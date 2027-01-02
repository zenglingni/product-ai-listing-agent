"""L4 契约层：锁死 `llm` 对 OpenAI 兼容 chat completions 响应的全部假设。

覆盖对象（契约范围）
------------------
1. 响应结构：`choices[0].message.content` 是字符串（文本与识图两条链路共用）。
2. content 语义：JSON 任务下 content 是 JSON 字符串，代码只做 ``` 围栏清洗，
   不做前缀解释剥离、不做 schema 校验。
3. 漂移行为：缺 `choices` / 空数组 / content 为 null / 顶层是数组时，
   解析函数的降级结果必须可预期（抛指定异常或返回未校验值）。
4. 请求侧形态（与响应对偶，故一并锁死）：user content 是纯字符串还是
   image_url block 列表、bytes 图片内联为 data URL、超限图片先压缩。

测试场景
--------
1. 样例结构自检：四份 chat completions 样例跑 schema，并用"把 content 改成数字"
   反向验证 schema 真的能失败。
2. 文本链路：实测样例原样返回、JSON 字符串解析、```json 围栏清洗。
3. 漂移检测：缺 choices、choices 为空、content 为 null、顶层是数组、JSON 前后带
   解释文本（P1-7 既有缺陷）。
4. 识图链路：共用同一 content 契约、无图时 user content 退化为纯字符串、围栏 JSON、
   非 OpenAI 兼容结构。
5. 请求侧：bytes 内联为 data URL、超过上限的图片压缩到上限内、质量阶梯仍超限时缩尺寸、
   无法解析的图片回退原图。

验证点与预期结果
--------------
被测代码**只读 `choices[0].message.content`**，其余字段（id/created/usage/finish_reason…）
不纳入必填，避免把"未被依赖的字段"也写成事实；结构漂移必须有确定行为（KeyError /
IndexError / AttributeError / ValueError 或原样返回 None），不得静默返回空串；解析
失败必须回显原始输出便于定位；压缩失败必须回退原图、不得返回空。

打桩边界（L4）
------------
只锁响应结构的解析/序列化契约，**不跨模块串联**（不碰 UI、存档、批量编排）：
`llm` 的模块级配置与 `requests.post` 全部打桩，未编排的请求直接判失败，全程离线。

样例来源
--------
`tests/fixtures/llm_chat_completions*.json`：
- `_source = "实测脱敏"` 的两份来自 2027-01-01 DeepSeek 冒烟实测
  （AGENTS §9.2：文本 `0.37s → 'OK'`、识图 `0.64s → '白色'`），仅保留被代码读取的字段。
- `_source = "代码假设"` 的两份是 JSON 输出形态，未验证（真实凭证下的 JSON 输出未留存）。
"""
import base64
import io
import json
import os
from pathlib import Path

import pytest
import requests
from jsonschema import Draft202012Validator

import llm

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CHAT_URL = "https://chat.example/v1/chat/completions"
SOURCE_VALUES = ["实测脱敏", "代码假设"]


# ══════════════════════════════════════════════
# 契约 schema 与样例加载
# ══════════════════════════════════════════════

# 只锁定代码真实读取的路径：choices[0].message.content 必须是字符串。
# 其余字段（id/created/usage/finish_reason…）代码从未读取，故不纳入必填，
# 避免把"未被依赖的字段"也写成事实。
CHAT_COMPLETIONS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["choices"],
    "properties": {
        "choices": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["message"],
                "properties": {
                    "message": {
                        "type": "object",
                        "required": ["content"],
                        "properties": {"content": {"type": "string"}},
                    }
                },
            },
        },
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
    "additionalProperties": True,
}


def _load(name: str) -> dict:
    """读取一份脱敏样例。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _content(fixture: dict) -> str:
    """取样例里的 choices[0].message.content。"""
    return fixture["choices"][0]["message"]["content"]


class _FakeResp:
    """最小 requests.Response 替身：只实现 llm 用到的 3 个成员。"""

    def __init__(self, payload=None, status_code: int = 200):
        """模拟 requests.Response 的 status_code/text，payload 即脱敏 chat completions 样例。"""
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        """模拟 requests.Response.json()：直接返回预置 dict，保证契约层不落真实 I/O。"""
        return self._payload

    def raise_for_status(self):
        """模拟 4xx/5xx 时抛 HTTPError（status_code < 400 时不抛），供错误分支契约使用。"""
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)


@pytest.fixture
def fake_chat(monkeypatch):
    """固定 llm 模块配置并把 requests.post 换成"返回指定样例"的替身。

    返回 (calls, set_payload)：calls 记录每次请求，set_payload 切换下一次返回的样例。
    """
    monkeypatch.setattr(llm, "API_KEY", "sk-DESENSITIZED")
    monkeypatch.setattr(llm, "BASE_URL", CHAT_URL)
    monkeypatch.setattr(llm, "MODEL_ID", "model-DESENSITIZED")
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")

    state = {"payload": _load("llm_chat_completions.json")}
    calls = []

    def fake_post(url, **kwargs):
        """模拟 llm.requests.post：记录调用并回当前样例；URL 不符直接断言，防止真的发网络。"""
        calls.append({"url": url, "kwargs": kwargs})
        if url != CHAT_URL:
            raise AssertionError(f"未编排的请求（说明真的发网络了）：{url}")
        return _FakeResp(state["payload"])

    monkeypatch.setattr(llm.requests, "post", fake_post)

    def set_payload(fixture):
        """切换下一次请求返回的样例，让同一 fixture 覆盖正常/围栏/纯文本/异常等多种响应契约。"""
        state["payload"] = fixture

    return calls, set_payload


# ══════════════════════════════════════════════
# 一、样例结构自检（schema 必须真的能失败）
# ══════════════════════════════════════════════

@pytest.mark.parametrize("name", [
    "llm_chat_completions.json",
    "llm_chat_completions_vision.json",
    "llm_chat_completions_json_plain.json",
    "llm_chat_completions_json_fenced.json",
])
def test_chat_completions样例符合契约schema(name):
    """测试场景：读取四份脱敏 chat completions 样例。
    验证点：Draft202012 校验必须零错误（choices[0].message.content 为字符串）。
    预期结果：errors 为空列表。
    """
    errors = list(Draft202012Validator(CHAT_COMPLETIONS_SCHEMA).iter_errors(_load(name)))
    assert errors == [], f"{name} 不符合 chat completions 契约：{errors}"


def test_schema能捕获content类型漂移():
    """测试场景：把样例的 content 改成数字 123（provider 换成非 OpenAI 兼容实现）。
    验证点：schema 必须报错且错误路径指向 choices[0].message.content。
    预期结果：至少 1 条错误，错误路径含 "content"。
    """
    drifted = _load("llm_chat_completions.json")
    drifted["choices"][0]["message"]["content"] = 123

    errors = list(Draft202012Validator(CHAT_COMPLETIONS_SCHEMA).iter_errors(drifted))
    paths = ["/".join(str(p) for p in e.absolute_path) for e in errors]
    assert errors, "content 由字符串漂移为数字时 schema 必须失败，否则契约形同虚设"
    assert any("content" in p for p in paths), f"错误路径应指向 content，实际为 {paths}"


# ══════════════════════════════════════════════
# 二、文本链路：choices[0].message.content
# ══════════════════════════════════════════════

def test_文本响应content原样返回(fake_chat):
    """测试场景：chat completions 返回实测样例（content="OK"）。
    验证点：call_llm 必须只取 choices[0].message.content，不做任何改写。
    预期结果：返回值严格等于 "OK"。
    """
    calls, _ = fake_chat
    assert llm.call_llm("你好") == "OK", "choices[0].message.content 必须原样返回"
    assert calls[0]["kwargs"]["json"]["stream"] is False, "请求必须是 stream=False 的非流式调用"


def test_JSON字符串content解析为dict(fake_chat):
    """测试场景：content 是一条 JSON 字符串（stage2 文案的既有输出形态）。
    验证点：call_llm_json 必须解析出样例里的具体字段值。
    预期结果：title_core="示例手提包"、selling_points=["轻便","耐磨"]。
    """
    _, set_payload = fake_chat
    set_payload(_load("llm_chat_completions_json_plain.json"))

    out = llm.call_llm_json("生成文案")
    assert out["title_core"] == "示例手提包", "content 是 JSON 字符串时必须解析为 dict"
    assert out["selling_points"] == ["轻便", "耐磨"]


def test_围栏包裹的JSON被清洗后解析(fake_chat):
    """测试场景：content 被 ```json 围栏包裹（模型常见的 markdown 输出）。
    验证点：代码必须剥掉所有以 ``` 开头的行后再 json.loads。
    预期结果：解析成功且 title_core="示例手提包"。
    """
    _, set_payload = fake_chat
    fenced = _load("llm_chat_completions_json_fenced.json")
    assert _content(fenced).startswith("```"), "样例前置条件：content 必须以 ``` 开头"
    set_payload(fenced)

    assert llm.call_llm_json("生成文案") == {"title_core": "示例手提包"}


# ══════════════════════════════════════════════
# 三、响应漂移检测（结构变了必须有可预期降级）
# ══════════════════════════════════════════════

def test_缺choices时抛KeyError(fake_chat):
    """测试场景：响应体没有 choices（provider 换成自定义包装）。
    验证点：_call 直接下标取顶层键，不得静默返回空串。
    预期结果：抛 KeyError('choices')，且只请求一次（不做无意义重试）。
    """
    calls, set_payload = fake_chat
    set_payload({"_source": "代码假设"})

    with pytest.raises(KeyError) as exc:
        llm.call_llm("你好")
    assert "choices" in str(exc.value)
    assert len(calls) == 1, "结构错误不属于网络类异常，不应重试"


def test_choices为空数组时抛IndexError(fake_chat):
    """测试场景：响应 choices=[]（内容被安全策略清空）。
    验证点：代码不做长度判断，必须显式暴露为 IndexError。
    预期结果：抛 IndexError。
    """
    _, set_payload = fake_chat
    set_payload({"choices": []})

    with pytest.raises(IndexError):
        llm.call_llm("你好")


def test_content为null时call_llm返回None且JSON解析抛AttributeError(fake_chat):
    """测试场景：响应 message.content=null（部分 provider 拒答时的形态）。
    验证点：call_llm 不做空值校验会返回 None；call_llm_json 在 None 上调用 .strip()。
    预期结果：call_llm 返回 None，call_llm_json 抛 AttributeError（非 ValueError）。
    """
    _, set_payload = fake_chat
    set_payload({"choices": [{"message": {"role": "assistant", "content": None}}]})

    assert llm.call_llm("你好") is None, "当前契约：content 为 null 时 call_llm 原样返回 None"
    with pytest.raises(AttributeError):
        llm.call_llm_json("你好")


def test_顶层是JSON数组时不校验直接返回list(fake_chat):
    """测试场景：模型输出的 content 是 JSON 数组而非对象。
    验证点：call_llm_json 只做 json.loads，不校验顶层类型（无 schema 校验）。
    预期结果：返回 list，且内容为样例里的数组。
    """
    _, set_payload = fake_chat
    set_payload({"choices": [{"message": {"content": '["a", "b"]'}}]})

    out = llm.call_llm_json("你好")
    assert out == ["a", "b"], "当前契约：顶层类型不做校验，数组原样透出"


def test_JSON前后带解释文本时抛ValueError并回显原文(fake_chat):
    """测试场景：content = 一句解释 + JSON（P1-7 的既有缺陷）。
    验证点：只剥离 ``` 围栏，不提取首个 JSON 片段，故必须失败且回显原文。
    预期结果：抛 ValueError，异常文本含原 content。
    """
    raw = "好的，以下是文案：\n{\"title_core\": \"示例手提包\"}"
    _, set_payload = fake_chat
    set_payload({"choices": [{"message": {"content": raw}}]})

    with pytest.raises(ValueError) as exc:
        llm.call_llm_json("生成文案")
    assert raw in str(exc.value), "解析失败必须回显原始输出，便于定位 P1-7"


# ══════════════════════════════════════════════
# 四、识图链路（共用同一响应契约）
# ══════════════════════════════════════════════

def test_识图响应content原样返回(fake_chat):
    """测试场景：识图调用返回实测样例（content="白色"）。
    验证点：call_llm_vision 与 call_llm 共用 choices[0].message.content 契约。
    预期结果：返回值严格等于 "白色"。
    """
    calls, set_payload = fake_chat
    set_payload(_load("llm_chat_completions_vision.json"))

    assert llm.call_llm_vision("这是什么颜色？", ["https://cdn.example/img.png"]) == "白色"
    assert calls[0]["kwargs"]["timeout"] == llm.VISION_TIMEOUT


def test_识图未传图片时user_content是纯字符串(fake_chat):
    """测试场景：images 传空列表（无图可传的降级路径）。
    验证点：_build_user_content 在无图时必须返回纯字符串，而不是空 block 列表；
              否则 OpenAI 兼容端点会因空 content 数组报 400。
    预期结果：messages[1].content == 提示词本身（str）。
    """
    calls, set_payload = fake_chat
    set_payload(_load("llm_chat_completions_vision.json"))

    llm.call_llm_vision("描述这张图", [])
    content = calls[0]["kwargs"]["json"]["messages"][1]["content"]
    assert content == "描述这张图", "无图片时 user content 必须是纯字符串"


def test_识图content为JSON字符串时可解析(fake_chat):
    """测试场景：识图返回被围栏包裹的 JSON（platform_maps/capture.py 的输入形态）。
    验证点：call_llm_vision_json 与 call_llm_json 的清洗规则一致。
    预期结果：解析出 {"material_guess": "PU"}。
    """
    _, set_payload = fake_chat
    set_payload({"choices": [{"message": {"content": '```json\n{"material_guess": "PU"}\n```'}}]})

    assert llm.call_llm_vision_json("识图", ["https://cdn.example/img.png"]) == {"material_guess": "PU"}


def test_识图响应缺choices时抛KeyError(fake_chat):
    """测试场景：识图接口返回非 OpenAI 兼容结构。
    验证点：识图分支不做结构兜底，必须显式失败而不是返回空描述。
    预期结果：抛 KeyError。
    """
    _, set_payload = fake_chat
    set_payload({"code": 0, "result": "白色"})

    with pytest.raises(KeyError):
        llm.call_llm_vision("识图", ["https://cdn.example/img.png"])


# ══════════════════════════════════════════════
# 五、请求侧契约：image_url block / data URL / 体积上限
# ══════════════════════════════════════════════

def test_bytes图片内联为data_url而非走中转(fake_chat):
    """测试场景：未配置 PT_IMAGE_RELAY_URL，直接上传图片 bytes。
    验证点：bytes 必须内联成 data:image/png;base64,... 且 base64 可解码回原字节。
    预期结果：content[1].image_url.url 以 data:image/png;base64, 开头且解码后等于原图。
    """
    calls, set_payload = fake_chat
    set_payload(_load("llm_chat_completions_vision.json"))
    payload = b"\x89PNG\r\n\x1a\n example"

    llm.call_llm_vision("识图", [payload], filenames=["a.png"])
    url = calls[0]["kwargs"]["json"]["messages"][1]["content"][1]["image_url"]["url"]

    assert url.startswith("data:image/png;base64,"), "bytes 必须内联为 data URL"
    assert base64.b64decode(url.split(",", 1)[1]) == payload, "base64 必须能还原原图字节"


def _noise_png(size=(800, 800), mode="RGBA") -> bytes:
    """生成一张噪声图（不可压缩），用于触发体积压缩分支。"""
    from PIL import Image

    channels = len(mode)
    img = Image.frombytes(mode, size, os.urandom(size[0] * size[1] * channels))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_超过上限的图片被压缩到上限以内():
    """测试场景：RGBA 噪声 PNG（约 2.5MB）超过 2MB 上传上限。
    验证点：_compress_image 必须先转 RGB、再按质量阶梯压到上限以内，输出必须是 JPEG。
    预期结果：返回字节数 <= 0.5MB，且以 JPEG 魔数 FFD8 开头。
    """
    raw = _noise_png()
    assert len(raw) > 512 * 1024, "样例前置条件：输入必须大于压缩上限"

    out = llm._compress_image(raw, max_mb=0.5)
    assert len(out) <= int(0.5 * 1024 * 1024), "压缩后必须不大于体积上限"
    assert out[:2] == b"\xff\xd8", "压缩产物必须是 JPEG（RGBA/P 需先转 RGB）"


def test_质量阶梯仍超限时继续缩小尺寸():
    """测试场景：上限压到 20KB，任何 JPEG 质量都装不下 800x800 噪声。
    验证点：代码必须进入"每轮缩到 0.8 倍"的循环，直到宽度 < 400 才停。
    预期结果：输出为 JPEG，且解码后宽度 < 400。
    """
    from PIL import Image

    raw = _noise_png(mode="RGB")
    out = llm._compress_image(raw, max_mb=0.02)

    img = Image.open(io.BytesIO(out))
    assert img.format == "JPEG", "缩尺寸分支同样以 JPEG 落盘"
    assert img.size[0] < 400, f"循环终止条件是宽度 < 400，实际 {img.size}"


def test_无法解析的图片压缩失败时回退原图():
    """测试场景：上传内容不是图片（3MB 的零字节），且超过上限。
    验证点：PIL 抛错时不得吞掉数据，必须回退原图继续上传。
    预期结果：返回值与原字节完全相等。
    """
    raw = b"\x00" * (3 * 1024 * 1024)
    assert llm._compress_image(raw, max_mb=0.1) == raw, "压缩失败必须回退原图，不得返回空"
