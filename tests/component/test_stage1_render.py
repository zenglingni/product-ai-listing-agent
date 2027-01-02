"""阶段一（基础字段）渲染层组件测试。

覆盖：空态/满态渲染、存档加载、SKU 行增删、图片上传回填、合成图生成按钮、
类目自定义分支、以及「下一步」的校验拦截与放行。
"""
import json
from pathlib import Path

import pytest

from ziduan import empty_product

ROW_BASE = {
    "color": "棕色",
    "sku_image": None,
    "images": [],
    "composite": "",
    "sku_code": "BAG-BRN",
    "price": "129.00",
    "stock": "200",
}


def test_阶段一空态_无存档无SKU时可渲染(make_app):
    """测试场景：全新会话、无任何存档与 SKU 行。

    验证点：app.py 以 stage=1 执行完毕、关键录入控件存在、存档区给出空态提示。

    预期结果：无 exception，`s1_name_zh` 控件存在，出现「暂无存档」提示。
    """
    at = make_app().run()
    assert not at.exception, at.exception[0].message
    assert at.text_input(key="s1_name_zh")
    assert at.selectbox(key="s1_category")
    assert any("暂无存档" in c.value for c in at.caption)


def test_阶段一满态_存档列表与双轴SKU矩阵均可渲染(make_app, build_product, sandbox, png):
    """测试场景：已有商品存档 + 2 行 SKU + 第二规格轴（尺寸 S/M）。

    验证点：存档下拉出现并带出名称，SKU 行控件全部渲染，第二轴列表与 SKU 矩阵预览展开项存在。

    预期结果：无 exception；`s1_prod_sel` 可选档；展开区标题含「SKU 矩阵预览」。
    """
    archive = sandbox / "products" / "product_旧款包_20270101_101010.json"
    archive.write_text(json.dumps({
        "saved_at": "2027-01-01 10:10:10",
        "stage1": {"name_zh": "旧款包", "sku_rows": []},
        "stage2": {},
    }, ensure_ascii=False), encoding="utf-8")

    composite = sandbox / "composite.png"
    composite.write_bytes(png((32, 32)))
    rows = [
        {**ROW_BASE, "images": [png()], "composite": str(composite)},
        {**ROW_BASE, "color": "黑色", "sku_code": "BAG-BLK", "images": [png()]},
    ]
    product = build_product(rows=rows, stage1={
        "sku_axis2_name": "尺寸", "sku_axis2_values": ["S", "M"],
    })

    at = make_app(product).run()
    assert not at.exception, at.exception[0].message
    assert at.selectbox(key="s1_prod_sel")
    assert at.text_input(key="s1_axis2_name")
    assert at.text_input(key="axis2_val_0")
    assert any("SKU 矩阵预览" in e.label for e in at.expander)
    # 合成图路径存在 → 渲染 st.image 成功分支，而不是降级为文字提示
    assert not any("合成参考图" in c.value for c in at.caption)


def test_阶段一选择存档并点击加载(make_app, build_product, sandbox):
    """测试场景：商品存档目录中存在一条存档，用户在下拉里选中并点「📂 加载」。

    验证点：`load_product_base` 结果覆盖到 session_state，`ai_generated` 依 stage2.title_core 置位。
    注：加载成功后会 `st.rerun()`，故「已加载」提示不可见，只能断言状态。

    预期结果：stage1.name_zh 变为存档里的名称，ai_generated 变为 True。
    """
    archive = sandbox / "products" / "product_旧款包_20270101_101010.json"
    archive.write_text(json.dumps({
        "saved_at": "2027-01-01 10:10:10",
        "stage1": {**empty_product()["stage1"], "name_zh": "旧款包"},
        "stage2": {"title_core": "旧标题"},
    }, ensure_ascii=False), encoding="utf-8")

    at = make_app(build_product(rows=[])).run()
    at.selectbox(key="s1_prod_sel").set_value("旧款包 (2027-01-01 10:10)").run()
    at.button(key="s1_load").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage1"]["name_zh"] == "旧款包"
    assert at.session_state["ai_generated"] is True


def test_阶段一加载残缺存档不崩溃且补默认值(make_app, build_product, sandbox):
    """测试场景：存档目录里放一份"能被列出但结构残缺"的存档
                （`stage2` 为 null、`sku_rows` 为 null、stage1 只有 name_zh）。

    验证点：P6 缺陷①修复后，「📂 加载」这一条**没有 try/except 的 UI 路径**不再把整页打成堆栈；
             缺失键由 EMPTY_PRODUCT 补齐（app.py 后面按 `s1["category"]` 下标取值）。
             这是"点一下就用不了"的直接防线：修复前下一步渲染必抛 KeyError: 'category'。

    预期结果：无 exception；stage1.name_zh 为存档值，category/sku_rows 回落默认（""/[]）。
    """
    archive = sandbox / "products" / "product_残缺档_20270102_120000.json"
    archive.write_text(json.dumps({
        "saved_at": "2027-01-02 12:00:00",
        "stage1": {"name_zh": "残缺档", "sku_rows": None},
        "stage2": None,
    }, ensure_ascii=False), encoding="utf-8")

    at = make_app(build_product(rows=[])).run()
    at.selectbox(key="s1_prod_sel").set_value("残缺档 (2027-01-02 12:00)").run()
    at.button(key="s1_load").click().run()

    assert not at.exception, at.exception[0].message
    s1 = at.session_state["product"]["stage1"]
    assert s1["name_zh"] == "残缺档"
    assert s1["category"] == ""
    assert s1["sku_rows"] == []
    assert at.selectbox(key="s1_category")


def test_阶段一保存与新建按钮(make_app, build_product, sandbox):
    """测试场景：点「💾 保存」把当前商品落盘，随后点「🗑 新建」清空。

    验证点：存档文件写入重定向后的 products 目录（不污染仓库 output/）；新建后 product 回到空态。

    预期结果：products 目录出现 product_*.json 且提示「已保存」；新建后 name_zh 为空。
    """
    at = make_app(build_product()).run()

    at.button(key="s1_save_top").click()
    at.run()
    assert any("已保存" in s.value for s in at.success)
    saved = list((sandbox / "products").glob("product_*.json"))
    assert len(saved) == 1

    at.button(key="s1_new").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage1"]["name_zh"] == ""


def test_阶段一自定义类目显示补充输入框(make_app, build_product):
    """测试场景：类目选择「其他（自定义）」。

    验证点：app.py 需额外渲染自定义类目名称输入框。

    预期结果：`s1_category_custom` 控件存在且无 exception。
    """
    at = make_app(build_product(stage1={"category": "其他（自定义）"})).run()
    assert not at.exception, at.exception[0].message
    assert at.text_input(key="s1_category_custom")


def test_阶段一上传SKU图与参考图集回填行数据(make_app, build_product, find_uploader, png):
    """测试场景：给第一行 SKU 上传 1 张 SKU 预览图 + 2 张参考图集。

    验证点：上传的 bytes 直接写回 `sku_rows[0].sku_image` 与 `.images`。

    预期结果：sku_image 非空；images 长度为 2。
    """
    at = make_app(build_product(with_image=False)).run()

    find_uploader(at, "sku_single_0").set_value(("a.png", png(), "image/png"))
    find_uploader(at, "sku_img_0").set_value([
        ("b.png", png(), "image/png"),
        ("c.png", png(), "image/png"),
    ])
    at.run()

    assert not at.exception, at.exception[0].message
    row = at.session_state["product"]["stage1"]["sku_rows"][0]
    assert row["sku_image"]
    assert len(row["images"]) == 2


def test_阶段一上传合成图写入临时文件(make_app, build_product, find_uploader, png):
    """测试场景：在「上传合成图」控件上传一张图。

    验证点：app.py 把上传内容写到临时文件并把路径写入 `composite`，随后渲染该图片。

    预期结果：composite 指向一个真实存在的本地文件。
    """
    at = make_app(build_product(with_image=False)).run()

    find_uploader(at, "sku_comp_up_0").set_value(("comp.png", png(), "image/png"))
    at.run()

    assert not at.exception, at.exception[0].message
    composite = at.session_state["product"]["stage1"]["sku_rows"][0]["composite"]
    assert composite and Path(composite).exists()


def test_阶段一生成合成图按钮走banana后端(make_app, build_product, sandbox, png, monkeypatch):
    """测试场景：SKU 行已有参考图，点击「🔍 生成合成图」。

    验证点：app.py 以 backend=banana 调用 `image_gen.generate_shot_images`（provider 边界打桩），
    成功后把返回路径写入 `composite` 并 rerun。

    预期结果：调用记录中 backend 为 banana；composite 等于桩函数返回值。
    """
    import image_gen

    out = sandbox / "generated.png"
    out.write_bytes(png((32, 32)))
    calls = {}

    def fake_shot(prompts, ref_chars, ref_scene=None, upload_server="",
                  backend="gptimage2", model="gpt-image-2", size="1:1"):
        """替身 image_gen.generate_shot_images：记录调用参数并返回预置图片路径，避免真实调用生图后端。"""
        calls.update(prompts=prompts, backend=backend, ref_chars=ref_chars)
        return [str(out)]

    monkeypatch.setattr(image_gen, "generate_shot_images", fake_shot)

    at = make_app(build_product()).run()
    at.button(key="sku_composite_0").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert calls["backend"] == "banana"
    assert at.session_state["product"]["stage1"]["sku_rows"][0]["composite"] == str(out)


def test_阶段一增删SKU行(make_app, build_product, find_button):
    """测试场景：点「＋ 添加颜色」新增一行，再点第一行的删除按钮。

    验证点：新增走 `make_sku_row`，删除走 `sku_rows.pop`，两者都会 rerun。

    预期结果：行数 1 → 2 → 1，且无 exception。
    """
    at = make_app(build_product(rows=[dict(ROW_BASE)])).run()

    find_button(at, "＋ 添加颜色").click()
    at.run()
    assert len(at.session_state["product"]["stage1"]["sku_rows"]) == 2

    at.button(key="sku_del_1").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert len(at.session_state["product"]["stage1"]["sku_rows"]) == 1


def test_阶段一校验拦截_缺必填项不进入阶段二(make_app, build_product, find_button):
    """测试场景：SKU 价格为空的商品点「下一步：AI 生成详细字段」。

    验证点：校验未通过时不得改 stage，且必须把缺什么讲清楚。

    预期结果：stage 仍为 1，页面出现「请填写」错误提示。
    """
    at = make_app(build_product(rows=[{**ROW_BASE, "price": ""}])).run()

    find_button(at, "下一步：AI 生成详细字段 →").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 1
    assert any("请填写" in e.value for e in at.error)


def test_阶段一校验通过后进入阶段二(make_app, build_product, find_button):
    """测试场景：类目/名称/发货地/SKU/价格齐全时点「下一步」。

    验证点：放行后 stage 置 2 并真实渲染阶段二（未生成态）。

    预期结果：stage 变为 2，阶段二的一键生成按钮存在，无 exception。
    """
    at = make_app(build_product()).run()

    find_button(at, "下一步：AI 生成详细字段 →").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 2
    assert find_button(at, "🤖 一键 AI 生成")


def test_阶段一文本输入回调写回product(make_app, build_product):
    """测试场景：修改「材质」输入框（on_change=_s1）。

    验证点：回调把控件值写进 `product["stage1"]["material"]`。

    预期结果：session_state 中 material 等于新输入值。
    """
    at = make_app(build_product()).run()

    at.text_input(key="s1_material").set_value("头层牛皮").run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage1"]["material"] == "头层牛皮"


@pytest.mark.parametrize("field,value", [
    ("s1_name_zh", "新的商品名"),
    ("s1_ship_from", "浙江省杭州市"),
])
def test_阶段一基础字段回调覆盖多个输入框(make_app, build_product, field, value):
    """测试场景：分别修改产品中文名与发货地。

    验证点：同一个 `_s1` 回调对不同字段都生效（避免只测通一个字段）。

    预期结果：对应字段被写回 product。
    """
    at = make_app(build_product()).run()
    at.text_input(key=field).set_value(value).run()

    assert not at.exception, at.exception[0].message
    key = field.replace("s1_", "")
    assert at.session_state["product"]["stage1"][key] == value
