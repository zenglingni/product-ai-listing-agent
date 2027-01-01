"""product 序列化/恢复的特征测试（T1-1）：export_product 与 load_product。"""
import json

import pytest

from ziduan import EMPTY_PRODUCT, DEFAULT_STOCK, empty_product, export_product, load_product


def _product_with_sku(**row_over):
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
    p = _product_with_sku()
    p["stage2"]["image_impression"] = {"material_guess": "PU"}
    data = json.loads(export_product(p))
    assert "image_impression" not in data["stage2"]


def test_导出把running状态重置为idle():
    p = _product_with_sku()
    p["stage4"]["sku_main_images"] = [{"color": "黑色", "status": "running", "image_paths": []}]
    p["stage4"]["detail_images"] = {"status": "running", "image_paths": []}
    data = json.loads(export_product(p))
    assert data["stage4"]["sku_main_images"][0]["status"] == "idle"
    assert data["stage4"]["detail_images"]["status"] == "idle"


def test_导出保留error状态():
    p = _product_with_sku()
    p["stage4"]["detail_images"] = {"status": "error", "image_paths": [], "error": "boom"}
    data = json.loads(export_product(p))
    assert data["stage4"]["detail_images"]["status"] == "error"
    assert data["stage4"]["detail_images"]["error"] == "boom"


def test_导出不修改原product对象():
    p = _product_with_sku()
    export_product(p)
    assert p["stage1"]["sku_rows"][0]["images"] == [b"a", b"b"]
    assert "image_impression" in p["stage2"]


# ── load_product ──────────────────────────────────────────────

def test_非法JSON抛ValueError():
    with pytest.raises(ValueError):
        load_product("{not json}")


def test_空对象恢复为完整默认结构():
    p = load_product("{}")
    assert set(p) == set(EMPTY_PRODUCT)
    assert set(p["stage1"]) == set(EMPTY_PRODUCT["stage1"])
    assert set(p["stage4"]) == set(EMPTY_PRODUCT["stage4"])


def test_缺失字段用默认值补齐():
    p = load_product(json.dumps({"stage1": {"name_zh": "只有名字"}}))
    assert p["stage1"]["name_zh"] == "只有名字"
    assert p["stage1"]["sku_axis1_name"] == "颜色"
    assert p["stage2"]["title_core"] == ""


def test_恢复后图片bytes为空且清掉张数记录():
    raw = export_product(_product_with_sku(sku_image=b"\x89PNG"))
    p = load_product(raw)
    row = p["stage1"]["sku_rows"][0]
    assert row["images"] == []
    assert row["sku_image"] is None
    assert "_image_count" not in row
    assert "_sku_image_count" not in row


def test_恢复后识图结果为空():
    p = load_product(json.dumps({"stage2": {"image_impression": {"a": 1}, "title_core": "t"}}))
    assert p["stage2"]["image_impression"] == {}
    assert p["stage2"]["title_core"] == "t"


def test_恢复后本地图片丢失则重置为idle(tmp_path):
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
    f = tmp_path / "ok.png"
    f.write_bytes(b"x")
    p = empty_product()
    p["stage4"]["detail_images"] = {"status": "done", "image_paths": [str(f)], "image_urls": []}
    data = load_product(json.dumps(p))
    assert data["stage4"]["detail_images"]["status"] == "done"
    assert data["stage4"]["detail_images"]["image_paths"] == [str(f)]


def test_恢复后sku主图图片丢失则重置(tmp_path):
    p = empty_product()
    p["stage4"]["sku_main_images"] = [{
        "color": "黑色", "status": "done",
        "image_paths": [str(tmp_path / "nope.png")], "image_urls": ["http://x"],
    }]
    item = load_product(json.dumps(p))["stage4"]["sku_main_images"][0]
    assert item["status"] == "idle"
    assert item["image_paths"] == []


def test_导出再恢复后库存保持整数():
    raw = export_product(_product_with_sku(stock="12"))
    restored = load_product(raw)
    assert restored["stage1"]["sku_rows"][0]["stock"] == "12"
    assert DEFAULT_STOCK == 9999
