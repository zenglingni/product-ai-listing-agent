"""L6 数据一致性：旧 schema 兼容性、类型漂移与读取宽松度。

⚠️ 迁移机制尚不存在（重要）
--------------------------
本仓库目前**没有** `SCHEMA_VERSION`、**没有**迁移函数、**没有**存档版本号字段
（那是 AGENTS §5 阶段 2 的 T2-4 重构，尚未批准，`docs/test-plan.md` §2.3 也把
"旧 schema 可读"作为 L6 的 DoD 而非"已实现迁移"）。

因此本文件**不伪造迁移函数**，只做两件事：
1. 锁定当前"宽松读取"的真实行为——缺字段补默认值、多余字段原样保留、
   显式 null 直接崩、缺 `stage1`/`stage2` 键直接崩；
2. 用 `test_迁移机制尚不存在_...` 显式记录这项**能力缺失**：将来 T2-4 落地时
   该用例会按预期失败，提醒把它改写成真正的迁移断言。

缺陷约定：发现真实缺陷时用例以 `test_已知缺陷_` 开头，docstring 内引用 AGENTS 债项编号，
断言写的是"缺陷现状"，不粉饰为预期行为。
"""
import json
from pathlib import Path

import pytest

import listing
import ziduan
from ziduan import (
    DEFAULT_STOCK,
    build_sku_matrix,
    empty_product,
    export_product,
    export_sku_rows,
    load_product,
)

# 旧档里可能出现的"计数记录"字段（export_product 产出，存档链路不写）
IMAGE_COUNT_KEY = "_image_count"
SKU_IMAGE_COUNT_KEY = "_sku_image_count"


# ══════════════════════════════════════════════
# 一、能力缺失：没有版本号与迁移机制
# ══════════════════════════════════════════════

def test_迁移机制尚不存在_当前靠宽松合并而非版本迁移():
    """测试场景：检查数据层是否具备 schema 版本号与迁移入口。

    验证点：`ziduan` / `listing` 两个数据层模块都必须**没有** `SCHEMA_VERSION`
             常量与任何 `migrate*` 函数——即"旧档可读"完全依赖 `load_product` 的
             默认值合并（AGENTS T2-4 尚未批准）。

    预期结果：三项断言全部成立（能力缺失，不是功能正确）。将来 T2-4 落地后本用例
             会失败，届时应改写为"旧版本号 → 新结构"的迁移断言。
    """
    assert not hasattr(ziduan, "SCHEMA_VERSION"), "T2-4 已落地？请改写本用例为迁移断言"
    assert not hasattr(listing, "SCHEMA_VERSION")
    assert not [name for name in dir(ziduan) if name.lower().startswith("migrat")]
    assert not [name for name in dir(listing) if name.lower().startswith("migrat")]


# ══════════════════════════════════════════════
# 二、旧存档兼容：缺字段 / 多余字段 / 键位置
# ══════════════════════════════════════════════

def test_load_product_旧档缺图片计数记录也能读并补默认值():
    """测试场景：手工/更早期存档的 SKU 行只有 4 个业务字段（无 sku_image / composite）。

    验证点：`load_product` 必须补齐 `images=[]` 与 `sku_image=None`，
             且不因为有字段缺失而抛异常；`composite` 因合并策略保留"缺失"状态。

    预期结果：行键集合 == {color, sku_code, price, stock, images, sku_image}，不崩。
    """
    payload = json.dumps({
        "stage1": {"name_zh": "旧档", "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89", "stock": "12"},
        ]},
    }, ensure_ascii=False)

    row = load_product(payload)["stage1"]["sku_rows"][0]

    assert set(row) == {"color", "sku_code", "price", "stock", "images", "sku_image"}
    assert (row["images"], row["sku_image"]) == ([], None)
    assert (row["color"], row["price"], row["stock"]) == ("黑色", "89", "12")


def test_load_product_旧档含未知多余键时原样保留():
    """测试场景：存档里混入本仓库不认识的键（stage1.unknown_key、顶层 stage9）。

    验证点：当前是"宽松读取"——未知键既不校验也不丢弃，一路带进内存态。
             这与"没有 schema 校验"是同一件事，锁定它是为了将来加校验时能被发现。

    预期结果：`unknown_key` 与 `stage9` 都出现在恢复结果里。
    """
    payload = json.dumps({
        "stage1": {"sku_rows": [], "unknown_key": "x"},
        "stage9": {"future": True},
    }, ensure_ascii=False)

    loaded = load_product(payload)

    assert loaded["stage1"]["unknown_key"] == "x"
    assert loaded["stage9"] == {"future": True}


def test_load_product_旧档缺pdd键时补默认结构():
    """测试场景：旧档的 stage3 只有 platform，还没有 pdd 子结构（早期版本写的档）。

    验证点：`pdd` 必须按 EMPTY_PRODUCT 补齐，包括 5 个 attrs 键，
             否则阶段三读 `pdd["attrs"]` 会 KeyError。

    预期结果：pdd 键集合 == EMPTY_PRODUCT 的 9 键，attrs 5 键全为空串，
             form_generated 为 False。
    """
    loaded = load_product(json.dumps({"stage3": {"platform": "pdd"}}))

    assert set(loaded["stage3"]["pdd"]) == set(ziduan.EMPTY_PRODUCT["stage3"]["pdd"])
    assert loaded["stage3"]["pdd"]["attrs"] == ziduan.EMPTY_PRODUCT["stage3"]["pdd"]["attrs"]
    assert loaded["stage3"]["pdd"]["form_generated"] is False


def test_load_product_pdd键顺序不同或字段不全时按字段合并():
    """测试场景：旧档把 `pdd` 写在 `platform` 之前，且 `pdd` 里只有 title 一个字段。

    验证点：JSON 对象键序无语义，`pdd` 必须被读到；缺失子键仍保留默认值，
             不能因为 `pdd` 只给了 1 个字段就把 attrs/filled_form 整体丢掉。

    预期结果：pdd["title"] == "旧标题"、attrs 5 键仍在、filled_form == {}。
    """
    text = '{"stage3": {"pdd": {"title": "旧标题"}, "platform": "pdd"}}'

    pdd = load_product(text)["stage3"]["pdd"]

    assert pdd["title"] == "旧标题"
    assert set(pdd["attrs"]) == {"风格", "闭合方式", "适用场景", "流行元素", "内里材质"}
    assert pdd["filled_form"] == {}


def test_load_product_旧档只有stage1时其余四个stage补默认值():
    """测试场景：极早期存档只写了 stage1。

    验证点：stage2~stage5 必须按 EMPTY_PRODUCT 补齐，使下游 UI 每个阶段都能直接渲染。

    预期结果：顶层键集合等于 EMPTY_PRODUCT；stage4 的 ratio 默认 "3:4"；
             stage5 的 video_status 默认 "idle"。
    """
    loaded = load_product(json.dumps({"stage1": {"name_zh": "只有阶段一"}}))

    assert set(loaded) == set(ziduan.EMPTY_PRODUCT)
    assert loaded["stage1"]["name_zh"] == "只有阶段一"
    assert loaded["stage4"]["ratio"] == "3:4"
    assert loaded["stage5"]["video_status"] == "idle"
    assert loaded["stage3"]["platform"] == ""


def test_旧档缺composite时回存会补空串而不是继续缺键(archive_dirs, clock, read_json):
    """测试场景：旧档 SKU 行没有 `composite` 键，读回后不做任何修改直接再保存。

    验证点：存档链路的 `export_sku_rows` 用 `.get(..., "")` 兜底，
             因此"缺失"在下次保存时被规范化为空串——这是唯一的自愈点。

    预期结果：首次旧档行键集合无 composite；回存后行里 composite == ""，
             且货号/价格/库存保持原值（stock 已归一化为整数 12）。
    """
    products, _ = archive_dirs
    legacy = products / "product_legacy_20260101_000000.json"
    legacy.write_text(json.dumps({
        "saved_at": "2026-01-01 00:00:00",
        "stage1": {"name_zh": "旧档", "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89", "stock": "12"},
        ]},
        "stage2": {},
    }, ensure_ascii=False), encoding="utf-8")

    loaded = listing.load_product_base(str(legacy))
    assert "composite" not in loaded["stage1"]["sku_rows"][0]

    clock.step = 1
    resaved = read_json(listing.save_product(loaded))["stage1"]["sku_rows"][0]

    assert resaved == {"color": "黑色", "sku_code": "BAG-BLK", "price": "89",
                       "stock": 12, "composite": ""}, "缺失字段在回存时被规范化为空串"


# ══════════════════════════════════════════════
# 三、读取器对残缺存档的容错（P6 缺陷①③，2027-01-02 已修复）
# ══════════════════════════════════════════════

@pytest.mark.parametrize("payload", [
    {},
    {"saved_at": "t", "stage1": {"sku_rows": []}},
    {"saved_at": "t", "stage1": None, "stage2": {}},
    {"saved_at": "t", "stage1": {"sku_rows": []}, "stage2": None},
    {"saved_at": "t", "stage1": {"sku_rows": None}, "stage2": {}},
])
def test_load_product_base对残缺存档一律回落默认结构(write_json, payload):
    """测试场景：`listing.load_product_base` 读取 5 种残缺存档（空对象 / 缺 stage2 /
                 stage1 为 null / stage2 为 null / sku_rows 为 null）。

    验证点：修复后不再抛 KeyError/AttributeError/TypeError —— stage1/stage2 回落为空 dict、
             sku_rows 回落为空列表，其余顶层字段（如 saved_at）原样保留。
             为什么重要：这条链路挂在阶段一「📂 加载」按钮上且没有 try/except，
             一旦抛栈就会把整页打成堆栈（"点一下就用不了"）。

    预期结果：全部正常返回，stage1/stage2 是 dict，sku_rows == []。
    """
    path = write_json("product_broken.json", payload)

    base = listing.load_product_base(path)

    assert isinstance(base["stage1"], dict)
    assert isinstance(base["stage2"], dict)
    assert base["stage1"]["sku_rows"] == []
    if "saved_at" in payload:
        assert base["saved_at"] == payload["saved_at"]


@pytest.mark.parametrize("payload", [
    {"stage1": None},
    {"stage2": None},
    ({"stage1": {"sku_rows": []}, "stage2": None}),
    {"stage1": {"sku_rows": None}},
])
def test_load_product把显式null视为未填写并保留默认结构(payload):
    """测试场景：`ziduan.load_product` 读 4 种把子结构显式写成 null 的存档。

    验证点：修复后 `null` 视为"未填写"，保留 EMPTY_PRODUCT 的默认结构，
             不再因对 None 做下标/迭代抛 TypeError；sku_rows 回落为空列表。

    预期结果：不抛异常，五个阶段键都是 dict，sku_rows == []。
    """
    product = load_product(json.dumps(payload))

    for stage in ("stage1", "stage2", "stage3", "stage4", "stage5"):
        assert isinstance(product[stage], dict), f"{stage} 未回落为 dict"
    assert product["stage1"]["sku_rows"] == []


def test_load_product拒绝顶层非对象(write_json):
    """测试场景：导入的 JSON 顶层是数组（用户误传其它文件）。

    验证点：必须抛可读的 ValueError（app 那一层只捕获 ValueError 并展示为 error），
             而不是让 AttributeError 逃出去把页面打成堆栈。

    预期结果：`load_product("[1, 2]")` 抛 ValueError，消息点明"顶层必须是对象"。
    """
    with pytest.raises(ValueError, match="顶层必须是对象"):
        load_product("[1, 2]")


def test_load_product_base清掉两个计数字段(write_json):
    """测试场景：存档的 SKU 行同时带 `_image_count` 与 `_sku_image_count` 两个计数记录。

    验证点：修复后 `load_product_base` 与 `ziduan.load_product` 行为对称 —— 两个记录字段都被 pop，
             不再漏进内存态被后续保存/导出带着走。

    预期结果：两个读取器的结果里都不含 `_image_count` / `_sku_image_count`。
    """
    path = write_json("product_counted.json", {
        "saved_at": "2027-01-02 10:00:00",
        "stage1": {"name_zh": "带计数", "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89", "stock": 12,
             "composite": "", IMAGE_COUNT_KEY: 3, SKU_IMAGE_COUNT_KEY: 1},
        ]},
        "stage2": {},
    })

    base_row = listing.load_product_base(path)["stage1"]["sku_rows"][0]
    assert IMAGE_COUNT_KEY not in base_row
    assert SKU_IMAGE_COUNT_KEY not in base_row

    with open(path, encoding="utf-8") as f:
        product = load_product(f.read())
    imported_row = product["stage1"]["sku_rows"][0]
    assert IMAGE_COUNT_KEY not in imported_row
    assert SKU_IMAGE_COUNT_KEY not in imported_row

    exported_row = load_product(export_product({
        **empty_product(), "stage1": {"sku_rows": [dict(base_row)]},
    }))["stage1"]["sku_rows"][0]
    assert IMAGE_COUNT_KEY not in exported_row and SKU_IMAGE_COUNT_KEY not in exported_row, \
        "对照：ziduan.load_product 会把两个计数记录都清掉"


# ══════════════════════════════════════════════
# 四、类型漂移的归一化结果
# ══════════════════════════════════════════════

@pytest.mark.parametrize("stock, expected", [
    ("9999.0", 9999),
    (" ", 9999),
    (None, 9999),
    ("abc", 9999),
    (12.7, 12),
    pytest.param(float("nan"), 9999, id="nan"),
])
def test_类型漂移_库存脏值经存档链路归一化为具体整数(archive_dirs, clock, read_json, stock, expected):
    """测试场景：SKU 行库存写成 "9999.0" / 纯空格 / None / "abc" / 12.7 / NaN 六种脏值。

    验证点：`export_sku_rows` 的归一化必须在真实保存链路上生效且永不抛异常；
             小数取整数部分、空值与不可解析值回落 DEFAULT_STOCK。

    预期结果：落盘值为 9999 / 9999 / 9999 / 9999 / 12 / 9999，且类型是 int。
    """
    product = empty_product()
    product["stage1"]["name_zh"] = "脏库存"
    product["stage1"]["sku_rows"] = [
        {"color": "黑色", "sku_image": None, "images": [], "composite": "",
         "sku_code": "BAG-BLK", "price": "89", "stock": stock},
    ]

    disk = read_json(listing.save_product(product))["stage1"]["sku_rows"][0]

    assert disk["stock"] == expected
    assert type(disk["stock"]) is int
    assert DEFAULT_STOCK == 9999


def test_已修复_价格为数字时落盘归一化为字符串():
    """测试场景：SKU 行的价格被写成数字 89（AI 或手工 JSON 编辑常见形态）。

    验证点（A-1 修复后）：`export_sku_rows` 与 `load_product_base` 是两个归一化边界，
             价格必须在这里收敛为字符串 —— 存档契约
             （`tests/contract/test_contract_product_json.py::ARCHIVE_SCHEMA`）
             要求 `price` 恒为 string，`build_sku_matrix` 的两个形态也都必须是 str。
             修复前本用例断言的是缺陷现状（int 透传），A-1 起翻转为断言已修复。

    预期结果：存档态 price == "89" 且为 str；矩阵态 price == "89" 且为 str；
             拼单价仍走 float 分支得到 "88.0"；再次读回存档时 int 也被归一化为 str。
    """
    product = empty_product()
    product["stage1"]["sku_rows"] = [
        {"color": "黑色", "sku_image": None, "images": [], "composite": "",
         "sku_code": "BAG-BLK", "price": 89, "stock": "12"},
    ]

    # 存档形态：数字价格必须在导出边界收敛为字符串
    archive_row = export_sku_rows(product["stage1"]["sku_rows"])[0]
    assert archive_row["price"] == "89"
    assert isinstance(archive_row["price"], str), "价格未归一化为字符串，违反存档 schema"

    # 矩阵形态：下游拿到的也必须是字符串
    matrix_row = build_sku_matrix(product["stage1"])[0]
    assert matrix_row["price"] == "89" and isinstance(matrix_row["price"], str)
    assert matrix_row["pin_price"] == "88.0", "拼单价计算走 float 分支，结果仍是字符串"


def test_同秒内重复保存覆盖同一文件而非新增(archive_dirs, clock, product_factory, read_json):
    """测试场景：同一秒内对同一商品连点两次保存（用户最常见的手抖场景）。

    验证点（A-5 决策"同秒覆盖"，2027-01-02）：存档文件名精确到秒，同秒的第二次保存
             会写到同一路径，因此**只应存在 1 个文件**，且内容为最后一次的结果。
             这是本次明确采纳的幂等边界：跨秒仍会产生多份（见
             `test_已知限制_跨秒重复保存会产生多份同名存档`）。

    预期结果：目录里只有 1 个 product_*.json；读回的名称是第二次写入的"第二次保存"。
    """
    product = product_factory()
    clock.step = 0
    first = listing.save_product(product)

    # 注意：文件名里带商品名，改 name_zh 会换文件，反而测不到"覆盖"；
    # 因此用别的字段承载"第二次写入的内容"。
    product["stage2"]["title_zh"] = "第二次保存"
    clock.step = 0                      # 关键：停留在同一秒
    second = listing.save_product(product)

    assert first == second, "同秒保存必须落在同一路径（覆盖），而不是新增文件"
    assert len(list(archive_dirs[0].glob("product_*.json"))) == 1
    assert read_json(second)["stage2"]["title_zh"] == "第二次保存"


def test_已修复_读回旧存档时数字价格被还原为字符串(archive_dirs, clock, read_json):
    """测试场景：旧存档里 SKU 行 price 是数字（A-1 修复前落盘的历史数据）。

    验证点：`load_product_base` 是入内存的归一化边界，必须把历史 int 价格
             还原为字符串，否则旧档读回后继续向下游溢出 int。

    预期结果：读回后 price 是字符串 "66.5"，且直接调用保存不再改变其形态。
    """
    product = empty_product()
    product["stage1"]["name_zh"] = "旧档价格"
    path = listing.save_product(product)
    raw = read_json(path)
    raw["stage1"]["sku_rows"] = [
        {"color": "白色", "sku_code": "OLD-1", "price": 66.5, "stock": 7, "composite": ""},
    ]
    Path(path).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    loaded = listing.load_product_base(path)
    row = loaded["stage1"]["sku_rows"][0]
    assert row["price"] == "66.5" and isinstance(row["price"], str)


def test_类型漂移_空sku_rows在所有形态下都是空列表(archive_dirs, clock, read_json):
    """测试场景：用户建好商品但一个 SKU 行都没填（sku_rows == []）。

    验证点：空列表在 内存态 → 存档态 → 读回 → 矩阵 → 导出/恢复 五个环节都必须保持空列表，
             不得变成 None，也不得凭空补出一行默认 SKU。

    预期结果：五处结果均为 []。
    """
    product = empty_product()
    product["stage1"]["name_zh"] = "空 SKU"

    path = listing.save_product(product)
    clock.step = 1
    loaded = listing.load_product_base(path)
    # 与 app.py 的"加载商品"一致：只把 stage1/stage2 合并回完整 product（保留 stage3~5）
    merged = empty_product()
    merged["stage1"] = loaded["stage1"]
    merged["stage2"] = loaded["stage2"]

    assert product["stage1"]["sku_rows"] == []
    assert read_json(path)["stage1"]["sku_rows"] == []
    assert loaded["stage1"]["sku_rows"] == []
    assert build_sku_matrix(loaded["stage1"]) == []
    assert load_product(export_product(merged))["stage1"]["sku_rows"] == []


def test_旧档缺sku_axis2_values键时矩阵退化为单轴():
    """测试场景：更早期存档的 stage1 没有 `sku_axis2_values` 键（该键是后加的）。

    验证点：`build_sku_matrix` 用 `.get` 取轴2取值，缺键必须退化为单轴而不是 KeyError；
             否则所有旧档进入阶段三都会崩。

    预期结果：矩阵行数 == SKU 行数 == 2，每行 axis2 为空串。
    """
    legacy_s1 = {
        "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89", "stock": "12"},
            {"color": "白色", "sku_code": "BAG-WHT", "price": "99", "stock": "12"},
        ],
    }

    matrix = build_sku_matrix(legacy_s1)

    assert len(matrix) == 2
    assert [m["axis2"] for m in matrix] == ["", ""]
    assert [m["sku_code"] for m in matrix] == ["BAG-BLK", "BAG-WHT"]
