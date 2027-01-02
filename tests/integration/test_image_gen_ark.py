"""火山方舟（Ark）生图接入的离线测试。

约束：全程不联网，requests.post 用假实现替换；
未配置 ARK_API_KEY 时不得发任何请求。
"""
import pytest
import requests

import image_gen

ARK_HOST = "https://ark.fake.test/api/v3"


class _Resp:
    def __init__(self, payload=None, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def ark(monkeypatch):
    """固定 Ark 配置，并替换 requests.post，返回调用记录列表。"""
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "ark-fake")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_BASE_URL", ARK_HOST)
    monkeypatch.setattr(image_gen, "ARK_IMAGE_MODEL", "doubao-fake")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_SIZE", "2K")
    calls = []

    def fake_post(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        return _Resp({"data": [{"url": "https://cdn.fake/a.png"}]}, 200)

    monkeypatch.setattr(image_gen.requests, "post", fake_post)
    return calls


def test_未配置ARK密钥时不发请求(monkeypatch):
    calls = []
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    monkeypatch.setattr(image_gen.requests, "post",
                        lambda *a, **k: calls.append(a) or _Resp({}))
    assert image_gen._call_ark("画一个包") is None
    assert calls == []


def test_请求结构与返回URL(ark):
    assert image_gen._call_ark("画一个红色手提包") == "https://cdn.fake/a.png"

    call = ark[0]
    assert call["url"] == f"{ARK_HOST}/images/generations"
    assert call["kwargs"]["headers"]["Authorization"] == "Bearer ark-fake"
    body = call["kwargs"]["json"]
    assert body["model"] == "doubao-fake"
    assert body["prompt"] == "画一个红色手提包"
    assert body["size"] == "2K"
    assert body["response_format"] == "url"
    assert body["watermark"] is False
    assert "image" not in body          # 无参考图时不传该字段


def test_单张参考图传字符串_多张传列表(ark):
    image_gen._call_ark("画图", ["https://cdn.fake/r1.png"])
    image_gen._call_ark("画图", ["https://cdn.fake/r1.png", "https://cdn.fake/r2.png"])

    assert ark[0]["kwargs"]["json"]["image"] == "https://cdn.fake/r1.png"
    assert ark[1]["kwargs"]["json"]["image"] == [
        "https://cdn.fake/r1.png", "https://cdn.fake/r2.png"]


@pytest.mark.parametrize("status", [401, 404, 429, 500])
def test_非200返回None并记录错误(ark, monkeypatch, status):
    monkeypatch.setattr(image_gen.requests, "post",
                        lambda url, **kw: _Resp({"error": "x"}, status, text="err body"))
    assert image_gen._call_ark("画图") is None


def test_200但无data返回None(ark, monkeypatch):
    monkeypatch.setattr(image_gen.requests, "post", lambda url, **kw: _Resp({"data": []}))
    assert image_gen._call_ark("画图") is None


def test_网络异常返回None(ark, monkeypatch):
    def boom(url, **kw):
        raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(image_gen.requests, "post", boom)
    assert image_gen._call_ark("画图") is None


def test_参考图本地内联data_url(ark, tmp_path):
    """参考图优先走 base64 内联，不依赖图片公网中转（2027-01-01 实测 Ark 接受）。"""
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n fake")
    ref2 = tmp_path / "ref2.jpg"
    ref2.write_bytes(b"\xff\xd8 fake")

    image_gen._call_ark("画图", ref_urls=["https://cdn.fake/ignored.png"],
                        ref_paths=[str(ref), str(ref2)])

    imgs = ark[0]["kwargs"]["json"]["image"]
    assert isinstance(imgs, list) and len(imgs) == 2
    assert imgs[0].startswith("data:image/png;base64,")
    assert imgs[1].startswith("data:image/jpeg;base64,")   # 按后缀推断 MIME


def test_本地参考图不可读时回退公网URL(ark, tmp_path):
    image_gen._call_ark("画图", ref_urls=["https://cdn.fake/r1.png"],
                        ref_paths=[str(tmp_path / "不存在.png")])
    assert ark[0]["kwargs"]["json"]["image"] == "https://cdn.fake/r1.png"


def test_无上传服务器时参考图走内联而非退回普通生图(monkeypatch, tmp_path):
    """未配 PT_IMAGE_RELAY_BASE_URL 时，带参考图的生图不应被降级成普通生图。"""
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n fake")
    seen = {}

    def fake_ark(prompt, ref_urls=None, ref_paths=None):
        seen["paths"] = ref_paths
        return "https://cdn.fake/a.png"

    monkeypatch.setattr(image_gen, "ARK_API_KEY", "ark-fake")
    monkeypatch.setattr(image_gen, "_call_ark", fake_ark)
    monkeypatch.setattr(image_gen, "_download", lambda url, i: "/tmp/fake.png")

    out = image_gen.generate_shot_images(["画图"], ref_chars=[str(ref)],
                                         ref_scene=None, upload_server="")
    assert out == ["/tmp/fake.png"]
    assert seen["paths"] == [str(ref)]


def test_worker优先走Ark(monkeypatch):
    """降级链顺序：Ark 成功时不再调云雾/grsai。"""
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "ark-fake")
    monkeypatch.setattr(image_gen, "_call_ark", lambda p, refs=None, paths=None: "https://cdn.fake/a.png")
    monkeypatch.setattr(image_gen, "_call_yunwu",
                        lambda *a, **k: pytest.fail("Ark 成功后不应再调云雾"))
    monkeypatch.setattr(image_gen, "_download", lambda url, i: "/tmp/fake.png")

    q = __import__("queue").Queue()
    image_gen._worker(0, "画图", "gpt-image-2", "1:1", q)
    assert q.get()["url"] == "/tmp/fake.png"


def test_对话base_url非云雾时跳过云雾降级(monkeypatch):
    """YUNWU_API_KEY 被 DeepSeek 复用时，不应再去打云雾域名白等 120s。"""
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "ark-fake")
    monkeypatch.setattr(image_gen, "YUNWU_IMAGE_ENABLED", False)
    monkeypatch.setattr(image_gen, "API_KEY", "")          # grsai 也未配置
    monkeypatch.setattr(image_gen, "_call_ark", lambda p, refs=None, paths=None: None)
    monkeypatch.setattr(image_gen, "_call_yunwu",
                        lambda *a, **k: pytest.fail("非云雾 provider 时不应调用云雾"))
    monkeypatch.setattr(image_gen, "_submit_gptimage2",
                        lambda *a, **k: pytest.fail("grsai 未配置 key 时不应提交"))

    q = __import__("queue").Queue()
    image_gen._worker(0, "画图", "gpt-image-2", "1:1", q)
    assert q.get()["url"] is None

