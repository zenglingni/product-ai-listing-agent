"""L4 契约层：锁死 `video_gen` 两家 provider 的响应契约。

契约范围
--------
1. 智谱 BigModel（CogVideoX）：提交 `POST {base}/videos/generations` 返回 `id`；
   查询 `GET {base}/async-result/{id}` 返回 `task_status` + `video_result[].url`。
2. 云雾：提交 `POST {base}/v1/video/create` 返回 `id`；
   查询 `GET {base}/v1/video/query` 返回 `status` + `video_url`。
3. 状态机契约：`SUCCESS_STATUSES` / `FINAL_STATUSES` / `extract_video_url`
   必须同时覆盖两种结构，成功 URL 必须能下载落盘为 mp4。

样例来源（见各文件 `_source`）
-----------------------------
- `实测脱敏`：智谱 CogVideoX `videos/generations`（返回 id）与 `async-result`
  （`task_status=SUCCESS` + `video_result[0].url`），2027-01-01 真实端到端验证
  （AGENTS §9.2：提交 → 36.7s → 下载 894KB mp4）。仅保留代码真实读取的字段。
- `代码假设`：云雾的 create/query 与智谱的 FAIL 结构，**未验证（无真实凭证）**。

全程离线：requests 的 post/get 一律打桩，sleep 打桩，未编排的 URL 直接判失败。
"""
import json
import re
from pathlib import Path

import pytest
import requests
from jsonschema import Draft202012Validator

import video_gen

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ZHIIPU_HOST = "https://zhipu.example/api/paas/v4"
YUNWU_HOST = "https://yunwu.example"
SOURCE_VALUES = ["实测脱敏", "代码假设"]


# ══════════════════════════════════════════════
# 契约 schema
# ══════════════════════════════════════════════

# 提交：两家都只承诺一个非空 id。
VIDEO_CREATE_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["id"],
    "properties": {"id": {"type": "string", "minLength": 1}},
    "_source": {"type": "string", "enum": SOURCE_VALUES},
    "additionalProperties": True,
}

# 智谱查询：SUCCESS 时必须给 video_result[0].url。
ZHIPU_RESULT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["task_status"],
    "properties": {
        "task_status": {"enum": ["PROCESSING", "SUCCESS", "FAIL"]},
        "video_result": {
            "type": "array",
            "items": {"type": "object", "required": ["url"],
                      "properties": {"url": {"type": "string"}}},
        },
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "allOf": [
        {
            "if": {"properties": {"task_status": {"const": "SUCCESS"}}},
            "then": {"required": ["video_result"],
                     "properties": {"video_result": {"minItems": 1}}},
        }
    ],
    "additionalProperties": True,
}

# 云雾查询：video_url 是独立字段（不是 video_result 数组）。
YUNWU_RESULT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["status"],
    "properties": {
        "status": {"type": "string"},
        "video_url": {"type": "string"},
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "additionalProperties": True,
}


def _load(name: str) -> dict:
    """读取一份脱敏样例。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _validate(schema, fixture, name: str) -> None:
    """用 Draft202012 校验样例，失败时把错误打全。"""
    errors = list(Draft202012Validator(schema).iter_errors(fixture))
    assert errors == [], f"{name} 不符合契约 schema：{errors}"


# ══════════════════════════════════════════════
# HTTP 替身
# ══════════════════════════════════════════════

class _FakeResp:
    """最小 requests.Response 替身。"""

    def __init__(self, payload=None, status_code: int = 200):
        """模拟 requests.Response 的 status_code/text，payload 即脱敏视频任务样例。"""
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        """模拟 requests.Response.json()：直接返回预置 dict，保证契约层不落真实 I/O。"""
        return self._payload

    def raise_for_status(self):
        """模拟 4xx/5xx 时抛 HTTPError（status_code < 400 时不抛），供任务失败分支契约使用。"""
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)


class _FakeStreamResp(_FakeResp):
    """下载用替身：按块返回视频字节。"""

    def __init__(self, chunks):
        """继承基础替身（body 为空 dict），额外持有分块视频字节列表。"""
        super().__init__({})
        self._chunks = chunks

    def iter_content(self, size):
        """模拟 requests.Response.iter_content：断言分块大小必须是 8192，再逐块吐出预置字节。"""
        assert size == 8192, "下载必须按 8192 字节分块写入"
        yield from self._chunks


class _FakeHTTP:
    """按 URL 编排响应的 requests 替身；未编排的 URL 直接判失败。"""

    def __init__(self):
        """初始化请求记录与 URL → 响应路由表，供 route_post / route_get 预编排。"""
        self.posts: list[dict] = []
        self.gets: list[dict] = []
        self._post_routes: dict[str, object] = {}
        self._get_routes: dict[str, object] = {}

    def route_post(self, url: str, resp):
        """登记某 URL 的 POST 响应并按链式返回 self，方便在 fixture 里连续编排智谱/云雾两家 provider。"""
        self._post_routes[url] = resp
        return self

    def route_get(self, url: str, resp):
        """登记某 URL 的 GET 响应并按链式返回 self，供轮询任务与下载分支编排。"""
        self._get_routes[url] = resp
        return self

    def post(self, url, **kwargs):
        """模拟 requests.post：记录调用；未编排的 URL 直接断言失败，防止真的发网络。"""
        self.posts.append({"url": url, "kwargs": kwargs})
        if url not in self._post_routes:
            raise AssertionError(f"未编排的 POST（说明真的发网络了）：{url}")
        return self._post_routes[url]

    def get(self, url, **kwargs):
        """模拟 requests.get：记录调用；未编排的 URL 直接断言失败，防止真的发网络。"""
        self.gets.append({"url": url, "kwargs": kwargs})
        if url not in self._get_routes:
            raise AssertionError(f"未编排的 GET（说明真的发网络了）：{url}")
        return self._get_routes[url]


@pytest.fixture
def http(monkeypatch) -> _FakeHTTP:
    """固定两家 provider 的模块级配置，并把 requests 与 sleep 换成替身。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(video_gen, "ZHIPU_BASE_URL", ZHIIPU_HOST)
    monkeypatch.setattr(video_gen, "ZHIPU_VIDEO_MODEL", "model-DESENSITIZED")
    monkeypatch.setattr(video_gen, "API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(video_gen, "API_BASE", YUNWU_HOST)
    monkeypatch.setattr(video_gen, "MODEL", "model-DESENSITIZED")
    monkeypatch.setattr(video_gen.time, "sleep", lambda s: None)

    fake = _FakeHTTP()
    monkeypatch.setattr(video_gen.requests, "post", fake.post)
    monkeypatch.setattr(video_gen.requests, "get", fake.get)
    return fake


@pytest.fixture
def yunwu_mode(monkeypatch):
    """切到云雾分支（无智谱 key）。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "")


ZP_CREATE_URL = f"{ZHIIPU_HOST}/videos/generations"
ZP_RESULT_URL = f"{ZHIIPU_HOST}/async-result/task-example-zhipu-1"
YW_CREATE_URL = f"{YUNWU_HOST}/v1/video/create"
YW_QUERY_URL = f"{YUNWU_HOST}/v1/video/query"


# ══════════════════════════════════════════════
# 一、样例结构自检
# ══════════════════════════════════════════════

@pytest.mark.parametrize("name", ["zhipu_videos_generations.json", "yunwu_video_create.json"])
def test_提交响应样例符合schema(name):
    """测试场景：读取智谱 / 云雾的提交响应样例。
    验证点：两家都只承诺一个非空 id。
    预期结果：schema 校验零错误。
    """
    _validate(VIDEO_CREATE_SCHEMA, _load(name), name)


def test_智谱查询样例符合schema():
    """测试场景：读取智谱 SUCCESS 查询样例。
    验证点：task_status 与 video_result[0].url 必须齐备。
    预期结果：schema 校验零错误。
    """
    _validate(ZHIPU_RESULT_SCHEMA, _load("zhipu_async_result_success.json"),
              "zhipu_async_result_success.json")


def test_智谱失败样例符合schema():
    """测试场景：读取智谱 FAIL 查询样例（结构为代码假设）。
    验证点：FAIL 也是合法终态，必须能被 schema 接受。
    预期结果：schema 校验零错误。
    """
    _validate(ZHIPU_RESULT_SCHEMA, _load("zhipu_async_result_fail.json"),
              "zhipu_async_result_fail.json")


def test_云雾查询样例符合schema():
    """测试场景：读取云雾 completed 查询样例（结构为代码假设）。
    验证点：云雾把视频地址放在顶层 video_url，而不是 video_result 数组。
    预期结果：schema 校验零错误，且样例无 video_result 键。
    """
    fixture = _load("yunwu_video_query_success.json")
    _validate(YUNWU_RESULT_SCHEMA, fixture, "yunwu_video_query_success.json")
    assert "video_result" not in fixture, "云雾结构差异点：视频地址用顶层 video_url"


def test_schema能捕获智谱SUCCESS缺video_result():
    """测试场景：把智谱 SUCCESS 样例的 video_result 删掉。
    验证点：契约要求 SUCCESS 必带 video_result，漂移必须被 schema 拦住。
    预期结果：至少 1 条错误。
    """
    drifted = _load("zhipu_async_result_success.json")
    drifted.pop("video_result")

    errors = list(Draft202012Validator(ZHIPU_RESULT_SCHEMA).iter_errors(drifted))
    assert errors, "SUCCESS 缺 video_result 时 schema 必须失败"


# ══════════════════════════════════════════════
# 二、智谱链路
# ══════════════════════════════════════════════

def test_智谱提交返回id且图片内联为data_url(http):
    """测试场景：配置了智谱 key 时提交视频任务。
    验证点：必须命中 /videos/generations、返回 id，且图片以 data URL 内联。
    预期结果：返回 task-example-zhipu-1；body["image_url"] 以 data:image/png;base64, 开头。
    """
    http.route_post(ZP_CREATE_URL, _FakeResp(_load("zhipu_videos_generations.json")))

    assert video_gen.create_video("让包缓慢旋转", b"\x89PNG", "a.png") == "task-example-zhipu-1"

    body = http.posts[0]["kwargs"]["json"]
    assert body["model"] == "model-DESENSITIZED"
    assert body["prompt"] == "让包缓慢旋转"
    assert body["image_url"].startswith("data:image/png;base64,"), "智谱契约：image_url 接受内联图"


def test_智谱查询返回task_status与video_result(http):
    """测试场景：查询智谱任务结果。
    验证点：必须命中 /async-result/{id}，且原样返回 provider 响应。
    预期结果：返回的 dict 与样例逐键相等。
    """
    fixture = _load("zhipu_async_result_success.json")
    http.route_get(ZP_RESULT_URL, _FakeResp(fixture))

    assert video_gen.query_task("task-example-zhipu-1") == fixture
    assert http.gets[0]["url"] == ZP_RESULT_URL


def test_智谱SUCCESS时提取并返回video_result地址(http):
    """测试场景：轮询到 task_status=SUCCESS。
    验证点：extract_video_url 取 video_result[0].url；poll_until_done 原样返回它。
    预期结果：两者都等于 https://cdn.example/v.mp4；进度回调收到 100。
    """
    fixture = _load("zhipu_async_result_success.json")
    http.route_get(ZP_RESULT_URL, _FakeResp(fixture))
    seen = []

    assert video_gen.extract_video_url(fixture) == "https://cdn.example/v.mp4"
    assert video_gen.poll_until_done("task-example-zhipu-1",
                                     callback=lambda s, p: seen.append((s, p))) == "https://cdn.example/v.mp4"
    assert seen == [("SUCCESS", 100)], "智谱 SUCCESS 必须映射到进度 100"


def test_智谱提交缺id时抛异常(http):
    """测试场景：智谱提交响应没有 id（结构漂移）。
    验证点：不得把 None 当任务号返回，必须立刻失败。
    预期结果：Exception 文本含"提交失败"。
    """
    http.route_post(ZP_CREATE_URL, _FakeResp({"task_status": "PROCESSING"}))

    with pytest.raises(Exception) as exc:
        video_gen.create_video("提示", b"x", "a.png")
    assert "提交失败" in str(exc.value)


# ══════════════════════════════════════════════
# 三、云雾链路
# ══════════════════════════════════════════════

def test_云雾提交返回id且带比例与尺寸(http, yunwu_mode):
    """测试场景：未配置智谱 key 时提交视频任务（云雾分支）。
    验证点：必须命中 /v1/video/create，body 带 aspect_ratio/size/images 数组。
    预期结果：返回 task-example-yunwu-1；images[0] 以 data:image/png;base64, 开头。
    """
    http.route_post(YW_CREATE_URL, _FakeResp(_load("yunwu_video_create.json")))

    assert video_gen.create_video("提示", b"\x89PNG", "a.png") == "task-example-yunwu-1"

    body = http.posts[0]["kwargs"]["json"]
    assert body["aspect_ratio"] == video_gen.ASPECT_RATIO
    assert body["size"] == video_gen.SIZE
    assert body["images"][0].startswith("data:image/png;base64,")


def test_云雾查询走v1_video_query(http, yunwu_mode):
    """测试场景：查询云雾任务结果。
    验证点：必须命中 /v1/video/query 并用 params 传 id，原样返回响应。
    预期结果：返回的 dict 与样例逐键相等，params == {"id": ...}。
    """
    fixture = _load("yunwu_video_query_success.json")
    http.route_get(YW_QUERY_URL, _FakeResp(fixture))

    assert video_gen.query_task("task-example-yunwu-1") == fixture
    assert http.gets[0]["kwargs"]["params"] == {"id": "task-example-yunwu-1"}


def test_云雾completed时提取并返回video_url(http, yunwu_mode):
    """测试场景：轮询到 status=completed。
    验证点：extract_video_url 取顶层 video_url；poll_until_done 原样返回它。
    预期结果：两者都等于 https://cdn.example/v-yunwu.mp4；进度回调收到 100。
    """
    fixture = _load("yunwu_video_query_success.json")
    http.route_get(YW_QUERY_URL, _FakeResp(fixture))
    seen = []

    url = video_gen.extract_video_url(fixture)
    assert url == "https://cdn.example/v-yunwu.mp4"
    assert video_gen.poll_until_done("task-example-yunwu-1",
                                     callback=lambda s, p: seen.append((s, p))) == url
    assert seen == [("completed", 100)], "云雾 completed 必须映射到进度 100"


def test_云雾提交缺id时抛异常(http, yunwu_mode):
    """测试场景：云雾提交响应没有 id。
    验证点：必须立刻失败而不是返回 None。
    预期结果：Exception 文本含"提交失败"。
    """
    http.route_post(YW_CREATE_URL, _FakeResp({"status": "queued"}))

    with pytest.raises(Exception) as exc:
        video_gen.create_video("提示", b"x", "a.png")
    assert "提交失败" in str(exc.value)


# ══════════════════════════════════════════════
# 四、状态机与地址提取契约
# ══════════════════════════════════════════════

def test_成功状态集合同时覆盖两家且都是终态():
    """测试场景：检查模块级状态集合常量。
    验证点：SUCCESS_STATUSES 必须同时含云雾 completed 与智谱 SUCCESS（BUG-2 回归），
              且必须全部包含在 FINAL_STATUSES 内，否则轮询会漏判终态。
    预期结果：集合相等且是 FINAL_STATUSES 的子集。
    """
    assert set(video_gen.SUCCESS_STATUSES) == {"completed", "SUCCESS"}, \
        "调用方判断可下载时依赖该集合，漏掉任一 provider 都会导致成功不下载"
    assert set(video_gen.SUCCESS_STATUSES) <= video_gen.FINAL_STATUSES
    assert {"failed", "FAIL"} <= video_gen.FINAL_STATUSES


def test_顶层status优先于task_status(http, yunwu_mode):
    """测试场景：响应里同时有 status 与 task_status，且取值矛盾。
    验证点：代码按 `status or task_status` 取值，status 必须优先。
    预期结果：以 status=completed 判定成功并取 video_url。
    """
    http.route_get(YW_QUERY_URL, _FakeResp({
        "status": "completed",
        "task_status": "FAIL",
        "video_url": "https://cdn.example/v-yunwu.mp4",
    }))
    assert video_gen.poll_until_done("task-example-yunwu-1") == "https://cdn.example/v-yunwu.mp4"


def test_成功但无视频地址时抛异常(http):
    """测试场景：智谱 SUCCESS 但 video_result=[]（结构漂移）。
    验证点：必须抛异常把结构问题暴露出来，不得返回 None 让下游写坏文件。
    预期结果：Exception 文本含"完成但无视频地址"。
    """
    http.route_get(ZP_RESULT_URL, _FakeResp({"task_status": "SUCCESS", "video_result": []}))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("task-example-zhipu-1")
    assert "完成但无视频地址" in str(exc.value)


def test_失败终态抛异常并带上provider错误(http):
    """测试场景：智谱返回 task_status=FAIL。
    验证点：FAIL 必须命中 FINAL_STATUSES 并抛异常，异常文本带状态与 provider 报错。
    预期结果：Exception 文本含 "FAIL" 与 error.message。
    """
    fixture = _load("zhipu_async_result_fail.json")
    http.route_get(ZP_RESULT_URL, _FakeResp(fixture))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("task-example-zhipu-1")
    assert "FAIL" in str(exc.value)
    assert fixture["error"]["message"] in str(exc.value), "provider 的错误原因必须透出"


def test_未知状态一直不终态时轮询超时(http, monkeypatch):
    """测试场景：provider 始终返回 PROCESSING，直到轮询次数耗尽。
    验证点：非终态不得提前返回，必须按 POLL_TIMEOUT 次数轮询后抛超时。
    预期结果：Exception 文本含"轮询超时"，且实际轮询次数等于 POLL_TIMEOUT。
    """
    monkeypatch.setattr(video_gen, "POLL_TIMEOUT", 2)
    http.route_get(ZP_RESULT_URL, _FakeResp({"task_status": "PROCESSING", "video_result": []}))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("task-example-zhipu-1")
    assert "轮询超时" in str(exc.value)
    assert len(http.gets) == 2, "必须恰好轮询 POLL_TIMEOUT 次"


@pytest.mark.parametrize("data, expected", [
    ({"video_url": "https://cdn.example/a.mp4"}, "https://cdn.example/a.mp4"),
    ({"video_result": [{"url": "https://cdn.example/b.mp4"}]}, "https://cdn.example/b.mp4"),
    ({"video_result": []}, None),
    ({"video_result": [{"url": ""}]}, ""),
    ({}, None),
])
def test_地址提取兼容两种结构且漂移返回None(data, expected):
    """测试场景：喂入两种 provider 的地址结构与三种漂移形态。
    验证点：extract_video_url 先读 video_url、再读 video_result[0].url，取不到才返回 None；
              空串属于"取到了但不可用"，原样返回，由调用方用真值判断兜住。
    预期结果：返回值与 expected 严格相等。
    """
    assert video_gen.extract_video_url(data) == expected


# ══════════════════════════════════════════════
# 五、产物落盘契约
# ══════════════════════════════════════════════

def test_视频地址可下载为mp4落盘(http, tmp_path):
    """测试场景：把 provider 返回的视频地址下载到本地目录。
    验证点：必须按 8192 字节分块写入、文件名符合 video_<ts>.mp4、内容与响应字节一致。
    预期结果：返回绝对路径存在，后缀 .mp4，文件内容等于两块字节拼接。
    """
    chunks = [b"fake-mp4-head", b"fake-mp4-tail"]
    http.route_get("https://cdn.example/v.mp4", _FakeStreamResp(chunks))

    path = video_gen.download_video("https://cdn.example/v.mp4", save_dir=str(tmp_path))

    assert Path(path).exists(), "下载后必须真实落盘"
    assert re.fullmatch(r"video_\d{8}_\d{6}\.mp4", Path(path).name), \
        f"文件名契约是 video_<YYYYmmdd_HHMMSS>.mp4，实际 {Path(path).name}"
    assert Path(path).read_bytes() == b"".join(chunks)


@pytest.mark.parametrize("filename, expected_prefix", [
    ("a.jpg", "data:image/jpeg;base64,"),
    ("a.jpeg", "data:image/jpeg;base64,"),
    ("a.webp", "data:image/webp;base64,"),
    ("a.png", "data:image/png;base64,"),
    ("a.bmp", "data:image/png;base64,"),   # 未知后缀回落 png
])
def test_内联图的MIME由文件后缀决定(filename, expected_prefix):
    """测试场景：用不同后缀的文件名内联首帧图片。
    验证点：_to_base64 只认 jpg/jpeg/webp，其余一律按 image/png 处理。
    预期结果：data URL 前缀与 expected_prefix 相等。
    """
    url = video_gen._to_base64(b"\x89PNG", filename)
    assert url.startswith(expected_prefix), f"{filename} 的 MIME 前缀应为 {expected_prefix}"
