"""组件层（L2）共享夹具：把落盘目录重定向到 tmp_path，并统一构造 AppTest。

设计约束（docs/test-plan.md §2.1 分母 B / §2.3 L2 DoD）：
- 每个 stage 至少一条「可渲染 + 关键控件存在 + 无 exception」，并覆盖空/满两态；
- 只允许打桩 provider 边界（llm / image_gen / video_gen），
  `app.py` 自身的函数以及 `ziduan` / `listing` / `prompt*` 的逻辑必须真实执行；
- 任何写盘都必须落到 `tmp_path`，跑完仓库工作区保持干净
  （`platform_maps/` 只读取真实字段定义，绝不改写）。
"""
import io
from pathlib import Path

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

# 2027-01-02 目录重构：入口脚本已移入 src/，AppTest 的驱动路径随之变化。
APP_PATH = Path(__file__).resolve().parents[2] / "src" / "app.py"

# 仓库里真实存在的 PDD 类目字段定义（阶段三/一键流程依赖它，只读）
PDD_CATEGORY = "箱包皮具/女包/男包 > 女包 > 手提包"


def _png(size=(16, 16), color=(139, 69, 19)) -> bytes:
    """生成一张可被 PIL 解码的真实 PNG（st.image 与识图链路都要求合法图片）。"""
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def png():
    """PNG bytes 工厂。"""
    return _png


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """把全部落盘目录重定向到 tmp_path，并让视频轮询不再真实 sleep。"""
    import image_gen
    import listing
    import video_gen

    dirs = {}
    for name in ("products", "listings", "videos", "images", "maps"):
        d = tmp_path / name
        d.mkdir()
        dirs[name] = d

    monkeypatch.setattr(listing, "PRODUCTS_DIR", dirs["products"])
    monkeypatch.setattr(listing, "LISTINGS_DIR", dirs["listings"])
    monkeypatch.setattr(video_gen, "SAVE_DIR", str(dirs["videos"]))
    monkeypatch.setattr(image_gen, "IMG_DIR", str(dirs["images"]))
    # 阶段五的轮询循环 sleep(POLL_INTERVAL)，默认 5s 会拖垮 C-8 时长门禁
    monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)
    return tmp_path


@pytest.fixture
def make_app(sandbox):
    """返回 AppTest 工厂：预置 session_state 后由调用方决定何时 .run()。"""

    def _make(product=None, stage=1, ai_generated=False, state=None) -> AppTest:
        """产出已预置 session_state 的 AppTest。"""
        at = AppTest.from_file(str(APP_PATH), default_timeout=120)
        at.session_state["stage"] = stage
        at.session_state["ai_generated"] = ai_generated
        if product is not None:
            at.session_state["product"] = product
        for key, value in (state or {}).items():
            at.session_state[key] = value
        return at

    return _make


@pytest.fixture
def build_product(png):
    """构造已填到某阶段的 product（默认带 1 行 SKU + 1 张实拍图）。"""

    def _build(rows=None, with_image=True, **stages) -> dict:
        """产出填好阶段一（含 SKU 行）、并可按关键字覆盖任意阶段默认值的 product。"""
        from ziduan import empty_product

        product = empty_product()
        product["stage1"].update({
            "category": "女包",
            "name_zh": "女士手提包",
            "material": "PU皮革",
            "ship_from": "广东省广州市",
            "target_category": PDD_CATEGORY,
        })
        if rows is None:
            rows = [{
                "color": "棕色",
                "sku_image": None,
                "images": [png()] if with_image else [],
                "composite": "",
                "sku_code": "BAG-BRN",
                "price": "129.00",
                "stock": "200",
            }]
        product["stage1"]["sku_rows"] = rows
        for stage_name, values in stages.items():
            product[stage_name].update(values)
        return product

    return _build


@pytest.fixture
def find_button():
    """按可见文案定位按钮（用于没有 key 的按钮）。"""

    def _find(at: AppTest, label: str):
        """按可见中文文案在 at.button 中逐个比对找到按钮，找不到就抛出当前按钮清单便于排错。"""
        for btn in at.button:
            if btn.label == label:
                return btn
        raise AssertionError(
            f"未找到按钮 {label!r}；当前按钮为 {[b.label for b in at.button]}"
        )

    return _find


@pytest.fixture
def find_uploader():
    """按 widget key 定位 file_uploader（该元件不支持按 key 直接索引）。"""

    def _find(at: AppTest, key: str):
        """在 at.get("file_uploader") 里按 key 匹配上传控件，因为该元件不支持 at[key] 直接索引。"""
        for el in at.get("file_uploader"):
            if el.key == key:
                return el
        raise AssertionError(f"未找到上传控件 key={key!r}")

    return _find
