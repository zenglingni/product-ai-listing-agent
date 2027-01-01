"""平台映射与工作流解析的特征测试（T1-1）。

覆盖：类目文件名归一化、发货时效映射、Coze 返回内容中的 URL 提取。
这些函数是"纯逻辑"，最适合作为重构时的回归锚点。
"""
import json

import pytest

from coze_workflow import _extract_urls
from platform_maps.capture import _category_to_filename
from platform_maps.mapper import _map_ship_time


# ── 类目 → 文件名 ─────────────────────────────────────────────

@pytest.mark.parametrize("category, expected", [
    ("女包", "女包"),
    ("箱包皮具/女包", "箱包皮具_女包"),
    ("箱包皮具/女包/男包 > 女包 > 手提包", "箱包皮具_女包_男包__女包__手提包"),
    ("A > B", "A__B"),
    ("带 空格 的类目", "带空格的类目"),
])
def test_类目名转安全文件名(category, expected):
    assert _category_to_filename(category) == expected


# ── 发货时效映射 ──────────────────────────────────────────────

@pytest.mark.parametrize("value, expected", [
    ("当日发", "当日发货及晚点"),
    ("24h", "24小时发货及晚点"),
    ("48h", "48小时发货及晚点"),
    ("72h", "48小时发货及晚点"),   # 现状：72h 降级为 48h
])
def test_发货时效映射到平台选项(value, expected):
    assert _map_ship_time(value) == expected


@pytest.mark.parametrize("value", ["", None])
def test_空发货时效回落48小时(value):
    assert _map_ship_time(value) == "48小时发货及晚点"


def test_未知非空发货时效原样透传():
    """锁定现状：mapping 未命中且值非空时原样返回，不回落默认值。"""
    assert _map_ship_time("未知值") == "未知值"


# ── Coze 返回内容 → URL ───────────────────────────────────────

def test_从JSON内容提取全部URL():
    content = json.dumps({"output": {"images": ["https://a.com/1.png", "https://a.com/2.jpg"]}})
    assert _extract_urls(content) == ["https://a.com/1.png", "https://a.com/2.jpg"]


def test_视频类型只保留视频扩展名():
    content = json.dumps({"data": ["https://a.com/x.mp4", "https://a.com/y.png"]})
    assert _extract_urls(content, "video") == ["https://a.com/x.mp4"]


def test_视频类型无视频扩展名时返回全部():
    """锁定现状：无扩展名的 URL 也返回，由调用方兜底。"""
    content = json.dumps({"data": ["https://a.com/x.png"]})
    assert _extract_urls(content, "video") == ["https://a.com/x.png"]


def test_非JSON内容走正则兜底():
    content = '结果: ![img](https://cdn.example.com/a/b.png) 完成'
    assert _extract_urls(content) == ["https://cdn.example.com/a/b.png"]


def test_非JSON且无扩展名时捕获全部http链接():
    content = "视频地址 https://cdn.example.com/video/abc 请查收"
    assert _extract_urls(content, "video") == ["https://cdn.example.com/video/abc"]


def test_无URL时返回空列表():
    assert _extract_urls("没有任何链接") == []
    assert _extract_urls("{}") == []


def test_嵌套结构中的URL也能递归提取():
    content = json.dumps({"a": [{"b": {"c": "https://x.com/deep.jpeg"}}]})
    assert _extract_urls(content) == ["https://x.com/deep.jpeg"]
