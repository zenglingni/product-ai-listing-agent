"""video_gen 的离线测试：智谱（CogVideoX）与云雾两条 provider 分支。

全程不联网；sleep 打桩，避免真等。
"""
import pytest
import requests

import video_gen

ZP = "https://zhipu.fake/api/paas/v4"
YW = "https://yunwu.fake"


class _Resp:
    def __init__(self, payload=None, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)


@pytest.fixture
def zhipu(monkeypatch):
    """启用智谱分支并替换 requests，返回 (post_calls, get_calls)。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "zp-fake")
    monkeypatch.setattr(video_gen, "ZHIPU_BASE_URL", ZP)
    monkeypatch.setattr(video_gen, "ZHIPU_VIDEO_MODEL", "cogvideox-flash-fake")
    monkeypatch.setattr(video_gen.time, "sleep", lambda s: None)
    posts, gets = [], []

    def fake_post(url, **kw):
        posts.append({"url": url, "kwargs": kw})
        return _Resp({"id": "task-1", "task_status": "PROCESSING"})

    def fake_get(url, **kw):
        gets.append({"url": url, "kwargs": kw})
        return _Resp({"task_status": "SUCCESS",
                      "video_result": [{"url": "https://cdn.fake/v.mp4"}]})

    monkeypatch.setattr(video_gen.requests, "post", fake_post)
    monkeypatch.setattr(video_gen.requests, "get", fake_get)
    return posts, gets


def test_智谱提交请求结构与base64图(zhipu):
    posts, _ = zhipu
    assert video_gen.create_video("让包缓慢旋转", b"\x89PNG", "a.png") == "task-1"

    call = posts[0]
    assert call["url"] == f"{ZP}/videos/generations"
    assert call["kwargs"]["headers"]["Authorization"] == "Bearer zp-fake"
    body = call["kwargs"]["json"]
    assert body["model"] == "cogvideox-flash-fake"
    assert body["prompt"] == "让包缓慢旋转"
    assert body["image_url"].startswith("data:image/png;base64,")


def test_智谱查询走async_result(zhipu):
    _, gets = zhipu
    video_gen.query_task("task-1")
    assert gets[0]["url"] == f"{ZP}/async-result/task-1"


def test_智谱轮询成功后返回video_result里的url(zhipu):
    assert video_gen.poll_until_done("task-1") == "https://cdn.fake/v.mp4"


def test_智谱任务失败时抛异常(zhipu, monkeypatch):
    monkeypatch.setattr(video_gen.requests, "get",
                        lambda url, **kw: _Resp({"task_status": "FAIL",
                                                 "error": {"message": "审核不通过"}}))
    with pytest.raises(Exception) as exc:
        video_gen.poll_until_done("task-1")
    assert "FAIL" in str(exc.value)


def test_未配置智谱key时走云雾(monkeypatch):
    """回归：ZHIPU_API_KEY 为空时必须保持原有云雾链路。"""
    monkeypatch.setattr(video_gen, "ZHIPU_API_KEY", "")
    monkeypatch.setattr(video_gen, "API_BASE", YW)
    posts = []

    def fake_post(url, **kw):
        posts.append({"url": url, "kwargs": kw})
        return _Resp({"id": "yw-1"})

    monkeypatch.setattr(video_gen.requests, "post", fake_post)
    assert video_gen.create_video("提示", b"x", "a.png") == "yw-1"

    call = posts[0]
    assert call["url"] == f"{YW}/v1/video/create"
    body = call["kwargs"]["json"]
    assert body["aspect_ratio"] == video_gen.ASPECT_RATIO
    assert body["images"][0].startswith("data:image/png;base64,")


@pytest.mark.parametrize("data, expected", [
    ({"video_url": "https://cdn.fake/a.mp4"}, "https://cdn.fake/a.mp4"),
    ({"video_result": [{"url": "https://cdn.fake/b.mp4"}]}, "https://cdn.fake/b.mp4"),
    ({"video_result": []}, None),
    ({}, None),
])
def test_视频地址提取兼容两种响应结构(data, expected):
    assert video_gen.extract_video_url(data) == expected


def test_成功状态同时覆盖云雾与智谱():
    """回归 BUG-2：调用方不能只认云雾的 completed，必须把智谱的 SUCCESS 也当成功。"""
    assert set(video_gen.SUCCESS_STATUSES) == {"completed", "SUCCESS"}
    assert set(video_gen.SUCCESS_STATUSES) <= video_gen.FINAL_STATUSES
