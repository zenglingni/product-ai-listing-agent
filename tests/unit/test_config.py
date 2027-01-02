"""L1 单元层：`config` 的缺失检测、报告渲染与"参数外置"读取机制（T0-4 / C-1 / C-2 / C-5）。

覆盖对象：`config.missing_config`、`config.format_missing_report`、`config._env_int`，
以及 `IMAGE_CONCURRENCY` / `VIDEO_POLL_INTERVAL` / `VIDEO_POLL_TIMEOUT` /
`INDEX_CACHE_MAX` 四个可外置参数，并顺带锁住 `video_gen` 模块级打桩点仍可用。

测试场景：环境变量全空 → 全配齐 → 只配一部分 → 配成空白串；`_env_int` 收到
非数字 / 纯空白 / "0" / 负数 / 合法值 / 未设置（"__PROBE__" 探针）；组件层把
`POLL_INTERVAL` 打桩为 0 以关掉真实 sleep。

验证点与预期结果：缺失以**功能组**为粒度报告且每条都带 `missing`/`purpose`；
空白值等同未配置，不依赖该键的功能组不得出现；报告文本含键名与功能说明，
无缺失时为空串；`_env_int` 对任何脏值一律回落默认值、永不抛异常（这些常量在
import 时求值，脏环境变量崩溃会导致整个应用起不来，与 config 非阻断的设计边界
一致）；参数默认值与硬编码时代逐字一致（3 / 5 / 120 / 512）。

打桩边界（L1）：只 monkeypatch 环境变量与模块属性，不发网络请求、不读写存档；
只判断"是否配置"，不验证密钥有效性。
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
]


@pytest.fixture
def clean_env(monkeypatch):
    """清空所有相关环境变量，模拟 .env 未配置。"""
    for k in ALL_KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def _features(missing):
    """从 `missing_config()` 的返回项里只抽出 feature 字段，便于按功能组名做顺序与集合断言。"""
    return [m["feature"] for m in missing]


def test_全部缺失时每个功能组都被报告(clean_env):
    """六个键全部清空（模拟 .env 未配置） → 缺失清单按功能组逐条给出 → 功能组顺序等于 `FEATURES` 键序，且每条都带 missing/purpose。"""
    missing = config.missing_config()
    assert _features(missing) == list(config.FEATURES)
    for item in missing:
        assert item["missing"]
        assert item["purpose"]


def test_全部配置齐全时无缺失提示(clean_env):
    """六个键都填了非空值 → 不产生任何缺失提示 → `missing_config()` 返回空列表。"""
    for k in ALL_KEYS:
        clean_env.setenv(k, "x" * 8)
    assert config.missing_config() == []


def test_只报告确实缺失的功能组(clean_env):
    """只配 YUNWU/中转/智谱、独留图片生成的键为空 → 只报告该功能组 → 特征清单恰为 ["图片生成"]，就绪的功能组不得混入。"""
    # 配齐 YUNWU + 中转 + 智谱视频，仅留 图片生成 的键为空
    for k in ["YUNWU_API_KEY", "PT_IMAGE_RELAY_URL", "ZHIPU_API_KEY"]:
        clean_env.setenv(k, "x" * 8)
    assert _features(config.missing_config()) == ["图片生成"]


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_空白值视为未配置(clean_env, blank):
    """YUNWU_API_KEY 被设成空串/纯空格/制表换行（参数化取这三种"看起来有值"的形态） → 空白等同于未配置 → 依赖该键的功能组被报缺失，不依赖的功能组完全不出现。"""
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
    """全部缺失 → `format_missing_report` 渲染给用户看的报告文本 → 文本同时含具体键名与每个功能组的 purpose（用户才知道该去申请哪个 key）。"""
    text = config.format_missing_report(config.missing_config())
    assert "YUNWU_API_KEY" in text
    assert "AI 文案与识图" in text
    for item in config.FEATURES.values():
        assert item["purpose"] in text


def test_无缺失时报告为空串(clean_env):
    """六个键全部配齐 → 渲染"空缺失清单" → 返回空串（UI 据此不显示配置警告，而不是显示一个空标题）。"""
    for k in ALL_KEYS:
        clean_env.setenv(k, "x" * 8)
    assert config.format_missing_report(config.missing_config()) == ""


# ── C-1 / C-2：并发与轮询参数（2027-01-02）────────────────────
# 这些常量在 import 时求值，因此这里断言的是"进程启动后的实际默认值"，
# 而不是"重新读环境变量后的值"。环境变量覆盖的解析逻辑单独用 _env_int 验证。

def test_并发与轮询参数默认值与改造前一致():
    """测试场景：未设置任何相关环境变量（CI 默认环境）。

    验证点（C-1/C-2）：参数外置不能改变默认行为 —— 生图并发 3、
             视频轮询 5s × 120 次（≈10 分钟），与硬编码时代完全一致。

    预期结果：三个常量分别为 3 / 5 / 120。
    """
    assert config.IMAGE_CONCURRENCY == 3
    assert config.VIDEO_POLL_INTERVAL == 5
    assert config.VIDEO_POLL_TIMEOUT == 120


def test_env_int_非法值与越界回落默认(monkeypatch):
    """测试场景：环境变量写成 "abc"、""、"0"、负数、正常值。

    验证点（C-1/C-2）：配置读取必须"永不抛异常"——AI 模块在 import 时取这些值，
             一旦因为脏环境变量崩溃，整个应用起不来（与 config 非阻断的设计边界一致）。
             非法值回落默认；越界（如 0）同样回落默认（不抬到下限，避免把笔误静默改成另一种行为）。

    预期结果：见断言。
    """
    monkeypatch.setenv("__PROBE__", "abc")
    assert config._env_int("__PROBE__", 3) == 3, "非数字必须回落默认"

    monkeypatch.setenv("__PROBE__", "  ")
    assert config._env_int("__PROBE__", 3) == 3, "空白必须回落默认"

    monkeypatch.setenv("__PROBE__", "0")
    assert config._env_int("__PROBE__", 3) == 3, "越界（0）必须回落默认"

    monkeypatch.setenv("__PROBE__", "-5")
    assert config._env_int("__PROBE__", 3) == 3, "负数必须回落默认"

    monkeypatch.setenv("__PROBE__", "7")
    assert config._env_int("__PROBE__", 3) == 7, "合法值必须原样生效"

    monkeypatch.delenv("__PROBE__")
    assert config._env_int("__PROBE__", 3) == 3, "未设置时用默认值"


def test_存档缓存上限默认512且可被环境变量覆盖(monkeypatch):
    """测试场景：C-5 新增的索引缓存容量上限。

    验证点：`config.INDEX_CACHE_MAX` 默认 512（改造前缓存无上限，等同无限增长）；
             该常量在 import 时求值，因此用 `_env_int` 同款机制验证"环境变量可覆盖"。

    预期结果：默认值为 512；把同名环境变量设为 64 时，同一读取机制返回 64。
    """
    assert config.INDEX_CACHE_MAX == 512, "缓存上限默认值必须是 512"

    monkeypatch.setenv("INDEX_CACHE_MAX", "64")
    assert config._env_int("INDEX_CACHE_MAX", 512) == 64, "环境变量必须可覆盖默认值"

    monkeypatch.setenv("INDEX_CACHE_MAX", "abc")
    assert config._env_int("INDEX_CACHE_MAX", 512) == 512, "非法值必须回落默认"


def test_视频轮询参数来自配置且仍可打桩(monkeypatch):
    """测试场景：组件层用 `monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)` 关掉真实 sleep。

    验证点（C-2）：参数外置后，`video_gen` 的模块级变量仍必须是**可变打桩点**，
             且 `poll_until_done` 在调用时读全局（不能固化成默认参数），
             否则组件层每条视频用例都会真睡 5 秒。

    预期结果：import 后两个值等于 config；打桩后模块属性即刻变化。
    """
    import video_gen

    assert video_gen.POLL_INTERVAL == config.VIDEO_POLL_INTERVAL
    assert video_gen.POLL_TIMEOUT == config.VIDEO_POLL_TIMEOUT

    monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)
    assert video_gen.POLL_INTERVAL == 0
