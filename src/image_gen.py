# 图像生成与编辑工具：封装上传、轮询和批量调用图像接口的能力。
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
    if not image_path or not os.path.exists(image_path):
        return None
    try:
        upload_url = f"{server_url.rstrip('/')}/upload/image"
        with open(image_path, "rb") as f:
            files = {"image": (Path(image_path).name, f, "image/png")}
            r = requests.post(
                upload_url, files=files,
                headers={"ngrok-skip-browser-warning": "true"}, timeout=60
            )
        if r.status_code == 200:
            result = r.json()
            url = result.get("url") or (result.get("data") or {}).get("url")
            if url and not url.startswith("http"):
                url = "http://" + url
            return url
        return None
    except Exception as e:
        logger.warning(f"[image_gen] 上传失败 {image_path}: {e}")
        return None


def _upload_refs(ref_paths: list[str], server_url: str) -> list[str]:
    if not server_url:
        return []
    urls = [None] * len(ref_paths)
    lock = threading.Lock()

    def worker(i, path):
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
    deadline = time.time() + timeout
    while time.time() < deadline:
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
    try:
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        filename = f"{IMG_DIR}/{int(time.time())}_{index}_{uuid.uuid4().hex[:8]}.png"
        with open(filename, "wb") as f:
            f.write(r.content)
        return filename
    except Exception:
        return None


# ── 云雾调用（单次，指定model）────────────────────────────────

def _call_yunwu(prompt: str, model: str,
                ref_urls: list[str] | None = None) -> str | None:
    try:
        headers = {"Authorization": f"Bearer {YUNWU_API_KEY}"}
        if ref_urls:
            # 下载参考图再以 multipart 上传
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
        payload["image"] = images[0] if len(images) == 1 else images
    try:
        resp = requests.post(
            f"{ARK_IMAGE_BASE_URL.rstrip('/')}/images/generations",
            headers={"Authorization": f"Bearer {ARK_API_KEY}",
                     "Content-Type": "application/json"},
            json=payload,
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
    logger.info(f"[image_gen] 提交生图 model={model} size={size}")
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
    try:
        url = None

        if backend == "banana":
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
