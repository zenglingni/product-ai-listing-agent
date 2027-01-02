"""L6 数据一致性层共享夹具（docs/test-plan.md §2.3 L6 DoD / §3.2）。

本层的职责边界
--------------
只测「跨操作的数据不变量」：存档往返、导出/恢复对称、SKU 矩阵三形态映射、
旧存档宽松读取。单函数内部行为属于 `tests/unit/`，JSON 键位契约属于
`tests/contract/`，渲染与控件存在性属于 `tests/component/`——本层不重复。

纪律
----
- 全部离线：落盘目录一律用 monkeypatch 重定向到 tmp_path，不写仓库 `output/`；
- 不修改生产代码，不引入新依赖（只用 stdlib + 已装的 streamlit/PIL）；
- 时钟用替身 `datetime` 控制，绝不 `time.sleep`，保证跨秒场景可复现且不拖慢时长。
"""
import json
from datetime import datetime as _real_datetime
from datetime import timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ziduan import empty_product, make_sku_row

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_PATH = REPO_ROOT / "src" / "app.py"  # 2027-01-02 目录重构：入口脚本移入 src/

# 仓库里真实存在的 PDD 类目字段定义（阶段三渲染依赖它，只读）
PDD_CATEGORY = "箱包皮具/女包/男包 > 女包 > 手提包"


# ══════════════════════════════════════════════
# 通用工具
# ══════════════════════════════════════════════

def _field_diff(left, right, path: str = "") -> list:
    """逐字段递归比对两个结构，返回 [(路径, 左值, 右值)]。

    约定：
    - dict：键的并集逐个下钻，缺失侧记为字符串 ``<missing>``；
    - list：先比长度（不一致记一条 ``<路径>/len``），再按下标逐项比对；
    - 标量：``!=`` 或类型不同即记一条（避免 ``"12"`` 与 ``12`` 被判为相等）。

    返回值是「差异列表」本身而不是布尔值，测试里可以直接断言 ``== []``
    或断言差异路径集合等于预期集合——后者能捕获"新增的静默丢字段"。
    """
    out: list = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            sub = f"{path}/{key}" if path else str(key)
            if key not in left:
                out.append((sub, "<missing>", right[key]))
            elif key not in right:
                out.append((sub, left[key], "<missing>"))
            else:
                out.extend(_field_diff(left[key], right[key], sub))
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            out.append((path + "/len", len(left), len(right)))
        for index, (l_item, r_item) in enumerate(zip(left, right)):
            out.extend(_field_diff(l_item, r_item, f"{path}[{index}]"))
    elif left != right or type(left) is not type(right):
        out.append((path, left, right))
    return out


@pytest.fixture
def field_diff():
    """返回逐字段比对函数（见 :func:`_field_diff`）。"""
    return _field_diff


@pytest.fixture
def archive_dirs(monkeypatch, tmp_path):
    """把商品/上架存档目录以及媒体落盘目录全部重定向到 tmp_path。

    返回 ``(products, listings)`` 两个真实目录，测试可直接在其中造旧存档。
    """
    import image_gen
    import listing
    import video_gen

    products = tmp_path / "products"
    listings = tmp_path / "listings"
    images = tmp_path / "images"
    videos = tmp_path / "videos"
    for d in (products, listings, images, videos):
        d.mkdir()

    monkeypatch.setattr(listing, "PRODUCTS_DIR", products)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings)
    monkeypatch.setattr(image_gen, "IMG_DIR", str(images))
    monkeypatch.setattr(video_gen, "SAVE_DIR", str(videos))
    monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)
    return products, listings


@pytest.fixture
def read_json():
    """读取落盘 JSON（统一 utf-8，避免测试里重复写编码参数）。"""

    def _read(path) -> dict:
        """读回真实落盘的 JSON，供存档往返时逐字段 diff 使用。"""
        return json.loads(Path(path).read_text(encoding="utf-8"))

    return _read


@pytest.fixture
def write_json(archive_dirs):
    """在商品存档目录里写一份任意内容的 JSON（用于造旧存档/脏档）。"""

    def _write(name: str, payload) -> str:
        """往 tmp_path 的存档目录写一份 JSON（dict 或原始字符串），用来造旧 schema / 脏档样本。"""
        products, _ = archive_dirs
        path = products / name
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        path.write_text(text, encoding="utf-8")
        return str(path)

    return _write


# ══════════════════════════════════════════════
# product / SKU 行工厂
# ══════════════════════════════════════════════

@pytest.fixture
def sku_row():
    """内存态 SKU 行工厂：字段与 ``ziduan.make_sku_row`` 完全一致，可注入脏值。"""

    def _make(
        color: str = "黑色",
        *,
        price="89.00",
        stock="12",
        images=None,
        sku_image=None,
        composite="",
        prefix: str = "BAG",
    ) -> dict:
        """造一行真实形态的 SKU 行：字段与 `make_sku_row` 一致，差价、图片与合成图可注入脏值。"""
        row = make_sku_row(color, prefix)
        row.update(
            {
                "images": list(images) if images is not None else [],
                "sku_image": sku_image,
                "composite": composite,
                "price": price,
                "stock": stock,
            }
        )
        return row

    return _make


@pytest.fixture
def product_factory(sku_row):
    """构造「多 SKU / 多图 / 五阶段都填过」的 product。

    默认两行：黑色（2 张参考图 + 1 张 SKU 图 + 合成图路径 + 库存 12）、
    白色（无图、库存空串→归一化为默认库存）。
    """

    def _build(name: str = "测试包", rows=None, stage1=None, **stages) -> dict:
        """按需组装产品字典：默认两行 SKU 覆盖「有图/无图、有库存/空库存」两形态，`**stages` 追加阶段字段。"""
        product = empty_product()
        product["stage1"].update(
            {
                "category": "女包",
                "name_zh": name,
                "sku_prefix": "BAG",
                "target_category": PDD_CATEGORY,
                "pin_price_diff": "1",
            }
        )
        product["stage1"].update(stage1 or {})
        if rows is None:
            rows = [
                sku_row(
                    "黑色",
                    price="89.00",
                    stock="12",
                    images=[b"\x89PNG-first", b"\x89PNG-second"],
                    sku_image=b"\x89PNG-sku",
                    composite="/tmp/ref/black.jpg",
                ),
                sku_row("白色", price="99.00", stock=""),
            ]
        product["stage1"]["sku_rows"] = rows
        for stage_name, values in stages.items():
            product[stage_name].update(values)
        return product

    return _build


# ══════════════════════════════════════════════
# 可控时钟（让「同一秒重复保存」这类场景可复现）
# ══════════════════════════════════════════════

@pytest.fixture
def clock(monkeypatch):
    """把 ``listing.datetime`` 换成可拨动的替身，返回该替身类。

    ``clock.step`` 是相对基准时间（2027-01-02 10:00:00）的秒偏移量：
    保持为 0 时多次保存落在同一秒，递增时跨秒。这样无需 sleep 即可稳定复现
    "同秒覆盖 / 跨秒新增"两种存档行为。
    """
    import listing

    class _FakeDatetime:
        base = _real_datetime(2027, 1, 2, 10, 0, 0)
        step = 0

        @classmethod
        def now(cls):
            """替代 `datetime.now()`：返回基准时间加可拨动的秒偏移，保证同秒/跨秒场景可复现且无需 sleep。"""
            return cls.base + timedelta(seconds=cls.step)

    monkeypatch.setattr(listing, "datetime", _FakeDatetime)
    return _FakeDatetime


# ══════════════════════════════════════════════
# 阶段三渲染（只为验证「规格表 → 存档」的数据不变量）
# ══════════════════════════════════════════════

@pytest.fixture
def render_stage3(archive_dirs):
    """跑一次真实的 app.py 阶段三（已填态），返回 AppTest 实例。

    仅用于观察 `_render_pdd_sku` 写进 ``filled_form["sku_matrix"]`` 的数据形态；
    渲染类断言留在 `tests/component/`，这里只关心数据。
    """

    def _render(rows=None, axis2_values=None, axis2_name="尺寸") -> AppTest:
        """以「已填态」启动真实 app.py 跑一次阶段三渲染，只取 `filled_form` 里的数据形态，不做渲染断言。"""
        product = empty_product()
        product["stage1"].update(
            {
                "category": "女包",
                "name_zh": "女士手提包",
                "material": "PU皮革",
                "ship_from": "广东省广州市",
                "target_category": PDD_CATEGORY,
                "sku_axis2_name": axis2_name if axis2_values else "",
                "sku_axis2_values": list(axis2_values or []),
            }
        )
        if rows is None:
            rows = [make_sku_row("黑色", "BAG")]
            rows[0].update({"price": "89.00", "stock": "12"})
        product["stage1"]["sku_rows"] = rows
        product["stage2"]["title_core"] = "女士手提包"
        product["stage3"]["platform"] = "pdd"
        product["stage3"]["pdd_category"] = PDD_CATEGORY
        product["stage3"]["pdd"]["form_generated"] = True
        product["stage3"]["pdd"]["filled_form"] = {"商品标题": "女士手提包"}

        at = AppTest.from_file(str(APP_PATH), default_timeout=120)
        at.session_state["stage"] = 3
        at.session_state["ai_generated"] = True
        at.session_state["product"] = product
        return at.run()

    return _render
