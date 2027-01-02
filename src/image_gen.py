"""
image_gen — 生图能力封装：多 provider 降级链、参考图内联与限流并发（2027-01-02）

设计约束：
1. 主路径是火山方舟（Ark）OpenAI 兼容 images/generations，失败后依次降级：
   云雾 gpt-image-2-all → 云雾 gpt-image-2 → grsai gpt-image-2（grsai 是
   "提交 + 轮询"两步）。任一环节拿到图即停止降级，整条链失败才返回 None，不抛异常；
2. 参考图有两条通道：配置了上传中转服务器就走公网 URL（multipart 换链）；
   否则把本地文件内联成 base64 data URL（2027-01-01 实测 Ark 接受）。因此只有
   Ark 能在没有图片公网中转的情况下带参考图，云雾/grsai 只能纯文生图；
3. 并发上限 IMAGE_CONCURRENCY（默认 config.IMAGE_CONCURRENCY = 3）：12 张详情图
   若每条 prompt 一条线程会直接触发 provider 限流/429，故统一用线程池压并发，
   并按 prompt 下标回填结果，保证**输出顺序恒等于输入顺序**；该变量会被测试
   monkeypatch，所以所有入口都必须在调用时读取，不能固化进函数默认参数；
4. 云雾是否可用由 YUNWU_CHAT_BASE_URL 是否指向 yunwu.ai 决定：YUNWU_API_KEY
   现被复用给 DeepSeek（AGENTS §9.2），盲试云雾只会每次白等 120s 超时；
5. 磁盘产物落在 ./images/，文件名带时间戳 + prompt 下标 + uuid 前 8 位，并发不撞名。
"""
import os
import time
import threading
import queue
import requests
from pathlib import Path
import uuid
import logging
from concurrent.futures import ThreadPoolExecutor

import config as _config

# 统一日志（B-3，2027-01-02）：不再用 print 当日志，便于 CI 与运行时统一采集
logger = logging.getLogger(__name__)

API_KEY = os.getenv("GRSAI_API_KEY", "")
BASE_URL = os.getenv("GRSAI_BASE_URL", "https://grsaiapi.com")
HEADERS  = {"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"}
IMG_DIR  = "images"

YUNWU_API_KEY = os.getenv("YUNWU_API_KEY", "")
# YUNWU_API_KEY 现被复用于 DeepSeek（见 AGENTS §9.2 决策），此时云雾生图必然失败。
# 仅当对话 base url 指向云雾时才把云雾当作生图降级 provider，避免每次白等 120s 超时。
YUNWU_CHAT_BASE_URL = os.getenv("YUNWU_CHAT_BASE_URL", "")
YUNWU_IMAGE_ENABLED = "yunwu.ai" in YUNWU_CHAT_BASE_URL

# ── 火山方舟（Ark）OpenAI 兼容生图，优先作为主 provider ──
ARK_API_KEY      = os.getenv("ARK_API_KEY", "")
ARK_IMAGE_BASE_URL = os.getenv("ARK_IMAGE_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
ARK_IMAGE_MODEL  = os.getenv("ARK_IMAGE_MODEL", "doubao-seedream-5-5-261028")
ARK_IMAGE_SIZE   = os.getenv("ARK_IMAGE_SIZE", "2K")

os.makedirs(IMG_DIR, exist_ok=True)

# C-1（T3-1，2027-01-02）：生图并发上限。默认取 config.IMAGE_CONCURRENCY（3）；
# 作为模块级变量暴露是刻意的 —— 测试可 monkeypatch 成 1/2 来稳定验证并发上限，
# 因此所有并发入口都必须在**调用时**读取它，不能在函数默认参数里固化。
IMAGE_CONCURRENCY = _config.IMAGE_CONCURRENCY

GPTIMAGE2_MODELS = ["gpt-image-2", "gpt-image-2-vip"]
BANANA_MODELS = [
    "nano-banana-fast", "nano-banana", "nano-banana-pro",
    "nano-banana-pro-vt", "nano-banana-2", "nano-banana-2-cl",
]


# ── 图片上传中转 ──────────────────────────────────────────────

def _upload_image(image_path: str, server_url: str) -> str | None:
    """上传单张本地图片到中转服务器换公网 URL；任一步失败都返回 None（不抛异常）。"""
    if not image_path or not os.path.exists(image_path):
        return None
    try:
        upload_url = f"{server_url.rstrip('/')}/upload/image"
        with open(image_path, "rb") as f:
            files = {"image": (Path(image_path).name, f, "image/png")}
            # timeout=60 给大图上传留余量；ngrok 隧道需要跳过浏览器警告拦截页
            r = requests.post(
                upload_url, files=files,
                headers={"ngrok-skip-browser-warning": "true"}, timeout=60
            )
        if r.status_code == 200:
            result = r.json()
            # 响应结构有两种：顶层 url 或 data.url；个别中转只回主机名，需补协议头
            url = result.get("url") or (result.get("data") or {}).get("url")
            if url and not url.startswith("http"):
                url = "http://" + url
            return url
        return None
    except Exception as e:
        logger.warning(f"[image_gen] 上传失败 {image_path}: {e}")
        return None


def _upload_refs(ref_paths: list[str], server_url: str) -> list[str]:
    """并发上传多张参考图，按原顺序返回成功的 URL（失败项直接丢弃）。"""
    if not server_url:
        return []
    urls = [None] * len(ref_paths)
    lock = threading.Lock()

    def worker(i, path):
        """线程池任务体：上传第 i 张参考图，按下标回填避免并发乱序。"""
        url = _upload_image(path, server_url)
        with lock:
            urls[i] = url

    targets = [(i, p) for i, p in enumerate(ref_paths) if p and os.path.exists(p)]
    if not targets:
        return []
    # C-1：参考图上传同样走线程池限流，避免一次上传 5~6 张时触发服务端限流
    with ThreadPoolExecutor(max_workers=max(1, IMAGE_CONCURRENCY)) as pool:
        list(pool.map(lambda args: worker(*args), targets))
    return [u for u in urls if u]


# ── 轮询 & 下载 ──────────────────────────────────────────────

def _poll(task_id: str, timeout: int = 300) -> str | None:
    """轮询 grsai 任务直到出图，返回第一张图 URL；失败或超时返回 None。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        # 固定 3s 间隔：grsai 出图通常 20~60s，轮询过密会被限流
        time.sleep(3)
        r = requests.post(
            f"{BASE_URL}/v1/draw/result", headers=HEADERS,
            json={"id": task_id}, timeout=15
        )
        res    = (r.json().get("data") or {})
        status = res.get("status")
        if status == "succeeded":
            results = res.get("results", [])
            return results[0]["url"] if results else None
        elif status == "failed":
            logger.warning(f"[image_gen] 生图失败: {res.get('failure_reason')} {res.get('error')}")
            return None
    return None


def _download(url: str, index: int) -> str | None:
    """把远程图片下载到 ./images/ 并返回本地路径；下载失败返回 None（上层退回用 URL）。"""
    try:
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        # 时间戳 + prompt 下标 + uuid 前 8 位：并发下载也基本不会撞名
        filename = f"{IMG_DIR}/{int(time.time())}_{index}_{uuid.uuid4().hex[:8]}.png"
        with open(filename, "wb") as f:
            f.write(r.content)
        return filename
    except Exception:
        return None


# ── 云雾调用（单次，指定model）────────────────────────────────

def _call_yunwu(prompt: str, model: str,
                ref_urls: list[str] | None = None) -> str | None:
    """单次调用云雾生图/改图接口，返回图片 URL 或 b64_json；失败返回 None。"""
    try:
        headers = {"Authorization": f"Bearer {YUNWU_API_KEY}"}
        if ref_urls:
            # 有参考图：先把公网图片下载成 bytes，再以 multipart 提交给 images/edits
            files = []
            for i, u in enumerate(ref_urls):
                try:
                    content = requests.get(u, timeout=30).content
                    files.append(("image[]", (f"ref_{i}.jpg", content, "image/jpeg")))
                except Exception as e:
                    logger.warning(f"[image_gen] 云雾下载参考图失败 {u}: {e}")
            resp = requests.post(
                "https://yunwu.ai/v1/images/edits",
                headers=headers,
                data={"model": model, "prompt": prompt},
                files=files,
                timeout=120,
            )
        else:
            # 纯文生图：JSON 提交，尺寸固定 1024x1024（云雾不接受任意宽高比）
            resp = requests.post(
                "https://yunwu.ai/v1/images/generations",
                headers={**headers, "Content-Type": "application/json"},
                json={"model": model, "prompt": prompt, "size": "1024x1024"},
                timeout=120,
            )
        data = resp.json()
        if "data" in data:
            return data["data"][0].get("url") or data["data"][0].get("b64_json")
        logger.warning(f"[image_gen] 云雾({model})返回异常: {data}")
        return None
    except Exception as e:
        logger.warning(f"[image_gen] 云雾({model})调用失败: {e}")
        return None


# ── 火山方舟（Ark）调用：OpenAI 兼容 images/generations ────────

# 扩展名 → MIME，内联成 data URL 时必须带对类型，否则 provider 会拒图
_MIME_MAP = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp"}


def _image_to_data_url(path: str) -> str | None:
    """
    把本地图片内联成 data URL，供 Ark 直接使用，无需图片公网中转。

    实测（2027-01-01）：Ark 接受 `image` 字段为 data URL，返回 200 并正常出图。
    （llm.py 里有 bytes 版本的同类实现，T2-1 抽 services 层时应合并去重。）
    """
    import base64

    try:
        data = Path(path).read_bytes()
    except OSError as e:
        logger.warning(f"[image_gen] 读取参考图失败 {path}: {e}")
        return None
    mime = _MIME_MAP.get(Path(path).suffix.lower(), "image/png")
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def _call_ark(prompt: str, ref_urls: list[str] | None = None,
              ref_paths: list[str] | None = None) -> str | None:
    """
    调用火山方舟生图，返回图片 URL（失败返回 None，交由上层继续降级）。

    参考图优先用本地路径内联（不依赖公网中转）；没有本地路径时才退回公网 URL。
    请求体按官方示例：model / prompt / size / response_format=url。
    """
    if not ARK_API_KEY:
        return None
    payload = {
        "model":           ARK_IMAGE_MODEL,
        "prompt":          prompt,
        "size":            ARK_IMAGE_SIZE,
        "response_format": "url",
        "watermark":       False,
        "stream":          False,
    }
    images = [d for d in (_image_to_data_url(p) for p in (ref_paths or [])) if d]
    if not images:
        images = list(ref_urls or [])
    if images:
        # 单图传字符串、多图传数组，这是 Ark 对 image 字段的接口约定
        payload["image"] = images[0] if len(images) == 1 else images
    try:
        resp = requests.post(
            f"{ARK_IMAGE_BASE_URL.rstrip('/')}/images/generations",
            headers={"Authorization": f"Bearer {ARK_API_KEY}",
                     "Content-Type": "application/json"},
            json=payload,
            # 连接 10s / 读取 180s：生图属于长耗时请求，读超时必须放宽
            timeout=(10, 180),
        )
        if resp.status_code != 200:
            logger.warning(f"[image_gen] Ark HTTP {resp.status_code}: {resp.text[:200]}")
            return None
        data = resp.json().get("data") or []
        if not data:
            logger.warning(f"[image_gen] Ark 返回无 data: {str(resp.json())[:200]}")
            return None
        return data[0].get("url") or data[0].get("b64_json")
    except Exception as e:
        logger.warning(f"[image_gen] Ark 调用失败: {e}")
        return None


# ── 提交 gptimage2（grsai）────────────────────────────────────

def _submit_gptimage2(prompt: str, model: str, size: str,
                      ref_urls: list[str] | None = None) -> str:
    """向 grsai 提交文生图任务并返回 task_id；提交被拒时抛 ValueError。"""
    logger.info(f"[image_gen] 提交生图 model={model} size={size}")
    # webHook 传 "-1" = 关闭回调（改用 _poll 主动轮询）；shutProgress = 关闭流式进度
    payload = {
        "model": model,
        "prompt": prompt,
        "aspectRatio": size,
        "shutProgress": True,
        "webHook": "-1",
    }
    if ref_urls:
        payload["urls"] = ref_urls
    r   = requests.post(f"{BASE_URL}/v1/draw/completions", headers=HEADERS, json=payload, timeout=30)
    raw = r.json()
    if raw.get("code") != 0:
        raise ValueError(f"提交失败: {raw.get('msg')}")
    task_id = (raw.get("data") or {}).get("id")
    if not task_id:
        raise ValueError(f"未获取到 task_id: {raw}")
    return task_id


def _submit_banana(prompt: str, model: str, size: str,
                   ref_urls: list[str] | None = None,
                   image_size: str = "4K") -> str:
    """向 grsai 的 nano-banana 通道提交任务并返回 task_id；提交被拒时抛 ValueError。

    image_size 是 banana 独有的输出档位（2K/4K），与 size（宽高比）是两个维度。
    """
    payload = {
        "model": model,
        "prompt": prompt,
        "aspectRatio": size,
        "imageSize": image_size,
        "shutProgress": True,
        "webHook": "-1",
    }
    if ref_urls:
        payload["urls"] = ref_urls
    r   = requests.post(f"{BASE_URL}/v1/draw/nano-banana", headers=HEADERS, json=payload, timeout=30)
    raw = r.json()
    if raw.get("code") != 0:
        raise ValueError(f"提交失败: {raw.get('msg')}")
    task_id = (raw.get("data") or {}).get("id")
    if not task_id:
        raise ValueError(f"未获取到 task_id: {raw}")
    return task_id


# ── worker ───────────────────────────────────────────────────

def _worker(index: int, prompt: str, model: str, size: str,
            q: queue.Queue, ref_urls: list[str] | None = None,
            backend: str = "gptimage2",
            ref_paths: list[str] | None = None):
    """单张图的工作线程：跑完当前 backend 的降级链，把 {"index", "url"} 塞进队列。"""
    try:
        url = None

        if backend == "banana":
            # 同为 2K 档位试两次：首次拿不到图时原地重试一次（历史写法，行为保持不变）
            for image_size in ["2K", "2K"]:
                try:
                    task_id = _submit_banana(prompt, model, size, ref_urls, image_size)
                    url     = _poll(task_id)
                    if url:
                        logger.info(f"[image_gen] banana {image_size} 成功 index={index}")
                        break
                    logger.warning(f"[image_gen] banana {image_size} 返回空，尝试降级")
                except Exception as e:
                    logger.warning(f"[image_gen] banana {image_size} 失败 index={index}: {e}")

        else:
            # 降级链：Ark（火山方舟）→ 云雾 gpt-image-2-all → 云雾 gpt-image-2 → grsai
            if ARK_API_KEY:
                logger.info(f"[image_gen] 尝试 Ark {ARK_IMAGE_MODEL} index={index}")
                url = _call_ark(prompt, ref_urls, ref_paths)

            if not url and YUNWU_IMAGE_ENABLED:
                logger.info(f"[image_gen] 尝试云雾 gpt-image-2-all index={index}")
                url = _call_yunwu(prompt, "gpt-image-2-all", ref_urls)

            if not url and YUNWU_IMAGE_ENABLED:
                logger.warning(f"[image_gen] 云雾 gpt-image-2-all 失败，降级云雾 gpt-image-2 index={index}")
                url = _call_yunwu(prompt, "gpt-image-2", ref_urls)

            if not url and API_KEY:
                logger.info(f"[image_gen] 降级 grsai index={index}")
                task_id = _submit_gptimage2(prompt, "gpt-image-2", size, ref_urls)
                url     = _poll(task_id)

        if url:
            local_path = _download(url, index)
            q.put({"index": index, "url": local_path or url})
        else:
            q.put({"index": index, "url": None})

    except Exception as e:
        logger.warning(f"[image_gen] worker error index={index}: {e}")
        q.put({"index": index, "url": None, "error": str(e)})


# ── 对外接口 ─────────────────────────────────────────────────

def generate_images(
    prompts: list[str],
    backend: str = "gptimage2",
    model: str = "gpt-image-2",
    size: str = "1:1",
) -> list[str | None]:
    """
    批量生图（不带参考图），返回与 prompts 等长的结果列表。

    Args:
        prompts: 生图提示词列表，下标即输出位置。
        backend: "gptimage2" 走 Ark→云雾→grsai 降级链；"banana" 走 nano-banana 链路。
        model: 生图模型名。
        size: 宽高比档位，如 "1:1"（透传给接口的 aspectRatio）。

    Returns:
        list[str | None]: 每项为本地文件路径（下载成功）或图片 URL（下载失败兜底），
        该张彻底失败时对应位置为 None。

    Raises:
        不主动抛异常：线程内异常已在 _worker 内捕获并折算成 None。
    """
    total   = len(prompts)
    results = [None] * total
    q       = queue.Queue()

    # C-1（T3-1）：原实现"每个 prompt 一条线程"，12 张详情图会同时打 12 条请求，
    # 极易触发 provider 限流/429。改用线程池把同时进行的请求压到 IMAGE_CONCURRENCY，
    # 结果仍按 prompt 下标回填（results[item["index"]]），**输出顺序与输入顺序一致**。
    with ThreadPoolExecutor(max_workers=max(1, IMAGE_CONCURRENCY)) as pool:
        for i, p in enumerate(prompts):
            pool.submit(_worker, i, p, model, size, q, None, backend)
        for _ in range(total):
            item = q.get()
            results[item["index"]] = item.get("url")
    return results


def generate_shot_images(
    prompts: list[str],
    ref_chars: list[str],
    ref_scene: str | None,
    upload_server: str = "",
    backend: str = "gptimage2",
    model: str = "gpt-image-2",
    size: str = "1:1",
) -> list[str | None]:
    """
    带参考图的批量生图（主图/详情图共用），返回与 prompts 等长的结果列表。

    Args:
        prompts: 生图提示词列表。
        ref_chars: 商品/角色参考图的本地路径列表（不存在的路径会被过滤掉）。
        ref_scene: 场景参考图本地路径，可为 None。
        upload_server: 参考图上传中转地址；为空则改走 base64 内联（只有 Ark 有效）。
        backend: "gptimage2" 或 "banana"。
        model: 生图模型名。
        size: 宽高比档位，如 "1:1"。

    Returns:
        list[str | None]: 与 prompts 等长，失败项为 None。

    Raises:
        不主动抛异常：既无参考图、也无可用参考图通道时自动退回 generate_images。
    """
    ref_paths = [p for p in ref_chars if p and os.path.exists(p)]
    if ref_scene and os.path.exists(ref_scene):
        ref_paths.append(ref_scene)

    if not ref_paths:
        logger.info("[image_gen] 无参考图，使用普通生图")
        return generate_images(prompts, backend, model, size)

    if upload_server:
        logger.info(f"[image_gen] 上传 {len(ref_paths)} 张参考图...")
        ref_urls = _upload_refs(ref_paths, upload_server)
        if ref_urls:
            logger.info(f"[image_gen] 上传成功 {len(ref_urls)} 张")
        else:
            logger.warning("[image_gen] 参考图上传全部失败，Ark 改为内联，其余 provider 无参考图")
    else:
        # Ark 支持 base64 内联参考图，因此没有图片公网中转也能带参考图生图
        ref_urls = []
        logger.info("[image_gen] 未配置上传服务器：参考图将以 base64 内联（Ark 支持）")

    if not ref_urls and not ARK_API_KEY:
        logger.info("[image_gen] 既无参考图 URL 通道也无 Ark，退回普通生图")
        return generate_images(prompts, backend, model, size)

    total   = len(prompts)
    results = [None] * total
    q       = queue.Queue()

    # C-1：与 generate_images 同款限流（主图/详情图共用同一个上限）
    with ThreadPoolExecutor(max_workers=max(1, IMAGE_CONCURRENCY)) as pool:
        for i, p in enumerate(prompts):
            pool.submit(_worker, i, p, model, size, q, ref_urls, backend, ref_paths)
        for _ in range(total):
            item = q.get()
            results[item["index"]] = item.get("url")
    return results
