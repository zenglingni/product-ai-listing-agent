"""
llm — 大模型调用封装：DeepSeek 文案生成与识图（重试、超时与 base64 内联）

设计约束：
1. 端点与模型全部由环境变量注入（YUNWU_CHAT_BASE_URL / YUNWU_TEXT_MODEL），
   本模块只拼 OpenAI 兼容的 chat/completions 请求体，换 provider 无需改代码；
2. 重试策略（2027-01-02）：只有 SSL / 连接 / 超时三类网络异常做指数退避重试，
   共 MAX_RETRIES + 1 次、间隔 RETRY_DELAY × 2^attempt（2/4/8/16s）；
   HTTP 4xx/5xx 由 raise_for_status 直接抛出，**不重试** —— 鉴权或参数错了
   重试只会把失败打满；识图调用（call_llm_vision）完全不重试；
3. 识图图片两条通道：配置了 PT_IMAGE_RELAY_URL 就先压缩再上传换公网 URL；
   未配置则压缩后内联成 base64 data URL（2027-01-01 实测 DeepSeek 能读图），
   这样单机部署不需要额外的图片中转服务；
4. 超时统一用 (连接, 读取) 元组：文本与识图都是 (40, 300)，读取给足 300s 是因为
   长文案生成常超过 1 分钟；图片上传中转单独给 60s；
5. JSON 解析失败统一抛 ValueError 并附上原始输出，便于前端直接展示原文排错。
"""
import time
import os
import json
import requests
from pathlib import Path
import logging

# 统一日志（B-3，2027-01-02）：不再用 print 当日志，便于 CI 与运行时统一采集
logger = logging.getLogger(__name__)

# ── 配置常量 ──
API_KEY = os.getenv("YUNWU_API_KEY", "")
BASE_URL = os.getenv("YUNWU_CHAT_BASE_URL", "https://yunwu.ai/v1/chat/completions")
MODEL_ID = os.getenv("YUNWU_TEXT_MODEL", "gpt-5.1")
IMAGE_RELAY_URL = os.getenv("PT_IMAGE_RELAY_URL", "")
TIMEOUT          = (40, 300)  # (连接, 读取)：读取给足 300s，长文案生成常超过 1 分钟
VISION_TIMEOUT   = (40, 300)  # 识图专用，与普通调用相同
IMG_UPLOAD_TIMEOUT = 60              # 上传中转服务器超时
# 网络类异常最多重试 4 次，退避 2/4/8/16s；HTTP 状态码错误不重试（见 _call）
MAX_RETRIES      = 4
RETRY_DELAY      = 2


# ══════════════════════════════════════════════
# 内部工具：上传图片到中转服务器，返回 URL
# ══════════════════════════════════════════════

def _compress_image(image_bytes: bytes, max_mb: float = 2.0) -> bytes:
    """
    压缩图片到指定大小以内，返回压缩后的 bytes（已达标或压缩失败则返回原图）。

    Args:
        image_bytes: 原始图片 bytes。
        max_mb: 目标体积上限，默认 2.0 MB —— 识图接口对单图体积的实际容忍度。

    Returns:
        bytes: 压缩后的 JPEG 数据；原图已达标或压缩过程异常时返回原始 bytes。
    """
    max_bytes = int(max_mb * 1024 * 1024)
    if len(image_bytes) <= max_bytes:
        return image_bytes
    try:
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        # 先降质量（85→45）再缩尺寸：尺寸变化对识图影响更大，能不动就不动
        for quality in [85, 75, 65, 55, 45]:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            if buf.tell() <= max_bytes:
                logger.info(f"[llm] 图片压缩: {len(image_bytes)//1024}KB → {buf.tell()//1024}KB (quality={quality})")
                return buf.getvalue()
        # 还是太大：缩小尺寸
        w, h = img.size
        while True:
            # 每轮缩到 80%；w < 400 视为到底线，避免为了体积把图缩成马赛克
            w, h = int(w * 0.8), int(h * 0.8)
            img = img.resize((w, h), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=75)
            if buf.tell() <= max_bytes or w < 400:
                logger.info(f"[llm] 图片缩尺寸压缩: {w}x{h}")
                return buf.getvalue()
    except Exception as e:
        logger.warning(f"[llm] 压缩失败，使用原图: {e}")
    return image_bytes


# ── 图片 MIME 映射（中转上传与内联 data URL 共用）──
MIME_MAP = {".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def _mime_of(filename: str) -> str:
    """按扩展名查 MIME；未知类型兜底 image/png（模型对 MIME 错误比较敏感）。"""
    return MIME_MAP.get(Path(filename).suffix.lower(), "image/png")


def _to_data_url(image_bytes: bytes, filename: str = "image.png") -> str:
    """
    把图片内联成 data URL（base64），不经过任何第三方中转服务。

    用途：未配置 PT_IMAGE_RELAY_URL 时，识图仍需把图片交给模型。
    实测（2027-01-01）：DeepSeek 的 chat/completions 接受 data URL，
    红图返回"红色"，说明模型确实读到了图像内容。
    """
    import base64

    return f"data:{_mime_of(filename)};base64," + base64.b64encode(image_bytes).decode()


def _upload_to_relay(image_bytes: bytes, filename: str = "image.png") -> str:
    """
    上传图片 bytes 到中转服务器，返回可公开访问的 URL。
    未配置中转地址或上传失败时抛出可读异常。
    """
    if not IMAGE_RELAY_URL:
        raise RuntimeError(
            "未配置 PT_IMAGE_RELAY_URL：识图需要先把图片上传到公网中转。"
            "请在项目根目录 .env 中补齐后重试（参考 .env.example）。"
        )
    image_bytes = _compress_image(image_bytes)  # 上传前压缩
    logger.info(f"[llm] 上传图片到中转 {filename} ({len(image_bytes)//1024}KB)...")

    resp = requests.post(
        IMAGE_RELAY_URL,
        files={"image": (filename, image_bytes, _mime_of(filename))},
        headers={"ngrok-skip-browser-warning": "true"},
        timeout=IMG_UPLOAD_TIMEOUT,
    )
    if resp.status_code != 200:
        raise Exception(f"图片上传失败: HTTP {resp.status_code} — {resp.text[:200]}")

    data = resp.json()
    url = data.get("url") or data.get("data", {}).get("url")
    if not url:
        raise Exception(f"中转服务器未返回 URL，原始响应: {data}")
    if not url.startswith("http"):
        url = "http://" + url
    return url


# ══════════════════════════════════════════════
# 内部工具：构建 user content（纯文本 or 图文混合）
# ══════════════════════════════════════════════

def _build_user_content(user_prompt: str, image_urls: list[str] | None):
    """
    image_urls=None  → 返回纯字符串（现有行为，不变）
    image_urls=[...] → 返回 list，text + 每张图的 image_url block
    """
    if not image_urls:
        return user_prompt

    content = [{"type": "text", "text": user_prompt}]
    for url in image_urls:
        content.append({"type": "image_url", "image_url": {"url": url}})
    return content


# ══════════════════════════════════════════════
# 核心：_call（所有调用的底层，带重试）
# ══════════════════════════════════════════════

def _call(user_content, system_prompt: str, model: str, timeout=None) -> str:
    """
    所有文本调用的底层实现：拼 OpenAI 兼容请求体 + 网络类异常重试。

    Args:
        user_content: 纯字符串，或 content block 列表（图文混合）。
        system_prompt: 系统角色提示词。
        model: 模型名。
        timeout: 覆盖默认 TIMEOUT 的 (连接, 读取) 元组，None 表示用默认值。

    Returns:
        str: 模型返回的第一条 message.content 文本。

    Raises:
        requests.exceptions.SSLError / ConnectionError / Timeout:
            退避重试 MAX_RETRIES 次后仍失败则抛出最后一次；
        requests.HTTPError 等其余异常: 不重试，直接抛出（鉴权/参数错误重试无意义）。
    """
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_content},
        ],
        "stream": False,
    }
    last_error = None
    # 共尝试 MAX_RETRIES + 1 次；退避间隔 RETRY_DELAY × 2^attempt（2/4/8/16s）
    for attempt in range(MAX_RETRIES + 1):
        try:
            _to = timeout or TIMEOUT
            resp = requests.post(BASE_URL, json=payload, headers=headers, timeout=_to)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except (requests.exceptions.SSLError,
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            last_error = e
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY * (2 ** attempt))
            else:
                raise
        except Exception:
            # 其余异常（主要是 HTTP 4xx/5xx）：重试无益，直接抛出
            raise
    raise last_error


# ══════════════════════════════════════════════
# 公开接口
# ══════════════════════════════════════════════

def call_llm(user_prompt: str, system_prompt: str = "你是一个专业助手") -> str:
    """
    纯文本调用，行为与之前完全一致。

    Args:
        user_prompt: 用户侧提示词。
        system_prompt: 系统角色，默认 "你是一个专业助手"。

    Returns:
        str: 模型输出文本（不做任何清洗）。

    Raises:
        见 _call：网络异常重试耗尽或 HTTP 错误时抛出。
    """
    return _call(user_prompt, system_prompt, MODEL_ID)


def call_llm_json(user_prompt: str, system_prompt: str = "你是一个专业助手") -> dict:
    """
    调用 LLM 并解析 JSON。
    成功       → 返回 dict
    解析失败   → raise ValueError（含原始输出，供调用方展示调试）
    网络失败   → 直接 raise

    Args:
        user_prompt: 用户侧提示词，建议显式要求"只输出 JSON"。
        system_prompt: 系统角色。

    Returns:
        dict: 解析后的 JSON 对象。

    Raises:
        ValueError: 返回值不是合法 JSON。模型爱把 JSON 包进 ``` 代码块，
            这里先剥离围栏再解析，符合本项目全部提示词的输出约定。
    """
    raw = call_llm(user_prompt, system_prompt)
    text = raw.strip()
    if text.startswith("```"):
        lines = [l for l in text.split("\n") if not l.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON解析失败: {e}\n\n原始输出：\n{raw}")


def call_llm_vision(
    user_prompt: str,
    images: list,                        # 每项可以是 bytes 或 URL字符串
    system_prompt: str = "你是一个专业助手",
    filenames: list[str] | None = None,  # 与 images 对应的文件名（用于 MIME 判断）
) -> str:
    """
    识图调用。

    - images 里每项是 bytes（Streamlit 上传文件的 .read()）或已有的 URL 字符串。
    - bytes 的处理：配置了 PT_IMAGE_RELAY_URL 时上传换公网 URL；
      未配置时内联为 data URL（base64）直接交给模型，不依赖任何中转服务。
    - 返回字符串，失败直接 raise。

    Args:
        user_prompt: 针对图片的提问。
        images: bytes 或 URL 字符串列表，顺序与 filenames 对齐。
        system_prompt: 系统角色。
        filenames: 与 images 一一对应的文件名，用于推断 MIME 类型。

    Returns:
        str: 模型对图片的文字分析结果。

    Raises:
        TypeError: images 里出现既非 bytes 也非 str 的元素。
        Exception: 中转上传失败、HTTP 错误或超时（本函数刻意不重试）。
    """
    image_urls = []
    for i, img in enumerate(images):
        if isinstance(img, str):
            # 已经是 URL / data URL，直接用
            image_urls.append(img)
        elif isinstance(img, bytes):
            fname = (filenames[i] if filenames and i < len(filenames) else f"image_{i}.png")
            if IMAGE_RELAY_URL:
                url = _upload_to_relay(img, fname)
            else:
                # 无中转：先压缩再 base64 内联，避免请求体过大被网关截断
                url = _to_data_url(_compress_image(img), fname)
            image_urls.append(url)
        else:
            raise TypeError(f"images[{i}] 类型不支持：{type(img)}，需要 bytes 或 str(URL)")

    user_content = _build_user_content(user_prompt, image_urls)
    # 识图不重试，超时直接抛出
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MODEL_ID,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_content},
        ],
        "stream": False,
    }
    resp = requests.post(BASE_URL, json=payload, headers=headers, timeout=VISION_TIMEOUT)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def call_llm_vision_json(
    user_prompt: str,
    images: list,
    system_prompt: str = "你是一个专业助手",
    filenames: list[str] | None = None,
) -> dict:
    """
    识图 + 解析 JSON。

    Args:
        user_prompt: 针对图片的提问，建议显式要求"只输出 JSON"。
        images: bytes 或 URL 字符串列表。
        system_prompt: 系统角色。
        filenames: 与 images 一一对应的文件名（推断 MIME）。

    Returns:
        dict: 解析后的 JSON 对象。

    Raises:
        ValueError: 输出不是合法 JSON（已先剥离 ``` 代码块围栏）；
            其余异常同 call_llm_vision —— 失败处理与 call_llm_json 一致。
    """
    raw = call_llm_vision(user_prompt, images, system_prompt, filenames)
    text = raw.strip()
    if text.startswith("```"):
        lines = [l for l in text.split("\n") if not l.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON解析失败: {e}\n\n原始输出：\n{raw}")


# ══════════════════════════════════════════════
# main：本地测试识图
# ══════════════════════════════════════════════

if __name__ == "__main__":
    # 本地手工验证识图用：把路径改成自己的图片，直接运行本文件即可
    TEST_IMAGE = r"D:\download\DOWN\image__00002_.png"

    print("=" * 60)
    with open(TEST_IMAGE, "rb") as f:
        image_bytes = f.read()
    print(f"图片大小：{len(image_bytes) / 1024:.1f} KB")
    print("调用识图中...")

    result = call_llm_vision(
        user_prompt="请详细描述这张图片里有什么，包括主体、颜色、材质、场景等细节。",
        images=[image_bytes],
        filenames=[Path(TEST_IMAGE).name],
    )
    print("\n识图结果：")
    print(result)
    print("=" * 60)
