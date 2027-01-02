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
        """记录假 Ark 响应的 JSON 体、状态码与文本（模拟方舟出图接口的返回）。"""
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def json(self):
        """返回预置 JSON 体，模拟方舟的成功响应解析。"""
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
        """替身 `requests.post`：记录请求并固定返回一张 Ark 出图 URL。"""
        calls.append({"url": url, "kwargs": kwargs})
        return _Resp({"data": [{"url": "https://cdn.fake/a.png"}]}, 200)

    monkeypatch.setattr(image_gen.requests, "post", fake_post)
    return calls


def test_未配置ARK密钥时不发请求(monkeypatch):
    """场景：ARK_API_KEY 为空 → 验证点：未配置的 provider 必须整段跳过 → 预期：返回 None 且零 POST。"""
    calls = []
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    monkeypatch.setattr(image_gen.requests, "post",
                        lambda *a, **k: calls.append(a) or _Resp({}))
    assert image_gen._call_ark("画一个包") is None
    assert calls == []


def test_请求结构与返回URL(ark):
    """场景：Ark 正常出图 → 验证点：URL/鉴权/模型/prompt/size/response_format/watermark 全部就位 → 预期：返回 data[0].url。"""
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
    """场景：参考图 1 张 vs 2 张 → 验证点：Ark 的 image 字段类型必须随数量切换 → 预期：单张为 str、多张为 list。"""
    image_gen._call_ark("画图", ["https://cdn.fake/r1.png"])
    image_gen._call_ark("画图", ["https://cdn.fake/r1.png", "https://cdn.fake/r2.png"])

    assert ark[0]["kwargs"]["json"]["image"] == "https://cdn.fake/r1.png"
    assert ark[1]["kwargs"]["json"]["image"] == [
        "https://cdn.fake/r1.png", "https://cdn.fake/r2.png"]


@pytest.mark.parametrize("status", [401, 404, 429, 500])
def test_非200返回None并记录错误(ark, monkeypatch, status):
    """场景：Ark 返回 401/404/429/500 → 验证点：非 200 不得抛给调用方而要让降级链继续 → 预期：返回 None。"""
    monkeypatch.setattr(image_gen.requests, "post",
                        lambda url, **kw: _Resp({"error": "x"}, status, text="err body"))
    assert image_gen._call_ark("画图") is None


def test_200但无data返回None(ark, monkeypatch):
    """场景：Ark 返回 200 但 data 为空 → 验证点：结构漂移不能当成功 → 预期：返回 None 交给下一级 provider。"""
    monkeypatch.setattr(image_gen.requests, "post", lambda url, **kw: _Resp({"data": []}))
    assert image_gen._call_ark("画图") is None


def test_网络异常返回None(ark, monkeypatch):
    """场景：requests 抛 ConnectionError → 验证点：网络异常必须收敛为 None 而非冒泡 → 预期：返回 None。"""
    def boom(url, **kw):
        """替身 `requests.post`：模拟 Ark 域名不可达。"""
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
    """场景：ref_paths 指向不存在的文件 → 验证点：内联失败必须回落已有 ref_urls → 预期：image 等于该公网 URL。"""
    image_gen._call_ark("画图", ref_urls=["https://cdn.fake/r1.png"],
                        ref_paths=[str(tmp_path / "不存在.png")])
    assert ark[0]["kwargs"]["json"]["image"] == "https://cdn.fake/r1.png"


def test_无上传服务器时参考图走内联而非退回普通生图(monkeypatch, tmp_path):
    """未配 PT_IMAGE_RELAY_BASE_URL 时，带参考图的生图不应被降级成普通生图。"""
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n fake")
    seen = {}

    def fake_ark(prompt, ref_urls=None, ref_paths=None):
        """替身 `_call_ark`：记录收到的 ref_paths，模拟 Ark 直接出图成功。"""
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

