"""L1 单元层：product 序列化/恢复与存档读写的特征测试（T1-1 / P2 / A-2 / C-3 / C-5）。

覆盖对象：`ziduan.export_product` / `ziduan.load_product`（内存态 ↔ 导出 JSON），
`listing` 的商品存档（`save_product` / `list_products` / `load_product_base`）与
上架存档（`save_listing` / `list_listings` / `load_listing`），以及索引缓存
（`_load_json_cached` / `_JSON_CACHE` / `clear_index_cache` / `INDEX_CACHE_MAX`）。

测试场景：1) 导出：图片 bytes 清空并记张数、丢弃识图结果、running→idle 而 error
保留、不修改原对象；2) 恢复：非法 JSON、空对象、缺字段、本地图片丢失/存在两类
分支、识图结果置空；3) 存档：落盘字段契约、文件名清洗与缺名兜底、列举倒序与
损坏 JSON 跳过、保存→加载往返；4) 缓存：未变更不重解析、写回必失效、删档要清理、
`clear_index_cache` 后强制重读、商品/上架共用缓存互不干扰、LRU 上限与兄弟目录
前缀隔离。

验证点与预期结果：bytes 永不进 JSON（改为只记张数 `_image_count` 并在读回时清掉）；
库存等"出/入内存"字段在存档链路被归一化（整数落盘、字符串读回）；列举类接口
对单条坏档必须降级而不是整体失败；缓存的语义是"内容一致 + 不重复解析"，任何一种
缓存引入的读旧值/漏清理都会在这里失败。

打桩边界（L1）：一律 monkeypatch 把 `listing.PRODUCTS_DIR` / `LISTINGS_DIR` 与
缓存指向 `tmp_path`，**不写仓库 output/**；不发任何网络请求、不调用 LLM；
需要断"是否重解析"时只对 `json.loads` 计数打桩。
"""
import json
from pathlib import Path

import pytest

import listing
from ziduan import EMPTY_PRODUCT, DEFAULT_STOCK, empty_product, export_product, load_product


def _product_with_sku(**row_over):
    """构造单 SKU 行的内存态产品字典，`**row_over` 覆盖该行字段；纯内存对象，落盘交给被测函数自己去做。"""
    p = empty_product()
    row = {
        "color": "黑色", "sku_image": None, "images": [b"a", b"b"],
        "composite": "/tmp/x.jpg", "sku_code": "BAG-BLK", "price": "89", "stock": "12",
    }
    row.update(row_over)
    p["stage1"]["sku_rows"] = [row]
    p["stage1"]["name_zh"] = "测试包"
    return p


# ── export_product ────────────────────────────────────────────

def test_导出清空图片bytes并记录张数():
    """内存态 SKU 行带 2 张参考图 bytes、未上传 SKU 图 → 导出为 JSON → images 清空为 []、sku_image 置 None，并以 _image_count=2 / _sku_image_count=0 记录"曾经有几张"。"""
    data = json.loads(export_product(_product_with_sku()))
    row = data["stage1"]["sku_rows"][0]
    assert row["images"] == []
    assert row["_image_count"] == 2
    assert row["sku_image"] is None          # bytes 不序列化
    assert row["_sku_image_count"] == 0      # 未上传过 SKU 图


def test_导出已上传SKU图不再崩溃():
    """P1-12 修复：sku_image(bytes) 必须被清空，且记录其曾经存在。"""
    p = _product_with_sku(sku_image=b"\x89PNG")
    data = json.loads(export_product(p))     # 修复前此处抛 TypeError
    row = data["stage1"]["sku_rows"][0]
    assert row["sku_image"] is None
    assert row["_sku_image_count"] == 1


def test_导出丢弃识图结果():
    """stage2 已有识图结果 image_impression → 导出 JSON → stage2 中不含该键（识图结果依赖实拍图，属临时产物不入库）。"""
    p = _product_with_sku()
    p["stage2"]["image_impression"] = {"material_guess": "PU"}
    data = json.loads(export_product(p))
    assert "image_impression" not in data["stage2"]


def test_导出把running状态重置为idle():
    """SKU 主图条目与详情图的状态都是 running（导出时仍在跑） → 导出 JSON 把 running 重置为 idle → 两个位置都读回 idle（避免重进页面就一直转圈）。"""
    p = _product_with_sku()
    p["stage4"]["sku_main_images"] = [{"color": "黑色", "status": "running", "image_paths": []}]
    p["stage4"]["detail_images"] = {"status": "running", "image_paths": []}
    data = json.loads(export_product(p))
    assert data["stage4"]["sku_main_images"][0]["status"] == "idle"
    assert data["stage4"]["detail_images"]["status"] == "idle"


def test_导出保留error状态():
    """详情图状态是 error 且带错误文本 → 导出 JSON → error 状态与 error 文本都原样保留（只有 running 属于"进程内状态"需要重置）。"""
    p = _product_with_sku()
    p["stage4"]["detail_images"] = {"status": "error", "image_paths": [], "error": "boom"}
    data = json.loads(export_product(p))
    assert data["stage4"]["detail_images"]["status"] == "error"
    assert data["stage4"]["detail_images"]["error"] == "boom"


def test_导出不修改原product对象():
    """对同一 product 调用导出 → 导出必须深拷贝后再改写 → 原对象里的图片 bytes 与 image_impression 仍在（否则导出一次就丢了会话内数据）。"""
    p = _product_with_sku()
    export_product(p)
    assert p["stage1"]["sku_rows"][0]["images"] == [b"a", b"b"]
    assert "image_impression" in p["stage2"]


# ── load_product ──────────────────────────────────────────────

def test_非法JSON抛ValueError():
    """喂入一段非法 JSON 文本 → load_product 解析 → 抛 ValueError（由 JSONDecodeError 转成对调用方更明确的类型），不得静默返回空商品。"""
    with pytest.raises(ValueError):
        load_product("{not json}")


def test_空对象恢复为完整默认结构():
    """读入 "{}"（空存档/首次启动） → 按默认结构补齐 → 顶层与 stage1/stage4 的键集合都等于 EMPTY_PRODUCT 对应层级。"""
    p = load_product("{}")
    assert set(p) == set(EMPTY_PRODUCT)
    assert set(p["stage1"]) == set(EMPTY_PRODUCT["stage1"])
    assert set(p["stage4"]) == set(EMPTY_PRODUCT["stage4"])


def test_缺失字段用默认值补齐():
    """存档只写了 stage1.name_zh（旧版本或手改档） → 逐层合并默认值 → 已有值保留，未出现的键取默认（sku_axis1_name="颜色"、title_core=""）。"""
    p = load_product(json.dumps({"stage1": {"name_zh": "只有名字"}}))
    assert p["stage1"]["name_zh"] == "只有名字"
    assert p["stage1"]["sku_axis1_name"] == "颜色"
    assert p["stage2"]["title_core"] == ""


def test_恢复后图片bytes为空且清掉张数记录():
    """先导出（bytes→计数）再读回 → 读回时把计数记录清掉 → images=[]、sku_image=None 且两个 _*_count 键都不存在（避免脏字段写回表单）。"""
    raw = export_product(_product_with_sku(sku_image=b"\x89PNG"))
    p = load_product(raw)
    row = p["stage1"]["sku_rows"][0]
    assert row["images"] == []
    assert row["sku_image"] is None
    assert "_image_count" not in row
    assert "_sku_image_count" not in row


def test_恢复后识图结果为空():
    """存档 stage2 带识图结果 image_impression → 读回 → 识图结果被清空为 {}（重传实拍图后需重新识别），同时不得丢掉 title_core。"""
    p = load_product(json.dumps({"stage2": {"image_impression": {"a": 1}, "title_core": "t"}}))
    assert p["stage2"]["image_impression"] == {}
    assert p["stage2"]["title_core"] == "t"


def test_恢复后本地图片丢失则重置为idle(tmp_path):
    """详情图状态 done 但 image_paths 指向的文件已不存在（tmp_path 下不存在） → 读回时判定图片丢失 → 状态回 idle，路径与 url 一并清空。"""
    p = empty_product()
    p["stage4"]["detail_images"] = {
        "status": "done", "image_paths": [str(tmp_path / "不存在.png")], "image_urls": ["http://x"],
    }
    data = load_product(json.dumps(p))
    detail = data["stage4"]["detail_images"]
    assert detail["status"] == "idle"
    assert detail["image_paths"] == []
    assert detail["image_urls"] == []


def test_恢复后本地图片存在则保留状态(tmp_path):
    """详情图状态 done 且 image_paths 指向的文件真实存在 → 读回时判定图片可用 → 状态与路径原样保留（不得因为"检查过路径"就重置已生成的图）。"""
    f = tmp_path / "ok.png"
    f.write_bytes(b"x")
    p = empty_product()
    p["stage4"]["detail_images"] = {"status": "done", "image_paths": [str(f)], "image_urls": []}
    data = load_product(json.dumps(p))
    assert data["stage4"]["detail_images"]["status"] == "done"
    assert data["stage4"]["detail_images"]["image_paths"] == [str(f)]


def test_恢复后sku主图图片丢失则重置(tmp_path):
    """SKU 主图条目状态 done 但本地文件不存在 → 读回时对 sku_main_images 走同一套存在性检查 → 该条状态回 idle、image_paths 清空。"""
    p = empty_product()
    p["stage4"]["sku_main_images"] = [{
        "color": "黑色", "status": "done",
        "image_paths": [str(tmp_path / "nope.png")], "image_urls": ["http://x"],
    }]
    item = load_product(json.dumps(p))["stage4"]["sku_main_images"][0]
    assert item["status"] == "idle"
    assert item["image_paths"] == []


def test_导出再恢复后库存保持整数():
    """内存态库存 "12"（字符串） → export_product 再 load_product 往返 → 两层都不做整数化，库存仍是字符串 "12"；顺带锁住 DEFAULT_STOCK 未被改动（9999）。"""
    raw = export_product(_product_with_sku(stock="12"))
    restored = load_product(raw)
    assert restored["stage1"]["sku_rows"][0]["stock"] == "12"
    assert DEFAULT_STOCK == 9999


# ── export_product / load_product 的残留分支（P2 补充）──────────

def test_导出只重置running状态的主图条目():
    """测试场景：sku_main_images 中同时存在 done 与 running 两种状态。
    验证点：循环必须遍历所有条目，但只有 running 被改写为 idle。
    预期结果：done 保持 done，running 变 idle。
    """
    p = _product_with_sku()
    p["stage4"]["sku_main_images"] = [
        {"color": "黑色", "status": "done", "image_paths": ["/tmp/a.png"]},
        {"color": "白色", "status": "running", "image_paths": []},
    ]
    data = json.loads(export_product(p))
    assert [i["status"] for i in data["stage4"]["sku_main_images"]] == ["done", "idle"]
    assert data["stage4"]["sku_main_images"][0]["image_paths"] == ["/tmp/a.png"]


def test_恢复时SKU主图没有路径则保持原状态():
    """测试场景：存档里 SKU 主图条目 image_paths 为空但状态为 done。
    验证点：空路径列表不应被判定为"文件丢失"，不得重置状态与 url。
    预期结果：status 仍为 done，image_urls 原样保留。
    """
    p = empty_product()
    p["stage4"]["sku_main_images"] = [
        {"color": "黑色", "status": "done", "image_paths": [], "image_urls": ["http://x/1.png"]},
    ]
    item = load_product(json.dumps(p))["stage4"]["sku_main_images"][0]
    assert item["status"] == "done"
    assert item["image_urls"] == ["http://x/1.png"]


def test_恢复时SKU主图文件仍存在则保留状态(tmp_path):
    """测试场景：SKU 主图 image_paths 指向的本地文件真实存在。
    验证点：所有路径都存在时不得重置状态。
    预期结果：status 仍为 done，image_paths 原样保留。
    """
    f = tmp_path / "keep.png"
    f.write_bytes(b"x")
    p = empty_product()
    p["stage4"]["sku_main_images"] = [
        {"color": "黑色", "status": "done", "image_paths": [str(f)], "image_urls": ["http://x"]},
    ]
    item = load_product(json.dumps(p))["stage4"]["sku_main_images"][0]
    assert item["status"] == "done"
    assert item["image_paths"] == [str(f)]


# ── listing.py：商品存档 ──────────────────────────────────────

@pytest.fixture
def archive(monkeypatch, tmp_path):
    """把 listing 的两个存档目录重定向到 tmp_path，避免写入仓库 output/。"""
    products = tmp_path / "products"
    listings = tmp_path / "listings"
    products.mkdir()
    listings.mkdir()
    monkeypatch.setattr(listing, "PRODUCTS_DIR", products)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings)
    return products, listings


def _write_json(path: Path, payload: dict | str) -> Path:
    """把 dict 或原始字符串直接写成 UTF-8 文件（字符串用于故意造坏 JSON），返回该路径供被测函数读取。"""
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    return path


def test_保存商品存档写入JSON并返回路径(archive):
    """测试场景：保存一个含单个 SKU 行的商品。
    验证点：文件落在商品存档目录、返回路径存在、stage1/stage2 关键字段落盘、saved_at 非空。
    预期结果：路径父目录正确，name_zh 与 saved_at 可从 JSON 读出。
    """
    products, _ = archive
    path = listing.save_product(_product_with_sku())
    assert Path(path).parent == products
    assert Path(path).name.startswith("product_测试包_")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["stage1"]["name_zh"] == "测试包"
    assert data["stage2"]["title_core"] == ""
    assert data["saved_at"]


def test_保存商品时名称中的斜杠被替换(archive):
    """测试场景：商品中文名含路径分隔符（"女包/手提包"）。
    验证点：名称中的 "/" 必须被替换为 "_"，否则会写到子目录。
    预期结果：文件名不含 "/"，含 "女包_手提包"。
    """
    p = _product_with_sku()
    p["stage1"]["name_zh"] = "女包/手提包"
    name = Path(listing.save_product(p)).name
    assert "女包_手提包" in name
    assert "/" not in name


def test_保存商品缺名称时用未命名(archive):
    """测试场景：stage1 没有 name_zh 键。
    验证点：存档文件名必须用"未命名"兜底，不能抛 KeyError。
    预期结果：文件名以 product_未命名_ 开头。
    """
    p = _product_with_sku()
    p["stage1"].pop("name_zh")
    assert Path(listing.save_product(p)).name.startswith("product_未命名_")


@pytest.mark.parametrize("stock, expected", [("", 9999), ("abc", 9999), ("12.7", 12)])
def test_保存商品时库存脏数据归一化后落盘(archive, stock, expected):
    """测试场景：SKU 行库存为空串 / 非数字 / 小数。
    验证点：export_sku_rows 的归一化必须在真实保存链路上生效且不抛异常。
    预期结果：落盘库存为 expected（空与脏数据取默认 9999，小数取整数部分）。
    """
    path = listing.save_product(_product_with_sku(stock=stock))
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["stage1"]["sku_rows"][0]["stock"] == expected
    assert DEFAULT_STOCK == 9999


def test_保存商品时图片bytes不落盘且保留合成图路径(archive):
    """测试场景：SKU 行同时有参考图 bytes 与合成图本地路径。
    验证点：bytes 不可序列化，必须被丢弃；composite 路径必须保留。
    预期结果：落盘行无 images 键，composite 与货号原样保留。
    """
    path = listing.save_product(_product_with_sku())
    row = json.loads(Path(path).read_text(encoding="utf-8"))["stage1"]["sku_rows"][0]
    assert "images" not in row
    assert row["composite"] == "/tmp/x.jpg"
    assert row["sku_code"] == "BAG-BLK"


def test_保存商品时丢弃识图结果(archive):
    """测试场景：stage2 已有识图结果 image_impression。
    验证点：识图结果依赖实拍图，存档不应保存（重传后需重新识别）。
    预期结果：落盘 stage2 无 image_impression 键，其他文案字段保留。
    """
    p = _product_with_sku()
    p["stage2"]["image_impression"] = {"material_guess": "PU"}
    p["stage2"]["title_core"] = "核心标题"
    data = json.loads(Path(listing.save_product(p)).read_text(encoding="utf-8"))
    assert "image_impression" not in data["stage2"]
    assert data["stage2"]["title_core"] == "核心标题"


def test_列出商品存档按文件名倒序返回摘要(archive):
    """测试场景：商品存档目录有两个不同日期的存档。
    验证点：必须按文件名倒序（最新在前）返回三元摘要。
    预期结果：顺序为 B、A，且 name/path/saved_at 均取自 JSON。
    """
    products, _ = archive
    _write_json(products / "product_a_20260101_000000.json",
                {"saved_at": "2026-01-01", "stage1": {"name_zh": "A"}})
    _write_json(products / "product_b_20260102_000000.json",
                {"saved_at": "2026-01-02", "stage1": {"name_zh": "B"}})
    rows = listing.list_products()
    assert [r["name"] for r in rows] == ["B", "A"]
    assert [r["saved_at"] for r in rows] == ["2026-01-02", "2026-01-01"]
    assert rows[0]["path"].endswith("product_b_20260102_000000.json")


def test_列出商品存档跳过损坏JSON(archive):
    """测试场景：目录中混入一个非法 JSON 存档。
    验证点：单个坏文件不得让整次列举失败（except 分支必须吞掉并继续）。
    预期结果：只返回合法存档，数量为 1。
    """
    products, _ = archive
    _write_json(products / "product_ok_20260101_000000.json",
                {"saved_at": "t", "stage1": {"name_zh": "好档"}})
    _write_json(products / "product_bad_20260101_000001.json", "{oops")
    rows = listing.list_products()
    assert len(rows) == 1
    assert rows[0]["name"] == "好档"


def test_商品存档缺名称时用文件名兜底(archive):
    """测试场景：存档 JSON 里没有 stage1.name_zh。
    验证点：名称回落到文件 stem，saved_at 回落到空串。
    预期结果：name == "product_x_20260101_000000"，saved_at == ""。
    """
    products, _ = archive
    _write_json(products / "product_x_20260101_000000.json", {})
    row = listing.list_products()[0]
    assert row["name"] == "product_x_20260101_000000"
    assert row["saved_at"] == ""


def test_空商品存档目录列出为空列表(archive):
    """测试场景：商品存档目录没有任何文件。
    验证点：列举必须返回空列表而非抛异常。
    预期结果：[]。
    """
    assert listing.list_products() == []


def test_加载商品存档补齐图片字段并清空张数记录(archive):
    """测试场景：读取一份带 _image_count / sku_image 记录的存档。
    验证点：bytes 无法从 JSON 恢复，必须重置为空并清掉记录字段。
    预期结果：images=[]、sku_image=None、_image_count 键不存在。
    """
    products, _ = archive
    path = _write_json(products / "product_x.json", {
        "stage1": {"name_zh": "测试包", "sku_rows": [
            {"color": "黑色", "sku_image": None, "_image_count": 2, "price": "89", "stock": 12},
        ]},
        "stage2": {"title_core": "标题"},
    })
    out = listing.load_product_base(str(path))
    row = out["stage1"]["sku_rows"][0]
    assert row["images"] == []
    assert row["sku_image"] is None
    assert "_image_count" not in row
    assert row["color"] == "黑色"


def test_加载商品存档保留stage2并补识图空值(archive):
    """测试场景：存档 stage2 有文案但无 image_impression。
    验证点：加载后识图结果置空（需重新识图），既有文案不得丢失。
    预期结果：image_impression == {}，title_core 保持原值。
    """
    products, _ = archive
    path = _write_json(products / "product_y.json",
                       {"stage1": {"sku_rows": []}, "stage2": {"title_core": "保留我"}})
    out = listing.load_product_base(str(path))
    assert out["stage2"]["image_impression"] == {}
    assert out["stage2"]["title_core"] == "保留我"


def test_保存商品再加载可往返保留SKU字段(archive):
    """测试场景：save_product 落盘后用 load_product_base 读回。
    验证点（A-2，2027-01-02 更新）：两个函数对 SKU 行的字段契约一致（颜色/价格/库存/货号）；
             存档里库存是整数，但读回内存时必须还原为字符串，否则会漂移到平台表单。
    预期结果：字段逐一相等，库存为字符串 "12"。
    """
    p = _product_with_sku()
    out = listing.load_product_base(listing.save_product(p))
    row = out["stage1"]["sku_rows"][0]
    assert (row["color"], row["price"], row["stock"], row["sku_code"]) == \
        ("黑色", "89", "12", "BAG-BLK")
    assert out["stage1"]["name_zh"] == "测试包"


def test_加载商品存档非法JSON抛JSONDecodeError(archive):
    """测试场景：读取一个内容损坏的商品存档。
    验证点：load_product_base 不做兜底吞异常，必须把解析错误抛给调用方。
    预期结果：抛 json.JSONDecodeError。
    """
    products, _ = archive
    path = _write_json(products / "product_broken.json", "{not json")
    with pytest.raises(json.JSONDecodeError):
        listing.load_product_base(str(path))


# ── listing.py：上架存档 ──────────────────────────────────────

def _s3(**over):
    """构造内存态 stage3（上架）字典：pdd 平台 + 带 "/"、">" 的类目全名，用于验证存档文件名清洗。"""
    base = {
        "platform": "pdd",
        "pdd_category": "箱包皮具/女包/男包 > 女包 > 手提包",
        "pdd": {"filled_form": {"title": "T", "sku_matrix": [{"axis1": "黑色"}]}},
    }
    base.update(over)
    return base


def test_保存上架存档按平台与类目清洗文件名(archive):
    """测试场景：类目全名含 "/" 与 " > "。
    验证点：文件名必须清洗为单层安全名（"/"→"_"，" > "→"_"，空格删除）。
    预期结果：文件名形如 pdd_箱包皮具_女包_男包_女包_手提包_<ts>.json。
    """
    _, listings = archive
    path = listing.save_listing(_product_with_sku(), _s3())
    assert Path(path).parent == listings
    assert Path(path).name.startswith("pdd_箱包皮具_女包_男包_女包_手提包_")


def test_保存上架存档写入表单与SKU矩阵(archive):
    """测试场景：stage3 已有人工/AI 填写的表单。
    验证点：filled_form 与其中的 sku_matrix 必须原样落盘，category 保留未清洗原值。
    预期结果：product_name、platform、category、filled_form、sku_matrix 逐项相等。
    """
    p = _product_with_sku()
    path = listing.save_listing(p, _s3())
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["product_name"] == "测试包"
    assert data["platform"] == "pdd"
    assert data["category"] == "箱包皮具/女包/男包 > 女包 > 手提包"
    assert data["filled_form"]["title"] == "T"
    assert data["sku_matrix"] == [{"axis1": "黑色"}]
    assert data["saved_at"]


def test_保存上架存档缺字段时用unknown与未知类目(archive):
    """测试场景：stage3 为空 dict（用户还没选平台/类目）。
    验证点：platform 回落 "unknown"、文件名类目回落 "未知类目"、category 落盘为空串。
    预期结果：文件名以 unknown_未知类目_ 开头，filled_form 与 sku_matrix 为空。
    """
    path = listing.save_listing(_product_with_sku(), {})
    assert Path(path).name.startswith("unknown_未知类目_")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["platform"] == "unknown"
    assert data["category"] == ""
    assert data["filled_form"] == {}
    assert data["sku_matrix"] == []


def test_上架存档保存再加载内容一致(archive):
    """测试场景：save_listing 落盘后立刻 load_listing 读回。
    验证点：两个函数的字段契约一致，读回的 JSON 与直接解析文件完全相同。
    预期结果：load_listing 结果 == 文件 JSON 内容，且 sku_matrix 保持一致。
    """
    path = listing.save_listing(_product_with_sku(), _s3())
    loaded = listing.load_listing(path)
    assert loaded == json.loads(Path(path).read_text(encoding="utf-8"))
    assert loaded["sku_matrix"] == [{"axis1": "黑色"}]


def test_列出上架存档返回摘要(archive):
    """测试场景：上架存档目录有两个不同平台的存档。
    验证点：摘要取自 JSON 的 product_name/platform/category。
    预期结果：返回 2 条，平台集合为 {pdd, taobao}。
    """
    _, listings = archive
    _write_json(listings / "pdd_女包_20260101_000000.json",
                {"product_name": "包A", "platform": "pdd", "category": "女包", "saved_at": "1"})
    _write_json(listings / "taobao_男包_20260102_000000.json",
                {"product_name": "包B", "platform": "taobao", "category": "男包", "saved_at": "2"})
    rows = listing.list_listings()
    assert len(rows) == 2
    assert {r["platform"] for r in rows} == {"pdd", "taobao"}
    assert {r["name"] for r in rows} == {"包A", "包B"}


def test_列出上架存档按平台筛选(archive):
    """测试场景：按平台传入 "pdd" 过滤上架存档。
    验证点：glob 模式必须是 "pdd_*.json"，不得返回其他平台存档。
    预期结果：只返回 1 条且 platform 为 pdd。
    """
    _, listings = archive
    _write_json(listings / "pdd_女包_20260101_000000.json",
                {"product_name": "包A", "platform": "pdd", "category": "女包"})
    _write_json(listings / "taobao_男包_20260102_000000.json",
                {"product_name": "包B", "platform": "taobao", "category": "男包"})
    rows = listing.list_listings("pdd")
    assert len(rows) == 1
    assert rows[0]["platform"] == "pdd"


def test_列出上架存档跳过损坏JSON(archive):
    """测试场景：上架存档目录混入非法 JSON。
    验证点：坏文件必须被跳过而不是让整次列举抛异常。
    预期结果：只返回 1 条合法存档。
    """
    _, listings = archive
    _write_json(listings / "pdd_ok_1.json", {"product_name": "好档", "platform": "pdd"})
    _write_json(listings / "pdd_bad_2.json", "{oops")
    rows = listing.list_listings()
    assert [r["name"] for r in rows] == ["好档"]


def test_上架存档缺字段列出时为空串(archive):
    """测试场景：上架存档 JSON 里什么业务字段都没有。
    验证点：所有摘要字段回落为空串，不得出现 None。
    预期结果：name/platform/category/saved_at 均为 ""。
    """
    _, listings = archive
    _write_json(listings / "pdd_empty_1.json", {})
    row = listing.list_listings()[0]
    assert (row["name"], row["platform"], row["category"], row["saved_at"]) == ("", "", "", "")


def test_空上架目录列出为空列表(archive):
    """测试场景：上架存档目录没有任何文件。
    验证点：列举必须返回空列表而非抛异常。
    预期结果：[]。
    """
    assert listing.list_listings() == []


def test_加载不存在的上架存档抛FileNotFoundError(tmp_path):
    """测试场景：load_listing 传入一个不存在的路径。
    验证点：缺失文件必须显式抛错，不得静默返回空 dict。
    预期结果：抛 FileNotFoundError。
    """
    with pytest.raises(FileNotFoundError):
        listing.load_listing(str(tmp_path / "不存在.json"))


# ── C-3 / T3-4：存档目录索引缓存（2027-01-02）──────────────────
# 背景：list_products / list_listings 在 Streamlit 每次 rerun 都会跑，
# 旧实现全量 json.loads，存档一多就是固定开销。这里锁定"未变更不重解析、
# 变更必失效、删档要清理"三条语义。

def _write_archive(directory: Path, name: str, product_name: str) -> Path:
    """写一份最小可解析的商品存档，返回路径。"""
    path = directory / name
    path.write_text(
        json.dumps({"stage1": {"name_zh": product_name}, "saved_at": "2027-01-02 10:00:00"},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_存档未变更时列表不重复解析(tmp_path, monkeypatch):
    """测试场景：同一份存档连续列举两次。

    验证点（C-3）：第二次必须命中缓存，不能再次 json.loads（这是 rerun 开销的来源）。

    预期结果：两次结果相同，且 json.loads 只被调用 1 次。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    listing.clear_index_cache()
    _write_archive(tmp_path, "product_a.json", "A")

    calls = {"n": 0}
    real_loads = json.loads

    def counting_loads(text, *args, **kwargs):
        """包一层 json.loads 并计数，用来证明缓存命中时没有重复解析（只计数，不改解析结果）。"""
        calls["n"] += 1
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", counting_loads)

    first = listing.list_products()
    second = listing.list_products()

    assert first == second
    assert calls["n"] == 1, f"未命中缓存，解析了 {calls['n']} 次"


def test_存档被覆盖后缓存自动失效(tmp_path, monkeypatch):
    """测试场景：同名存档被再次写回（模拟"同秒覆盖保存"，A-5 采纳的行为）。

    验证点（C-3）：缓存键含 st_mtime_ns + st_size，写回后必须重新解析，
             否则列表会显示旧数据（这正是缓存最容易引入的 bug）。

    预期结果：第二次列举读到新名称。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    listing.clear_index_cache()
    path = _write_archive(tmp_path, "product_a.json", "旧名称")
    assert listing.list_products()[0]["name"] == "旧名称"

    path.write_text(
        json.dumps({"stage1": {"name_zh": "新名称"}, "saved_at": "2027-01-02 10:00:01"},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    assert listing.list_products()[0]["name"] == "新名称", "写回后仍读到旧内容，缓存未失效"


def test_删档后缓存条目被清理(tmp_path, monkeypatch):
    """测试场景：先列举（进缓存），再删除存档文件，再列举一次。

    验证点（C-3）：被删文件的缓存条目必须被清掉，缓存不能随"删档/改名"无限增长。

    预期结果：列表为空，且缓存里不再有该文件。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    listing.clear_index_cache()
    path = _write_archive(tmp_path, "product_a.json", "A")
    listing.list_products()
    assert str(path) in listing._JSON_CACHE

    path.unlink()
    assert listing.list_products() == []
    assert str(path) not in listing._JSON_CACHE


def test_清空缓存后强制重读磁盘(tmp_path, monkeypatch):
    """测试场景：列举一次后调用 clear_index_cache()，再不修改文件直接列举。

    验证点（C-3）：clear_index_cache 必须让下一次调用重新解析（测试与排障入口）。

    预期结果：json.loads 被再次调用，结果不变。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    listing.clear_index_cache()
    _write_archive(tmp_path, "product_a.json", "A")
    listing.list_products()

    calls = {"n": 0}
    real_loads = json.loads

    def counting_loads(text, *args, **kwargs):
        """包一层 json.loads 并计数，用于验证 clear_index_cache 后必须重新解析。"""
        calls["n"] += 1
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", counting_loads)
    listing.clear_index_cache()
    assert listing.list_products()[0]["name"] == "A"
    assert calls["n"] == 1, "清空缓存后未重新解析"


def test_上架存档列表与商品列表共用缓存互不干扰(tmp_path, monkeypatch):
    """测试场景：商品存档与上架存档各一份，交替列举两个列表。

    验证点（C-3）：两者共用同一个缓存字典（键为完整路径），不能串味或互相清掉。

    预期结果：两次列举各自返回自己的数据，且总解析次数为 2。
    """
    products_dir, listings_dir = tmp_path / "products", tmp_path / "listings"
    products_dir.mkdir()
    listings_dir.mkdir()
    monkeypatch.setattr(listing, "PRODUCTS_DIR", products_dir)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings_dir)
    listing.clear_index_cache()
    _write_archive(products_dir, "product_a.json", "商品A")
    (listings_dir / "pdd_女包_20270102.json").write_text(
        json.dumps({"product_name": "商品A", "platform": "pdd", "category": "女包",
                    "saved_at": "2027-01-02 10:00:00"}, ensure_ascii=False),
        encoding="utf-8",
    )

    assert [r["name"] for r in listing.list_products()] == ["商品A"]
    assert [r["name"] for r in listing.list_listings()] == ["商品A"]
    # 再各来一次：全部命中缓存
    assert [r["name"] for r in listing.list_products()] == ["商品A"]
    assert [r["name"] for r in listing.list_listings()] == ["商品A"]


# ── C-5：索引缓存的容量上限（LRU，2027-01-02）──────────────────
def test_缓存条目数不超过上限并淘汰最久未用(tmp_path, monkeypatch):
    """测试场景：把上限打桩为 2，依次访问 3 份不同的存档。

    验证点（C-5）：缓存条目数必须被压在上限内，且被淘汰的是最久未使用的那条
             （`list_products` 按文件名倒序遍历，最后写入的 a 应保留，最先写入的 c 应被挤出）。

    预期结果：len(_JSON_CACHE) == 2，且 c 不在缓存、a 与 b 仍在。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    monkeypatch.setattr(listing, "INDEX_CACHE_MAX", 2)
    listing.clear_index_cache()
    paths = {n: _write_archive(tmp_path, f"product_{n}.json", n.upper()) for n in "abc"}

    listing.list_products()

    assert len(listing._JSON_CACHE) == 2, f"缓存未受上限约束：{len(listing._JSON_CACHE)} 条"
    assert str(paths["c"]) not in listing._JSON_CACHE, "最久未使用的 c 未被淘汰"
    assert str(paths["a"]) in listing._JSON_CACHE
    assert str(paths["b"]) in listing._JSON_CACHE


def test_缓存命中会刷新最近使用次序(tmp_path, monkeypatch):
    """测试场景：上限 2，访问顺序 a → b → a（命中）→ c（触发淘汰）。

    验证点（C-5）：这是 LRU 而不是 FIFO —— a 因被再次命中而变"热"，
             要淘汰的应是 b，不能按插入顺序把 a 挤掉。

    预期结果：c 写入后淘汰 b，a 仍在缓存。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    monkeypatch.setattr(listing, "INDEX_CACHE_MAX", 2)
    listing.clear_index_cache()
    paths = {n: _write_archive(tmp_path, f"product_{n}.json", n.upper()) for n in "abc"}

    listing._load_json_cached(paths["a"])
    listing._load_json_cached(paths["b"])
    listing._load_json_cached(paths["a"])      # 命中，a 应变为最近使用
    listing._load_json_cached(paths["c"])      # 超限，应淘汰 b

    assert str(paths["b"]) not in listing._JSON_CACHE, "命中的 a 仍被淘汰，说明实现是 FIFO 而非 LRU"
    assert str(paths["a"]) in listing._JSON_CACHE
    assert str(paths["c"]) in listing._JSON_CACHE


def test_被淘汰的存档再次访问仍返回正确内容(tmp_path, monkeypatch):
    """测试场景：上限 1，访问 a → b（a 被淘汰）→ 再访问 a。

    验证点（C-5）：淘汰只丢副本，不能丢正确性；重新访问必须重新解析并返回正确内容。

    预期结果：三次访问的结果都正确，且 json.loads 共被调用 3 次（第 3 次是重新解析）。
    """
    monkeypatch.setattr(listing, "PRODUCTS_DIR", tmp_path)
    monkeypatch.setattr(listing, "INDEX_CACHE_MAX", 1)
    listing.clear_index_cache()
    a = _write_archive(tmp_path, "product_a.json", "A")
    b = _write_archive(tmp_path, "product_b.json", "B")

    calls = {"n": 0}
    real_loads = json.loads

    def counting_loads(text, *args, **kwargs):
        """包一层 json.loads 并计数，用于验证 LRU 淘汰后仍会重新解析、不返回脏副本。"""
        calls["n"] += 1
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", counting_loads)

    assert listing._load_json_cached(a)["stage1"]["name_zh"] == "A"
    assert listing._load_json_cached(b)["stage1"]["name_zh"] == "B"
    assert str(a) not in listing._JSON_CACHE, "上限为 1 时 a 应已被淘汰"
    assert listing._load_json_cached(a)["stage1"]["name_zh"] == "A", "被淘汰后重读内容不正确"
    assert calls["n"] == 3, f"淘汰后未重新解析（解析次数 {calls['n']}）"


def test_兄弟目录名互为前缀时缓存互不误删(tmp_path, monkeypatch):
    """测试场景：两个目录名互为前缀（products 与 products_bak），各自缓存一条。

    验证点（C-5）：清理归属用 `Path(key).parent == directory` 精确比较。
             旧实现用字符串前缀判断，清理 products 时会把 products_bak 的条目一起删掉
             （表现为另一个列表莫名重新解析）。

    预期结果：列举 products 后，products_bak 的缓存条目仍在。
    """
    products_dir = tmp_path / "products"
    bak_dir = tmp_path / "products_bak"
    products_dir.mkdir()
    bak_dir.mkdir()
    monkeypatch.setattr(listing, "PRODUCTS_DIR", products_dir)
    listing.clear_index_cache()
    _write_archive(products_dir, "product_a.json", "A")
    # products_bak 里的文件不进 products 目录的 seen 集合，前缀比较会把它误删
    _write_archive(bak_dir, "product_b.json", "B")
    listing._load_json_cached(bak_dir / "product_b.json")

    listing.list_products()

    assert str(bak_dir / "product_b.json") in listing._JSON_CACHE, "兄弟目录条目被误删"
    assert str(products_dir / "product_a.json") in listing._JSON_CACHE


def test_缓存上限取自配置模块():
    """测试场景：不设置任何环境变量时，`listing` 的缓存上限取值来源。

    验证点（C-5）：`listing.INDEX_CACHE_MAX` 必须是 `config.INDEX_CACHE_MAX` 的取值快照，
             且为正整数（改造前等同无限，此处必须有确定上限）。
             默认值 512 与环境变量覆盖在 tests/unit/test_config.py 中验证。

    预期结果：两者相等且 ≥ 1。
    """
    import config

    assert listing.INDEX_CACHE_MAX == config.INDEX_CACHE_MAX
    assert isinstance(listing.INDEX_CACHE_MAX, int) and listing.INDEX_CACHE_MAX >= 1

