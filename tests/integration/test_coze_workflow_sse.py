"""L3 集成：Coze 工作流（coze_workflow / cozedaihuo）的 SSE 解析与驱动链路。

覆盖范围（任务书 §要建的文件-5）：
- SSE 解析：正常多事件流、`event: Message` / `event: Error`、`data: {}`、非法 JSON、
  缺 data 的断流、`node_is_finish` 过滤；
- 工作流驱动：中转上传 → 参数组装 → 流式调用 → URL 提取 → 下载落盘；
- 图片工作流与视频工作流的差异（保存目录、扩展名规范化）；
- 两模块各自的失败分支（HTTP 非 200、无内容、无 URL、中转未配置）。

假响应（`stream=True` + `iter_lines()`）由 tests/integration/conftest.py 的
`sse_resp` / `sse_lines` 提供，本文件不重复实现。

约束：只替换最外层 `requests.post/get`；SSE 状态机、URL 提取、下载全部走真实实现。
`COZE_TOKEN` / `IMAGE_RELAY_URL` / `WORKFLOWS` 是 import 期读 env（AGENTS P1-3），
一律用 monkeypatch 改模块属性，不改 os.environ。
"""
import json
import sys
from pathlib import Path

import pytest

import coze_workflow
import cozedaihuo
from conftest import FakeResp, sse_lines, sse_resp  # noqa: F401  (同目录 conftest 已在 sys.path 上)

COZE_URL = "https://api.coze.cn/v1/workflow/stream_run"
RELAY = "https://relay.fake/upload"
IMG1 = "https://cdn.fake/img1.png"
IMG2 = "https://cdn.fake/img2.jpg"
VIDEO = "https://cdn.fake/video.mp4"


# ══════════════════════════════════════════════
# 夹具与流构造
# ══════════════════════════════════════════════

@pytest.fixture
def coze_env(monkeypatch, fake_http, tmp_path):
    """固定 coze_workflow 的配置：token、中转地址、四个工作流 id（不污染真配置）。"""
    monkeypatch.setattr(coze_workflow, "COZE_TOKEN", "coze-fake")
    monkeypatch.setattr(coze_workflow, "IMAGE_RELAY_URL", RELAY)
    monkeypatch.setattr(coze_workflow, "WORKFLOWS", {
        name: {**cfg, "workflow_id": f"wf-{name}"}
        for name, cfg in coze_workflow.WORKFLOWS.items()
    })
    return fake_http


@pytest.fixture
def daihuo_env(monkeypatch, fake_http):
    """固定 cozedaihuo 的配置（精品带货视频工作流）。"""
    monkeypatch.setattr(cozedaihuo, "COZE_TOKEN", "coze-fake")
    monkeypatch.setattr(cozedaihuo, "IMAGE_RELAY_URL", RELAY)
    monkeypatch.setattr(cozedaihuo, "WORKFLOW_ID", "wf-shipintu")
    monkeypatch.setenv("COZE_MIHE_KEY", "mihe-fake")
    return fake_http


def _message_event(content: str, finish: bool = True, node: str = "node-1"):
    """构造一个 `event: Message` 事件。"""
    return ("Message", json.dumps(
        {"content": content, "node_is_finish": finish, "node_title": node}, ensure_ascii=False))


def _image_content(*urls: str) -> str:
    """工作流节点的图片输出内容（JSON 包裹的 URL 列表）。"""
    return json.dumps({"output": [{"url": u} for u in urls]}, ensure_ascii=False)


def _upload_ok(url: str = "https://cdn.fake/uploaded.png"):
    return FakeResp({"url": url})


_sse_events = sse_lines


# ══════════════════════════════════════════════
# 一、coze_workflow：图片工作流正常链路
# ══════════════════════════════════════════════

def test_主图工作流上传后解析流并下载图片(coze_env, tmp_path):
    """测试场景：完整跑一次 zhutu（主图）工作流，SSE 返回 2 个节点结果。
    验证点：中转上传 → 参数组装 → 流式解析 → URL 提取 → 按扩展名落盘。
    预期结果：image_urls 与节点内容一致，2 个本地文件存在且内容正确。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([
        _message_event(_image_content(IMG1), node="a"),
        _message_event(_image_content(IMG2), node="b"),
    ]))
    coze_env.route_get(IMG1, FakeResp(chunks=[b"IMG-1"]))
    coze_env.route_get(IMG2, FakeResp(chunks=[b"IMG-2"]))

    out = coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png",
                                     product_name="黑色手提包", save_dir=str(tmp_path))

    assert out["output_type"] == "image"
    assert out["image_urls"] == [IMG1, IMG2]
    assert len(out["image_paths"]) == 2
    assert Path(out["image_paths"][0]).read_bytes() == b"IMG-1"
    assert Path(out["image_paths"][0]).name == "zhutu_01.png"
    assert Path(out["image_paths"][0]).parent.parent.name == "zhutu"

    req = coze_env.posts_to(COZE_URL)[0]["kwargs"]
    assert req["stream"] is True
    assert req["headers"]["Authorization"] == "Bearer coze-fake"
    assert req["json"]["workflow_id"] == "wf-zhutu"
    params = req["json"]["parameters"]
    assert params["img"] == "https://cdn.fake/uploaded.png"
    assert params["image"] == "https://cdn.fake/uploaded.png"
    assert params["chanpinming"] == "黑色手提包"
    assert params["chajian"] == "即梦", "fixed_params 必须并入参数"


def test_额外参数覆盖固定参数(coze_env, tmp_path):
    """测试场景：传入 extra_params（如 shipintu 的 maidian / name）。
    验证点：extra_params 的优先级高于 fixed_params 默认值。
    预期结果：提交参数里 name 为调用方传入值，maidian 原样透传。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([_message_event(
        json.dumps({"output": [{"url": VIDEO}]}, ensure_ascii=False))]))
    coze_env.route_get(VIDEO, FakeResp(chunks=[b"V"]))

    coze_workflow.run_workflow("shipintu", b"\x89PNG", "p.png", save_dir=str(tmp_path),
                               video_dir=str(tmp_path / "videos"),
                               extra_params={"maidian": "牛仔拼接", "name": "小雨"})

    params = coze_env.posts_to(COZE_URL)[0]["kwargs"]["json"]["parameters"]
    assert params["name"] == "小雨"
    assert params["maidian"] == "牛仔拼接"
    assert params["key"] == coze_workflow.WORKFLOWS["shipintu"]["fixed_params"]["key"]


def test_视频工作流保存到视频目录并规范扩展名(coze_env, tmp_path):
    """测试场景：shipintu（视频）工作流，返回带 .mp4 的地址。
    验证点：输出类型为 video，落盘目录是 video_dir/<工作流名>/<时间戳>/。
    预期结果：video_paths 1 项，后缀 .mp4，文件内容正确。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([_message_event(
        json.dumps({"output": [{"url": VIDEO}]}, ensure_ascii=False))]))
    coze_env.route_get(VIDEO, FakeResp(chunks=[b"MP4"]))

    out = coze_workflow.run_workflow("shipintu", b"\x89PNG", "p.png",
                                     save_dir=str(tmp_path / "images"),
                                     video_dir=str(tmp_path / "videos"))

    assert out["output_type"] == "video"
    assert out["video_urls"] == [VIDEO]
    path = Path(out["video_paths"][0])
    assert path.suffix == ".mp4" and path.read_bytes() == b"MP4"
    assert path.parent.parent.name == "shipintu"
    assert path.parents[2] == tmp_path / "videos"


def test_视频工作流把非视频扩展名改成mp4(coze_env, tmp_path):
    """测试场景：视频工作流的节点返回的是 .png 地址（部分工作流 URL 无扩展名或错扩展）。
    验证点：扩展名必须规范化成 .mp4，且文件名带序号。
    预期结果：落盘文件后缀为 .mp4，内容仍为下载内容。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([_message_event(_image_content(IMG1))]))
    coze_env.route_get(IMG1, FakeResp(chunks=[b"WEIRD"]))

    out = coze_workflow.run_workflow("shipintu", b"\x89PNG", "p.png",
                                     video_dir=str(tmp_path / "videos"),
                                     save_dir=str(tmp_path / "images"))

    assert Path(out["video_paths"][0]).suffix == ".mp4"
    assert Path(out["video_paths"][0]).name == "shipintu_01.mp4"


def test_中转返回无协议URL时补http(coze_env, tmp_path):
    """测试场景：中转返回 {"url": "cdn/x.png"} 与 {"data": {"url": …}} 两种包裹。
    验证点：取值顺序 url → data.url，且无协议时补 http://。
    预期结果：提交给工作流的 img 参数是可用 URL。
    """
    coze_env.route_post(RELAY, FakeResp({"data": {"url": "cdn/nested.png"}}))
    coze_env.route_post(COZE_URL, sse_resp([_message_event(_image_content(IMG1))]))
    coze_env.route_get(IMG1, FakeResp(chunks=[b"I"]))

    coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir=str(tmp_path))

    assert coze_env.posts_to(COZE_URL)[0]["kwargs"]["json"]["parameters"]["img"] \
        == "http://cdn/nested.png"


# ══════════════════════════════════════════════
# 二、coze_workflow：SSE 脏流与失败分支
# ══════════════════════════════════════════════

def test_脏流里的无效事件被跳过但仍取到有效结果(coze_env, tmp_path):
    """测试场景：流里混入 `data: {}`、非法 JSON、缺 data 的 event、node_is_finish=False。
    验证点：这四类事件都必须被静默跳过，不能影响同一条流里的有效事件。
    预期结果：最终仍提取到 1 个 URL 并成功下载。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([
        ("Message", "{}"),                                  # 空对象，直接跳过
        ("Message", "{不是合法 JSON"),                       # 解析失败，跳过
        ("Message", None),                                  # 缺 data 的断流
        (None, None),                                       # 连续空行
        _message_event(_image_content(IMG1), finish=False),  # 节点未完成，不收
        _message_event(_image_content(IMG2)),                # 唯一有效事件
    ]))
    coze_env.route_get(IMG2, FakeResp(chunks=[b"I2"]))

    out = coze_workflow.run_workflow("xiangxitu", b"\x89PNG", "p.png", save_dir=str(tmp_path))

    assert out["image_urls"] == [IMG2]


def test_Error事件直接抛工作流错误(coze_env):
    """测试场景：SSE 返回 `event: Error`。
    验证点：错误事件必须立刻中断，并带上 provider 的 error_message。
    预期结果：Exception 文本含"工作流错误"与原始错误信息。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([
        ("Error", json.dumps({"error_message": "节点执行失败：额度不足"}, ensure_ascii=False)),
    ]))

    with pytest.raises(Exception) as exc:
        coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir="/tmp/unused")
    assert "工作流错误" in str(exc.value) and "额度不足" in str(exc.value)


def test_HTTP非200时抛异常并带状态码(coze_env):
    """测试场景：stream_run 返回 500。
    验证点：异常文本必须含状态码与响应片段。
    预期结果：Exception 文本含 "HTTP 500"。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, FakeResp(None, status_code=500, text="internal error"))

    with pytest.raises(Exception) as exc:
        coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir="/tmp/unused")
    assert "HTTP 500" in str(exc.value)


def test_流无任何内容时抛异常(coze_env):
    """测试场景：流里只有空行，没有任何 node_is_finish 的内容。
    验证点：必须显式报"未返回任何内容"，而不是返回空结果。
    预期结果：Exception 文本含"未返回任何内容"。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([(None, None)]))

    with pytest.raises(Exception) as exc:
        coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir="/tmp/unused")
    assert "未返回任何内容" in str(exc.value)


@pytest.mark.parametrize("content", [
    "生成完成，请查看后台",                            # 纯文本，无 URL
    '{"output": []}',                                  # JSON 合法但 urls 为空 → 走正则兜底 → 仍无 URL
])
def test_内容里没有URL时抛异常(coze_env, content):
    """测试场景：节点内容不含任何 http URL（含 JSON 空数组的分支）。
    验证点：不得把空列表当成功；JSON 空数组时必须继续走正则兜底而不是提前返回。
    预期结果：Exception 文本含"未返回任何图片 URL"。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([_message_event(content)]))

    with pytest.raises(Exception) as exc:
        coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir="/tmp/unused")
    assert "未返回任何图片 URL" in str(exc.value)


def test_视频工作流无可用地址时抛视频专属提示(coze_env):
    """测试场景：shipintu 工作流返回的节点内容里没有任何 URL。
    验证点：错误文案必须按输出类型区分（视频/图片）。
    预期结果：Exception 文本含"未返回任何视频 URL"。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([_message_event("没有任何链接")]))

    with pytest.raises(Exception) as exc:
        coze_workflow.run_workflow("shipintu", b"\x89PNG", "p.png",
                                   video_dir="/tmp/unused", save_dir="/tmp/unused")
    assert "未返回任何视频 URL" in str(exc.value)


def test_未知工作流名抛ValueError并列出可选项(coze_env):
    """测试场景：workflow_name 不在 WORKFLOWS 里。
    验证点：必须在发起任何请求（含中转上传）之前失败，并给出可选名字。
    预期结果：ValueError 文本含非法名字与全部可选项，零 HTTP 调用。
    """
    with pytest.raises(ValueError) as exc:
        coze_workflow.run_workflow("nonexistent", b"\x89PNG", "p.png")
    assert "nonexistent" in str(exc.value)
    for name in coze_workflow.WORKFLOWS:
        assert name in str(exc.value)
    assert coze_env.posts == []


def test_中转返回结构漂移时直接抛KeyError(coze_env):
    """测试场景：中转返回 200 但既无 url 也无 data（AGENTS P2 债项：本模块无 P0-4 保护）。
    验证点：锁定当前行为——没有可读报错，直接 KeyError。
    预期结果：KeyError，且不发起工作流请求。
    """
    coze_env.route_post(RELAY, FakeResp({"code": 0}))

    with pytest.raises(KeyError):
        coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir="/tmp/unused")
    assert coze_env.posts_to(COZE_URL) == []


def test_非SSE行被忽略且正则兜底能取到裸URL(coze_env, tmp_path):
    """测试场景：流里混入 SSE 注释/心跳行（既非 event 也非 data），
    且节点内容是"文本 + 裸图片 URL"（不是 JSON）。
    验证点：非 SSE 行必须被忽略；JSON 解析失败后正则兜底必须能捞出裸 URL。
    预期结果：仍提取到 1 个 URL 并下载成功。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, FakeResp(lines=[
        b"id: 1", b": keep-alive", b"",                    # 非 SSE 行 + 心跳
        *_sse_events([_message_event(f"主图已生成：{IMG1} 请查收")]),
    ]))
    coze_env.route_get(IMG1, FakeResp(chunks=[b"RAW"]))

    out = coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir=str(tmp_path))

    assert out["image_urls"] == [IMG1]
    assert Path(out["image_paths"][0]).read_bytes() == b"RAW"


def test_未知事件类型被忽略(coze_env, tmp_path):
    """测试场景：流里出现 `event: Done` / `event: Ping` 等非 Message/Error 事件。
    验证点：未知事件类型必须被忽略，不得当成错误或结果。
    预期结果：后续 Message 事件仍能正常解析。
    """
    coze_env.route_post(RELAY, _upload_ok())
    coze_env.route_post(COZE_URL, sse_resp([
        ("Done", json.dumps({"status": "ok"})),
        ("Ping", json.dumps({"ts": 1})),
        _message_event(_image_content(IMG1)),
    ]))
    coze_env.route_get(IMG1, FakeResp(chunks=[b"I"]))

    out = coze_workflow.run_workflow("zhutu", b"\x89PNG", "p.png", save_dir=str(tmp_path))

    assert out["image_urls"] == [IMG1]


# ══════════════════════════════════════════════
# 三、cozedaihuo：精品带货视频工作流
# ══════════════════════════════════════════════

def test_带货视频工作流完整链路(daihuo_env, tmp_path):
    """测试场景：完整跑一次精品带货视频工作流。
    验证点：上传换 URL → 参数（img/key/maidian/name）→ SSE 解析 → 下载落盘；
    请求体必须带 is_async=False 与 save_log=True（AGENTS §8.2 未验证参数，先锁形态）。
    预期结果：video_urls/video_paths 各 1 项，本地 mp4 内容正确。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([
        _message_event(json.dumps({"url": VIDEO}, ensure_ascii=False)),
    ]))
    daihuo_env.route_get(VIDEO, FakeResp(chunks=[b"MP4-A", b"MP4-B"]))

    out = cozedaihuo.run_video_workflow(b"\x89PNG", "牛仔拼接PU皮革", "p.png",
                                        name="小雨", video_dir=str(tmp_path))

    assert out["video_urls"] == [VIDEO]
    path = Path(out["video_paths"][0])
    assert path.suffix == ".mp4" and path.read_bytes() == b"MP4-AMP4-B"

    body = daihuo_env.posts_to(COZE_URL)[0]["kwargs"]["json"]
    assert body["workflow_id"] == "wf-shipintu"
    assert body["is_async"] is False and body["save_log"] is True
    assert body["parameters"] == {
        "img": "https://cdn.fake/uploaded.png",
        "key": "mihe-fake",
        "maidian": "牛仔拼接PU皮革",
        "name": "小雨",
    }


def test_带货视频未配置中转时报可读错误(daihuo_env, monkeypatch):
    """测试场景：PT_IMAGE_RELAY_URL 为空。
    验证点：必须在任何请求前抛可读 RuntimeError（T0-4 的保护）。
    预期结果：RuntimeError 文本含配置键，零 HTTP 调用。
    """
    monkeypatch.setattr(cozedaihuo, "IMAGE_RELAY_URL", "")

    with pytest.raises(RuntimeError) as exc:
        cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir="/tmp/unused")
    assert "PT_IMAGE_RELAY_URL" in str(exc.value)
    assert daihuo_env.posts == []


def test_带货视频中转URL补http前缀(daihuo_env, tmp_path):
    """测试场景：中转返回无协议地址。
    验证点：必须补 http:// 后再作为 img 参数提交。
    预期结果：parameters["img"] == "http://cdn/x.png"。
    """
    daihuo_env.route_post(RELAY, FakeResp({"url": "cdn/x.png"}))
    daihuo_env.route_post(COZE_URL, sse_resp([_message_event(json.dumps({"url": VIDEO}))]))
    daihuo_env.route_get(VIDEO, FakeResp(chunks=[b"V"]))

    cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir=str(tmp_path))

    assert daihuo_env.posts_to(COZE_URL)[0]["kwargs"]["json"]["parameters"]["img"] \
        == "http://cdn/x.png"


def test_带货视频Error事件抛异常(daihuo_env):
    """测试场景：SSE 返回 `event: Error`。
    验证点：错误事件必须带上 error_message 抛出。
    预期结果：Exception 文本含"工作流错误"与原始信息。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([
        ("Error", json.dumps({"error_message": "任务队列已满"}, ensure_ascii=False)),
    ]))

    with pytest.raises(Exception) as exc:
        cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir="/tmp/unused")
    assert "工作流错误" in str(exc.value) and "任务队列已满" in str(exc.value)


def test_带货视频HTTP非200抛异常(daihuo_env):
    """测试场景：stream_run 返回 503。
    验证点：异常文本含状态码。
    预期结果：Exception 文本含 "HTTP 503"。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, FakeResp(None, status_code=503, text="unavailable"))

    with pytest.raises(Exception) as exc:
        cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir="/tmp/unused")
    assert "HTTP 503" in str(exc.value)


def test_带货视频脏流被跳过但仍取到URL(daihuo_env, tmp_path):
    """测试场景：流里混入 data:{}、非法 JSON、缺 data 的 event、未完成节点。
    验证点：四类无效事件都要跳过，不影响后续有效事件。
    预期结果：仍下载到 1 个视频。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([
        ("Message", "{}"),
        ("Message", "{坏 JSON"),
        ("Message", None),
        (None, None),
        _message_event(json.dumps({"url": "https://cdn.fake/ignored.mp4"}), finish=False),
        _message_event(json.dumps({"url": VIDEO})),
    ]))
    daihuo_env.route_get(VIDEO, FakeResp(chunks=[b"OK"]))

    out = cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir=str(tmp_path))

    assert out["video_urls"] == [VIDEO]


def test_带货视频无URL时抛异常(daihuo_env):
    """测试场景：节点内容里没有任何 URL。
    验证点：必须抛"未返回任何视频 URL"。
    预期结果：Exception 文本含该提示。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([_message_event("生成失败，请重试")]))

    with pytest.raises(Exception) as exc:
        cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir="/tmp/unused")
    assert "未返回任何视频 URL" in str(exc.value)


def test_带货视频URL提取走正则兜底(daihuo_env, tmp_path):
    """测试场景：节点 content 不是 JSON，而是含裸 URL 的文本。
    验证点：JSON 解析失败后必须走正则兜底，把裸 URL 捞出来。
    预期结果：仍能下载到视频，video_urls 为文本里的 URL。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([
        _message_event(f"视频已生成：{VIDEO} 请查收"),
    ]))
    daihuo_env.route_get(VIDEO, FakeResp(chunks=[b"REGEX"]))

    out = cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir=str(tmp_path))

    assert out["video_urls"] == [VIDEO]
    assert Path(out["video_paths"][0]).read_bytes() == b"REGEX"


def test_带货视频无扩展名地址落盘为mp4(daihuo_env, tmp_path):
    """测试场景：视频地址不带扩展名。
    验证点：扩展名必须规范化为 .mp4。
    预期结果：落盘文件名以 .mp4 结尾。
    """
    bare = "https://cdn.fake/noext"
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([_message_event(json.dumps({"url": bare}))]))
    daihuo_env.route_get(bare, FakeResp(chunks=[b"NOEXT"]))

    out = cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir=str(tmp_path))

    assert Path(out["video_paths"][0]).suffix == ".mp4"


def test_带货视频优先返回带视频扩展名的地址():
    """测试场景：同一节点里既有封面图 URL 也有视频 URL。
    验证点：`_extract_video_urls` 必须优先挑出视频扩展名的地址。
    预期结果：返回顺序为视频在前的一批 URL 中被筛成仅视频（此处 1 条）。
    """
    content = json.dumps({"cover": IMG1, "videos": [VIDEO]})
    assert cozedaihuo._extract_video_urls(content) == [VIDEO]


def test_带货视频内容为JSON空数组时走正则兜底并失败(daihuo_env):
    """测试场景：节点 content 是合法 JSON 但内部只有空数组（无任何 URL）。
    验证点：解析出的 urls 为空时必须继续走正则兜底，而不是提前返回空结果。
    预期结果：Exception 文本含"未返回任何视频 URL"。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, sse_resp([_message_event('{"videos": [], "cover": []}')]))

    with pytest.raises(Exception) as exc:
        cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir="/tmp/unused")
    assert "未返回任何视频 URL" in str(exc.value)


def test_带货视频忽略非SSE行(daihuo_env, tmp_path):
    """测试场景：流里混入 `id:` 与心跳注释行（既非 event 也非 data）。
    验证点：非 SSE 行必须被忽略，不影响后续有效事件。
    预期结果：仍能下载到 1 个视频。
    """
    daihuo_env.route_post(RELAY, _upload_ok())
    daihuo_env.route_post(COZE_URL, FakeResp(lines=[
        b"id: 7", b": heartbeat", b"",
        *_sse_events([_message_event(json.dumps({"url": VIDEO}))]),
    ]))
    daihuo_env.route_get(VIDEO, FakeResp(chunks=[b"HB"]))

    out = cozedaihuo.run_video_workflow(b"\x89PNG", "卖点", "p.png", video_dir=str(tmp_path))

    assert out["video_urls"] == [VIDEO]


# ══════════════════════════════════════════════
# 四、脚本入口（学习/自测路径）
# ══════════════════════════════════════════════

def _exec_module_as_main(module_path: str) -> dict:
    """以 `__main__` 身份执行模块源码（行号保持一致，覆盖统计仍记在真实文件上）。"""
    code = compile(Path(module_path).read_text(encoding="utf-8-sig"), module_path, "exec")
    namespace: dict = {"__name__": "__main__", "__file__": module_path}
    exec(code, namespace)
    return namespace


def test_工作流脚本缺少参数时打印用法并退出(monkeypatch, capsys):
    """测试场景：`python coze_workflow.py` 不带工作流名。
    验证点：入口必须打印可选工作流并 sys.exit(1)，而不是抛别的异常。
    预期结果：SystemExit(1)，stdout 含"用法"与全部工作流名。
    """
    monkeypatch.setattr(sys, "argv", ["coze_workflow.py"])

    with pytest.raises(SystemExit) as exc:
        _exec_module_as_main(coze_workflow.__file__)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "用法" in out
    assert "zhutu" in out and "shipintu" in out


@pytest.mark.parametrize("module", [coze_workflow, cozedaihuo])
def test_工作流脚本硬编码本地图片路径导致FileNotFoundError(monkeypatch, module):
    """测试场景：`python coze_workflow.py zhutu` / `python cozedaihuo.py`。
    验证点：锁定 AGENTS P2-5 债项——脚本模式读硬编码 Windows 路径，
    在非 Windows 环境必然 FileNotFoundError（不是逻辑缺陷，但不可跨平台使用）。
    预期结果：FileNotFoundError。
    """
    monkeypatch.setattr(sys, "argv", ["script.py", "zhutu"])

    with pytest.raises(FileNotFoundError):
        _exec_module_as_main(module.__file__)
