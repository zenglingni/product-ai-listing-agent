"""L6 数据一致性：SKU 矩阵在多轴展开与三种数据形态之间的不变量。

三种形态（AGENTS §2.3 / docs/test-plan.md §1.6 已登记）
-----------------------------------------------------
- 内存态：`stage1.sku_rows`，价格/库存都是 UI 传来的字符串，含图片 bytes；
- 矩阵态：`ziduan.build_sku_matrix` 产出，库存空值回落默认库存、拼单价 = 单买价 - 差额；
- 存档态：`ziduan.export_sku_rows` 产出，库存归一化为整数、不含图片字段。

本文件的断言都是"跨形态/跨操作"的：行数与笛卡尔积一致、每个单元格取自正确的源行、
三形态同名字段语义等价；以及两个已登记缺陷的锁定（不粉饰为"正确行为"）。
"""
import json
from pathlib import Path

import pytest

import listing
from ziduan import (
    DEFAULT_STOCK,
    build_sku_matrix,
    empty_product,
    export_product,
    export_sku_rows,
    make_sku_row,
)

# 已知缺陷 BUG-5：无第二轴时 `_render_pdd_sku` 用空字符串当第二轴键名，
# 导致 `filled_form["sku_matrix"]` 的每行都带一个 `"": ""` 的脏键（AGENTS §9.2）。
BUG5_DIRTY_KEY = ""


def _row(color: str, price: str, stock: str, sku_code: str | None = None) -> dict:
    """造一行内存态 SKU（货号默认由 make_sku_row 按 COLORS 映射自动生成）。

    `sku_code` 显式传空串可模拟"用户没填货号"（A-4 边界用例）。
    """
    row = make_sku_row(color, "BAG")
    row.update({"price": price, "stock": stock, "composite": f"/tmp/ref/{color}.jpg"})
    if sku_code is not None:
        row["sku_code"] = sku_code
    return row


# ══════════════════════════════════════════════
# 一、多轴 × 多值：行数与单元格来源
# ══════════════════════════════════════════════

@pytest.mark.parametrize("axis2_values, expected_rows", [
    (["S", "M", "L", "XL"], 12),
    (["S"], 3),
    ([], 3),
])
def test_双轴多值_行数等于两轴数量的乘积(axis2_values, expected_rows):
    """测试场景：3 个颜色 SKU 行 × 第二轴取值个数（4 / 1 / 0）。

    验证点：矩阵行数必须是 `len(sku_rows) × max(1, len(axis2_values))`，
             第二轴为空时退化为单轴而不是产生 0 行。

    预期结果：行数分别为 12 / 3 / 3；行数不为 0 且不重复。
    """
    s1 = {
        "sku_rows": [_row("黑色", "100.00", "12"), _row("白色", "100.00", "12"),
                     _row("红色", "100.00", "12")],
        "sku_axis2_name": "尺寸" if axis2_values else "",
        "sku_axis2_values": list(axis2_values),
        "pin_price_diff": "2",
    }

    matrix = build_sku_matrix(s1)

    assert len(matrix) == expected_rows
    assert len({(m["axis1"], m["axis2"]) for m in matrix}) == expected_rows, \
        "同一 (颜色, 尺寸) 组合不得出现两行"


def test_双轴多值_展开顺序按SKU行优先再按第二轴顺序():
    """测试场景：2 个颜色 × 3 个尺码，逐行检查展开顺序。

    验证点：外层循环是 SKU 行、内层是第二轴取值，顺序决定 UI 表格与平台表单的行序，
             一旦顺序变了用户填好的库存就会错位到别的规格上。

    预期结果：(颜色, 尺码) 序列严格等于硬编码清单。
    """
    s1 = {
        "sku_rows": [_row("黑色", "100.00", "12"), _row("白色", "200.00", "34")],
        "sku_axis2_name": "尺寸",
        "sku_axis2_values": ["S", "M", "L"],
        "pin_price_diff": "2",
    }

    assert [(m["axis1"], m["axis2"]) for m in build_sku_matrix(s1)] == [
        ("黑色", "S"), ("黑色", "M"), ("黑色", "L"),
        ("白色", "S"), ("白色", "M"), ("白色", "L"),
    ]


def test_双轴多值_每个单元格的取值来自对应的源SKU行():
    """测试场景：3 个颜色行分别给不同的价格与库存，第二轴 2 个尺码。

    验证点：矩阵里每个单元格的价格、拼单价、库存、货号都必须来自**该颜色那一行**，
             不能被上一行/下一行串味（这是笛卡尔积实现最常见的错位缺陷）。

    预期结果：6 行的 (货号, 单买价, 拼单价, 库存) 逐条等于硬编码期望值。
    """
    s1 = {
        "sku_rows": [
            _row("黑色", "100.00", "12"),
            _row("白色", "88.00", "0"),
            _row("红色", "50.50", ""),
        ],
        "sku_axis2_name": "尺寸",
        "sku_axis2_values": ["S", "M"],
        "pin_price_diff": "2",
    }

    cells = [(m["axis1"], m["axis2"], m["sku_code"], m["price"], m["pin_price"], m["stock"])
             for m in build_sku_matrix(s1)]

    assert cells == [
        ("黑色", "S", "BAG-BLK-S", "100.00", "98.0", "12"),
        ("黑色", "M", "BAG-BLK-M", "100.00", "98.0", "12"),
        ("白色", "S", "BAG-WHT-S", "88.00", "86.0", "0"),
        ("白色", "M", "BAG-WHT-M", "88.00", "86.0", "0"),
        ("红色", "S", "BAG-RED-S", "50.50", "48.5", str(DEFAULT_STOCK)),
        ("红色", "M", "BAG-RED-M", "50.50", "48.5", str(DEFAULT_STOCK)),
    ], "库存 0 与空串必须区分：0 保留 \"0\"，空串回落默认库存；货号按第二轴追加后缀（A-4）"


def test_轴2配置漂移_第二轴名字与取值不一致时按取值决定行数():
    """测试场景：三种配置漂移——① 无轴2名无取值；② 有轴2名但取值为空；③ 有取值但轴2名为空。

    验证点：只有 `sku_axis2_values` 非空才展开（实现只看取值列表）；
             空值场景下每行 `axis2` 必须是空串（供 UI 判断是否渲染第二列）。

    预期结果：行数分别为 2 / 2 / 4，前两例 axis2 全为 ""，第三例为 ["S","M","S","M"]。
    """
    rows = [_row("黑色", "100.00", "12"), _row("白色", "100.00", "12")]
    cases = [
        ({"sku_axis2_name": "", "sku_axis2_values": []}, 2, ["", ""]),
        ({"sku_axis2_name": "尺寸", "sku_axis2_values": []}, 2, ["", ""]),
        ({"sku_axis2_name": "", "sku_axis2_values": ["S", "M"]}, 4, ["S", "M", "S", "M"]),
    ]

    for override, expected_len, expected_axis2 in cases:
        s1 = {"sku_rows": rows, "pin_price_diff": "1", **override}
        matrix = build_sku_matrix(s1)
        assert len(matrix) == expected_len, f"配置 {override} 的行数不符"
        assert [m["axis2"] for m in matrix] == expected_axis2, f"配置 {override} 的轴2取值不符"


def test_已修复_双轴展开后每个规格都有唯一货号():
    """测试场景：2 个颜色 × 2 个尺码展开成 4 行。

    验证点（A-4 修复后）：`build_sku_matrix` 在双轴分支给货号追加第二轴后缀，
             保证 4 行货号两两不同 —— 平台侧要求 SKU 编码唯一，货号重复会被拒。
             修复前只把源行货号原样复制给每个尺寸，4 行只有 2 个不同编码。

    预期结果：货号依次为 BAG-BLK-S / BAG-BLK-M / BAG-WHT-S / BAG-WHT-M，去重后 4 个。
    """
    s1 = {
        "sku_rows": [_row("黑色", "100.00", "12"), _row("白色", "100.00", "12")],
        "sku_axis2_name": "尺寸",
        "sku_axis2_values": ["S", "M"],
        "pin_price_diff": "1",
    }

    matrix = build_sku_matrix(s1)
    codes = [m["sku_code"] for m in matrix]

    assert len(codes) == 4
    assert codes == ["BAG-BLK-S", "BAG-BLK-M", "BAG-WHT-S", "BAG-WHT-M"]
    assert len(set(codes)) == 4, "货号必须按第二轴唯一，否则平台上架会因重复编码被拒"


def test_双轴_货号为空时不凭空拼接后缀():
    """测试场景：用户没填货号（sku_code 为空）但有第二轴。

    验证点（A-4 边界）：基码为空时不得拼出 "-S" 这种脏码，也不得在同一行内出现空后缀拼接。

    预期结果：4 行货号全为空字符串。
    """
    s1 = {
        "sku_rows": [_row("黑色", "100.00", "12", sku_code=""),
                     _row("白色", "100.00", "12", sku_code="")],
        "sku_axis2_name": "尺寸",
        "sku_axis2_values": ["S", "M"],
        "pin_price_diff": "1",
    }
    assert [m["sku_code"] for m in build_sku_matrix(s1)] == ["", "", "", ""]


# ══════════════════════════════════════════════
# 二、矩阵态 ↔ 存档态字段映射一致
# ══════════════════════════════════════════════

def test_三形态映射一致_矩阵与存档行的价格货号库存逐字段对齐():
    """测试场景：同一份 `stage1` 同时走矩阵链路（build_sku_matrix）与存档链路（export_sku_rows）。

    验证点：两条链路的同义字段必须一一对应——颜色、货号、单买价原样一致；
             库存只允许表示差异（矩阵是字符串、存档是整数），数值必须相等；
             拼单价 = 单买价 - 差额（用存档里的单买价独立复算）。

    预期结果：逐行断言通过；库存 12↔12、空串↔9999。
    """
    s1 = {
        "sku_rows": [_row("黑色", "100.00", "12"), _row("白色", "88.00", "")],
        "sku_axis2_name": "",
        "sku_axis2_values": [],
        "pin_price_diff": "2",
    }

    matrix = build_sku_matrix(s1)
    archive = export_sku_rows(s1["sku_rows"])

    assert len(matrix) == len(archive) == 2
    for m, a in zip(matrix, archive):
        assert a["color"] == m["axis1"]
        assert a["sku_code"] == m["sku_code"]
        assert a["price"] == m["price"]
        assert a["stock"] == int(m["stock"])
        assert float(m["pin_price"]) == round(float(a["price"]) - 2, 2)
    assert [a["stock"] for a in archive] == [12, DEFAULT_STOCK]


def test_三形态映射_导出态保留UI原值而矩阵与存档已归一化():
    """测试场景：库存留空的 SKU 行同时走导出链路（export_product）与存档链路。

    验证点：三种形态对"空库存"的表示不同，但语义必须一致：
             内存/导出态保留空串（等用户填），矩阵与存档态已回落默认库存。
             这条差异是契约（AGENTS §9.2 记录的"export_product 不做库存整数化"），
             断言它是为了避免下游把空串当成"库存 0"上架。

    预期结果：导出态 stock == ""、矩阵态 stock == "9999"、存档态 stock == 9999(int)。
    """
    s1 = {
        "sku_rows": [_row("白色", "88.00", "")],
        "sku_axis2_name": "",
        "sku_axis2_values": [],
        "pin_price_diff": "1",
    }
    product = empty_product()
    product["stage1"].update(s1)

    exported = json.loads(export_product(product))["stage1"]["sku_rows"][0]
    matrix = build_sku_matrix(s1)[0]
    archive = export_sku_rows(s1["sku_rows"])[0]

    assert exported["stock"] == ""
    assert matrix["stock"] == str(DEFAULT_STOCK)
    assert archive["stock"] == DEFAULT_STOCK
    assert int(archive["stock"]) == int(matrix["stock"]), "矩阵与存档语义一致"
    assert int(archive["stock"]) != int(exported["stock"] or 0), \
        "导出态空串不得被当成数字 0；矩阵与存档给出的才是默认库存语义"


def test_拼单价差额在各轴展开值上保持一致():
    """测试场景：差额为小数 2.5，2 个颜色 × 3 个尺码。

    验证点：同一颜色的所有尺码共享同一拼单价；拼单价不允许出现负数；
             差额字符串非法时回落 1 元（与单轴行为一致）。

    预期结果：黑色各行 pin_price 均为 "97.5"，白色均为 "85.5"；非法差额时均为 "99.0"。
    """
    rows = [_row("黑色", "100.00", "12"), _row("白色", "88.00", "12")]
    s1 = {"sku_rows": rows, "sku_axis2_name": "尺寸",
          "sku_axis2_values": ["S", "M", "L"], "pin_price_diff": "2.5"}

    matrix = build_sku_matrix(s1)
    by_color = {}
    for m in matrix:
        by_color.setdefault(m["axis1"], set()).add(m["pin_price"])
    assert by_color == {"黑色": {"97.5"}, "白色": {"85.5"}}

    bad_diff = build_sku_matrix({**s1, "pin_price_diff": "abc"})
    assert {m["pin_price"] for m in bad_diff} == {"99.0", "87.0"}


def test_已修复_存档读回的整数库存被还原为字符串库存(archive_dirs, clock):
    """测试场景：用户填了字符串库存 → 保存存档 → 重新载入存档 → 再算矩阵。

    验证点（A-2 修复后）：存档态 `stock` 按契约是整数，内存态/矩阵态必须是字符串
             （LISTING_SCHEMA 要求 `库存` 为 string）。修复前 `load_product_base`
             不做还原，整数会一路漂移到平台表单与上架存档。
             A-2 起把还原放在"入内存"边界，且**存档落盘形态不变**（仍是整数），
             因此旧存档与手工编辑存档走同一条修复路径。

    预期结果：内存态 stock 是 "12"（str）→ 矩阵态也是 "12"（str）；
             存档文件里的 stock 仍是整数 12（契约要求，不许改）。
    """
    product_row = _row("黑色", "100.00", "12")
    s1_memory = {"sku_rows": [product_row], "sku_axis2_values": [], "pin_price_diff": "1"}
    product = {"stage1": {**s1_memory, "name_zh": "类型漂移"}, "stage2": {}}

    assert build_sku_matrix(s1_memory)[0]["stock"] == "12", "未存档时矩阵库存是字符串"

    path = listing.save_product(product)
    clock.step = 1

    # 存档落盘仍是整数（契约：存档态 stock 为 integer），确认修复没有偷偷改存档格式
    archived = json.loads(Path(path).read_text(encoding="utf-8"))
    assert archived["stage1"]["sku_rows"][0]["stock"] == 12

    loaded = listing.load_product_base(path)
    drifted = build_sku_matrix(loaded["stage1"])[0]

    assert loaded["stage1"]["sku_rows"][0]["stock"] == "12"
    assert drifted["stock"] == "12" and isinstance(drifted["stock"], str), \
        "存档读回后库存必须还原为字符串，否则进入平台表单带来类型漂移"


# ══════════════════════════════════════════════
# 三、阶段三规格表 → 上架存档（跨操作）
# ══════════════════════════════════════════════

def test_已修复_BUG5_无第二轴时规格表不写空字符串键(render_stage3, archive_dirs):
    """测试场景：商品只有一轴（颜色），进入阶段三已填态渲染规格表并保存上架数据。

    验证点（A-3 / BUG-5 修复后）：`_render_pdd_sku` 只在 `has_ax2` 为真时写第二轴键。
             修复前无论有没有第二轴都用 `axis2`（无第二轴时为 ""）做键，于是每行规格
             都带 `"": ""` 脏键，`save_listing` 会把脏键写进上架存档，平台表单多出
             一个无名空字段。修复后该键既不在内存态出现，也不落盘。

    预期结果：行键集合恰为 {颜色, 规格编码, 单买价, 拼单价, 库存}；
             上架存档的 sku_matrix 同样不含空字符串键。
    """
    at = render_stage3()
    assert not at.exception, at.exception[0].message

    rows = at.session_state["product"]["stage3"]["pdd"]["filled_form"]["sku_matrix"]
    assert len(rows) == 1
    assert rows[0] == {
        "颜色": "黑色",
        "规格编码": "BAG-BLK",
        "单买价": "89.00",
        "拼单价": "88.0",
        "库存": "12",
    }, "BUG-5 未修复：无第二轴时规格行仍带空字符串键"
    assert BUG5_DIRTY_KEY not in rows[0]

    for button in at.button:
        if button.label == "💾 保存上架数据":
            button.click()
            break
    else:  # pragma: no cover - 按钮缺失说明 UI 结构变了，应立刻暴露
        raise AssertionError(f"未找到保存按钮，现有按钮：{[b.label for b in at.button]}")
    at.run()

    assert not at.exception, at.exception[0].message
    _, listings_dir = archive_dirs
    saved = json.loads(next(listings_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert BUG5_DIRTY_KEY not in saved["sku_matrix"][0], \
        "脏键不得随 filled_form 落进上架存档"


def test_有第二轴时规格表不含空字符串键(render_stage3):
    """测试场景：商品配置了第二轴（尺寸 S/M），进入阶段三渲染规格表。

    验证点：有第二轴时规格行的键是真实轴名（"尺寸"），不得出现空字符串键；
             这是 BUG-5 的"正常分支"对照，确保缺陷范围仅限无第二轴。

    预期结果：两行规格，键集合都是 {颜色, 尺寸, 规格编码, 单买价, 拼单价, 库存}。
    """
    rows = [make_sku_row("黑色", "BAG")]
    rows[0].update({"price": "89.00", "stock": "12"})
    at = render_stage3(rows=rows, axis2_values=["S", "M"])

    assert not at.exception, at.exception[0].message
    matrix = at.session_state["product"]["stage3"]["pdd"]["filled_form"]["sku_matrix"]
    assert len(matrix) == 2
    expected_keys = {"颜色", "尺寸", "规格编码", "单买价", "拼单价", "库存"}
    assert [set(row) for row in matrix] == [expected_keys, expected_keys]
    assert [(row["颜色"], row["尺寸"]) for row in matrix] == [("黑色", "S"), ("黑色", "M")]


def test_矩阵行数经阶段三保存后在上架存档中保持一致(render_stage3, archive_dirs):
    """测试场景：2 个颜色 × 2 个尺码 = 4 行矩阵，渲染后点「保存上架数据」。

    验证点：`build_sku_matrix` 的行数必须与阶段三规格表行数、上架存档 sku_matrix 行数
             三者完全一致；且每行的货号/价格与矩阵逐条对齐（跨操作不丢行、不错位）。

    预期结果：三处行数都是 4；存档 sku_matrix 的 (颜色, 尺寸, 规格编码, 单买价) 与
             矩阵逐条相等；存档里没有图片类字段。
    """
    rows = [
        {**_row("黑色", "100.00", "12"), "images": [b"x"], "sku_image": b"y"},
        {**_row("白色", "88.00", "34"), "images": [], "sku_image": None},
    ]
    at = render_stage3(rows=rows, axis2_values=["S", "M"])
    assert not at.exception, at.exception[0].message

    expected = build_sku_matrix(at.session_state["product"]["stage1"])
    assert len(expected) == 4

    for button in at.button:
        if button.label == "💾 保存上架数据":
            button.click()
            break
    else:  # pragma: no cover
        raise AssertionError(f"未找到保存按钮，现有按钮：{[b.label for b in at.button]}")
    at.run()
    assert not at.exception, at.exception[0].message

    _, listings_dir = archive_dirs
    saved = json.loads(next(listings_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert len(saved["sku_matrix"]) == len(expected) == 4
    assert [(r["颜色"], r["尺寸"], r["规格编码"], r["单买价"]) for r in saved["sku_matrix"]] == \
        [(m["axis1"], m["axis2"], m["sku_code"], m["price"]) for m in expected]
    assert all("images" not in r and "sku_image" not in r for r in saved["sku_matrix"]), \
        "上架存档不应携带图片 bytes 字段"
