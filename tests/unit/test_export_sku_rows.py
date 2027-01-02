"""L1 单元层：`ziduan.export_sku_rows` 与两个归一化边界的导出契约（T0-3 / A-1 / A-2）。

覆盖对象：`export_sku_rows`（内存态 SKU 行 → 存档态 5 字段行）、
`_normalize_price_str`（出内存边界）、`_normalize_stock_str`（入内存边界），
以及 `listing.save_product` 对脏库存的容忍度（唯一的跨模块串联点）。

测试场景：四类——1) 特征测试：颜色/货号/价格/合成图保留、图片 bytes 不落盘、
合法库存（含整数、整数 float、"9999.0"、全角、负数）归一化为整数；2) 缺陷修复
测试：空值/NaN/inf/非数字一律回落 `DEFAULT_STOCK`、缺键不再 KeyError；
3) 集成：保存链路遇到脏库存仍整体成功；4) 两个归一化函数的逐分支矩阵
（None / bool / 空白 / 带小数 / nan / inf）。

验证点与预期结果：导出行恒为 5 字段且不含 bytes；库存归一化成功即取整数、
失败即回落默认且**永不抛异常**；价格与库存反向归一化恒返回字符串，绝不产出
"None"/"nan"/"inf" 这类脏值写进存档或 FORM。

打桩边界（L1）：归一化用例是纯函数、不落盘；仅 `test_save_product_容忍脏库存`
把 `listing.PRODUCTS_DIR` 打桩到 `tmp_path`，全程不发网络请求。
"""
import json
from pathlib import Path

import pytest

from ziduan import DEFAULT_STOCK, export_sku_rows, _normalize_price_str, _normalize_stock_str


def _row(**over):
    """提供一行合法的内存态 SKU 行（含空库存串），`**over` 覆盖个别字段；不落盘，仅作纯函数入参。"""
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
    """完整一行（含合成图路径、库存为空串） → 导出为存档态行 → 恰为 5 个字段且值原样，空库存被补成 DEFAULT_STOCK。"""
    rows = export_sku_rows([_row(composite="/tmp/x.jpg")])
    assert rows == [{
        "color": "黑色",
        "sku_code": "BAG-BLK",
        "price": "89.00",
        "stock": DEFAULT_STOCK,
        "composite": "/tmp/x.jpg",
    }]


def test_导出的行不含图片bytes():
    """内存态行带参考图 bytes 与 SKU 图 bytes → 导出时整体丢弃 → 输出行既无 images 也无 sku_image 键（bytes 不可 JSON 序列化）。"""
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
    """合法库存的 9 种合法形态（纯数字、整数 float、小数、全角、负数、带空格） → 逐个归一化 → 取整数结果（小数截断而非回落默认，避免库存虚增；负数原样，导出层不做业务校验）。"""
    assert export_sku_rows([_row(stock=stock)])[0]["stock"] == expected


# ── 2. 缺陷修复测试：P0-3 ──────────────────────────────────────

@pytest.mark.parametrize("stock", ["", "   ", None, "abc", "{}", "nan", "inf", "-inf"])
def test_空值或非法库存回落默认值(stock):
    """空值/无法解析（含 inf、nan）一律回落 DEFAULT_STOCK，不得抛异常。"""
    assert export_sku_rows([_row(stock=stock)])[0]["stock"] == DEFAULT_STOCK


@pytest.mark.parametrize("missing", ["color", "sku_code", "price", "stock", "composite"])
def test_缺失字段不再抛KeyError(missing):
    """逐个删掉 5 个存档字段中的某一个（参数化覆盖全部键） → 走 `.get` 默认值 → 输出仍含该键且不抛 KeyError。"""
    row = _row()
    del row[missing]
    out = export_sku_rows([row])[0]
    assert missing in out  # 键必须存在（取默认值），不能 KeyError


def test_空列表返回空列表():
    """传入空 SKU 列表（用户还没建规格） → 导出 → 返回空列表而非抛异常。"""
    assert export_sku_rows([]) == []


# ── 3. 集成：保存流程不再因脏库存整体失败 ──────────────────────

def test_save_product_容忍脏库存(tmp_path, monkeypatch):
    """真实保存链路遇到 "9999.0" 与空库存两种脏值（打桩存档目录到 tmp_path） → 落盘前经 export_sku_rows 归一化 → 两种脏值分别变成 9999 与 DEFAULT_STOCK，保存不整体失败。"""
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


# ── 4. A-1/A-2 归一化边界（2027-01-02） ────────────────────────
# 这两个函数分别是"出内存"与"入内存"两个边界的唯一收敛点，
# 分支较多且都要求"永不抛异常"，因此逐分支锁定。

@pytest.mark.parametrize("value, expected", [
    (None, ""),                 # 空值 → 空串（不能用 None 污染表单）
    ("   ", ""),                # 纯空白 → 空串
    (" 89.00 ", "89.00"),       # 字符串只 strip，保留用户输入精度
    ("89", "89"),
    (89, "89"),                 # int → 去数值形态
    (89.0, "89"),               # 整数值 float → 去 ".0"
    (66.5, "66.5"),             # 带小数 → 保留小数
    (True, ""),                 # bool 是 int 子类，必须先挡掉
    (float("nan"), ""),         # nan 不能变成字符串 "nan" 写进存档
    (float("inf"), ""),
])
def test_价格归一化恒为字符串且永不抛异常(value, expected):
    """测试场景：A-1 的 `_normalize_price_str` 逐个分支。
    验证点：任何输入都返回 str，且不产生 "nan"/"inf"/"None" 这类脏值。
    预期结果：见参数表。
    """
    out = _normalize_price_str(value)
    assert isinstance(out, str)
    assert out == expected


@pytest.mark.parametrize("value, expected", [
    (None, ""),                 # 空值 → 空串（UI 表示"未填"）
    (True, ""),                 # bool 先挡掉
    (" 12 ", "12"),             # 字符串 strip
    (12, "12"),                 # 存档态整数 → 内存态字符串
    (12.0, "12"),               # 整数值 float → 去 ".0"
    (12.5, "12.5"),             # 非整数 float → 保留小数
    (float("nan"), ""),
    (float("inf"), ""),
])
def test_库存反向归一化恒为字符串且永不抛异常(value, expected):
    """测试场景：A-2 的 `_normalize_stock_str` 逐个分支。
    验证点：读回存档时把整数库存还原为字符串，且脏值（nan/inf/None）不得进入表单。
    预期结果：见参数表。
    """
    out = _normalize_stock_str(value)
    assert isinstance(out, str)
    assert out == expected
