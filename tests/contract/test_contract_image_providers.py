"""L4 契约层：锁死 `image_gen` 三家 provider 的响应契约与请求形态。

覆盖对象（契约范围）
------------------
1. 火山方舟 Ark（OpenAI 兼容 `images/generations`）：`data[0].url` / `data[0].b64_json`。
2. grsai 提交（`v1/draw/completions`、`v1/draw/nano-banana`）：`code==0` + `data.id`。
3. grsai 轮询（`v1/draw/result`）：`data.status` / `data.results[0].url` / `data.failure_reason`。
4. 云雾（`images/generations` 与 `images/edits` 两条分支）：`data[0].url` / `data[0].b64_json`。

测试场景
--------
1. 样例结构自检：四份 images 样例 + 两份 grsai 样例跑 schema，并用"把 code 改成非 0"
   反向验证 schema 真的能失败。
2. 三条链路逐分支：正常取值、b64 回退、结构漂移（缺 data / 空 data / 无 url-b64）、
   非 200 限流、业务错误码、缺 task_id、轮询 succeeded / failed / 空 results / 已超时。
3. 请求侧形态（与响应对偶，故一并锁死）：提交体字段名、参考图走 `urls`、banana 分支
   多传 `imageSize`、云雾 edits 走 multipart 且字段名 `image[]`。

验证点与预期结果
--------------
成功响应必须能取出可下载地址（`url` 优先、`b64_json` 兜底）；结构漂移与业务错误
一律收敛为 None 或带 provider msg 的 ValueError —— 绝不静默返回脏值、不因下标越界
崩溃、不打断整批生图的降级链；契约漂移必须被 schema 拦住，样例自检不能是空转。

打桩边界（L4）
------------
只锁数据结构解析/序列化契约，**不跨模块串联**（不碰 UI、存档、批量编排）：
`image_gen` 的模块级配置、`requests.post/get`、`time.sleep` 全部打桩，未编排的
URL 直接判失败，全程离线。

样例来源（见各文件 `_source`）
-----------------------------
- `实测脱敏`：火山方舟 Ark `images/generations`，2027-01-01 真实出图验证（AGENTS §9.2），
  仅保留代码真实读取的 `data[0].url`，其余响应字段未留存。
- `代码假设`：grsai / 云雾 / Ark 的 b64 形态，**未验证（无真实凭证）**，
  结构完全由 image_gen.py 的读取代码反推。
"""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import image_gen

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ARK_HOST = "https://ark.example/api/v3"
GRSAI_HOST = "https://grsai.example"
SOURCE_VALUES = ["实测脱敏", "代码假设"]


# ══════════════════════════════════════════════
# 契约 schema
# ══════════════════════════════════════════════

# OpenAI 兼容生图响应：data 非空数组，每项至少提供 url 或 b64_json 之一。
IMAGES_GENERATIONS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["data"],
    "properties": {
        "data": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "anyOf": [{"required": ["url"]}, {"required": ["b64_json"]}],
                "properties": {
                    "url": {"type": "string"},
                    "b64_json": {"type": "string"},
                },
            },
        },
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "additionalProperties": True,
}

# grsai 提交：code 必须为 0，且 data.id 为非空字符串。
GRSAI_SUBMIT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["code", "data"],
    "properties": {
        "code": {"const": 0},
        "msg": {"type": "string"},
        "data": {
            "type": "object",
            "required": ["id"],
            "properties": {"id": {"type": "string", "minLength": 1}},
        },
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "additionalProperties": True,
}

# grsai 轮询：succeeded 必须带 results[0].url；failed 必须带 failure_reason。
GRSAI_RESULT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["data"],
    "properties": {
        "code": {"type": "integer"},
        "data": {
            "type": "object",
            "required": ["status"],
            "properties": {"status": {"enum": ["succeeded", "failed"]}},
        },
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "allOf": [
        {
            "if": {"properties": {"data": {"properties": {"status": {"const": "succeeded"}}}}},
            "then": {
                "properties": {
                    "data": {
                        "required": ["results"],
                        "properties": {
                            "results": {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "object",
                                    "required": ["url"],
                                    "properties": {"url": {"type": "string"}},
                                },
                            }
                        },
                    }
                }
            },
        },
        {
            "if": {"properties": {"data": {"properties": {"status": {"const": "failed"}}}}},
            "then": {"properties": {"data": {"required": ["failure_reason"]}}},
        },
    ],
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
    """最小 requests.Response 替身：post 用 status_code/text，get 用 content。"""

    def __init__(self, payload=None, status_code: int = 200, content: bytes = b""):
        """模拟 requests.Response 的 status_code/text/content 三个字段，payload 即脱敏样例结构。"""
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)
        self.content = content

    def json(self):
        """模拟 requests.Response.json()：直接返回预置 dict，不解析 text，确保契约测试零真实 I/O。"""
        return self._payload


class _FakeHTTP:
    """按 URL 编排响应的 requests 替身；未编排的 URL 直接判失败。"""

    def __init__(self):
        """初始化请求记录与 URL → 响应路由表，供 route_post / route_get 预编排。"""
        self.posts: list[dict] = []
        self.gets: list[dict] = []
        self._post_routes: dict[str, object] = {}
        self._get_routes: dict[str, object] = {}

    def route_post(self, url: str, resp):
        """登记某 URL 的 POST 响应并按链式返回 self，方便在 fixture 里连续编排多家 provider。"""
        self._post_routes[url] = resp
        return self

    def route_get(self, url: str, resp):
        """登记某 URL 的 GET 响应并按链式返回 self，供轮询/下载分支编排。"""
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

    def posts_to(self, url: str) -> list[dict]:
        """按 URL 过滤 POST 记录，供断言某家 provider 被调了几次、请求体结构如何。"""
        return [c for c in self.posts if c["url"] == url]


@pytest.fixture
def http(monkeypatch) -> _FakeHTTP:
    """固定三家 provider 的模块级配置，并把 requests.post/get 换成路由替身。"""
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_BASE_URL", ARK_HOST)
    monkeypatch.setattr(image_gen, "ARK_IMAGE_MODEL", "model-DESENSITIZED")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_SIZE", "2K")
    monkeypatch.setattr(image_gen, "API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(image_gen, "BASE_URL", GRSAI_HOST)
    monkeypatch.setattr(image_gen, "HEADERS", {"Authorization": "Bearer sk-DESENSITIZED"})
    monkeypatch.setattr(image_gen, "YUNWU_API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(image_gen.time, "sleep", lambda s: None)

    fake = _FakeHTTP()
    monkeypatch.setattr(image_gen.requests, "post", fake.post)
    monkeypatch.setattr(image_gen.requests, "get", fake.get)
    return fake


ARK_URL = f"{ARK_HOST}/images/generations"
GRSAI_SUBMIT_URL = f"{GRSAI_HOST}/v1/draw/completions"
GRSAI_BANANA_URL = f"{GRSAI_HOST}/v1/draw/nano-banana"
GRSAI_POLL_URL = f"{GRSAI_HOST}/v1/draw/result"
YUNWU_GEN_URL = "https://yunwu.ai/v1/images/generations"
YUNWU_EDIT_URL = "https://yunwu.ai/v1/images/edits"


# ══════════════════════════════════════════════
# 一、样例结构自检
# ══════════════════════════════════════════════

@pytest.mark.parametrize("name", [
    "ark_images_generations.json",
    "ark_images_generations_b64.json",
    "yunwu_images_generations.json",
    "yunwu_images_generations_b64.json",
])
def test_生图响应样例符合OpenAI兼容schema(name):
    """测试场景：读取 Ark / 云雾的 images/generations 样例。
    验证点：data 必须是非空数组，且每项至少含 url 或 b64_json。
    预期结果：schema 校验零错误。
    """
    _validate(IMAGES_GENERATIONS_SCHEMA, _load(name), name)


def test_grsai提交样例符合schema():
    """测试场景：读取 grsai 提交响应样例。
    验证点：成功契约是 code==0 且 data.id 为非空字符串。
    预期结果：schema 校验零错误。
    """
    _validate(GRSAI_SUBMIT_SCHEMA, _load("grsai_draw_completions.json"), "grsai_draw_completions.json")


@pytest.mark.parametrize("name", ["grsai_draw_result.json", "grsai_draw_result_failed.json"])
def test_grsai轮询样例符合schema(name):
    """测试场景：读取 grsai 轮询的 succeeded / failed 两份样例。
    验证点：succeeded 必带 results[0].url，failed 必带 failure_reason。
    预期结果：schema 校验零错误。
    """
    _validate(GRSAI_RESULT_SCHEMA, _load(name), name)


def test_schema能捕获grsai提交失败码():
    """测试场景：把提交样例的 code 改成非 0（额度不足等业务错误）。
    验证点：契约要求 code 恒为 0，漂移必须被 schema 拦住。
    预期结果：至少 1 条错误，路径指向 code。
    """
    drifted = _load("grsai_draw_completions.json")
    drifted["code"] = 40001

    errors = list(Draft202012Validator(GRSAI_SUBMIT_SCHEMA).iter_errors(drifted))
    assert errors, "code!=0 时 schema 必须失败，否则 code==0 的契约形同虚设"
    assert any("code" in "/".join(str(p) for p in e.absolute_path) for e in errors)


# ══════════════════════════════════════════════
# 二、火山方舟 Ark
# ══════════════════════════════════════════════

def test_Ark从data0url取地址(http):
    """测试场景：Ark 返回实测样例（data[0].url）。
    验证点：_call_ark 必须返回 data[0].url，且请求体是 OpenAI 兼容生图结构。
    预期结果：返回值等于 https://cdn.example/ark-0.png，请求含 response_format=url。
    """
    http.route_post(ARK_URL, _FakeResp(_load("ark_images_generations.json")))

    assert image_gen._call_ark("画一个红色手提包") == "https://cdn.example/ark-0.png"
    body = http.posts_to(ARK_URL)[0]["kwargs"]["json"]
    assert body["response_format"] == "url", "契约：显式要求返回 url 而非 b64"


def test_Ark无url时回退b64_json(http):
    """测试场景：Ark 配置成返回 b64（样例标记为代码假设）。
    验证点：代码按 `url or b64_json` 取值，b64 形态必须可用。
    预期结果：返回 b64 字符串本身。
    """
    fixture = _load("ark_images_generations_b64.json")
    http.route_post(ARK_URL, _FakeResp(fixture))

    assert image_gen._call_ark("画图") == fixture["data"][0]["b64_json"]


@pytest.mark.parametrize("payload", [
    {"object": "list"},
    {"data": []},
    {"data": [{"revised_prompt": "只有改写后的提示词"}]},
])
def test_Ark响应结构漂移时降级为None(http, payload):
    """测试场景：Ark 返回缺 data / 空 data / 无 url-b64 的条目。
    验证点：结构漂移必须降级为 None 交给上层继续降级，不得抛异常打断整批生图。
    预期结果：_call_ark 返回 None。
    """
    http.route_post(ARK_URL, _FakeResp(payload))
    assert image_gen._call_ark("画图") is None


def test_Ark非200时降级为None(http):
    """测试场景：Ark 返回 429 限流。
    验证点：非 200 不抛异常，返回 None 让降级链继续。
    预期结果：_call_ark 返回 None，且只请求一次。
    """
    http.route_post(ARK_URL, _FakeResp({"error": "rate limited"}, status_code=429))
    assert image_gen._call_ark("画图") is None
    assert len(http.posts_to(ARK_URL)) == 1


# ══════════════════════════════════════════════
# 三、grsai 提交
# ══════════════════════════════════════════════

def test_grsai提交从data_id取任务号(http):
    """测试场景：grsai 提交返回 code==0 + data.id。
    验证点：_submit_gptimage2 返回任务号，请求体字段名与 provider 约定一致。
    预期结果：返回 task-example-grsai-1；body 含 model/prompt/aspectRatio/shutProgress/webHook。
    """
    http.route_post(GRSAI_SUBMIT_URL, _FakeResp(_load("grsai_draw_completions.json")))

    task_id = image_gen._submit_gptimage2("画一个包", "gpt-image-2", "1:1")
    assert task_id == "task-example-grsai-1"

    body = http.posts_to(GRSAI_SUBMIT_URL)[0]["kwargs"]["json"]
    assert body == {"model": "gpt-image-2", "prompt": "画一个包", "aspectRatio": "1:1",
                    "shutProgress": True, "webHook": "-1"}, "提交体字段名是 provider 契约的一部分"


def test_grsai提交带参考图时传urls(http):
    """测试场景：带 2 张参考图的公网 URL。
    验证点：参考图必须以 `urls` 数组字段传给 provider（不是 files、不是 image）。
    预期结果：body["urls"] 等于传入列表。
    """
    http.route_post(GRSAI_SUBMIT_URL, _FakeResp(_load("grsai_draw_completions.json")))
    refs = ["https://cdn.example/r0.png", "https://cdn.example/r1.png"]

    image_gen._submit_gptimage2("画图", "gpt-image-2", "1:1", ref_urls=refs)
    assert http.posts_to(GRSAI_SUBMIT_URL)[0]["kwargs"]["json"]["urls"] == refs


def test_grsai提交业务错误码抛ValueError(http):
    """测试场景：grsai 返回 code!=0（额度不足）。
    验证点：必须抛 ValueError 且异常文本带上 provider 的 msg，便于用户定位。
    预期结果：ValueError 文本含"提交失败"与 msg。
    """
    http.route_post(GRSAI_SUBMIT_URL,
                    _FakeResp({"code": 40001, "msg": "额度不足", "data": {}}))

    with pytest.raises(ValueError) as exc:
        image_gen._submit_gptimage2("画图", "gpt-image-2", "1:1")
    assert "提交失败" in str(exc.value) and "额度不足" in str(exc.value)


def test_grsai提交缺data_id抛ValueError(http):
    """测试场景：code==0 但 data 里没有 id（响应结构漂移）。
    验证点：不得把 None 当任务号继续轮询，必须立刻失败。
    预期结果：ValueError 文本含"未获取到 task_id"。
    """
    http.route_post(GRSAI_SUBMIT_URL, _FakeResp({"code": 0, "data": {}}))

    with pytest.raises(ValueError) as exc:
        image_gen._submit_gptimage2("画图", "gpt-image-2", "1:1")
    assert "未获取到 task_id" in str(exc.value)


def test_banana提交走独立端点并带imageSize(http):
    """测试场景：走 banana 后端提交。
    验证点：端点必须是 /v1/draw/nano-banana，且请求体多一个 imageSize 字段。
    预期结果：返回同一个任务号；body["imageSize"] == "4K"。
    """
    http.route_post(GRSAI_BANANA_URL, _FakeResp(_load("grsai_draw_completions.json")))

    assert image_gen._submit_banana("画图", "nano-banana", "1:1") == "task-example-grsai-1"
    body = http.posts_to(GRSAI_BANANA_URL)[0]["kwargs"]["json"]
    assert body["imageSize"] == "4K", "banana 分支多传 imageSize，是 provider 契约差异点"


def test_banana提交业务错误码抛ValueError(http):
    """测试场景：banana 端点返回 code!=0。
    验证点：与 gptimage2 提交同样必须抛 ValueError。
    预期结果：ValueError 文本含"提交失败"。
    """
    http.route_post(GRSAI_BANANA_URL, _FakeResp({"code": 50000, "msg": "model not found"}))
    with pytest.raises(ValueError) as exc:
        image_gen._submit_banana("画图", "nano-banana", "1:1")
    assert "提交失败" in str(exc.value)


# ══════════════════════════════════════════════
# 四、grsai 轮询
# ══════════════════════════════════════════════

def test_grsai轮询succeeded返回results0url(http):
    """测试场景：轮询到 status=succeeded 且 results 有 1 项。
    验证点：必须返回 results[0].url，并以 {"id": task_id} 查询。
    预期结果：返回 https://cdn.example/grsai-0.png。
    """
    http.route_post(GRSAI_POLL_URL, _FakeResp(_load("grsai_draw_result.json")))

    assert image_gen._poll("task-example-grsai-1") == "https://cdn.example/grsai-0.png"
    assert http.posts_to(GRSAI_POLL_URL)[0]["kwargs"]["json"] == {"id": "task-example-grsai-1"}


def test_grsai轮询failed返回None(http):
    """测试场景：轮询到 status=failed（内容审核拒绝）。
    验证点：失败必须降级为 None（P1-9：失败原因目前只 print，不向上传递）。
    预期结果：返回 None，且不抛异常。
    """
    http.route_post(GRSAI_POLL_URL, _FakeResp(_load("grsai_draw_result_failed.json")))
    assert image_gen._poll("task-example-grsai-1") is None


def test_grsai轮询succeeded但results为空时返回None(http):
    """测试场景：succeeded 但 results=[]（结构漂移）。
    验证点：不得因下标越界崩溃，必须降级为 None。
    预期结果：返回 None。
    """
    http.route_post(GRSAI_POLL_URL, _FakeResp({"code": 0, "data": {"status": "succeeded", "results": []}}))
    assert image_gen._poll("task-example-grsai-1") is None


def test_grsai轮询超时返回None且不继续打扰provider(http):
    """测试场景：deadline 已过（timeout=0）。
    验证点：循环必须先判时间再请求，超时后不得再发请求。
    预期结果：返回 None，且 POST 次数为 0。
    """
    assert image_gen._poll("task-example-grsai-1", timeout=0) is None
    assert http.posts_to(GRSAI_POLL_URL) == [], "超时后不应再请求 provider"


# ══════════════════════════════════════════════
# 五、云雾
# ══════════════════════════════════════════════

def test_云雾文生图从data0url取地址(http):
    """测试场景：无参考图时走 images/generations。
    验证点：必须命中云雾 generations 端点、JSON 体带 size，且取 data[0].url。
    预期结果：返回 https://cdn.example/yunwu-0.png。
    """
    http.route_post(YUNWU_GEN_URL, _FakeResp(_load("yunwu_images_generations.json")))

    assert image_gen._call_yunwu("画一个包", "gpt-image-2-all") == "https://cdn.example/yunwu-0.png"
    body = http.posts_to(YUNWU_GEN_URL)[0]["kwargs"]["json"]
    assert body == {"model": "gpt-image-2-all", "prompt": "画一个包", "size": "1024x1024"}


def test_云雾无url时回退b64_json(http):
    """测试场景：云雾配置成返回 b64（样例标记为代码假设）。
    验证点：代码按 `url or b64_json` 取值。
    预期结果：返回 b64 字符串本身。
    """
    fixture = _load("yunwu_images_generations_b64.json")
    http.route_post(YUNWU_GEN_URL, _FakeResp(fixture))

    assert image_gen._call_yunwu("画图", "gpt-image-2-all") == fixture["data"][0]["b64_json"]


def test_云雾带参考图时走images_edits分支(http):
    """测试场景：传入 1 张参考图 URL。
    验证点：必须先 GET 下载参考图，再以 multipart（字段名 image[]）POST 到 images/edits。
    预期结果：edits 端点收到 files 1 项 + data 含 model/prompt。
    """
    http.route_get("https://cdn.example/ref-0.png", _FakeResp(content=b"ref-bytes"))
    http.route_post(YUNWU_EDIT_URL, _FakeResp(_load("yunwu_images_generations.json")))

    out = image_gen._call_yunwu("画图", "gpt-image-2-all", ref_urls=["https://cdn.example/ref-0.png"])
    assert out == "https://cdn.example/yunwu-0.png", "edits 分支与 generations 共用 data[0] 取值契约"

    kwargs = http.posts_to(YUNWU_EDIT_URL)[0]["kwargs"]
    assert kwargs["data"] == {"model": "gpt-image-2-all", "prompt": "画图"}
    assert len(kwargs["files"]) == 1
    assert kwargs["files"][0][0] == "image[]", "multipart 字段名是 provider 契约"
    assert kwargs["files"][0][1][1] == b"ref-bytes"


@pytest.mark.parametrize("payload", [
    {"error": {"message": "model not found"}},
    {"data": []},
    {"code": 0, "result": "https://cdn.example/ignored.png"},
])
def test_云雾响应结构漂移时降级为None(http, payload):
    """测试场景：云雾返回业务错误 / 空 data / 非 data 包裹的结构。
    验证点：结构漂移或下标越界都必须被收敛成 None，交给上层降级到 grsai。
    预期结果：_call_yunwu 返回 None。
    """
    http.route_post(YUNWU_GEN_URL, _FakeResp(payload))
    assert image_gen._call_yunwu("画图", "gpt-image-2-all") is None
