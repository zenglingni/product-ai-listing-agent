"""L4 契约层：锁死存档 JSON 的键名、类型与必填项。

契约范围
--------
1. `ziduan.EMPTY_PRODUCT`：stage1~stage5 五层结构，每层键位与类型硬编码在此文件里。
2. `ziduan.export_product`：完整导出 JSON（含 sku_rows 的 9 个字段、库存为整数）。
3. `listing.save_product`：商品存档只落 stage1+stage2，SKU 行是 5 字段的存档形态。
4. `listing.save_listing`：上架存档落 filled_form 与其中的 sku_matrix。

样例来源
--------
`tests/fixtures/product_archive.json` / `listing_archive.json` 的 `_source` 均为
`"代码假设"`：它们是本仓库自定义的落盘格式（非外部 provider 响应），
结构由 `ziduan.EMPTY_PRODUCT`、`ziduan.export_product`、`listing.save_product`、
`listing.save_listing` 静态读出，且未经真实用户存档交叉验证。
本文件不含任何 provider 凭证依赖，故不涉及 provider 类样例所需的
`未验证（无真实凭证）` 标注（该标注见 image / video 两个契约文件）。

关键设计：本文件的键位清单是**硬编码**的，不从 `ziduan` 反推。
这样 `EMPTY_PRODUCT` 一旦增删字段，这里就会失败——契约才有意义。

全程离线：存档目录一律重定向到 tmp_path，不写仓库 output/。
"""
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import listing
import ziduan
from ziduan import EMPTY_PRODUCT, empty_product, export_product, load_product

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SOURCE_VALUES = ["实测脱敏", "代码假设"]

# ── 硬编码的结构契约（与代码对齐前请先改契约，再改代码）──────────

PRODUCT_STAGES = ["stage1", "stage2", "stage3", "stage4", "stage5"]

STAGE1_KEYS = {
    "category", "name_zh", "name_en", "brand", "material",
    "size_l", "size_w", "size_h", "weight_g", "sku_prefix",
    "packaging", "ship_from", "ship_time", "return_policy", "company",
    "certification", "freight_template",
    "target_platform", "target_category",
    "sku_axis1_name", "sku_axis2_name", "sku_axis2_values", "pin_price_diff",
    "sku_rows",
}
STAGE1_LIST_KEYS = {"sku_axis2_values", "sku_rows"}

STAGE2_KEYS = {
    "image_impression", "title_core", "selling_points", "description",
    "use_scenes", "differentiation", "detail_page_structure", "after_sale_notes",
    "keywords_core", "keywords_longtail", "keywords_backend", "target_audience",
}
STAGE2_LIST_KEYS = {"selling_points", "use_scenes", "keywords_core",
                    "keywords_longtail", "target_audience"}

STAGE3_KEYS = {"platform", "pdd_category", "pdd"}
PDD_KEYS = {"generated", "form_generated", "filled_form", "title",
            "selling_points", "description", "keywords", "attrs", "field_values"}
PDD_ATTR_KEYS = {"风格", "闭合方式", "适用场景", "流行元素", "内里材质"}

STAGE4_KEYS = {"ratio", "sku_main_images", "detail_images"}
SKU_MAIN_IMAGE_KEYS = {"color", "workflow", "status", "image_paths", "image_urls"}
DETAIL_IMAGE_KEYS = {"workflow", "status", "image_paths", "image_urls"}

STAGE5_KEYS = {
    "script1", "script2", "script_status", "selected_images",
    "task_id1", "task_id2", "video_status", "path1", "path2", "merged_path",
    "premium_video_status", "premium_video_urls", "premium_video_paths",
}
STAGE5_LIST_KEYS = {"selected_images", "premium_video_urls", "premium_video_paths"}

# export_product 产出的 SKU 行（9 字段，库存整数）
# 内存态 SKU 行（make_sku_row 产出，stock 是 UI 传来的字符串）
SOURCE_ROW_KEYS = {"color", "sku_image", "images", "composite", "sku_code", "price", "stock"}
# export_product 产出的 SKU 行（在内存态基础上多两个计数记录字段）
EXPORTED_ROW_KEYS = SOURCE_ROW_KEYS | {"_image_count", "_sku_image_count"}
# save_product 产出的 SKU 行（5 字段，来自 export_sku_rows，库存已归一化为整数）
ARCHIVE_ROW_KEYS = {"color", "sku_code", "price", "stock", "composite"}


# ══════════════════════════════════════════════
# schema 构造
# ══════════════════════════════════════════════

def _string_fields(keys, list_keys) -> dict:
    """把键名清单转成 "{键: {type: string}}"，列表键单独给 array 类型。"""
    props = {k: {"type": "string"} for k in sorted(keys - list_keys)}
    for k in sorted(list_keys):
        props[k] = {"type": "array", "items": {"type": "string"}}
    return props


def _object(keys, props, extra_required=()) -> dict:
    """严格对象：键位封闭，不在清单内的字段视为契约漂移。"""
    return {"type": "object", "required": sorted(set(keys) | set(extra_required)),
            "properties": props, "additionalProperties": False}


def _row_schema(keys, stock_type: str) -> dict:
    """SKU 行 schema。stock 在内存态/导出态是字符串，在存档态是整数。"""
    props = {"color": {"type": "string"}, "sku_image": {"type": ["string", "null"]},
             "images": {"type": "array"}, "composite": {"type": "string"},
             "sku_code": {"type": "string"}, "price": {"type": "string"},
             "stock": {"type": stock_type}}
    if "_image_count" in keys:
        props["_image_count"] = {"type": "integer"}
        props["_sku_image_count"] = {"type": "integer"}
    return _object(keys, props)


def _stage1_schema(row_keys, stock_type: str) -> dict:
    """stage1 schema：sku_rows 的行形态由调用方决定（内存/导出/存档三态不同）。"""
    return _object(STAGE1_KEYS, {
        **_string_fields(STAGE1_KEYS, STAGE1_LIST_KEYS),
        "sku_rows": {"type": "array", "items": _row_schema(row_keys, stock_type)},
    })


def _stage2_schema(keys) -> dict:
    """stage2 schema：image_impression 是对象，且导出时会被整体丢弃。"""
    props = _string_fields(keys, STAGE2_LIST_KEYS & keys)
    if "image_impression" in keys:
        props["image_impression"] = {"type": "object"}
    return _object(keys, props)


def _product_schema(stage2_keys, row_keys, stock_type: str) -> dict:
    """完整的 stage1~stage5 schema；导出态与内存态只差 stage2 与行形态。"""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": PRODUCT_STAGES,
        "additionalProperties": False,
        "properties": {
            "stage1": _stage1_schema(row_keys, stock_type),
            "stage2": _stage2_schema(stage2_keys),
            "stage3": _object(STAGE3_KEYS, {
                "platform": {"type": "string"},
                "pdd_category": {"type": "string"},
                "pdd": _object(PDD_KEYS, {
                    "generated": {"type": "boolean"},
                    "form_generated": {"type": "boolean"},
                    "filled_form": {"type": "object"},
                    "title": {"type": "string"},
                    "selling_points": {"type": "array"},
                    "description": {"type": "string"},
                    "keywords": {"type": "array"},
                    "attrs": _object(PDD_ATTR_KEYS,
                                     {k: {"type": "string"} for k in PDD_ATTR_KEYS}),
                    "field_values": {"type": "object"},
                }),
            }),
            "stage4": _object(STAGE4_KEYS, {
                "ratio": {"type": "string"},
                "sku_main_images": {"type": "array", "items": _object(SKU_MAIN_IMAGE_KEYS, {
                    "color": {"type": "string"}, "workflow": {"type": "string"},
                    "status": {"type": "string"}, "image_paths": {"type": "array"},
                    "image_urls": {"type": "array"}})},
                "detail_images": _object(DETAIL_IMAGE_KEYS, {
                    "workflow": {"type": "string"}, "status": {"type": "string"},
                    "image_paths": {"type": "array"}, "image_urls": {"type": "array"}}),
            }),
            "stage5": _object(STAGE5_KEYS, _string_fields(STAGE5_KEYS, STAGE5_LIST_KEYS)),
        },
    }


# 内存态（EMPTY_PRODUCT / load_product 的返回）
PRODUCT_SCHEMA = _product_schema(STAGE2_KEYS, SOURCE_ROW_KEYS, "string")
# 导出态（export_product 的返回：无 image_impression，行多两个计数记录字段）
EXPORTED_SCHEMA = _product_schema(STAGE2_KEYS - {"image_impression"}, EXPORTED_ROW_KEYS, "string")

ARCHIVE_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["saved_at", "stage1", "stage2"],
    "additionalProperties": False,
    "properties": {
        "saved_at": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2} "},
        "stage1": _stage1_schema(ARCHIVE_ROW_KEYS, "integer"),
        "stage2": _stage2_schema(STAGE2_KEYS - {"image_impression"}),
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
}

LISTING_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["saved_at", "product_name", "platform", "category", "filled_form", "sku_matrix"],
    "additionalProperties": False,
    "properties": {
        "saved_at": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2} "},
        "product_name": {"type": "string"},
        "platform": {"type": "string"},
        "category": {"type": "string"},
        "filled_form": {"type": "object"},
        # 规格名（颜色/尺码等）是用户可改的动态键，故只锁 4 个固定键。
        "sku_matrix": {"type": "array", "items": {
            "type": "object",
            "required": ["规格编码", "单买价", "拼单价", "库存"],
            "properties": {"规格编码": {"type": "string"}, "单买价": {"type": "string"},
                           "拼单价": {"type": "string"}, "库存": {"type": "string"}},
            "additionalProperties": True,
        }},
        "_source": {"type": "string", "enum": SOURCE_VALUES},
    },
}


def _load(name: str) -> dict:
    """读取一份样例。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _validate(schema, instance, name: str) -> None:
    """用 Draft202012 校验，失败时把错误打全。"""
    errors = list(Draft202012Validator(schema).iter_errors(instance))
    assert errors == [], f"{name} 不符合契约 schema：{[e.message for e in errors]}"


def _product_with_row(**row_over):
    """构造一个含单个 SKU 行的完整 product。"""
    p = empty_product()
    p["stage1"]["name_zh"] = "示例手提包"
    row = ziduan.make_sku_row("黑色", "BAG")
    row.update({"images": [b"a", b"b"], "composite": "/tmp/example/x.jpg",
                "price": "89", "stock": "12"})
    row.update(row_over)
    p["stage1"]["sku_rows"] = [row]
    return p


@pytest.fixture
def archive_dirs(monkeypatch, tmp_path):
    """把商品/上架存档目录重定向到 tmp_path，避免写仓库 output/。"""
    products = tmp_path / "products"
    listings = tmp_path / "listings"
    products.mkdir()
    listings.mkdir()
    monkeypatch.setattr(listing, "PRODUCTS_DIR", products)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings)
    return products, listings


# ══════════════════════════════════════════════
# 一、EMPTY_PRODUCT 键位契约
# ══════════════════════════════════════════════

def test_EMPTY_PRODUCT的stage层级锁死():
    """测试场景：读取 ziduan.EMPTY_PRODUCT 的顶层结构。
    验证点：顶层必须恰好是 stage1~stage5 五层，不得新增/缺失。
    预期结果：键集合严格等于 {"stage1".."stage5"}。
    """
    assert set(EMPTY_PRODUCT) == set(PRODUCT_STAGES), \
        "EMPTY_PRODUCT 顶层键位是存档契约的根，增删必须显式改契约"


@pytest.mark.parametrize("stage, expected", [
    ("stage1", STAGE1_KEYS),
    ("stage2", STAGE2_KEYS),
    ("stage3", STAGE3_KEYS),
    ("stage4", STAGE4_KEYS),
    ("stage5", STAGE5_KEYS),
])
def test_每个stage的键位锁死(stage, expected):
    """测试场景：逐个 stage 比对键位清单。
    验证点：每层的键集合必须与本文件硬编码的清单完全一致。
    预期结果：集合相等，多一个或少一个都失败。
    """
    assert set(EMPTY_PRODUCT[stage]) == expected, \
        f"{stage} 键位与契约不一致：多 {set(EMPTY_PRODUCT[stage]) - expected}，" \
        f"少 {expected - set(EMPTY_PRODUCT[stage])}"


def test_stage3的pdd子结构与平台假设锁死():
    """测试场景：检查 stage3.pdd 与 pdd.attrs 的键位。
    验证点：当前实现把平台维度写死在 pdd 键内（AGENTS T2-4 待改造），
              子键位一旦变化，旧存档就会读不出表单。
    预期结果：pdd 9 个键、attrs 5 个键均严格相等。
    """
    pdd = EMPTY_PRODUCT["stage3"]["pdd"]
    assert set(pdd) == PDD_KEYS, f"pdd 键位漂移：{set(pdd) ^ PDD_KEYS}"
    assert set(pdd["attrs"]) == PDD_ATTR_KEYS, f"attrs 键位漂移：{set(pdd['attrs']) ^ PDD_ATTR_KEYS}"


def test_EMPTY_PRODUCT通过产品schema校验():
    """测试场景：把 EMPTY_PRODUCT 整体喂给产品 schema。
    验证点：空态必须合法（所有必填键都在、类型正确、无多余键）。
    预期结果：schema 校验零错误。
    """
    _validate(PRODUCT_SCHEMA, empty_product(), "EMPTY_PRODUCT")


def test_空stage4子结构键位锁死():
    """测试场景：检查 stage4 的空态细节结构。
    验证点：SKU 主图是数组、详情图是固定 4 键对象、默认比例 3:4。
    预期结果：detail_images 键集合 == 4 键，ratio == "3:4"，sku_main_images == []。
    """
    stage4 = EMPTY_PRODUCT["stage4"]
    assert set(stage4["detail_images"]) == DETAIL_IMAGE_KEYS
    assert stage4["ratio"] == "3:4", "stage4.ratio 默认值被 xiangxitu2 直接使用"
    assert stage4["sku_main_images"] == []


# ══════════════════════════════════════════════
# 二、export_product 导出契约
# ══════════════════════════════════════════════

def test_导出空商品符合导出schema():
    """测试场景：导出未填任何内容的空商品。
    验证点：导出 JSON 必须仍是完整 5 层结构，且 stage2 已丢掉 image_impression。
    预期结果：导出态 schema 零错误；stage2 无 image_impression 键。
    """
    data = json.loads(export_product(empty_product()))
    _validate(EXPORTED_SCHEMA, data, "空商品导出")
    assert "image_impression" not in data["stage2"], "导出契约：识图结果不落导出 JSON"


def test_导出SKU行字段集合锁死():
    """测试场景：导出含 1 个 SKU 行（2 张参考图、无 SKU 图）的商品。
    验证点：导出行字段固定为 9 个；bytes 必须清空并记张数；
              export_product 不做库存归一化（归一化只发生在 export_sku_rows 存档链路）。
    预期结果：键集合 == EXPORTED_ROW_KEYS；stock 仍是字符串 "12"；images == []；_image_count == 2。
    """
    data = json.loads(export_product(_product_with_row()))
    row = data["stage1"]["sku_rows"][0]

    assert set(row) == EXPORTED_ROW_KEYS, f"导出 SKU 行字段漂移：{set(row) ^ EXPORTED_ROW_KEYS}"
    assert row["stock"] == "12" and isinstance(row["stock"], str), \
        "导出保留 UI 输入的字符串库存；整数化只发生在存档链路的 export_sku_rows"
    assert row["images"] == [] and row["_image_count"] == 2, "bytes 不落盘，只记张数"
    assert row["sku_image"] is None and row["_sku_image_count"] == 0


def test_导出结果符合导出schema且可被load_product读回():
    """测试场景：导出 → 读回的完整往返。
    验证点：导出 JSON 通过导出态 schema；读回后回到内存态（含 image_impression），
              且库存原样带回 sku_rows（读回层不做类型转换）。
    预期结果：两次 schema 校验均零错误；读回 stock == "12"。
    """
    raw = export_product(_product_with_row())
    _validate(EXPORTED_SCHEMA, json.loads(raw), "导出结果")

    restored = load_product(raw)
    _validate(PRODUCT_SCHEMA, restored, "读回结果")
    assert restored["stage2"]["image_impression"] == {}, "读回后必须补空识图结果"
    assert restored["stage1"]["sku_rows"][0]["stock"] == "12", \
        "读回契约：存档里的库存原样带回 sku_rows"


def test_schema能捕获导出库存类型漂移():
    """测试场景：把导出行的 stock 从字符串改成整数 12。
    验证点：导出态契约要求 stock 为字符串（与 UI 输入一致），漂移必须被拦住。
    预期结果：至少 1 条错误，路径指向 stock。
    """
    drifted = json.loads(export_product(_product_with_row()))
    drifted["stage1"]["sku_rows"][0]["stock"] = 12

    errors = list(Draft202012Validator(EXPORTED_SCHEMA).iter_errors(drifted))
    paths = ["/".join(str(p) for p in e.absolute_path) for e in errors]
    assert errors, "stock 由字符串漂移为整数时 schema 必须失败"
    assert any("stock" in p for p in paths), f"错误路径应指向 stock，实际为 {paths}"


# ══════════════════════════════════════════════
# 三、商品存档（listing.save_product）契约
# ══════════════════════════════════════════════

def test_商品存档样例符合schema():
    """测试场景：读取商品存档脱敏样例。
    验证点：存档只有 saved_at/stage1/stage2 三个业务键，SKU 行是 5 字段存档形态。
    预期结果：schema 校验零错误，且 SKU 行键集合 == ARCHIVE_ROW_KEYS。
    """
    fixture = _load("product_archive.json")
    _validate(ARCHIVE_SCHEMA, fixture, "product_archive.json")
    assert set(fixture["stage1"]["sku_rows"][0]) == ARCHIVE_ROW_KEYS


def test_保存商品落盘结构符合存档schema(archive_dirs):
    """测试场景：用真实 save_product 落盘一个含 SKU 行的商品。
    验证点：落盘 JSON 必须符合存档 schema；只存 stage1+stage2；
              SKU 行不含 images、库存为整数、识图结果不落盘。
    预期结果：schema 零错误；顶层无 stage3/4/5；saved_at 形如 "YYYY-mm-dd HH:MM:SS"。
    """
    products, _ = archive_dirs
    path = listing.save_product(_product_with_row())
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    _validate(ARCHIVE_SCHEMA, data, "save_product 落盘")
    assert Path(path).parent == products
    assert set(data) == {"saved_at", "stage1", "stage2"}, \
        "商品存档契约：只存 stage1+stage2，stage3/4/5 不落盘"
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", data["saved_at"])
    row = data["stage1"]["sku_rows"][0]
    assert set(row) == ARCHIVE_ROW_KEYS
    assert "images" not in row and row["stock"] == 12
    assert "image_impression" not in data["stage2"], "识图结果依赖实拍图，不落盘"


def test_商品存档缺stage2时保存失败(archive_dirs):
    """测试场景：product 只有 stage1（未生成文案）就点保存。
    验证点：save_product 直接下标取 stage2，契约上要求完整 product 对象。
    预期结果：抛 KeyError('stage2')。
    """
    p = _product_with_row()
    p.pop("stage2")

    with pytest.raises(KeyError) as exc:
        listing.save_product(p)
    assert "stage2" in str(exc.value)


def test_旧存档库存为字符串时读取不校验类型(archive_dirs):
    """测试场景：读一份库存是字符串 "9999" 的历史存档。
    验证点：存档读取层不做类型/数值校验（校验在导出层与 UI 层），字符串原样返回。
    预期结果：load_product_base 读回的 stock 仍是字符串 "9999"。
    """
    products, _ = archive_dirs
    path = products / "product_legacy_20260101_000000.json"
    path.write_text(json.dumps({
        "saved_at": "2026-01-01 00:00:00",
        "stage1": {"name_zh": "旧档", "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89",
             "stock": "9999", "composite": ""},
        ]},
        "stage2": {},
    }, ensure_ascii=False), encoding="utf-8")

    row = listing.load_product_base(str(path))["stage1"]["sku_rows"][0]
    assert row["stock"] == "9999", "读取层宽容：类型校验不在这一层"
    assert row["images"] == [] and row["sku_image"] is None


# ══════════════════════════════════════════════
# 四、上架存档（listing.save_listing）契约
# ══════════════════════════════════════════════

def test_上架存档样例符合schema():
    """测试场景：读取上架存档脱敏样例。
    验证点：顶层 6 个业务键齐备；sku_matrix 行含 4 个固定键（规格名动态）。
    预期结果：schema 校验零错误。
    """
    fixture = _load("listing_archive.json")
    _validate(LISTING_SCHEMA, fixture, "listing_archive.json")
    assert set(fixture["sku_matrix"][0]) >= {"规格编码", "单买价", "拼单价", "库存"}


def test_保存上架落盘结构符合schema(archive_dirs):
    """测试场景：用真实 save_listing 落盘一次上架数据。
    验证点：落盘 JSON 符合上架 schema；filled_form 与其中的 sku_matrix 原样复制；
             文件名按 "平台_类目_时间戳" 约定。
    预期结果：schema 零错误；product_name/platform/category/sku_matrix 逐项相等。
    """
    _, listings = archive_dirs
    s3 = {
        "platform": "pdd",
        "pdd_category": "箱包皮具 > 女包 > 手提包",
        "pdd": {"filled_form": {"商品标题": "示例标题", "sku_matrix": [
            {"颜色": "黑色", "规格编码": "BAG-BLK", "单买价": "89", "拼单价": "88", "库存": "12"},
        ]}},
    }
    path = listing.save_listing(_product_with_row(), s3)
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    _validate(LISTING_SCHEMA, data, "save_listing 落盘")
    assert Path(path).parent == listings
    assert re.match(r"^pdd_箱包皮具_女包_手提包_\d{8}_\d{6}\.json$", Path(path).name), \
        f"上架存档文件名契约不匹配：{Path(path).name}"
    assert data["product_name"] == "示例手提包"
    assert data["platform"] == "pdd"
    assert data["category"] == "箱包皮具 > 女包 > 手提包"
    assert data["sku_matrix"] == s3["pdd"]["filled_form"]["sku_matrix"], \
        "sku_matrix 是从 filled_form 复制出来的冗余字段，必须保持一致"


def test_上架存档缺filled_form时落空对象(archive_dirs):
    """测试场景：stage3 存在但 AI 还没填表（filled_form 缺失）。
    验证点：存档必须用空对象兜底，不得把 None 写成 null 破坏读取方。
    预期结果：filled_form == {} 且 sku_matrix == []，schema 仍通过。
    """
    path = listing.save_listing(_product_with_row(), {"platform": "pdd", "pdd": {}})
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    _validate(LISTING_SCHEMA, data, "缺 filled_form 的上架存档")
    assert data["filled_form"] == {}
    assert data["sku_matrix"] == []
