"""build_sku_matrix 的特征测试（T1-1）。

锁定改造前的现有行为，用于后续重构的回归防线。
注意：部分行为是"现状即契约"，即使不够理想也先锁住，改行为需另开任务。
"""
import pytest

from ziduan import DEFAULT_STOCK, build_sku_matrix, make_sku_row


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


@pytest.mark.parametrize("price,expected", [("", ""), ("abc", "abc"), (None, "")])
def test_单轴_非法价格时拼单价回落为原值(price, expected):
    """测试场景：价格不可解析（空串 / 非数字 / None）时不计算拼单价，直接沿用原值。

    验证点（A-1，2027-01-02 更新）：`build_sku_matrix` 的价格来自归一化边界
             `_normalize_price_str`，`None` 会被收敛为空串 —— 因为契约层
             （ARCHIVE_SCHEMA / LISTING_SCHEMA）要求 `price` 与 `拼单价` 恒为字符串，
             `None` 会直接违反契约。因此本用例的期望值由"原样 None"改为""，
             用例数量与覆盖的参数组合不变（断言强度未降低）。

    预期结果：空串 → ""；"abc" → 原样 "abc"；None → ""。
    """
    m = build_sku_matrix(_s1(sku_rows=[{"color": "黑", "sku_code": "", "price": price, "stock": ""}]))
    assert m[0]["pin_price"] == expected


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


def test_双轴_非法价格时拼单价回落为原值():
    """测试场景：双轴笛卡尔积展开时单价为空串（无法解析）。
    验证点：双轴分支的异常兜底必须与单轴一致 —— 拼单价沿用原始字符串。
    预期结果：两条记录的 pin_price 均为 ""，条数仍按第二轴数量展开。
    """
    m = build_sku_matrix(_s1(
        sku_axis2_values=["S", "M"],
        sku_rows=[{"color": "黑", "sku_code": "BAG", "price": "", "stock": ""}],
    ))
    assert len(m) == 2
    assert [r["pin_price"] for r in m] == ["", ""]
    assert [r["axis2"] for r in m] == ["S", "M"]


def test_库存为字符串0时保留0而不回落默认库存():
    """测试场景：SKU 行库存显式填 "0"。
    验证点：`or DEFAULT_STOCK` 只应拦截空串，不得把 "0" 当作空值。
    预期结果：stock == "0"。
    """
    m = build_sku_matrix(_s1(sku_rows=[{"color": "黑", "sku_code": "", "price": "10", "stock": "0"}]))
    assert m[0]["stock"] == "0"


# ── make_sku_row ──────────────────────────────────────────────

def test_新建SKU行按颜色映射生成货号():
    """测试场景：用已知颜色"黑色"与货号前缀"BAG"新建 SKU 行。
    验证点：货号 = 前缀-颜色代码（COLOR_MAP["黑色"]=="BLK"），其余字段为初始空值。
    预期结果：sku_code=="BAG-BLK"，sku_image 为 None，images==[]，composite/price/stock 为空串。
    """
    row = make_sku_row("黑色", "BAG")
    assert row["color"] == "黑色"
    assert row["sku_code"] == "BAG-BLK"
    assert row["sku_image"] is None
    assert row["images"] == []
    assert (row["composite"], row["price"], row["stock"]) == ("", "", "")
    assert set(row) == {"color", "sku_image", "images", "composite", "sku_code", "price", "stock"}


def test_新建SKU行未命中颜色映射时取前三位大写():
    """测试场景：颜色值不在 COLOR_MAP 中（英文 "navy"）。
    验证点：未命中映射时回落"取前三位并大写"的规则。
    预期结果：sku_code == "BAG-NAV"。
    """
    assert make_sku_row("navy", "BAG")["sku_code"] == "BAG-NAV"


def test_新建SKU行无前缀时不生成货号():
    """测试场景：只给颜色、不给货号前缀。
    验证点：缺前缀或颜色代码时货号必须为空，不得返回 "-BLK"。
    预期结果：sku_code == ""。
    """
    assert make_sku_row("黑色")["sku_code"] == ""


def test_新建SKU行无参数时生成空行():
    """测试场景：不传任何参数新建 SKU 行。
    验证点：允许空行（用户尚未填写），且不得因空值切报错。
    预期结果：color=="" 且 sku_code==""。
    """
    row = make_sku_row()
    assert row["color"] == ""
    assert row["sku_code"] == ""


def test_新建SKU行的图片列表互不共享():
    """测试场景：连续新建两个 SKU 行，并向第一行追加参考图。
    验证点：images 必须是每行独立的新列表（防可变默认值/共享引用缺陷）。
    预期结果：第二行 images 仍为空列表。
    """
    a = make_sku_row("黑色")
    b = make_sku_row("白色")
    a["images"].append(b"x")
    assert b["images"] == []

# ── A-4 货号后缀编排（2027-01-02）────────────────────────────
@pytest.mark.parametrize("base, axis2, expected", [
    ("BAG-BLK", "S", "BAG-BLK-S"),      # 正常拼接
    ("BAG-BLK", "", "BAG-BLK"),         # 第二轴为空：不产生尾随短横线
    ("BAG-BLK", None, "BAG-BLK"),       # 第二轴缺失（旧数据）
    ("", "S", ""),                      # 基码为空：不凭空造 "-S"
    (None, "S", ""),                    # 基码缺失
    ("  BAG-BLK  ", " S ", "BAG-BLK-S"),  # 两侧空白需 trim
])
def test_货号后缀编排的边界(base, axis2, expected):
    """测试场景：A-4 的 `_compose_axis2_sku_code` 逐个边界。

    验证点：只有"基码与第二轴都非空"时才拼接；其余情况保持基码或空串，
             绝不产出 "BAG--S" / "BAG-" / "-S" 这类脏码。

    预期结果：见参数表。
    """
    from ziduan import _compose_axis2_sku_code

    assert _compose_axis2_sku_code(base, axis2) == expected
