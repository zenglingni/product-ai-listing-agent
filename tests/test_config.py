"""配置校验测试（T0-4）。

约束：只判断"是否配置"，不验证密钥有效性、不发网络请求。
"""
import pytest

import config


ALL_KEYS = [
    "YUNWU_API_KEY",
    "PT_IMAGE_RELAY_URL",
    "PT_IMAGE_RELAY_BASE_URL",
    "GRSAI_API_KEY",
    "ARK_API_KEY",
    "ZHIPU_API_KEY",
    "COZE_TOKEN",
    "COZE_MIHE_KEY",
    "COZE_WORKFLOW_VIDEO_ID",
]


@pytest.fixture
def clean_env(monkeypatch):
    """清空所有相关环境变量，模拟 .env 未配置。"""
    for k in ALL_KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def _features(missing):
    return [m["feature"] for m in missing]


def test_全部缺失时每个功能组都被报告(clean_env):
    missing = config.missing_config()
    assert _features(missing) == list(config.FEATURES)
    for item in missing:
        assert item["missing"]
        assert item["purpose"]


def test_全部配置齐全时无缺失提示(clean_env):
    for k in ALL_KEYS:
        clean_env.setenv(k, "x" * 8)
    assert config.missing_config() == []


def test_只报告确实缺失的功能组(clean_env):
    # 配齐 YUNWU + 中转 + Coze 视频 + 智谱视频，仅留 图片生成 的键为空
    for k in ["YUNWU_API_KEY", "PT_IMAGE_RELAY_URL", "ZHIPU_API_KEY",
              "COZE_TOKEN", "COZE_MIHE_KEY", "COZE_WORKFLOW_VIDEO_ID"]:
        clean_env.setenv(k, "x" * 8)
    assert _features(config.missing_config()) == ["图片生成"]


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_空白值视为未配置(clean_env, blank):
    for k in ALL_KEYS:
        clean_env.setenv(k, "x" * 8)
    clean_env.setenv("YUNWU_API_KEY", blank)

    by_feature = {m["feature"]: m["missing"] for m in config.missing_config()}
    for feature, spec in config.FEATURES.items():
        if "YUNWU_API_KEY" in spec["required"]:
            assert "YUNWU_API_KEY" in by_feature[feature]
        else:
            assert feature not in by_feature  # 该功能组不依赖 YUNWU，应完全就绪


def test_报告文本包含键名与功能说明(clean_env):
    text = config.format_missing_report(config.missing_config())
    assert "YUNWU_API_KEY" in text
    assert "AI 文案与识图" in text
    for item in config.FEATURES.values():
        assert item["purpose"] in text


def test_无缺失时报告为空串(clean_env):
    for k in ALL_KEYS:
        clean_env.setenv(k, "x" * 8)
    assert config.format_missing_report(config.missing_config()) == ""
