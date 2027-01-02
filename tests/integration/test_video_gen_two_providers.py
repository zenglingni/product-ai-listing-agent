"""L3 集成：video_gen 两 provider 的「提交 → 轮询 → 下载」串联。

覆盖范围（任务书 §要建的文件-3）：
- 智谱 BigModel（CogVideoX）与云雾两条 provider 链路的完整串联（`generate_video`）；
- `poll_until_done` 的进度回调、未知状态兜底、超时与 FAIL 分支；
- `query_task` / `download_video` 的请求形态与分块落盘；
- `_to_base64` 的 MIME 推断。

约束：只替换最外层 `requests.post/get` 与 `time.sleep`；轮询、状态判定、
地址提取全部走真实实现。配置常量是 import 期读 env，按 AGENTS P1-3 用 monkeypatch 改属性。
"""
import base64

import pytest
import requests

import video_gen
from conftest import FakeResp  # noqa: F401  (同目录 conftest 已在 sys.path 上)

ZP = "https://zhipu.fake/api/paas/v4"
YW = "https://yunwu.fake"
CDN_VIDEO = "https://cdn.fake/v.mp4"


def _zhipu_submit_ok(task_id: str = "zp-task-1"):
    """造一个智谱提交成功响应（`id` + PROCESSING 状态）。"""
    return FakeResp({"id": task_id, "task_status": "PROCESSING"})


def _yunwu_submit_ok(task_id: str = "yw-task-1"):
    """造一个云雾提交成功响应（`id` + pending 状态）。"""
    return FakeResp({"id": task_id, "status": "pending"})


@pytest.fixture
def zhipu_env(monkeypatch, fake_http, sleep_calls):
    """启用智谱分支（配置了 ZHIPU_API_KEY 时优先）。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "zp-fake")
    monkeypatch.setattr(video_gen, "ZHIPU_BASE_URL", ZP)
    monkeypatch.setattr(video_gen, "ZHIPU_VIDEO_MODEL", "cogvideox-flash-fake")
    return fake_http


@pytest.fixture
def yunwu_env(monkeypatch, fake_http, sleep_calls):
    """关闭智谱分支，回落到云雾。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "")
    monkeypatch.setattr(video_gen, "API_BASE", YW)
    monkeypatch.setattr(video_gen, "MODEL", "grok-video-3-10s")
    return fake_http


# ══════════════════════════════════════════════
# 一、智谱完整链路
# ══════════════════════════════════════════════

def test_智谱链路提交轮询下载完整串联(zhipu_env, tmp_path):
    """测试场景：智谱 provider，先 PROCESSING 再 SUCCESS，最后下载落地。
    验证点：`generate_video` 必须把三段串起来并返回 task_id / video_url / local_path。
    预期结果：本地 mp4 存在、内容等于下载到的分块拼接结果。
    """
    zhipu_env.route_post(f"{ZP}/videos/generations", _zhipu_submit_ok("zp-1"))
    zhipu_env.route_get(f"{ZP}/async-result/zp-1",
                        FakeResp({"task_status": "PROCESSING"}),
                        FakeResp({"task_status": "SUCCESS", "video_result": [{"url": CDN_VIDEO}]}))
    zhipu_env.route_get(CDN_VIDEO, FakeResp(chunks=[b"MP4-A", b"MP4-B"]))

    out = video_gen.generate_video("让包缓慢旋转", b"\x89PNG", "a.png", save_dir=str(tmp_path))

    assert out["task_id"] == "zp-1"
    assert out["video_url"] == CDN_VIDEO
    assert out["local_path"].endswith(".mp4")
    with open(out["local_path"], "rb") as f:
        assert f.read() == b"MP4-AMP4-B", "下载必须按 iter_content 分块拼成完整文件"


def test_智谱提交无id时抛异常(zhipu_env):
    """测试场景：智谱提交返回 200 但无 id（结构漂移）。
    验证点：不得拿 None 去轮询。
    预期结果：Exception 文本含"提交失败"。
    """
    zhipu_env.route_post(f"{ZP}/videos/generations", FakeResp({"task_status": "PROCESSING"}))

    with pytest.raises(Exception) as exc:
        video_gen.create_video("提示", b"\x89PNG", "a.png")
    assert "提交失败" in str(exc.value)


def test_智谱提交HTTP错误向上抛(zhipu_env):
    """测试场景：智谱提交返回 401。
    验证点：`raise_for_status` 必须把 HTTPError 抛给调用方（不做静默降级）。
    预期结果：requests.exceptions.HTTPError。
    """
    zhipu_env.route_post(f"{ZP}/videos/generations", FakeResp(None, status_code=401, text="bad key"))

    with pytest.raises(requests.exceptions.HTTPError):
        video_gen.create_video("提示", b"\x89PNG", "a.png")


def test_智谱查询HTTP错误向上抛(zhipu_env):
    """测试场景：查询接口返回 500。
    验证点：轮询不得把错误吞成"未知状态"继续空转 10 分钟。
    预期结果：requests.exceptions.HTTPError。
    """
    zhipu_env.route_get(f"{ZP}/async-result/x", FakeResp(None, status_code=500, text="boom"))

    with pytest.raises(requests.exceptions.HTTPError):
        video_gen.query_task("x")


# ══════════════════════════════════════════════
# 二、云雾完整链路
# ══════════════════════════════════════════════

def test_云雾链路提交轮询下载完整串联(yunwu_env, tmp_path):
    """测试场景：未配置智谱 key，走云雾 `v1/video/create` + `v1/video/query`。
    验证点：提交体含 aspect_ratio/size/images；查询用 params={"id": …}。
    预期结果：返回 video_url，本地文件落盘。
    """
    yunwu_env.route_post(f"{YW}/v1/video/create", _yunwu_submit_ok("yw-1"))
    yunwu_env.route_get(f"{YW}/v1/video/query",
                        FakeResp({"status": "completed", "video_url": CDN_VIDEO}))
    yunwu_env.route_get(CDN_VIDEO, FakeResp(chunks=[b"YW-MP4"]))

    out = video_gen.generate_video("提示", b"\x89PNG", "a.png", save_dir=str(tmp_path))

    body = yunwu_env.posts_to(f"{YW}/v1/video/create")[0]["kwargs"]["json"]
    assert body["model"] == "grok-video-3-10s"
    assert body["aspect_ratio"] == video_gen.ASPECT_RATIO and body["size"] == video_gen.SIZE
    assert body["images"][0].startswith("data:image/png;base64,")
    assert yunwu_env.gets_to(f"{YW}/v1/video/query")[0]["kwargs"]["params"] == {"id": "yw-1"}
    assert out["video_url"] == CDN_VIDEO


def test_云雾提交无id时抛异常(yunwu_env):
    """测试场景：云雾提交返回 200 但无 id。
    验证点：与智谱分支同样必须立刻失败。
    预期结果：Exception 文本含"提交失败"。
    """
    yunwu_env.route_post(f"{YW}/v1/video/create", FakeResp({"status": "pending"}))

    with pytest.raises(Exception) as exc:
        video_gen.create_video("提示", b"\x89PNG", "a.png")
    assert "提交失败" in str(exc.value)


# ══════════════════════════════════════════════
# 三、poll_until_done 的进度、超时与失败
# ══════════════════════════════════════════════

def test_轮询把各阶段状态映射成进度并回调(yunwu_env, sleep_calls):
    """测试场景：状态依次 pending → video_generating → unknown_xx → completed。
    验证点：progress_map 命中已知状态，未知状态兜底为 5；每次轮询间隔 POLL_INTERVAL。
    预期结果：回调序列 [(pending,10), (video_generating,50), (unknown_xx,5), (completed,100)]。
    """
    yunwu_env.route_get(f"{YW}/v1/video/query",
                        FakeResp({"status": "pending"}),
                        FakeResp({"status": "video_generating"}),
                        FakeResp({"status": "unknown_xx"}),
                        FakeResp({"status": "completed", "video_url": CDN_VIDEO}))
    seen = []

    assert video_gen.poll_until_done("yw-1", callback=lambda s, p: seen.append((s, p))) == CDN_VIDEO

    assert seen == [("pending", 10), ("video_generating", 50), ("unknown_xx", 5), ("completed", 100)]
    assert sleep_calls == [video_gen.POLL_INTERVAL] * 4


def test_轮询超时抛异常(yunwu_env, monkeypatch, sleep_calls):
    """测试场景：状态一直是 pending，且 POLL_TIMEOUT 收到 2 次。
    验证点：超时必须抛可读异常，而不是返回 None 让上层误判成功。
    预期结果：Exception 文本含"轮询超时"，查询接口只被调用 2 次。
    """
    monkeypatch.setattr(video_gen, "POLL_TIMEOUT", 2)
    yunwu_env.route_get(f"{YW}/v1/video/query", FakeResp({"status": "pending"}))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("yw-1")
    assert "轮询超时" in str(exc.value)
    assert len(yunwu_env.gets_to(f"{YW}/v1/video/query")) == 2


def test_成功状态但无视频地址时抛异常(zhipu_env):
    """测试场景：智谱 SUCCESS 但 video_result 缺失（BUG-2 的邻接场景）。
    验证点：不得返回 None/空串，必须抛异常让用户看到失败。
    预期结果：Exception 文本含"完成但无视频地址"。
    """
    zhipu_env.route_get(f"{ZP}/async-result/zp-2", FakeResp({"task_status": "SUCCESS"}))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("zp-2")
    assert "完成但无视频地址" in str(exc.value)


def test_失败状态抛出带状态与错误信息的异常(zhipu_env):
    """测试场景：智谱返回 FAIL + error.message。
    验证点：异常必须同时带上状态与 provider 的错误信息，便于定位审核拒绝等原因。
    预期结果：Exception 文本含 "FAIL" 与 "审核不通过"。
    """
    zhipu_env.route_get(f"{ZP}/async-result/zp-3",
                        FakeResp({"task_status": "FAIL", "error": {"message": "审核不通过"}}))

    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("zp-3")
    assert "FAIL" in str(exc.value) and "审核不通过" in str(exc.value)


def test_下载视频按分块写盘并自动建目录(yunwu_env, tmp_path):
    """测试场景：save_dir 尚不存在的多级目录 + 响应分 3 块。
    验证点：必须自动 mkdir(parents=True)，且逐块写入不丢字节。
    预期结果：文件路径以 .mp4 结尾、内容为 3 块拼接、调用带流式参数。
    """
    target = tmp_path / "nested" / "videos"
    yunwu_env.route_get(CDN_VIDEO, FakeResp(chunks=[b"AAA", b"BB", b"C"]))

    path = video_gen.download_video(CDN_VIDEO, save_dir=str(target))

    assert path.endswith(".mp4") and target.exists()
    with open(path, "rb") as f:
        assert f.read() == b"AAABBC"
    assert yunwu_env.gets_to(CDN_VIDEO)[0]["kwargs"]["stream"] is True


@pytest.mark.parametrize("filename, mime", [
    ("a.png", "image/png"),
    ("a.jpg", "image/jpeg"),
    ("a.jpeg", "image/jpeg"),
    ("a.webp", "image/webp"),
    ("a.bmp", "image/png"),
])
def test_图生视频按后缀内联base64(filename, mime):
    """测试场景：不同后缀的图片作为视频首帧。
    验证点：data URL 的 MIME 必须与后缀一致（智谱与云雾共用）；
    未收录后缀回落 image/png。
    预期结果：前缀为 data:<mime>;base64,，内容为原字节的 base64。
    """
    out = video_gen._to_base64(b"\x89PNG-data", filename)
    assert out == f"data:{mime};base64," + base64.b64encode(b"\x89PNG-data").decode()
