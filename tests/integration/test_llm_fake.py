"""llm 调用的离线 fake 测试（T1-2）。

约束与设计：
- 全程不联网：`requests.post` 被 monkeypatch 替换为假实现，未编排的 URL 直接断言失败，
  因此任一用例通过即证明"零真实请求"。
- 不引入 `responses` 等新依赖（AGENTS §0-3 不改依赖），只做手工 fake。
- `llm` 的 API_KEY / BASE_URL / IMAGE_RELAY_URL / MODEL_ID 是 import 期读 env（P1-3），
  所以测试改的是模块属性，而不是 os.environ。
- 重试逻辑含 `time.sleep(2/4/8/16)`，一律打桩记录，避免用例真等 30s。
"""
import json

import pytest
import requests

import llm

CHAT_URL = "https://fake.yunwu.test/v1/chat/completions"
RELAY_URL = "https://fake.relay.test/upload"


# ══════════════════════════════════════════════
# 测试替身
# ══════════════════════════════════════════════

class _FakeResp:
    """最小 requests.Response 替身：只实现 llm 用到的 4 个成员。"""

    def __init__(self, payload=None, status_code: int = 200, text: str = ""):
        """记录假响应的 JSON 体、状态码与文本（模拟 chat/completions 的返回）。"""
        self._payload = payload
        self.status_code = status_code
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self):
        """返回预置 JSON 体；`payload=None` 时抛 ValueError（模拟非 JSON 响应）。"""
        if self._payload is None:
            raise ValueError("响应无 JSON 体")
        return self._payload

    def raise_for_status(self):
        """模拟 requests 的 4xx/5xx 抛 HTTPError 行为（用于验证"HTTP 错误不重试"）。"""
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)


def _chat_ok(content: str = "ok") -> _FakeResp:
    """正常的 chat/completions 响应。"""
    return _FakeResp({"choices": [{"message": {"content": content}}]})


def _relay_ok(url: str = "https://cdn.test/a.png") -> _FakeResp:
    """正常的中转上传响应。"""
    return _FakeResp({"url": url})


class _FakePost:
    """按 URL 编排响应的 requests.post 替身，并记录每次调用的参数。"""

    def __init__(self):
        """初始化调用记录、sleep 延迟记录与按 URL 的响应队列。"""
        self.calls: list[dict] = []      # [{"url": ..., "kwargs": {...}}]
        self.sleeps: list[float] = []    # llm.time.sleep 被调用的延迟序列
        self._queues: dict[str, list] = {}

    def route(self, url: str, *responses):
        """为某个 URL 预设响应序列；序列可含 _FakeResp 或异常实例，最后一项会被重复使用。"""
        self._queues[url] = list(responses)
        return self

    def __call__(self, url, **kwargs):
        """替身 `requests.post`：记录调用后按 URL 弹出预置响应，未编排的 URL 直接断言失败。

        只替换最外层库属性、不 mock `llm` 内部逻辑；llm 以 `llm.requests.post` 形式调用
        （调用时读属性），因此 monkeypatch 生效；若改成 `from requests import post` 会静默失效。
        """
        self.calls.append({"url": url, "kwargs": kwargs})
        queue = self._queues.get(url)
        if not queue:
            raise AssertionError(f"未编排的请求（说明真的发网络了）：{url}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def calls_to(self, url: str) -> list[dict]:
        """筛出发往该 URL 的全部调用记录，供断言请求体与重试次数。"""
        return [c for c in self.calls if c["url"] == url]


@pytest.fixture
def fake(monkeypatch) -> _FakePost:
    """替换 llm.requests.post 与 llm.time.sleep，并固定模块级配置常量。"""
    monkeypatch.setattr(llm, "API_KEY", "fake-key")
    monkeypatch.setattr(llm, "BASE_URL", CHAT_URL)
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", RELAY_URL)
    monkeypatch.setattr(llm, "MODEL_ID", "fake-model")

    post = _FakePost()
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", post.sleeps.append)
    return post


def _vision_content(call: dict) -> list:
    """取出 vision 请求 payload 里的 user content。"""
    return call["kwargs"]["json"]["messages"][1]["content"]


# ══════════════════════════════════════════════
# call_llm_json：JSON 清洗层（打桩 call_llm，不涉及 HTTP）
# ══════════════════════════════════════════════

@pytest.mark.parametrize("raw, expected", [
    ('{"a": 1}', {"a": 1}),
    ('{"a": "中文"}', {"a": "中文"}),
    ('```json\n{"a": 1}\n```', {"a": 1}),      # 带语言标记的围栏
    ('```\n{"a": 1}\n```', {"a": 1}),          # 无语言标记的围栏
    ('\n  {"a": 1}  \n', {"a": 1}),            # 前后空白
])
def test_call_llm_json_能从各种包裹形式解析(monkeypatch, raw, expected):
    """场景：裸 JSON / 带语言围栏 / 无语言围栏 / 前后空白 → 验证点：清洗层要能吃掉这些包裹 → 预期：都解析成同一 dict。"""
    monkeypatch.setattr(llm, "call_llm", lambda *a, **k: raw)
    assert llm.call_llm_json("prompt") == expected


def test_call_llm_json_透传用户与系统提示词(monkeypatch):
    """场景：同时给用户提示与系统提示 → 验证点：清洗层不得吞参或改写提示词 → 预期：call_llm 原样收到两者。"""
    seen = {}

    def fake_call(user_prompt, system_prompt="你是一个专业助手"):
        """替身 `call_llm`：记录收到的两条提示词并回一段合法 JSON。"""
        seen["user"], seen["system"] = user_prompt, system_prompt
        return '{"ok": true}'

    monkeypatch.setattr(llm, "call_llm", fake_call)
    llm.call_llm_json("用户提示", system_prompt="系统提示")
    assert seen == {"user": "用户提示", "system": "系统提示"}


def test_call_llm_json_非法JSON抛ValueError并附原始输出(monkeypatch):
    """场景：模型回一段非 JSON 文本 → 验证点：解析失败必须报错并回显原文 → 预期：ValueError 文本含原因与原输出。"""
    raw = "这不是 JSON"
    monkeypatch.setattr(llm, "call_llm", lambda *a, **k: raw)
    with pytest.raises(ValueError) as exc:
        llm.call_llm_json("prompt")
    assert "JSON解析失败" in str(exc.value)
    assert raw in str(exc.value)   # 原始输出必须回显，便于用户与日志定位


def test_已知缺陷P1_7_带前置解释的JSON解析失败(monkeypatch):
    """锁定 P1-7 现状：只剥离 ``` 围栏，模型多说一句解释就解析失败。

    修复 P1-7（提取首个 JSON 片段 + 修复重试）后，本用例应改为断言解析成功。
    """
    raw = '好的，以下是商品文案：\n{"title_core": "测试包"}'
    monkeypatch.setattr(llm, "call_llm", lambda *a, **k: raw)
    with pytest.raises(ValueError):
        llm.call_llm_json("prompt")


# ══════════════════════════════════════════════
# call_llm：HTTP 层与重试策略
# ══════════════════════════════════════════════

def test_call_llm_请求结构与响应解析(fake):
    """场景：chat 接口正常返回 → 验证点：鉴权头/模型/stream=False/消息顺序/超时都要对上 → 预期：返回 content 文本。"""
    fake.route(CHAT_URL, _chat_ok("你好"))
    assert llm.call_llm("用户问题", "系统提示") == "你好"

    kw = fake.calls_to(CHAT_URL)[0]["kwargs"]
    assert kw["headers"]["Authorization"] == "Bearer fake-key"
    assert kw["json"]["model"] == "fake-model"
    assert kw["json"]["stream"] is False
    assert kw["json"]["messages"] == [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "用户问题"},
    ]
    assert kw["timeout"] == llm.TIMEOUT


def test_call_llm_HTTP错误不重试(fake):
    """HTTPError 不在重试白名单（SSL/连接/超时）内，应立即失败。"""
    fake.route(CHAT_URL, _FakeResp({"error": "boom"}, status_code=500))
    with pytest.raises(requests.exceptions.HTTPError):
        llm.call_llm("q")
    assert len(fake.calls_to(CHAT_URL)) == 1
    assert fake.sleeps == []


def test_call_llm_连接错误按指数退避重试后成功(fake):
    """场景：连续 2 次 ConnectionError 后成功 → 验证点：退避延迟必须是 2、4 的指数序列且共调 3 次 → 预期：最终拿到文本。"""
    fake.route(
        CHAT_URL,
        requests.exceptions.ConnectionError("第一次失败"),
        requests.exceptions.ConnectionError("第二次失败"),
        _chat_ok("重试成功"),
    )
    assert llm.call_llm("q") == "重试成功"
    assert len(fake.calls_to(CHAT_URL)) == 3
    assert fake.sleeps == [llm.RETRY_DELAY, llm.RETRY_DELAY * 2]   # [2, 4]


def test_call_llm_超时同样重试(fake):
    """场景：首次 Timeout → 验证点：超时也必须进重试白名单（只等 1 个退避周期）→ 预期：第二次成功。"""
    fake.route(CHAT_URL, requests.exceptions.Timeout("慢"), _chat_ok("ok"))
    assert llm.call_llm("q") == "ok"
    assert fake.sleeps == [llm.RETRY_DELAY]


def test_call_llm_重试耗尽后抛出原异常(fake):
    """场景：连接错误一直不恢复 → 验证点：重试次数必须封顶（首次 + MAX_RETRIES）且延迟为 2/4/8/16 → 预期：抛出原异常。"""
    fake.route(CHAT_URL, requests.exceptions.ConnectionError("一直失败"))
    with pytest.raises(requests.exceptions.ConnectionError):
        llm.call_llm("q")
    assert len(fake.calls_to(CHAT_URL)) == llm.MAX_RETRIES + 1   # 首次 + 4 次重试
    assert fake.sleeps == [2, 4, 8, 16]


# ══════════════════════════════════════════════
# call_llm_vision：图片分支与中转链路
# ══════════════════════════════════════════════

def test_vision_纯URL图片不触发中转上传(fake):
    """场景：images 全是已有 URL → 验证点：不得多走一次中转上传 → 预期：content 为 text + image_url 两块，RELAY 零调用。"""
    fake.route(CHAT_URL, _chat_ok("描述"))
    assert llm.call_llm_vision("看图", ["https://cdn.test/a.png"]) == "描述"

    assert fake.calls_to(RELAY_URL) == []      # 已是 URL，不应再上传
    content = _vision_content(fake.calls_to(CHAT_URL)[0])
    assert content == [
        {"type": "text", "text": "看图"},
        {"type": "image_url", "image_url": {"url": "https://cdn.test/a.png"}},
    ]


def test_vision_使用识图超时常量(fake):
    """场景：识图请求发出 → 验证点：识图必须用更长的 VISION_TIMEOUT 而非普通 TIMEOUT → 预期：timeout 等于该常量。"""
    fake.route(CHAT_URL, _chat_ok("描述"))
    llm.call_llm_vision("看图", ["https://cdn.test/a.png"])
    assert fake.calls_to(CHAT_URL)[0]["kwargs"]["timeout"] == llm.VISION_TIMEOUT


def test_vision_bytes先上传中转再使用返回URL(fake):
    """场景：images 传原始 bytes → 验证点：必须先上传中转（字段名/MIME/ngrok 头/超时）再用其 URL → 预期：模型收到中转 URL。"""
    fake.route(RELAY_URL, _relay_ok("https://cdn.test/up.png"))
    fake.route(CHAT_URL, _chat_ok("描述"))

    assert llm.call_llm_vision("看图", [b"\x89PNG\r\n"], filenames=["a.png"]) == "描述"

    up = fake.calls_to(RELAY_URL)[0]["kwargs"]
    filename, content, mime = up["files"]["image"]
    assert (filename, content, mime) == ("a.png", b"\x89PNG\r\n", "image/png")
    assert up["headers"]["ngrok-skip-browser-warning"] == "true"
    assert up["timeout"] == llm.IMG_UPLOAD_TIMEOUT

    content = _vision_content(fake.calls_to(CHAT_URL)[0])
    assert content[1]["image_url"]["url"] == "https://cdn.test/up.png"


def test_vision_中转返回无协议URL时补http前缀(fake):
    """场景：中转返回 `cdn.test/up.png`（无协议）→ 验证点：必须补齐协议否则模型侧无法取图 → 预期：image_url 为 http:// 开头。"""
    fake.route(RELAY_URL, _relay_ok("cdn.test/up.png"))
    fake.route(CHAT_URL, _chat_ok("描述"))
    llm.call_llm_vision("看图", [b"x"])
    assert _vision_content(fake.calls_to(CHAT_URL)[0])[1]["image_url"]["url"] == "http://cdn.test/up.png"


def test_vision_按文件后缀推断MIME(fake):
    """场景：上传 `x.jpg` → 验证点：MIME 必须按后缀推断成 image/jpeg → 预期：multipart 第三项为该 MIME。"""
    fake.route(RELAY_URL, _relay_ok())
    fake.route(CHAT_URL, _chat_ok("描述"))
    llm.call_llm_vision("看图", [b"a"], filenames=["x.jpg"])
    assert fake.calls_to(RELAY_URL)[0]["kwargs"]["files"]["image"][2] == "image/jpeg"


def test_vision_未提供文件名时按序号命名(fake):
    """场景：bytes 不带 filenames 且有两张 → 验证点：上传文件名必须有稳定兜底且互不覆盖 → 预期：image_0.png / image_1.png。"""
    fake.route(RELAY_URL, _relay_ok())
    fake.route(CHAT_URL, _chat_ok("描述"))
    llm.call_llm_vision("看图", [b"a", b"b"])
    names = [c["kwargs"]["files"]["image"][0] for c in fake.calls_to(RELAY_URL)]
    assert names == ["image_0.png", "image_1.png"]


def test_vision_不支持的图片类型抛TypeError且不发请求(fake):
    """场景：images 混入 int → 验证点：必须发请求前就失败并指出是第几个元素 → 预期：TypeError 含 images[1] 且零调用。"""
    with pytest.raises(TypeError) as exc:
        llm.call_llm_vision("看图", ["https://cdn.test/a.png", 123])
    assert "images[1]" in str(exc.value)
    assert fake.calls == []


def test_vision_未配置中转时内联data_url直传模型(fake, monkeypatch):
    """中转未配置 ≠ 识图不可用：bytes 走 base64 data URL 内联，不发第三方上传。

    实测依据（2027-01-01）：DeepSeek 接受 data URL，纯红图返回"红色"。
    """
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    fake.route(CHAT_URL, _chat_ok("描述"))

    assert llm.call_llm_vision("看图", [b"\x89PNG\r\n"], filenames=["a.png"]) == "描述"

    assert fake.calls_to(RELAY_URL) == []          # 关键：完全不碰中转
    url = _vision_content(fake.calls_to(CHAT_URL)[0])[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")


def test_vision_内联data_url按后缀推断MIME(fake, monkeypatch):
    """场景：中转未配置 + 文件名 `x.jpg` → 验证点：内联 data URL 的 MIME 也要按后缀推断 → 预期：前缀为 data:image/jpeg;base64,。"""
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    fake.route(CHAT_URL, _chat_ok("描述"))
    llm.call_llm_vision("看图", [b"a"], filenames=["x.jpg"])
    url = _vision_content(fake.calls_to(CHAT_URL)[0])[1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")


def test_vision_中转上传失败时报错且不调用模型(fake):
    """场景：中转返回 413 → 验证点：拿不到图片地址就不得请求模型（否则得到"看不到图"的假结果）→ 预期：报错含 413 且 chat 零调用。"""
    fake.route(RELAY_URL, _FakeResp({"err": "too large"}, status_code=413, text="too large"))
    with pytest.raises(Exception) as exc:
        llm.call_llm_vision("看图", [b"x"])
    assert "413" in str(exc.value)
    assert fake.calls_to(CHAT_URL) == []


def test_vision_中转未返回URL时报错(fake):
    """场景：中转 200 但响应无 url → 验证点：不得把 None 当图片地址交给模型 → 预期：报错含"未返回 URL"且 chat 零调用。"""
    fake.route(RELAY_URL, _FakeResp({"data": {}}))
    with pytest.raises(Exception) as exc:
        llm.call_llm_vision("看图", [b"x"])
    assert "未返回 URL" in str(exc.value)
    assert fake.calls_to(CHAT_URL) == []


def test_已知缺陷P1_8_识图网络错误不重试(fake):
    """锁定 P1-8 现状：call_llm_vision 未复用 _call 的重试，网络抖动一次即整步失败。

    修复 P1-8（加入退避重试）后，本用例应改为断言重试成功。
    """
    fake.route(CHAT_URL, requests.exceptions.ConnectionError("抖动"))
    with pytest.raises(requests.exceptions.ConnectionError):
        llm.call_llm_vision("看图", ["https://cdn.test/a.png"])
    assert len(fake.calls_to(CHAT_URL)) == 1
    assert fake.sleeps == []


# ══════════════════════════════════════════════
# call_llm_vision_json：识图 + JSON 清洗
# ══════════════════════════════════════════════

@pytest.mark.parametrize("raw", [
    '{"material_guess": "PU"}',
    '```json\n{"material_guess": "PU"}\n```',
])
def test_vision_json_解析正常与围栏JSON(monkeypatch, raw):
    """场景：识图模型回裸 JSON 或 ```json 围栏 → 验证点：识图 JSON 清洗必须吞掉围栏 → 预期：解析出同一 dict。"""
    monkeypatch.setattr(llm, "call_llm_vision", lambda *a, **k: raw)
    assert llm.call_llm_vision_json("看图", ["https://cdn.test/a.png"]) == {"material_guess": "PU"}


def test_vision_json_非法JSON抛ValueError并附原始输出(monkeypatch):
    """场景：识图模型回一句自然语言 → 验证点：不得静默返回空 dict，必须回显原文便于定位 → 预期：ValueError 含原因与原文。"""
    raw = "看起来是一只黑色的包"
    monkeypatch.setattr(llm, "call_llm_vision", lambda *a, **k: raw)
    with pytest.raises(ValueError) as exc:
        llm.call_llm_vision_json("看图", [])
    assert "JSON解析失败" in str(exc.value)
    assert raw in str(exc.value)
