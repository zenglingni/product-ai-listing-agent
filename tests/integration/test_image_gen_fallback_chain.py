"""L3 集成：image_gen 生图编排与三级降级链的串联测试。

覆盖范围（任务书 §要建的文件-1）：
`generate_images` / `generate_shot_images` / `_worker` / `_download` /
`_upload_image` / `_upload_refs` 的**编排语义**：

- 降级顺序：Ark（火山方舟）→ 云雾 `gpt-image-2-all` → 云雾 `gpt-image-2` → grsai 兜底；
- `YUNWU_IMAGE_ENABLED` 开关与 grsai 空 key 跳过；
- banana 后端分支（提交 → 轮询 → 二次尝试）；
- 参考图两条路径：base64 内联（Ark）/ 公网上传 URL（grsai）；
- 线程 + 队列的结果按 index 聚合。

约束：
- 全程离线，只替换最外层 `requests.post/get` 与 `time.sleep`（见 tests/integration/conftest.py）。
- 落盘目录 `image_gen.IMG_DIR` 注入 tmp_path，仓库 `images/` 零写入。
"""
import queue
from pathlib import Path

import pytest
import requests

import image_gen
from conftest import FakeResp  # noqa: F401  (pytest 以同目录 conftest 注入 sys.path)

ARK_HOST = "https://ark.fake/api/v3"
GRSAI_HOST = "https://grsai.fake"
RELAY = "https://relay.fake"

ARK_URL = f"{ARK_HOST}/images/generations"
GRSAI_SUBMIT = f"{GRSAI_HOST}/v1/draw/completions"
GRSAI_BANANA = f"{GRSAI_HOST}/v1/draw/nano-banana"
GRSAI_POLL = f"{GRSAI_HOST}/v1/draw/result"
YUNWU_GEN = "https://yunwu.ai/v1/images/generations"
YUNWU_EDIT = "https://yunwu.ai/v1/images/edits"
RELAY_UPLOAD = f"{RELAY}/upload/image"


@pytest.fixture
def gen_env(monkeypatch, tmp_path, fake_http, sleep_calls):
    """固定 image_gen 的模块级配置（import 期读 env，只能改模块属性），并注入临时落盘目录。

    默认状态：Ark 可用、grsai 可用、云雾**关闭**（对应 AGENTS §9.2 的真实配置：
    YUNWU_API_KEY 被 DeepSeek 复用，云雾生图必然失败）。
    """
    monkeypatch.setattr(image_gen, "IMG_DIR", str(tmp_path))
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "ark-fake")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_BASE_URL", ARK_HOST)
    monkeypatch.setattr(image_gen, "ARK_IMAGE_MODEL", "doubao-fake")
    monkeypatch.setattr(image_gen, "ARK_IMAGE_SIZE", "2K")
    monkeypatch.setattr(image_gen, "API_KEY", "grsai-fake")
    monkeypatch.setattr(image_gen, "BASE_URL", GRSAI_HOST)
    monkeypatch.setattr(image_gen, "HEADERS", {"Authorization": "Bearer grsai-fake"})
    monkeypatch.setattr(image_gen, "YUNWU_API_KEY", "yunwu-fake")
    monkeypatch.setattr(image_gen, "YUNWU_IMAGE_ENABLED", False)
    return fake_http


def _ark_ok(url: str = "https://cdn.fake/a.png"):
    """造一个 Ark 成功响应（`data[0].url`）。"""
    return FakeResp({"data": [{"url": url}]})


def _grsai_submit_ok(task_id: str = "task-1"):
    """造一个 grsai 提交成功响应（`code=0` 且带任务号）。"""
    return FakeResp({"code": 0, "data": {"id": task_id}})


def _grsai_poll_ok(url: str = "https://cdn.fake/g.png"):
    """造一个 grsai 轮询终态成功响应（`status=succeeded` + results[0].url）。"""
    return FakeResp({"data": {"status": "succeeded", "results": [{"url": url}]}})


# ══════════════════════════════════════════════
# 一、generate_images：线程/队列聚合与全链路成功
# ══════════════════════════════════════════════

def test_生成图片全部成功时按提示词序号聚合(gen_env):
    """测试场景：3 条提示词，Ark 全部成功且下载成功。
    验证点：线程并发完成顺序不确定，结果必须按 index 回填到对应位置。
    预期结果：返回 3 个互不相同的本地文件，内容等于下载到的字节。
    """
    gen_env.route_post(ARK_URL, _ark_ok())
    gen_env.route_get("https://cdn.fake/a.png", FakeResp(content=b"PNG-BYTES"))

    out = image_gen.generate_images(["p0", "p1", "p2"])

    assert len(out) == 3
    assert len(set(out)) == 3, "每张图必须落盘为独立文件"
    for path in out:
        assert Path(path).exists()
        assert Path(path).read_bytes() == b"PNG-BYTES"
    prompts = sorted(c["kwargs"]["json"]["prompt"] for c in gen_env.posts_to(ARK_URL))
    assert prompts == ["p0", "p1", "p2"], "3 条提示词都必须提交，不能丢"


def test_空提示词列表直接返回空列表(gen_env):
    """测试场景：prompts 为空列表。
    验证点：不启动线程、不取队列（否则会永久阻塞）。
    预期结果：返回 []，零 HTTP 调用。
    """
    assert image_gen.generate_images([]) == []
    assert gen_env.posts == []


def test_Ark成功时不再触发任何降级(gen_env, monkeypatch):
    """测试场景：Ark 首次即返回图片 URL。
    验证点：降级链必须在第一个成功处短路。
    预期结果：云雾与 grsai 端点零调用。
    """
    monkeypatch.setattr(image_gen, "YUNWU_IMAGE_ENABLED", True)
    gen_env.route_post(ARK_URL, _ark_ok())
    gen_env.route_get("https://cdn.fake/a.png", FakeResp(content=b"P"))

    image_gen.generate_images(["画图"])

    assert gen_env.posts_to(YUNWU_GEN) == []
    assert gen_env.posts_to(GRSAI_SUBMIT) == []


# ══════════════════════════════════════════════
# 二、降级链：Ark → 云雾 → grsai
# ══════════════════════════════════════════════

def test_Ark失败后降级云雾(gen_env, monkeypatch):
    """测试场景：Ark 返回空 data（结构漂移），云雾开关打开。
    验证点：失败必须继续降级，用云雾第一个模型 `gpt-image-2-all`。
    预期结果：返回云雾图的本地路径。
    """
    monkeypatch.setattr(image_gen, "YUNWU_IMAGE_ENABLED", True)
    gen_env.route_post(ARK_URL, FakeResp({"data": []}))
    gen_env.route_post(YUNWU_GEN, FakeResp({"data": [{"url": "https://cdn.fake/yw.png"}]}))
    gen_env.route_get("https://cdn.fake/yw.png", FakeResp(content=b"YW"))

    out = image_gen.generate_images(["画图"])

    assert Path(out[0]).read_bytes() == b"YW"
    assert [c["kwargs"]["json"]["model"] for c in gen_env.posts_to(YUNWU_GEN)] == ["gpt-image-2-all"]


def test_云雾首个模型失败时降级第二个模型(gen_env, monkeypatch):
    """测试场景：Ark 失败 + 云雾 `gpt-image-2-all` 返回业务错误（无 data 字段）。
    验证点：降级顺序必须是 gpt-image-2-all → gpt-image-2，且两次都带同一 prompt。
    预期结果：最终返回第 2 个模型给出的图。
    """
    monkeypatch.setattr(image_gen, "YUNWU_IMAGE_ENABLED", True)
    gen_env.route_post(ARK_URL, FakeResp({"data": []}))
    gen_env.route_post(
        YUNWU_GEN,
        FakeResp({"error": {"message": "model not found"}}),
        FakeResp({"data": [{"url": "https://cdn.fake/yw2.png"}]}),
    )
    gen_env.route_get("https://cdn.fake/yw2.png", FakeResp(content=b"YW2"))

    out = image_gen.generate_images(["画图"])

    models = [c["kwargs"]["json"]["model"] for c in gen_env.posts_to(YUNWU_GEN)]
    assert models == ["gpt-image-2-all", "gpt-image-2"]
    assert Path(out[0]).read_bytes() == b"YW2"


def test_Ark与云雾都失败时降级grsai兜底(gen_env, monkeypatch):
    """测试场景：Ark 网络异常 + 云雾关闭（真实配置），grsai 可用。
    验证点：兜底 provider 必须收到 model/aspectRatio，并走"提交 → 轮询 → 下载"。
    预期结果：返回 grsai 结果的本地路径。
    """
    gen_env.route_post(ARK_URL, requests.exceptions.ConnectionError("ark down"))
    gen_env.route_post(GRSAI_SUBMIT, _grsai_submit_ok("task-9"))
    gen_env.route_post(GRSAI_POLL, _grsai_poll_ok("https://cdn.fake/g9.png"))
    gen_env.route_get("https://cdn.fake/g9.png", FakeResp(content=b"G9"))

    out = image_gen.generate_images(["画图"], size="3:4")

    body = gen_env.posts_to(GRSAI_SUBMIT)[0]["kwargs"]["json"]
    assert body["model"] == "gpt-image-2" and body["aspectRatio"] == "3:4"
    assert gen_env.posts_to(GRSAI_POLL)[0]["kwargs"]["json"] == {"id": "task-9"}
    assert Path(out[0]).read_bytes() == b"G9"


def test_grsai未配置key时跳过提交(gen_env, monkeypatch):
    """测试场景：ARK 与 grsai 都未配置 key、云雾关闭。
    验证点：空 key 的 provider 必须整段跳过，不得提交后等报错。
    预期结果：返回 [None]，零 HTTP 调用。
    """
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    monkeypatch.setattr(image_gen, "API_KEY", "")

    assert image_gen.generate_images(["a", "b"]) == [None, None]
    assert gen_env.posts == []


def test_全部provider失败时返回None列表而不抛异常(gen_env, monkeypatch):
    """测试场景：Ark 429 限流 + grsai 提交业务失败 + 云雾关闭。
    验证点：单张图失败不能打断整批（任务书要求"全失败时返回可预期的空结果"）。
    预期结果：每个位置都是 None，用例本身不抛异常。
    """
    gen_env.route_post(ARK_URL, FakeResp({"error": "rate limited"}, status_code=429))
    gen_env.route_post(GRSAI_SUBMIT, FakeResp({"code": 40001, "msg": "额度不足"}))

    assert image_gen.generate_images(["a", "b"]) == [None, None]


def test_下载失败时回退为远端URL(gen_env):
    """测试场景：provider 出图成功，但下载图片时网络中断。
    验证点：`url or local_path` 语义 —— 拿不到本地文件时返回远端 URL 交给前端。
    预期结果：返回远端 URL 字符串而非 None。
    """
    gen_env.route_post(ARK_URL, _ark_ok("https://cdn.fake/keep.png"))
    gen_env.route_get("https://cdn.fake/keep.png", requests.exceptions.ConnectionError("下载中断"))

    assert image_gen.generate_images(["画图"]) == ["https://cdn.fake/keep.png"]


def test_worker把grsai提交异常收敛为错误项(gen_env, monkeypatch):
    """测试场景：grsai 提交返回 code!=0（额度不足）导致 `_submit_gptimage2` 抛 ValueError。
    验证点：worker 必须捕获异常并带上 error 文本，而不是让线程崩掉。
    预期结果：队列项为 {index:0, url:None, error:'…额度不足…'}。
    """
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    gen_env.route_post(GRSAI_SUBMIT, FakeResp({"code": 40001, "msg": "额度不足"}))

    q: queue.Queue = queue.Queue()
    image_gen._worker(0, "画图", "gpt-image-2", "1:1", q)

    item = q.get()
    assert item["index"] == 0 and item["url"] is None
    assert "额度不足" in item["error"]


# ══════════════════════════════════════════════
# 三、banana 后端分支
# ══════════════════════════════════════════════

def test_banana后端提交并轮询成功(gen_env):
    """测试场景：backend="banana"。
    验证点：必须走 `/v1/draw/nano-banana`，且 worker 传的 imageSize 是 "2K"。
    预期结果：返回本地图片路径。
    """
    gen_env.route_post(GRSAI_BANANA, _grsai_submit_ok("banana-1"))
    gen_env.route_post(GRSAI_POLL, _grsai_poll_ok("https://cdn.fake/b.png"))
    gen_env.route_get("https://cdn.fake/b.png", FakeResp(content=b"B"))

    out = image_gen.generate_images(["画图"], backend="banana", model="nano-banana")

    body = gen_env.posts_to(GRSAI_BANANA)[0]["kwargs"]["json"]
    assert body["model"] == "nano-banana" and body["imageSize"] == "2K"
    assert Path(out[0]).read_bytes() == b"B"


def test_banana首次返回空结果时重试第二个档位(gen_env):
    """测试场景：banana 第一次轮询 succeeded 但 results 为空（结构漂移）。
    验证点：worker 的 for 循环必须再试一次，而不是直接放弃。
    预期结果：返回第二次成功的图片，banana 提交端点被调用 2 次。
    """
    gen_env.route_post(GRSAI_BANANA, _grsai_submit_ok("banana-1"))
    gen_env.route_post(GRSAI_POLL,
                       FakeResp({"data": {"status": "succeeded", "results": []}}),
                       _grsai_poll_ok("https://cdn.fake/b2.png"))
    gen_env.route_get("https://cdn.fake/b2.png", FakeResp(content=b"B2"))

    out = image_gen.generate_images(["画图"], backend="banana", model="nano-banana")

    assert len(gen_env.posts_to(GRSAI_BANANA)) == 2
    assert Path(out[0]).read_bytes() == b"B2"


def test_banana两次尝试都失败时返回None(gen_env):
    """测试场景：banana 提交一直返回业务错误。
    验证点：循环内的异常必须被吞掉并进入下一档位，最后给 None 而不是抛异常。
    预期结果：返回 [None]，提交端点仍被尝试 2 次。
    """
    gen_env.route_post(GRSAI_BANANA, FakeResp({"code": 50000, "msg": "model not found"}))

    assert image_gen.generate_images(["画图"], backend="banana", model="nano-banana") == [None]
    assert len(gen_env.posts_to(GRSAI_BANANA)) == 2


def test_banana提交带参考图时透传urls(gen_env):
    """测试场景：banana 分支 + 公网参考图 URL。
    验证点：参考图必须以 `urls` 字段透传（与 gptimage2 提交一致）。
    预期结果：body["urls"] 等于传入列表。
    """
    gen_env.route_post(GRSAI_BANANA, _grsai_submit_ok("banana-2"))
    refs = ["https://cdn.fake/r0.png", "https://cdn.fake/r1.png"]

    assert image_gen._submit_banana("画图", "nano-banana", "1:1", refs) == "banana-2"
    assert gen_env.posts_to(GRSAI_BANANA)[0]["kwargs"]["json"]["urls"] == refs


def test_banana提交code为0但无任务号时抛ValueError(gen_env):
    """测试场景：banana 端点返回 code==0 但 data 里没有 id（结构漂移）。
    验证点：不得把 None 当任务号继续轮询，必须立刻抛错。
    预期结果：ValueError 文本含"未获取到 task_id"。
    """
    gen_env.route_post(GRSAI_BANANA, FakeResp({"code": 0, "data": {}}))

    with pytest.raises(ValueError) as exc:
        image_gen._submit_banana("画图", "nano-banana", "1:1")
    assert "未获取到 task_id" in str(exc.value)


def test_轮询处理中状态会继续轮询(gen_env, sleep_calls):
    """测试场景：第一次轮询 status=running，第二次 succeeded。
    验证点：非终态不得提前返回 None，必须继续轮询直到出图。
    预期结果：返回最终图片 URL，轮询接口被调用 2 次。
    """
    gen_env.route_post(GRSAI_POLL,
                       FakeResp({"data": {"status": "running"}}),
                       _grsai_poll_ok("https://cdn.fake/late.png"))

    assert image_gen._poll("task-9") == "https://cdn.fake/late.png"
    assert len(gen_env.posts_to(GRSAI_POLL)) == 2
    assert sleep_calls == [3, 3], "每次轮询间隔固定 3s（time.sleep 已打桩）"


# ══════════════════════════════════════════════
# 四、generate_shot_images：参考图两条路径
# ══════════════════════════════════════════════

def test_参考图都不存在时退回普通生图(gen_env):
    """测试场景：ref_chars 全为空串 / 不存在的路径，ref_scene 为 None。
    验证点：没有可用参考图时不得上传，也不得给 Ark 传 image 字段。
    预期结果：走普通生图，Ark 请求体无 "image"。
    """
    gen_env.route_post(ARK_URL, _ark_ok())
    gen_env.route_get("https://cdn.fake/a.png", FakeResp(content=b"P"))

    out = image_gen.generate_shot_images(["画图"], ref_chars=["", "/no/such.png"],
                                        ref_scene=None, upload_server=RELAY)

    assert gen_env.posts_to(RELAY_UPLOAD) == []
    assert "image" not in gen_env.posts_to(ARK_URL)[0]["kwargs"]["json"]
    assert Path(out[0]).exists()


def test_未配置中转时参考图以base64内联给Ark(gen_env, tmp_path):
    """测试场景：upload_server=""（未配图片公网中转），有 1 张本地参考图。
    验证点：Ark 支持 data URL 内联，因此不依赖公网中转也能带参考图。
    预期结果：Ark 请求体 image 为 `data:image/png;base64,` 前缀，且零上传请求。
    """
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG-ref")
    gen_env.route_post(ARK_URL, _ark_ok())
    gen_env.route_get("https://cdn.fake/a.png", FakeResp(content=b"P"))

    out = image_gen.generate_shot_images(["画图"], ref_chars=[str(ref)],
                                        ref_scene=None, upload_server="")

    body = gen_env.posts_to(ARK_URL)[0]["kwargs"]["json"]
    assert body["image"].startswith("data:image/png;base64,")
    assert gen_env.posts == gen_env.posts_to(ARK_URL), "未配中转时不得有任何上传请求"
    assert Path(out[0]).exists()


def test_角色图与场景图都会被内联(gen_env, tmp_path):
    """测试场景：1 张角色图 + 1 张场景图。
    验证点：ref_scene 存在时必须并入参考图列表，多张时 Ark 的 image 是数组。
    预期结果：image 为 2 元素列表，两个元素都是 data URL。
    """
    char = tmp_path / "char.png"
    char.write_bytes(b"C")
    scene = tmp_path / "scene.jpg"
    scene.write_bytes(b"S")
    gen_env.route_post(ARK_URL, _ark_ok())
    gen_env.route_get("https://cdn.fake/a.png", FakeResp(content=b"P"))

    image_gen.generate_shot_images(["画图"], ref_chars=[str(char)],
                                  ref_scene=str(scene), upload_server="")

    imgs = gen_env.posts_to(ARK_URL)[0]["kwargs"]["json"]["image"]
    assert isinstance(imgs, list) and len(imgs) == 2
    assert imgs[0].startswith("data:image/png;base64,")
    assert imgs[1].startswith("data:image/jpeg;base64,")


def test_参考图上传成功后URL传给grsai(gen_env, tmp_path, monkeypatch):
    """测试场景：配置了中转、Ark 不可用（真实配置下可能发生），grsai 兜底。
    验证点：上传得到的公网 URL 必须以 `urls` 数组透传给 grsai。
    预期结果：urls 顺序与 ref_paths 一致。
    """
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    ref1 = tmp_path / "ref1.png"
    ref1.write_bytes(b"R1")
    ref2 = tmp_path / "ref2.png"
    ref2.write_bytes(b"R2")

    def upload_ok(kwargs):
        """假中转上传：用请求里的 multipart 文件名拼出公网 URL，模拟"上传即返回可访问地址"。"""
        name = kwargs["files"]["image"][0]
        return FakeResp({"url": f"https://cdn.fake/{name}"})

    gen_env.route_post(RELAY_UPLOAD, upload_ok)
    gen_env.route_post(GRSAI_SUBMIT, _grsai_submit_ok())
    gen_env.route_post(GRSAI_POLL, _grsai_poll_ok("https://cdn.fake/g.png"))
    gen_env.route_get("https://cdn.fake/g.png", FakeResp(content=b"G"))

    out = image_gen.generate_shot_images(["画图"], ref_chars=[str(ref1), str(ref2)],
                                        ref_scene=None, upload_server=RELAY)

    assert len(gen_env.posts_to(RELAY_UPLOAD)) == 2
    body = gen_env.posts_to(GRSAI_SUBMIT)[0]["kwargs"]["json"]
    assert body["urls"] == ["https://cdn.fake/ref1.png", "https://cdn.fake/ref2.png"]
    assert Path(out[0]).exists()


def test_上传全部失败且无Ark时退回普通生图(gen_env, tmp_path, monkeypatch):
    """测试场景：中转上传全部 500，且 Ark 未配置。
    验证点：既无参考图 URL 通道也无 Ark 时不得硬带参考图，必须退回普通生图。
    预期结果：grsai 提交体不含 urls 字段，图片仍能产出。
    """
    monkeypatch.setattr(image_gen, "ARK_API_KEY", "")
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"R")
    gen_env.route_post(RELAY_UPLOAD, FakeResp({"err": "boom"}, status_code=500))
    gen_env.route_post(GRSAI_SUBMIT, _grsai_submit_ok())
    gen_env.route_post(GRSAI_POLL, _grsai_poll_ok("https://cdn.fake/g.png"))
    gen_env.route_get("https://cdn.fake/g.png", FakeResp(content=b"G"))

    out = image_gen.generate_shot_images(["画图"], ref_chars=[str(ref)],
                                        ref_scene=None, upload_server=RELAY)

    assert "urls" not in gen_env.posts_to(GRSAI_SUBMIT)[0]["kwargs"]["json"]
    assert Path(out[0]).read_bytes() == b"G"


# ══════════════════════════════════════════════
# 五、_upload_image / _upload_refs / 云雾参考图降级
# ══════════════════════════════════════════════

def test_上传图片返回中转给出的URL(gen_env, tmp_path):
    """测试场景：中转服务器返回 {"url": "https://cdn/…"}。
    验证点：请求必须是 multipart（字段名 image）+ ngrok 跳过头 + 60s 超时。
    预期结果：返回 http(s) URL，请求参数逐项匹配。
    """
    img = tmp_path / "a.png"
    img.write_bytes(b"IMG")
    gen_env.route_post(RELAY_UPLOAD, FakeResp({"url": "https://cdn.fake/a.png"}))

    assert image_gen._upload_image(str(img), RELAY) == "https://cdn.fake/a.png"

    kw = gen_env.posts_to(RELAY_UPLOAD)[0]["kwargs"]
    filename, handle, mime = kw["files"]["image"]
    assert (filename, mime) == ("a.png", "image/png")
    assert Path(handle.name) == img, "multipart 必须直传文件句柄（避免整图读进内存）"
    assert kw["headers"] == {"ngrok-skip-browser-warning": "true"}
    assert kw["timeout"] == 60


def test_上传图片路径不存在时直接返回None(gen_env):
    """测试场景：传入不存在的本地路径。
    验证点：不得发出请求（避免 404 噪声）。
    预期结果：返回 None 且零 POST。
    """
    assert image_gen._upload_image("/no/such/file.png", RELAY) is None
    assert gen_env.posts == []


def test_上传图片兼容data嵌套并补http前缀(gen_env, tmp_path):
    """测试场景：中转返回 {"data": {"url": "cdn/a.png"}}（无协议）。
    验证点：取值顺序 url → data.url，且无协议时补 http://。
    预期结果：返回 http://cdn/a.png。
    """
    img = tmp_path / "a.png"
    img.write_bytes(b"IMG")
    gen_env.route_post(RELAY_UPLOAD, FakeResp({"data": {"url": "cdn/a.png"}}))

    assert image_gen._upload_image(str(img), RELAY) == "http://cdn/a.png"


def test_上传图片非200或无url时返回None(gen_env, tmp_path):
    """测试场景：中转 500 / 返回 200 但缺 url。
    验证点：两种异常都必须收敛为 None，交给上层继续降级。
    预期结果：两次调用都返回 None。
    """
    img = tmp_path / "a.png"
    img.write_bytes(b"IMG")
    gen_env.route_post(RELAY_UPLOAD,
                       FakeResp({"err": "boom"}, status_code=500),
                       FakeResp({"data": {}}))

    assert image_gen._upload_image(str(img), RELAY) is None
    assert image_gen._upload_image(str(img), RELAY) is None
    assert gen_env.posts_to(RELAY_UPLOAD)[0]["kwargs"]["files"]["image"][0] == "a.png"


def test_上传图片异常时返回None(gen_env, tmp_path):
    """测试场景：multipart POST 抛连接错误。
    验证点：上传失败不得把异常抛给调用方（参考图是"尽力而为"）。
    预期结果：返回 None。
    """
    img = tmp_path / "a.png"
    img.write_bytes(b"IMG")
    gen_env.route_post(RELAY_UPLOAD, requests.exceptions.ConnectionError("down"))

    assert image_gen._upload_image(str(img), RELAY) is None


def test_批量上传未配置中转时返回空列表(gen_env, tmp_path):
    """测试场景：server_url 为空。
    验证点：不应产生任何线程与请求。
    预期结果：返回 []，零 POST。
    """
    img = tmp_path / "a.png"
    img.write_bytes(b"IMG")

    assert image_gen._upload_refs([str(img)], "") == []
    assert gen_env.posts == []


def test_批量上传跳过不存在路径并按原序返回(gen_env, tmp_path):
    """测试场景：ref_paths = [存在的图, 不存在的图, 空串]。
    验证点：只上传存在的图，结果按原始下标保序（线程完成顺序不影响）。
    预期结果：返回 1 个 URL。
    """
    a = tmp_path / "a.png"
    a.write_bytes(b"A")
    gen_env.route_post(RELAY_UPLOAD,
                       lambda kwargs: FakeResp({"url": f"https://cdn.fake/{kwargs['files']['image'][0]}"}))

    urls = image_gen._upload_refs([str(a), str(tmp_path / "missing.png"), ""], RELAY)

    assert urls == ["https://cdn.fake/a.png"]
    assert len(gen_env.posts_to(RELAY_UPLOAD)) == 1


def test_云雾参考图下载失败时仍发起生成(gen_env):
    """测试场景：云雾 edits 分支里下载参考图抛异常。
    验证点：单张参考图失败不能让整次调用失败，应退化为"无参考图的 edits 请求"。
    预期结果：files 为空列表，仍返回生成的图片 URL。
    """
    gen_env.route_get("https://cdn.fake/ref.png", requests.exceptions.ConnectionError("down"))
    gen_env.route_post(YUNWU_EDIT, FakeResp({"data": [{"url": "https://cdn.fake/yw-edit.png"}]}))

    out = image_gen._call_yunwu("画图", "gpt-image-2-all", ref_urls=["https://cdn.fake/ref.png"])

    assert out == "https://cdn.fake/yw-edit.png"
    assert gen_env.posts_to(YUNWU_EDIT)[0]["kwargs"]["files"] == []
