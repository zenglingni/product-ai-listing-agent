"""L3 集成：llm 的中转上传、内联 data URL、识图两分支与压缩链路。

覆盖范围（任务书 §要建的文件-2）：
- `_upload_to_relay`：未配置时的可读报错、上传前压缩、成功/失败/无 URL；
- `_to_data_url` / `_mime_of`：bytes 内联（不依赖第三方中转）；
- `call_llm_vision`：URL 与 bytes 两条分支、混合输入；
- `_compress_image`：超大图压到上限内、非法图片回退原图；
- 脚本入口（`python llm.py`）的本地识图冒烟。

约束：只替换最外层 `requests.post`，`llm` 内部的压缩、MIME 推断、content 组装、
JSON 清洗全部走真实实现。各配置常量是 import 期读 env（AGENTS P1-3），
一律用 monkeypatch 改模块属性。
"""
import base64
import builtins
import io
import os
from pathlib import Path

import pytest
from PIL import Image

import llm
from conftest import FakeResp  # noqa: F401  (同目录 conftest 已在 sys.path 上)

CHAT_URL = "https://chat.fake/v1/chat/completions"
RELAY_URL = "https://relay.fake/upload"
MODULE_PATH = Path(llm.__file__).resolve()


@pytest.fixture
def llm_env(monkeypatch, fake_http, sleep_calls):
    """固定 llm 的模块级配置：中转已配置、chat 指向假域名、重试不真等。"""
    monkeypatch.setattr(llm, "API_KEY", "llm-fake")
    monkeypatch.setattr(llm, "BASE_URL", CHAT_URL)
    monkeypatch.setattr(llm, "MODEL_ID", "model-fake")
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", RELAY_URL)
    return fake_http


def _chat_ok(content: str = "识图结果"):
    """造一个正常 chat/completions 响应（模型返回 content 文本）。"""
    return FakeResp({"choices": [{"message": {"content": content}}]})


def _vision_content(call: dict) -> list:
    """从一次识图请求记录里取出 user 消息的 content 块列表（用于核对图片 URL/MIME）。"""
    return call["kwargs"]["json"]["messages"][1]["content"]


def _noise_png(size: int = 1500) -> bytes:
    """生成一张不可压缩（随机像素）的 PNG，体积远超 2MB。"""
    img = Image.frombytes("RGB", (size, size), os.urandom(size * size * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ══════════════════════════════════════════════
# 一、中转上传
# ══════════════════════════════════════════════

def test_中转上传成功返回URL并且请求形态正确(llm_env):
    """测试场景：中转服务器返回 {"url": ...}。
    验证点：multipart 字段名 image、MIME 按后缀推断、带 ngrok 跳过头与 60s 超时。
    预期结果：返回 URL，请求参数逐项匹配。
    """
    llm_env.route_post(RELAY_URL, FakeResp({"url": "https://cdn.fake/a.png"}))

    assert llm._upload_to_relay(b"\x89PNG-small", "a.png") == "https://cdn.fake/a.png"

    kw = llm_env.posts_to(RELAY_URL)[0]["kwargs"]
    filename, content, mime = kw["files"]["image"]
    assert (filename, content, mime) == ("a.png", b"\x89PNG-small", "image/png")
    assert kw["headers"] == {"ngrok-skip-browser-warning": "true"}
    assert kw["timeout"] == llm.IMG_UPLOAD_TIMEOUT


def test_中转上传前会把超大图压到2MB以内(llm_env):
    """测试场景：上传 1500×1500 随机像素 PNG（原始体积 > 2MB）。
    验证点：P1-7 的压缩环节必须真的生效——中转收到的字节 ≤ 2MB 且已是 JPEG。
    预期结果：中转返回 URL，实际发出的图片以 JPEG 魔数开头。
    """
    big = _noise_png()
    assert len(big) > 2 * 1024 * 1024, "样本必须真的超过压缩阈值，否则本用例无效"
    llm_env.route_post(RELAY_URL, FakeResp({"url": "https://cdn.fake/big.png"}))

    assert llm._upload_to_relay(big, "big.png") == "https://cdn.fake/big.png"

    sent = llm_env.posts_to(RELAY_URL)[0]["kwargs"]["files"]["image"][1]
    assert len(sent) <= 2 * 1024 * 1024
    assert sent[:2] == b"\xff\xd8", "压缩后必须是 JPEG"


def test_中转未配置时报可读错误且不发任何请求(monkeypatch, fake_http):
    """测试场景：PT_IMAGE_RELAY_URL 为空。
    验证点：必须抛可读 RuntimeError（含配置键与修复提示），而不是 requests 的 MissingSchema。
    预期结果：RuntimeError 且零 HTTP 调用。
    """
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")

    with pytest.raises(RuntimeError) as exc:
        llm._upload_to_relay(b"\x89PNG", "a.png")
    assert "PT_IMAGE_RELAY_URL" in str(exc.value) and ".env" in str(exc.value)
    assert fake_http.posts == []


def test_中转非200时报错并带上状态码与响应体(llm_env):
    """测试场景：中转返回 413（体积超限）。
    验证点：异常文本必须含状态码与响应片段，便于用户定位。
    预期结果：Exception 文本含 "413" 与 "too large"。
    """
    llm_env.route_post(RELAY_URL, FakeResp(None, status_code=413, text="too large"))

    with pytest.raises(Exception) as exc:
        llm._upload_to_relay(b"\x89PNG", "a.png")
    assert "413" in str(exc.value) and "too large" in str(exc.value)


def test_中转返回200但无url时报错并回显原始响应(llm_env):
    """测试场景：中转返回 200 但既无 url 也无 data.url。
    验证点：不得把 None 当图片地址交给模型，必须立刻失败。
    预期结果：Exception 文本含"未返回 URL"。
    """
    llm_env.route_post(RELAY_URL, FakeResp({"code": 0, "data": {}}))

    with pytest.raises(Exception) as exc:
        llm._upload_to_relay(b"\x89PNG", "a.png")
    assert "未返回 URL" in str(exc.value)


# ══════════════════════════════════════════════
# 二、压缩逻辑
# ══════════════════════════════════════════════

@pytest.mark.parametrize("ext, expected", [
    (".png", "image/png"),
    (".jpg", "image/jpeg"),
    (".jpeg", "image/jpeg"),
    (".webp", "image/webp"),
    (".gif", "image/gif"),
    (".bmp", "image/png"),      # 未收录后缀 → 默认 png
])
def test_MIME按后缀推断(ext, expected):
    """测试场景：遍历 MIME_MAP 收录与未收录的后缀。
    验证点：识图内联与中转上传共用同一份 MIME 推断（T2-1 去重前的基线）。
    预期结果：返回对应 MIME，未知后缀回落 image/png。
    """
    assert llm._mime_of(f"image{ext}") == expected


def test_压缩把小图原样返回(llm_env):
    """测试场景：图片体积已在阈值内。
    验证点：不得做无谓的重新编码（会损失质量）。
    预期结果：返回同一份 bytes。
    """
    small = b"\x89PNG-tiny"
    assert llm._compress_image(small) is small
    assert llm_env.posts == []


def test_压缩到指定上限内并转成JPEG():
    """测试场景：1500×1500 随机像素 PNG + 0.2MB 上限。
    验证点：多档质量/缩尺寸循环必须把体积压到上限内，且产物可被 PIL 打开为 JPEG。
    预期结果：len(out) ≤ 0.2MB 且 Image.open 识别为 JPEG。
    """
    big = _noise_png(1200)

    out = llm._compress_image(big, max_mb=0.2)

    assert len(out) <= int(0.2 * 1024 * 1024)
    assert Image.open(io.BytesIO(out)).format == "JPEG"


def test_压缩遇到非法图片时回退原图():
    """测试场景：bytes 不是合法图片但体积超过阈值。
    验证点：压缩失败不得丢图，必须原样返回交给上传/模型。
    预期结果：返回的 bytes 与输入完全一致。
    """
    bogus = b"not-an-image" * 300_000   # ≈ 3.6MB

    assert llm._compress_image(bogus) == bogus


# ══════════════════════════════════════════════
# 三、内联 data URL 与识图两分支
# ══════════════════════════════════════════════

def test_bytes内联为data_url且不发中转请求(monkeypatch, fake_http):
    """测试场景：中转未配置，识图传 bytes。
    验证点：必须内联 base64 data URL（AGENTS §9.2 决策：识图不依赖公网中转）。
    预期结果：content 的第 2 块 image_url 以 data:image/png;base64, 开头，零上传请求。
    """
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    monkeypatch.setattr(llm, "BASE_URL", CHAT_URL)
    monkeypatch.setattr(llm, "API_KEY", "llm-fake")
    fake_http.route_post(CHAT_URL, _chat_ok("蓝色"))

    assert llm.call_llm_vision("看图", [b"\x89PNG-inline"], filenames=["a.png"]) == "蓝色"

    assert fake_http.posts_to(RELAY_URL) == []
    url = _vision_content(fake_http.posts_to(CHAT_URL)[0])[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert url.endswith(base64.b64encode(b"\x89PNG-inline").decode())


def test_识图混合URL与bytes两条分支(llm_env):
    """测试场景：images = [已有 URL, bytes]（中转已配置）。
    验证点：URL 原样使用、bytes 先上传换成中转 URL，顺序与入参一致。
    预期结果：content 为 [text, URL块, 上传后的URL块]。
    """
    llm_env.route_post(RELAY_URL, FakeResp({"url": "https://cdn.fake/up.png"}))
    llm_env.route_post(CHAT_URL, _chat_ok("描述"))

    assert llm.call_llm_vision("看图", ["https://cdn.fake/direct.png", b"\x89PNG"],
                               filenames=["direct.png", "up.png"]) == "描述"

    content = _vision_content(llm_env.posts_to(CHAT_URL)[0])
    assert [c["type"] for c in content] == ["text", "image_url", "image_url"]
    assert content[1]["image_url"]["url"] == "https://cdn.fake/direct.png"
    assert content[2]["image_url"]["url"] == "https://cdn.fake/up.png"
    assert len(llm_env.posts_to(RELAY_URL)) == 1, "只有 bytes 需要走中转"


def test_识图bytes分支上传失败时整体失败且不调用模型(llm_env):
    """测试场景：中转 500。
    验证点：图片拿不到公网地址时不得继续请求模型（会拿到"看不到图"的假结果）。
    预期结果：抛异常且 CHAT_URL 零请求。
    """
    llm_env.route_post(RELAY_URL, FakeResp(None, status_code=500, text="relay down"))

    with pytest.raises(Exception) as exc:
        llm.call_llm_vision("看图", [b"\x89PNG"])
    assert "500" in str(exc.value)
    assert llm_env.posts_to(CHAT_URL) == []


def test_识图JSON串联解析带围栏的输出(llm_env):
    """测试场景：模型返回 ```json 围栏包裹的识图 JSON。
    验证点：`call_llm_vision_json` 必须清洗围栏并解析成 dict。
    预期结果：返回 {"colors_detected": ["黑色"]}。
    """
    payload = '{"colors_detected": ["黑色"]}'
    llm_env.route_post(CHAT_URL, _chat_ok(f"```json\n{payload}\n```"))

    assert llm.call_llm_vision_json("看图", ["https://cdn.fake/a.png"]) == {"colors_detected": ["黑色"]}


def test_识图不支持的类型抛TypeError且零请求(llm_env):
    """测试场景：images 里混入非 bytes/str（如 int）。
    验证点：必须在发请求前就失败，并指出是第几个元素。
    预期结果：TypeError 文本含 images[1]，零 HTTP 调用。
    """
    with pytest.raises(TypeError) as exc:
        llm.call_llm_vision("看图", ["https://cdn.fake/a.png", 123])
    assert "images[1]" in str(exc.value)
    assert llm_env.posts == []


# ══════════════════════════════════════════════
# 四、脚本入口（python llm.py）冒烟
# ══════════════════════════════════════════════

def _exec_as_main(monkeypatch, env: dict, image_bytes: bytes):
    """以 `__main__` 身份执行 llm.py 源码（行号不变），返回执行后的命名空间。

    说明：`python llm.py` 的入口代码硬编码了 Windows 本地图片路径（AGENTS P2-5 债项），
    在测试机上必然 `FileNotFoundError`。这里把 `builtins.open` 换成 BytesIO，
    让真实入口代码（读图 → 识图 → 打印）完整跑一遍；行号与源码一致，
    因此覆盖率统计的是真实文件行。
    """
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    code = compile(MODULE_PATH.read_text(encoding="utf-8-sig"), str(MODULE_PATH), "exec")
    monkeypatch.setattr(builtins, "open", lambda *a, **k: io.BytesIO(image_bytes))
    namespace: dict = {"__name__": "__main__", "__file__": str(MODULE_PATH)}
    exec(code, namespace)
    return namespace


def test_脚本入口读图识图并打印结果(monkeypatch, fake_http, capsys):
    """测试场景：以 `python llm.py` 方式执行入口代码，图片由假 open 提供。
    验证点：入口代码必须走真实识图链路（内联 data URL → 模型 → 打印结果）。
    预期结果：stdout 含"识图结果"，请求体里的 data URL 就是假图片的内容。
    """
    fake_http.route_post(CHAT_URL, _chat_ok("图中是一只黑色手提包"))
    _exec_as_main(monkeypatch, {
        "YUNWU_CHAT_BASE_URL": CHAT_URL,
        "YUNWU_API_KEY": "llm-fake",
        "PT_IMAGE_RELAY_URL": "",
    }, b"\x89PNG-main-entry")

    out = capsys.readouterr().out
    assert "识图结果" in out
    assert "图中是一只黑色手提包" in out

    url = _vision_content(fake_http.posts_to(CHAT_URL)[0])[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert url.endswith(base64.b64encode(b"\x89PNG-main-entry").decode())
