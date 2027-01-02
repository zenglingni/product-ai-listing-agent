"""L6 数据一致性：商品存档的往返无损性与保存幂等性。

被测链路（跨操作，不测单函数内部）
--------------------------------
1. `listing.save_product` → `listing.load_product_base` → 再 `listing.save_product`
   —— 两次落盘 JSON 必须逐字段相等（仅 `saved_at` 时间戳允许不同）。
2. `ziduan.export_product` → `json.dumps/loads` → `ziduan.load_product`
   —— 差异路径集合必须**恰好**等于契约约定的丢失项，多一条都说明有静默丢数据。
3. 同一 product 连续保存 —— 同秒覆盖（幂等）/ 跨秒新增（已登记缺陷）。

与其它层的分工：`tests/unit/test_product_io.py` 锁单函数分支，
`tests/contract/test_contract_product_json.py` 锁 JSON 键位 schema，
本文件只锁「多次操作串起来之后数据还在不在、能不能原样回来」。
"""
import json
from pathlib import Path

import listing
from ziduan import DEFAULT_STOCK, build_sku_matrix, export_product, load_product

# 导出/恢复链路上「按契约允许丢失」的字段，见 ziduan.export_product 的 docstring
ALLOWED_LOSS_NOTE = "images(bytes) / sku_image(bytes) / image_impression / 本地文件失效的 stage4 图状态"


# ══════════════════════════════════════════════
# 一、存档往返：save → load → save
# ══════════════════════════════════════════════

def test_存档往返_两次落盘的逐字段差异仅为时间戳(archive_dirs, clock, product_factory, read_json, field_diff):
    """测试场景：一个五阶段都填过的商品，保存后读回再保存一次（两次保存跨秒，落在不同文件）。

    验证点：两条链路对 stage1/stage2 的落盘形态必须完全一致，除 `saved_at` 外零差异；
             若读回时悄悄丢了字段或改了类型，差异列表会立刻非空。

    预期结果：两个 JSON 都真实存在且不同名，去掉 `saved_at` 后 `field_diff` 返回 []。
    """
    product = product_factory(
        stage2={"image_impression": {"material_guess": "PU"}, "title_core": "标题"},
        stage3={"platform": "pdd"},
        stage5={"script1": "脚本1"},
    )

    first = listing.save_product(product)
    clock.step = 1                                  # 跨一秒，确保落到另一个文件
    restored = listing.load_product_base(first)
    second = listing.save_product(restored)

    assert Path(first) != Path(second)
    assert Path(first).exists() and Path(second).exists()

    left = read_json(first)
    right = read_json(second)
    assert left.pop("saved_at") != right.pop("saved_at"), "两次保存的时间戳本就不同，需显式剔除"
    assert field_diff(left, right) == []


def test_存档往返_约定允许丢失的字段确实丢失(archive_dirs, clock, product_factory, read_json):
    """测试场景：商品含实拍图 bytes、SKU 预览图 bytes、识图结果，以及 stage3/4/5 数据。

    验证点：存档只保留 stage1+stage2；下列字段必须按约定丢失（而不是"碰巧没测到"）：
             ① `sku_rows[].images` → []；② `sku_rows[].sku_image` → None；
             ③ `stage2.image_impression` → {}；④ stage3/4/5 整体不落盘、读回也不存在。

    预期结果：四项逐一命中，且 `composite` 路径与文案字段**不**丢失（对照组）。
    """
    product = product_factory(
        stage2={"image_impression": {"material_guess": "PU"}, "title_core": "标题"},
        stage3={"platform": "pdd"},
        stage4={"detail_images": {"workflow": "xiangxitu", "status": "done",
                                  "image_paths": ["/tmp/a.png"], "image_urls": []}},
        stage5={"script1": "脚本1"},
    )
    original_row = product["stage1"]["sku_rows"][0]
    assert original_row["images"] == [b"\x89PNG-first", b"\x89PNG-second"]
    assert original_row["sku_image"] == b"\x89PNG-sku"

    loaded = listing.load_product_base(listing.save_product(product))
    row = loaded["stage1"]["sku_rows"][0]

    assert sorted(loaded) == ["saved_at", "stage1", "stage2"], \
        "商品存档契约：只存 stage1+stage2，stage3/4/5 不落盘（故读回也不该有）"
    assert row["images"] == [], "bytes 无法序列化，读回按约定重置为空列表"
    assert row["sku_image"] is None, "bytes 无法序列化，读回按约定重置为 None"
    assert loaded["stage2"]["image_impression"] == {}, \
        "识图结果依赖实拍图，读回按约定清空（需用户重传后重新识图）"
    # 对照组：这些字段不该丢
    assert row["composite"] == "/tmp/ref/black.jpg"
    assert loaded["stage2"]["title_core"] == "标题"
    assert loaded["stage1"]["name_zh"] == "测试包"


def test_存档往返_除丢失项外每个字段逐一相等(archive_dirs, clock, product_factory, field_diff):
    """测试场景：把默认工厂商品（2 行 SKU、含图像与脏库存）保存再读回。

    验证点：stage1/stage2 的非丢失字段逐个比对（用递归 field_diff，不做取样断言）；
             SKU 行按存档形态（5 字段 + 补齐的 images/sku_image）做整行 dict 相等。

    预期结果：① 非丢失字段零差异；② 行列表等于硬编码的期望值（含库存归一化结果）。
    """
    product = product_factory(
        stage1={"sku_axis2_name": "尺寸", "sku_axis2_values": ["S", "M"], "pin_price_diff": "1.5"},
        stage2={"title_core": "标题", "selling_points": ["卖点1", "卖点2"]},
    )
    loaded = listing.load_product_base(listing.save_product(product))

    original_stage1 = {k: v for k, v in product["stage1"].items() if k != "sku_rows"}
    loaded_stage1 = {k: v for k, v in loaded["stage1"].items() if k != "sku_rows"}
    assert field_diff(original_stage1, loaded_stage1) == []

    original_stage2 = {k: v for k, v in product["stage2"].items() if k != "image_impression"}
    loaded_stage2 = {k: v for k, v in loaded["stage2"].items() if k != "image_impression"}
    assert field_diff(original_stage2, loaded_stage2) == []

    assert loaded["stage1"]["sku_rows"] == [
        {"color": "黑色", "sku_image": None, "images": [], "composite": "/tmp/ref/black.jpg",
         "sku_code": "BAG-BLK", "price": "89.00", "stock": "12"},
        {"color": "白色", "sku_image": None, "images": [], "composite": "",
         "sku_code": "BAG-WHT", "price": "99.00", "stock": str(DEFAULT_STOCK)},
    ], "读回后库存已还原为字符串（A-2）：往返不再发生库存类型漂移"


def test_存档往返_SKU行键集合先收敛为5字段再补齐为7字段(archive_dirs, clock, product_factory, read_json):
    """测试场景：追踪同一个 SKU 行在「内存态 → 存档态 → 读回内存态」的键集合变化。

    验证点：内存态 7 字段 → 落盘 5 字段（图片类字段被丢弃）→ 读回补齐为 7 字段（图片字段复位）。
             任何一环节偷偷多写/少写字段，键集合断言就会失败。

    预期结果：三处键集合分别为 {color,sku_image,images,composite,sku_code,price,stock}、
             {color,sku_code,price,stock,composite}、再次为 7 字段。
    """
    memory_keys = {"color", "sku_image", "images", "composite", "sku_code", "price", "stock"}
    archive_keys = {"color", "sku_code", "price", "stock", "composite"}

    product = product_factory()
    assert set(product["stage1"]["sku_rows"][0]) == memory_keys

    path = listing.save_product(product)
    disk_row = read_json(path)["stage1"]["sku_rows"][0]
    assert set(disk_row) == archive_keys
    assert "_image_count" not in disk_row and "_sku_image_count" not in disk_row, \
        "存档链路由 export_sku_rows 产出，不写导出链路的计数记录字段"

    loaded_row = listing.load_product_base(path)["stage1"]["sku_rows"][0]
    assert set(loaded_row) == memory_keys


def test_存档往返_保存不修改内存中的product对象(archive_dirs, clock, product_factory):
    """测试场景：调用 `save_product` 之后检查传入的 product 是否被就地改写。

    验证点：存档是"取快照"，不得顺手清空内存里的 bytes 或识图结果，
             否则同一会话里用户再点导出/识图就会拿到空数据。

    预期结果：images 仍是两个 bytes、sku_image 仍是 bytes、image_impression 仍在、
             stock 仍是 UI 输入的字符串 "12"。
    """
    product = product_factory(stage2={"image_impression": {"material_guess": "PU"}})
    listing.save_product(product)

    row = product["stage1"]["sku_rows"][0]
    assert row["images"] == [b"\x89PNG-first", b"\x89PNG-second"]
    assert row["sku_image"] == b"\x89PNG-sku"
    assert product["stage2"]["image_impression"] == {"material_guess": "PU"}
    assert row["stock"] == "12"


# ══════════════════════════════════════════════
# 二、导出/恢复对称性：export → json → load
# ══════════════════════════════════════════════

def test_导出恢复对称_差异路径集合恰好等于约定丢失项(archive_dirs, product_factory, field_diff):
    """测试场景：完整导出 → JSON 序列化/反序列化 → 恢复，对整份 product 做递归比对。

    验证点：差异**路径集合**必须恰好是 `ALLOWED_LOSS_NOTE` 那几项，且前后值符合契约：
             bytes 清空、识图结果清空、stage4 里 running 复位、本地文件失效的图状态复位。
             若将来某次改动又悄悄丢/改了一个字段，这里会多出一条路径而失败。

    预期结果：差异列表逐条等于下方字面量（顺序由路径字典序决定）。
    """
    product = product_factory(
        stage2={"image_impression": {"material_guess": "PU"}, "title_core": "标题"},
    )
    product["stage4"]["sku_main_images"] = [
        {"color": "黑色", "workflow": "zhutu", "status": "running",
         "image_paths": [], "image_urls": []},
        {"color": "白色", "workflow": "zhutu", "status": "done",
         "image_paths": [], "image_urls": ["http://cdn.example/w.png"]},
    ]
    product["stage4"]["detail_images"] = {
        "workflow": "xiangxitu", "status": "done",
        "image_paths": ["/nonexistent/l6-roundtrip.png"],
        "image_urls": ["http://cdn.example/d.png"],
    }

    restored = load_product(export_product(product))

    assert field_diff(product, restored) == [
        # bytes 不序列化：2 张参考图 → 0 张；SKU 预览图 → None
        ("stage1/sku_rows[0]/images/len", 2, 0),
        ("stage1/sku_rows[0]/sku_image", b"\x89PNG-sku", None),
        # 识图结果不落 JSON
        ("stage2/image_impression/material_guess", "PU", "<missing>"),
        # 详情图本地文件已失效 → 状态与地址全部复位
        ("stage4/detail_images/image_paths/len", 1, 0),
        ("stage4/detail_images/image_urls/len", 1, 0),
        ("stage4/detail_images/status", "done", "idle"),
        # 导出时 running 一律复位为 idle（进程重启后不可能还在跑）
        ("stage4/sku_main_images[0]/status", "running", "idle"),
    ], f"允许丢失项应仅限：{ALLOWED_LOSS_NOTE}"


def test_导出恢复对称_图片计数记录与实际张数一致(product_factory, sku_row):
    """测试场景：三个 SKU 行分别带 3 张参考图+SKU 图、0 张图、1 张参考图。

    验证点：`_image_count` 必须等于 images 的实际张数；`_sku_image_count` 为 0/1；
             恢复后这两个记录字段必须被清掉（它们只是"提示用户重传"的临时标记）。

    预期结果：计数为 (3,1)/(0,0)/(1,0)，恢复后三行都不含 `_image_count`/`_sku_image_count`。
    """
    rows = [
        sku_row("黑色", images=[b"1", b"2", b"3"], sku_image=b"sku"),
        sku_row("白色"),
        sku_row("红色", images=[b"only"]),
    ]
    raw = export_product(product_factory(rows=rows))
    exported_rows = json.loads(raw)["stage1"]["sku_rows"]

    assert [(r["_image_count"], r["_sku_image_count"]) for r in exported_rows] == \
        [(3, 1), (0, 0), (1, 0)], "计数记录必须等于 images 张数与 sku_image 存在性的真实值"

    restored = load_product(raw)
    restored_rows = restored["stage1"]["sku_rows"]
    assert [r["images"] for r in restored_rows] == [[], [], []]
    assert [r["sku_image"] for r in restored_rows] == [None, None, None]
    assert all("_image_count" not in r and "_sku_image_count" not in r for r in restored_rows), \
        "计数记录只是提示用户重传的临时标记，恢复后必须清掉"


def test_导出恢复对称_无SKU行时其余阶段空态结构不变(product_factory, field_diff):
    """测试场景：商品没有任何 SKU 行、也没有图（用户刚建好商品就导出）。

    验证点：往返必须零差异，且阶段三/四/五的空态结构不得被导出层改动。

    预期结果：差异列表为 []，restored 的 stage3/4/5 与原始空态 dict 完全相等。
    """
    product = product_factory(rows=[])
    restored = load_product(export_product(product))

    assert field_diff(product, restored) == []
    assert restored["stage3"] == product["stage3"]
    assert restored["stage4"] == product["stage4"]
    assert restored["stage5"] == product["stage5"]


# ══════════════════════════════════════════════
# 三、保存幂等性
# ══════════════════════════════════════════════

def test_幂等_同秒连续保存三次只落一个文件且内容逐字节相同(archive_dirs, clock, product_factory, read_json):
    """测试场景：时钟冻结在同一秒，对同一 product 连续保存 3 次。

    验证点：文件名时间戳精度为秒，同一秒内三次保存落到同一个文件（覆盖而非新增），
             因此 `list_products` 只看到 1 条，且文件内容稳定。

    预期结果：存档目录 1 个文件；三次返回路径相同；文件字节内容与首次一致。
    """
    clock.step = 0
    product = product_factory()

    paths = [listing.save_product(product) for _ in range(3)]
    assert len({str(Path(p)) for p in paths}) == 1
    assert len(list((archive_dirs[0]).glob("product_*.json"))) == 1
    assert len(listing.list_products()) == 1

    first_bytes = Path(paths[0]).read_bytes()
    listing.save_product(product)
    assert Path(paths[0]).read_bytes() == first_bytes
    assert read_json(paths[0])["stage1"]["sku_rows"][0]["stock"] == 12


def test_已知限制_跨秒重复保存会产生多份同名存档(archive_dirs, clock, product_factory, read_json):
    """测试场景：同一 product 在 3 个不同秒各保存一次（模拟用户反复点保存）。

    验证点（2027-01-02 A-5 决策后的**已知限制**）：本次采纳"同秒覆盖"方案，
             只保证同一秒内重复保存不产生副本；跨秒重复保存仍会各留一份同名存档，
             `list_products` 因而出现多条同名记录。要真正幂等需改文件命名规则
             （内容指纹去重），属下一轮独立任务。

    预期结果：落盘 3 个文件、`list_products` 返回 3 条同名记录、三份内容除
             `saved_at` 外完全相同 —— 断言与决策前一字未改，只是把"缺陷"
             重新定性为"已决策接受的行为"。
    """
    product = product_factory()
    paths = []
    for step in range(3):
        clock.step = step
        paths.append(listing.save_product(product))

    assert len({Path(p).name for p in paths}) == 3
    assert len(list((archive_dirs[0]).glob("product_*.json"))) == 3

    listed = listing.list_products()
    assert [row["name"] for row in listed] == ["测试包", "测试包", "测试包"]

    contents = []
    for path in paths:
        data = read_json(path)
        data.pop("saved_at")
        contents.append(data)
    assert contents[0] == contents[1] == contents[2], "三份存档内容一致，只多了时间戳"


def test_幂等_读回后再次保存不改变SKU矩阵语义(archive_dirs, clock, product_factory):
    """测试场景：保存 → 读回 → 用读回数据算 SKU 矩阵，与用内存数据算矩阵比对。

    验证点：存档往返引入的唯一类型变化是库存 str→int，矩阵的语义值（价格、拼单价、
             货号、颜色、轴2）必须逐字段不变；库存只允许类型变化、数值必须相等。

    预期结果：矩阵行数相同；axis1/axis2/price/pin_price/sku_code 完全相等；
             `int(库存)` 相等（存档态整数可直接参与数值比较）。
    """
    product = product_factory(
        stage1={"sku_axis2_name": "尺寸", "sku_axis2_values": ["S", "M"], "pin_price_diff": "1.5"},
    )
    clock.step = 1
    loaded = listing.load_product_base(listing.save_product(product))

    memory_matrix = build_sku_matrix(product["stage1"])
    archive_matrix = build_sku_matrix(loaded["stage1"])

    assert len(memory_matrix) == len(archive_matrix) == 4
    for before, after in zip(memory_matrix, archive_matrix):
        assert (after["axis1"], after["axis2"]) == (before["axis1"], before["axis2"])
        assert (after["price"], after["pin_price"]) == (before["price"], before["pin_price"])
        assert after["sku_code"] == before["sku_code"]
        assert int(after["stock"]) == int(before["stock"])
