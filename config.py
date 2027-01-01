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

# 功能分组 → 必需环境变量。键的顺序即展示顺序。
# 说明：Coze 主图/详情图工作流（COZE_WORKFLOW_ZHUTU_ID 等）当前未被应用接入，
#       故意不纳入校验，避免对用户产生误报。
FEATURES = {
    "AI 文案与识图": {
        "purpose": "生成标题/卖点/描述/关键词，分析实拍图",
        # 识图不再依赖公网中转：bytes 会内联为 data URL（见 llm._to_data_url）；
        # PT_IMAGE_RELAY_URL 仅 Coze 工作流需要，故不列入本组。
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
    "带货视频（精品/Coze）": {
        "purpose": "生成 15 秒精品带货视频",
        "required": ["COZE_TOKEN", "PT_IMAGE_RELAY_URL", "COZE_MIHE_KEY", "COZE_WORKFLOW_VIDEO_ID"],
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
