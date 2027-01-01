"""build_sku_matrix 的特征测试（T1-1）。

锁定改造前的现有行为，用于后续重构的回归防线。
注意：部分行为是"现状即契约"，即使不够理想也先锁住，改行为需另开任务。
"""
import pytest

from ziduan import DEFAULT_STOCK, build_sku_matrix


def _s1(**over):
    base = {
        "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89.00", "stock": ""},
            {"color": "白色", "sku_code": "BAG-WHT", "price": "99.00", "stock": "50"},
        ],
        "sku_axis2_name": "",
        "sku_axis2_values": [],
        "pin_price_diff": "1",
    }
    base.update(over)
    return base


# ── 单轴 ──────────────────────────────────────────────────────

def test_单轴_每个SKU行产出一行():
    m = build_sku_matrix(_s1())
    assert len(m) == 2
    assert [r["axis1"] for r in m] == ["黑色", "白色"]
    assert all(r["axis2"] == "" for r in m)


def test_单轴_拼单价为单买价减差值并保留两位():
    m = build_sku_matrix(_s1())
    assert m[0]["price"] == "89.00"
    assert m[0]["pin_price"] == "88.0"


def test_单轴_库存为空时取默认库存():
    m = build_sku_matrix(_s1())
    assert m[0]["stock"] == str(DEFAULT_STOCK)
    assert m[1]["stock"] == "50"


def test_单轴_货号原样传递():
    assert [r["sku_code"] for r in build_sku_matrix(_s1())] == ["BAG-BLK", "BAG-WHT"]


@pytest.mark.parametrize("price", ["", "abc", None])
def test_单轴_非法价格时拼单价回落为原值(price):
    """锁定现状：价格不可解析时不计算拼单价，直接沿用原始字符串。"""
    m = build_sku_matrix(_s1(sku_rows=[{"color": "黑", "sku_code": "", "price": price, "stock": ""}]))
    assert m[0]["pin_price"] == price


def test_单轴_拼单价不允许为负():
    """锁定现状：差值大于价格时按 0 计，str(round(0,2)) 得到 "0" 而非 "0.0"。"""
    m = build_sku_matrix(_s1(sku_rows=[{"color": "黑", "sku_code": "", "price": "0.5", "stock": ""}]))
    assert m[0]["pin_price"] == "0"


def test_差值非法时按1元处理():
    m = build_sku_matrix(_s1(pin_price_diff="abc"))
    assert m[0]["pin_price"] == "88.0"


def test_差值可为小数():
    m = build_sku_matrix(_s1(pin_price_diff="2.5"))
    assert m[0]["pin_price"] == "86.5"


# ── 双轴 ──────────────────────────────────────────────────────

def test_双轴_按笛卡尔积展开():
    m = build_sku_matrix(_s1(sku_axis2_name="尺寸", sku_axis2_values=["S", "M", "L"]))
    assert len(m) == 6
    assert [(r["axis1"], r["axis2"]) for r in m] == [
        ("黑色", "S"), ("黑色", "M"), ("黑色", "L"),
        ("白色", "S"), ("白色", "M"), ("白色", "L"),
    ]


def test_双轴_同一颜色各尺寸价格一致():
    m = build_sku_matrix(_s1(sku_axis2_values=["S", "M"]))
    by_axis1 = {}
    for r in m:
        by_axis1.setdefault(r["axis1"], set()).add((r["price"], r["pin_price"]))
    assert all(len(v) == 1 for v in by_axis1.values())


def test_双轴_第二轴值为空列表时退化为单轴():
    m = build_sku_matrix(_s1(sku_axis2_name="尺寸", sku_axis2_values=[]))
    assert len(m) == 2
    assert all(r["axis2"] == "" for r in m)


# ── 边界 ──────────────────────────────────────────────────────

def test_无SKU行返回空列表():
    assert build_sku_matrix(_s1(sku_rows=[])) == []


def test_缺少可选键时使用默认值():
    """s1 只有 sku_rows 也能工作（其余键走 .get 默认值）。"""
    m = build_sku_matrix({"sku_rows": [{"color": "黑", "sku_code": "", "price": "10", "stock": ""}]})
    assert m[0]["pin_price"] == "9.0"
    assert m[0]["stock"] == str(DEFAULT_STOCK)
