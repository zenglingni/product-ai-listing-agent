"""export_sku_rows 的导出契约测试（T0-3）。

分两类：
1. 特征测试（characterization）：锁定改造前就正确的行为，防止回归。
2. 缺陷修复测试：锁定"空值/非法 stock 一律回落 DEFAULT_STOCK、缺失键不再抛异常"。
"""
import json
from pathlib import Path

import pytest

from ziduan import DEFAULT_STOCK, export_sku_rows


def _row(**over):
    base = {
        "color": "黑色",
        "sku_image": None,
        "images": [],
        "composite": "",
        "sku_code": "BAG-BLK",
        "price": "89.00",
        "stock": "",
    }
    base.update(over)
    return base


# ── 1. 特征测试：锁定既有正确行为 ──────────────────────────────

def test_导出保留颜色货号价格与合成图路径():
    rows = export_sku_rows([_row(composite="/tmp/x.jpg")])
    assert rows == [{
        "color": "黑色",
        "sku_code": "BAG-BLK",
        "price": "89.00",
        "stock": DEFAULT_STOCK,
        "composite": "/tmp/x.jpg",
    }]


def test_导出的行不含图片bytes():
    rows = export_sku_rows([_row(images=[b"\x89PNG"], sku_image=b"\x89PNG")])
    assert "images" not in rows[0]
    assert "sku_image" not in rows[0]


@pytest.mark.parametrize("stock, expected", [
    ("100", 100),
    ("0", 0),
    (" 12 ", 12),
    (100, 100),
    (100.0, 100),
    ("9999.0", 9999),   # 原缺陷点：int("9999.0") 抛 ValueError
    ("12.7", 12),       # 合法数值，截断而非回落默认值，避免库存虚增
    ("１００", 100),     # 全角数字可被 int() 解析，属合法输入
    ("-5", -5),         # 导出层不做业务校验，保持既有行为
])
def test_合法库存被归一化为整数(stock, expected):
    assert export_sku_rows([_row(stock=stock)])[0]["stock"] == expected


# ── 2. 缺陷修复测试：P0-3 ──────────────────────────────────────

@pytest.mark.parametrize("stock", ["", "   ", None, "abc", "{}", "nan", "inf", "-inf"])
def test_空值或非法库存回落默认值(stock):
    """空值/无法解析（含 inf、nan）一律回落 DEFAULT_STOCK，不得抛异常。"""
    assert export_sku_rows([_row(stock=stock)])[0]["stock"] == DEFAULT_STOCK


@pytest.mark.parametrize("missing", ["color", "sku_code", "price", "stock", "composite"])
def test_缺失字段不再抛KeyError(missing):
    row = _row()
    del row[missing]
    out = export_sku_rows([row])[0]
    assert missing in out  # 键必须存在（取默认值），不能 KeyError


def test_空列表返回空列表():
    assert export_sku_rows([]) == []


# ── 3. 集成：保存流程不再因脏库存整体失败 ──────────────────────

def test_save_product_容忍脏库存(tmp_path, monkeypatch):
    import listing

    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    product = {
        "stage1": {
            "name_zh": "测试手提包",
            "sku_rows": [
                _row(stock="9999.0"),
                _row(color="白色", sku_code="BAG-WHT", stock=""),
            ],
        },
        "stage2": {"title_core": "标题"},
    }
    path = listing.save_product(product)
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    assert [r["stock"] for r in saved["stage1"]["sku_rows"]] == [9999, DEFAULT_STOCK]
