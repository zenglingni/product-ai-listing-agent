"""配置校验：集中声明各 AI 功能的必需环境变量，并在启动时给出可读的缺失提示。

设计边界（T0-4）：
- 只判断"是否已配置"，不做密钥有效性验证、不发任何网络请求；
- 非阻断：缺失只提示，不阻止应用启动（用户仍可录入/查看/导出数据）；
- 各集成模块仍在 import 时读取 env（收敛为依赖注入属于阶段 2 的 T2-1），
  本模块不改变该行为，只负责把"缺什么、影响什么"提前讲清楚。

用法：
    from config import missing_config, format_missing_report
    missing = missing_config()          # [] 表示全部就绪
    text    = format_missing_report(missing)
"""
import os


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """从环境变量读整数，非法值或越界值一律回落默认值（不抛异常、不影响启动）。

    这里只做"能读到一个合理整数"的最低保证：AI 集成模块在 import 时取这些默认值，
    若因为环境变量写成 "3 张" 之类就崩溃，会让整个应用起不来（与 config 模块
    "非阻断"的设计边界保持一致）。

    越界（如 IMAGE_CONCURRENCY=0）也回落默认而不是抬到下限：把 0 静默改成 1
    会让"我配了 0"这种笔误变成另一种意料之外的行为，回落到默认更可预测。
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


# ── 并发与轮询参数（C-1 / C-2，2027-01-02）────────────────────
# 生图并发上限：旧实现"每个 prompt 一条线程"，12 张详情图会同时打 12 条请求，
# 极易触发 provider 限流与 429。默认 3 是保守值，可用 IMAGE_CONCURRENCY 覆盖。
IMAGE_CONCURRENCY = _env_int("IMAGE_CONCURRENCY", 3)

# 视频轮询：间隔（秒）与最大次数。默认仍为 5s × 120 次（≈10 分钟），
# 与改造前完全一致；参数外置只是让长任务可被配置/在测试中缩短，不改变默认行为。
VIDEO_POLL_INTERVAL = _env_int("VIDEO_POLL_INTERVAL", 5)
VIDEO_POLL_TIMEOUT = _env_int("VIDEO_POLL_TIMEOUT", 120)

# 存档列表索引缓存的 LRU 条目上限（C-5，2027-01-02）。
# 缓存的是解析后的 dict，条目数=被访问过的存档数，故必须设上限；512 足以覆盖常见
# 存档规模，超出后淘汰最久未用条目（丢的只是副本，下次访问重新解析，结果不变）。
INDEX_CACHE_MAX = _env_int("INDEX_CACHE_MAX", 512)

# 功能分组 → 必需环境变量。键的顺序即展示顺序。
FEATURES = {
    "AI 文案与识图": {
        "purpose": "生成标题/卖点/描述/关键词，分析实拍图",
        # 识图默认把 bytes 内联为 data URL（见 llm._to_data_url）；
        # PT_IMAGE_RELAY_URL 只是可选的中转兜底，故不列入本组。
        "required": ["YUNWU_API_KEY"],
    },
    "图片生成": {
        "purpose": "生成主图与详情图（含参考图上传、生图兜底）",
        # 主 provider 为火山方舟（OpenAI 兼容 images/generations）；
        # 云雾 / grsai 仅作降级备选，不配也能出图，故不列入必需。
        "required": ["ARK_API_KEY"],
    },
    "带货视频（普通）": {
        "purpose": "生成两段 10 秒带货视频",
        # 智谱 CogVideoX（image_url 支持 base64 内联图）；云雾视频为备选，不配也可用
        "required": ["ZHIPU_API_KEY"],
    },
}


def is_configured(key: str) -> bool:
    """键存在且去除空白后非空，即视为已配置。"""
    return bool(os.getenv(key, "").strip())


def missing_config() -> list[dict]:
    """
    返回缺失配置的功能组列表；全部就绪时返回空列表。
    每项：{"feature": 功能名, "purpose": 影响说明, "missing": [缺失键, ...]}
    """
    result = []
    for feature, spec in FEATURES.items():
        missing = [k for k in spec["required"] if not is_configured(k)]
        if missing:
            result.append({
                "feature": feature,
                "purpose": spec["purpose"],
                "missing": missing,
            })
    return result


def format_missing_report(missing: list[dict]) -> str:
    """把缺失项格式化为多行文本，供 UI 直接展示；无缺失时返回空串。"""
    if not missing:
        return ""
    lines = []
    for item in missing:
        lines.append(f"- {item['feature']}：缺少 {', '.join(item['missing'])}")
        lines.append(f"  影响：{item['purpose']}")
    return "\n".join(lines)
