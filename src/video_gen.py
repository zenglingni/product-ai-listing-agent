"""
video_gen — 视频生成封装：智谱 CogVideoX / 云雾两家 provider 的提交、轮询与下载

设计约束：
1. provider 选择只有一条判据：配置了 ZHIPU_API_KEY 就整条链路走智谱 BigModel
   （CogVideoX），否则走云雾；两家请求体、状态字段、响应结构都不同，差异全部
   在本模块内部消化，对外仍是 create_video → poll_until_done → download_video；
2. 状态字段兼容（易踩坑）：云雾把状态放在 status，智谱放在 task_status，且成功
   值分别是 completed / SUCCESS。故读取时取 `status or task_status`，判断成功
   一律用 SUCCESS_STATUSES，禁止在调用方硬编码单个状态字符串；
3. 轮询节奏来自 config（VIDEO_POLL_INTERVAL / VIDEO_POLL_TIMEOUT，默认 5s × 120
   次 ≈ 10 分钟）。保留模块级同名变量是刻意设计：测试用 monkeypatch 把它们改成
   0 关掉真实 sleep，因此 poll_until_done 必须在调用时读全局；
4. 图生视频的参考图以 base64 data URL 内联（2027-01-01 实测两家都接受），
   不依赖图片公网中转，省掉一台上传服务器；
5. 输出参数固定 9:16 / 720P（竖屏短视频场景），要改请走 config 或 env，
   不要在调用点零散覆盖。
"""
import base64
import os
import time
import requests
from pathlib import Path
from datetime import datetime
import logging

import config as _config

# 统一日志（B-3，2027-01-02）：不再用 print 当日志，便于 CI 与运行时统一采集
logger = logging.getLogger(__name__)

API_KEY = os.getenv("YUNWU_API_KEY", "")
API_BASE = os.getenv("YUNWU_BASE_URL", "https://yunwu.ai")
MODEL = os.getenv("YUNWU_VIDEO_MODEL", "grok-video-3-10s")

# ── 智谱 BigModel（CogVideoX）：配置了 key 时优先使用 ──
# 实测（2027-01-01）：cogvideox-flash 文生视频与图生视频均可用，
# 且 image_url 接受 data:image/...;base64 内联图，无需图片公网中转。
ZHIPU_API_KEY    = os.getenv("ZHIPU_API_KEY", "")
ZHIPU_BASE_URL   = os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
ZHIPU_VIDEO_MODEL = os.getenv("ZHIPU_VIDEO_MODEL", "cogvideox-flash")

ASPECT_RATIO = "9:16"
SIZE         = "720P"
# C-2（T3-2，2027-01-02）：轮询参数改为从 config 读取默认值，不再硬编码。
# 保留模块级同名变量是刻意设计：tests/component/conftest.py 用
# `monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)` 关闭真实 sleep，
# 而 poll_until_done 在调用时读全局，因此打桩仍然生效。
POLL_INTERVAL = _config.VIDEO_POLL_INTERVAL
POLL_TIMEOUT  = _config.VIDEO_POLL_TIMEOUT   # 次，默认 120 × 5s ≈ 10 分钟
SAVE_DIR      = "./output/videos"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type":  "application/json",
    "Accept":        "application/json",
}

FINAL_STATUSES = {
    "completed", "failed", "error",
    "video_generation_failed", "video_upsampling_failed",
    "SUCCESS", "FAIL",          # 智谱
}

# 各 provider 的"成功"状态（云雾 completed / 智谱 SUCCESS）。
# 调用方判断是否可下载时必须用它，不要硬编码单个字符串。
SUCCESS_STATUSES = ("completed", "SUCCESS")


def _to_base64(image_bytes: bytes, filename: str) -> str:
    """把参考图 bytes 转成 data URL（base64 内联），按扩展名推断 MIME。"""
    ext  = filename.rsplit(".", 1)[-1].lower()
    mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(ext, "image/png")
    return f"data:{mime};base64," + base64.b64encode(image_bytes).decode()


def create_video(prompt: str, image_bytes: bytes, filename: str = "image.png") -> str:
    """
    提交视频生成任务，返回 task_id。配置了智谱 key 时走智谱，否则走云雾。

    Args:
        prompt: 视频描述词（通常来自 prompt_video 生成的两段脚本之一）。
        image_bytes: 首帧参考图 bytes（图生视频）。
        filename: 参考图文件名，仅用于推断 MIME 类型。

    Returns:
        str: provider 返回的任务 id，交给 poll_until_done 轮询。

    Raises:
        requests.HTTPError: 提交接口返回非 2xx（raise_for_status）。
        Exception: 响应体里没有 id，说明任务被 provider 拒绝。

    Note:
        两家请求体差异在此抵消：智谱用 image_url（单个 data URL 字符串），
        云雾用 images（data URL 列表）。
    """
    if ZHIPU_API_KEY:
        payload = {
            "model":     ZHIPU_VIDEO_MODEL,
            "prompt":    prompt,
            "image_url": _to_base64(image_bytes, filename),
        }
        resp = requests.post(f"{ZHIPU_BASE_URL}/videos/generations",
                             headers={"Authorization": f"Bearer {ZHIPU_API_KEY}",
                                      "Content-Type": "application/json"},
                             json=payload,
                             # 连接 10s / 读取 120s：提交时要先把内联图传给智谱
                             timeout=(10, 120))
        resp.raise_for_status()
        data = resp.json()
        task_id = data.get("id")
        if not task_id:
            raise Exception(f"提交失败：{data}")
        logger.info(f"[video_gen] 智谱任务已提交 id={task_id} status={data.get('task_status')}")
        return task_id

    payload = {
        "model":        MODEL,
        "prompt":       prompt,
        "aspect_ratio": ASPECT_RATIO,
        "size":         SIZE,
        "images":       [_to_base64(image_bytes, filename)],
    }
    resp = requests.post(f"{API_BASE}/v1/video/create", headers=HEADERS, json=payload, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    task_id = data.get("id")
    if not task_id:
        raise Exception(f"提交失败：{data}")
    return task_id


def query_task(task_id: str) -> dict:
    """
    查询任务状态，返回原始 dict（不做状态归一化，保留 provider 原始字段）。

    Args:
        task_id: create_video 返回的任务 id。

    Returns:
        dict: 原始响应；状态可能落在 status（云雾）或 task_status（智谱）。

    Raises:
        requests.HTTPError: 查询接口返回非 2xx。
    """
    if ZHIPU_API_KEY:
        resp = requests.get(f"{ZHIPU_BASE_URL}/async-result/{task_id}",
                            headers={"Authorization": f"Bearer {ZHIPU_API_KEY}"}, timeout=30)
        resp.raise_for_status()
        return resp.json()

    resp = requests.get(f"{API_BASE}/v1/video/query",
                        params={"id": task_id}, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def poll_until_done(task_id: str, callback=None) -> str:
    """
    轮询直到完成，返回 video_url。

    Args:
        task_id: 任务 id。
        callback: 可选进度回调 callback(status: str, progress: int)，
            供调用方（UI 进度条）更新状态；progress 由 progress_map 折算成 5~100。

    Returns:
        str: 可直接下载的视频地址。

    Raises:
        Exception: 状态进入失败集合、完成但无视频地址、或轮询次数耗尽（超时）。
    """
    progress_map = {
        "pending": 10, "image_downloading": 20, "video_generating": 50,
        "video_generation_completed": 70, "video_upsampling": 85,
        "video_upsampling_completed": 95, "completed": 100,
        # 智谱
        "PROCESSING": 50, "SUCCESS": 100,
    }
    # POLL_TIMEOUT 是"次数"不是秒：每轮先 sleep(POLL_INTERVAL) 再查一次
    for _ in range(POLL_TIMEOUT):
        time.sleep(POLL_INTERVAL)
        data   = query_task(task_id)
        # 字段名兼容：云雾用 status，智谱用 task_status，取到哪个算哪个
        status = data.get("status") or data.get("task_status", "unknown")
        # 未知状态给 5%：宁可不动，也不让进度条回退
        prog   = progress_map.get(status, 5)
        if callback:
            callback(status, prog)
        if status in SUCCESS_STATUSES:
            url = extract_video_url(data)
            if not url:
                raise Exception(f"完成但无视频地址：{str(data)[:300]}")
            return url
        if status in FINAL_STATUSES:
            raise Exception(f"生成失败，状态: {status} — {str(data.get('error') or '')[:200]}")
    raise Exception("轮询超时（10分钟）")


def extract_video_url(data: dict) -> str | None:
    """
    取视频地址，兼容云雾（video_url）与智谱（video_result[].url）两种响应结构。

    Args:
        data: query_task 返回的原始 dict。

    Returns:
        str | None: 视频地址；两种结构都取不到时返回 None。
    """
    if data.get("video_url"):
        return data["video_url"]
    results = data.get("video_result") or []
    if results and isinstance(results[0], dict):
        return results[0].get("url")
    return None


def download_video(url: str, save_dir: str = SAVE_DIR) -> str:
    """
    下载视频到本地，返回绝对路径。

    Args:
        url: 视频地址（poll_until_done 的返回值）。
        save_dir: 保存目录，不存在会自动创建。

    Returns:
        str: 本地绝对路径，文件名形如 video_<年月日_时分秒>.mp4。

    Raises:
        requests.HTTPError: 下载地址返回非 2xx。
    """
    Path(save_dir).mkdir(parents=True, exist_ok=True)
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(save_dir) / f"video_{ts}.mp4"
    resp = requests.get(url, timeout=120, stream=True)
    resp.raise_for_status()
    with open(path, "wb") as f:
        # 8192 字节分块流式落盘：视频动辄几十 MB，不能整体读进内存
        for chunk in resp.iter_content(8192):
            f.write(chunk)
    return str(path.resolve())


def generate_video(
    prompt: str,
    image_bytes: bytes,
    filename: str = "image.png",
    save_dir: str = SAVE_DIR,
    callback=None,
) -> dict:
    """
    完整流程：提交 → 轮询 → 下载。

    Args:
        prompt: 视频描述词。
        image_bytes: 首帧参考图 bytes。
        filename: 参考图文件名（仅用于推断 MIME）。
        save_dir: 视频保存目录。
        callback: 进度回调，原样透传给 poll_until_done。

    Returns:
        dict: {"task_id": str, "video_url": str, "local_path": str}。

    Raises:
        Exception: 提交被拒或轮询失败（详见 create_video / poll_until_done）。
    """
    task_id   = create_video(prompt, image_bytes, filename)
    video_url = poll_until_done(task_id, callback)
    local     = download_video(video_url, save_dir)
    return {"task_id": task_id, "video_url": video_url, "local_path": local}
# 视频生成 API 封装：提交任务、查询状态并下载最终视频文件。
