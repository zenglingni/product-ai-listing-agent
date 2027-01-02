"""阶段三（平台适配）渲染层组件测试。

覆盖：表单未填/已填两态、AI 一键填写及其两种失败分支、必填缺失提示、SKU 规格表、
保存上架数据、阶段跳转，以及「录入新类目」面板与识图落盘（字段定义写到 tmp_path）。
"""
import json
import shutil
from pathlib import Path

from platform_maps import capture

# 仓库 platform_maps/pdd 中真实存在的类目全名（只读，用于命中字段定义加载分支）
PDD_CATEGORY = "箱包皮具/女包/男包 > 女包 > 手提包"

# 与 platform_maps/pdd 中真实字段定义对齐的填写结果（含超长标题，用于覆盖 max_length 告警）
FILLED_FORM = {
    "商品标题": "女士手提包通勤大容量单肩斜挎包" * 5,
    "品牌": "无品牌",
    "产地": "广东",
    "款式": "通勤",
    "风格": "简约",
    "流行元素": "纯色",
    "闭合方式": "拉链",
    "适用年龄": "通用",
    "面料材质": "PU皮革",
    "内里材质": "涤纶",
    "包装方式": "单件",
    "商品货号": "BAG-BRN",
    "搜索关键词": "女包,手提包",
    "商品详情": "详情描述",
    "发货时效": "48小时发货及晚点",
    "退货政策": "7天无理由退换",
    "运费险": True,
}

PARSED_CAPTURE = {
    "platform": "pdd",
    "category": "箱包皮具/女包/男包 > 女包 > 单肩包",
    "sections": [{"name": "基本信息", "fields": [{"name": "商品标题"}, {"name": "品牌"}]}],
}


def _stage3(make_app, build_product, form_generated=True, **stage3):
    """产出 stage=3 且 ai_generated=True 的 AppTest；form_generated 控制表单已填/未填两态。"""
    s3 = {"platform": "pdd", "pdd_category": PDD_CATEGORY}
    s3.update(stage3)
    product = build_product(stage2={"title_core": "女士手提包"}, stage3=s3)
    if form_generated:
        product["stage3"]["pdd"]["form_generated"] = True
        product["stage3"]["pdd"]["filled_form"] = dict(FILLED_FORM)
    return make_app(product, stage=3, ai_generated=True)


def test_阶段三未填写态_显示一键填写入口(make_app, build_product, find_button):
    """测试场景：stage=3、类目已选（仓库中真实存在映射）、表单尚未填写。

    验证点：`_get_available_categories` 读到类目、提示文案带类目全名、「AI 一键填写表单」按钮存在。

    预期结果：无 exception，info 中出现类目全名，按钮可定位。
    """
    at = _stage3(make_app, build_product, form_generated=False).run()

    assert not at.exception, at.exception[0].message
    assert any(PDD_CATEGORY in i.value for i in at.info)
    assert find_button(at, "🤖 AI 一键填写表单")


def test_阶段三一键填写成功渲染完整表单(make_app, build_product, find_button, monkeypatch):
    """测试场景：点击「🤖 AI 一键填写表单」，provider 返回完整字段（含超长标题）。

    验证点：filled_form 落盘、form_generated 置 True；rerun 后渲染 select/text/richtext/radio/checkbox、
    SKU 规格表与「必填未填」告警（标题超长也会告警）。

    预期结果：filled_form 等于桩返回；出现超长告警与必填缺失告警；无 exception。
    """
    import llm

    monkeypatch.setattr(llm, "call_llm_json", lambda *args, **kwargs: dict(FILLED_FORM))

    at = _stage3(make_app, build_product, form_generated=False).run()
    find_button(at, "🤖 AI 一键填写表单").click()
    at.run()

    assert not at.exception, at.exception[0].message
    pdd = at.session_state["product"]["stage3"]["pdd"]
    assert pdd["form_generated"] is True
    assert pdd["filled_form"]["商品标题"] == FILLED_FORM["商品标题"]
    assert any("超出 60 字限制" in w.value for w in at.warning)
    assert at.text_input(key="pdd_f_商品货号")


def test_阶段三必填字段缺失时给出警告(make_app, build_product):
    """测试场景：已填态但 filled_form 为空（AI 什么都没填）。

    验证点：渲染完所有字段后统计缺失必填项并告警。

    预期结果：出现「以下必填字段未填写」告警，页面无 exception。
    """
    at = _stage3(make_app, build_product, form_generated=True,
                 pdd={"form_generated": True, "filled_form": {}}).run()

    assert not at.exception, at.exception[0].message
    assert any("以下必填字段未填写" in w.value for w in at.warning)


def test_阶段三已填态_双轴SKU规格表渲染(make_app, build_product):
    """测试场景：已填态且阶段一配置了第二规格轴（尺寸 S/M）。

    验证点：`_render_pdd_sku` 按笛卡尔积生成 2 行规格，并渲染第二轴只读列。

    预期结果：sku_matrix 长度为 2，`s3_sk_a2_0` 控件存在。
    """
    product = build_product(
        stage1={"sku_axis2_name": "尺寸", "sku_axis2_values": ["S", "M"]},
        stage2={"title_core": "女士手提包"},
        stage3={"platform": "pdd", "pdd_category": PDD_CATEGORY},
    )
    product["stage3"]["pdd"]["form_generated"] = True
    product["stage3"]["pdd"]["filled_form"] = dict(FILLED_FORM)

    at = make_app(product, stage=3, ai_generated=True).run()

    assert not at.exception, at.exception[0].message
    assert len(at.session_state["product"]["stage3"]["pdd"]["filled_form"]["sku_matrix"]) == 2
    assert at.text_input(key="s3_sk_a2_0")


def test_阶段三已填态_保存上架数据落盘(make_app, build_product, find_button, sandbox):
    """测试场景：已填态点「💾 保存上架数据」。

    验证点：`listing.save_listing` 把 platform/category/filled_form/sku_matrix 写到重定向后的目录。

    预期结果：listings 目录出现一个 json，内容含平台与类目。
    """
    at = _stage3(make_app, build_product).run()

    find_button(at, "💾 保存上架数据").click()
    at.run()

    assert not at.exception, at.exception[0].message
    saved = list((sandbox / "listings").glob("*.json"))
    assert len(saved) == 1
    data = json.loads(saved[0].read_text(encoding="utf-8"))
    assert data["platform"] == "pdd"
    assert data["category"] == PDD_CATEGORY
    assert data["filled_form"]["商品标题"] == FILLED_FORM["商品标题"]


def test_阶段三已填态_下一步进入阶段四(make_app, build_product, find_button):
    """测试场景：已填态点「下一步：图片生成 →」。

    验证点：stage 置 4 并真实渲染阶段四。

    预期结果：stage 为 4，出现「生成详情图」按钮。
    """
    at = _stage3(make_app, build_product).run()

    find_button(at, "下一步：图片生成 →").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 4
    assert find_button(at, "▶ 生成详情图")


def test_阶段三已填态_重新填写清空表单(make_app, build_product, find_button):
    """测试场景：已填态点「🔄 重新 AI 填写」。

    验证点：清空 filled_form 并把 form_generated 置 False，页面回到一键填写入口
    （未填态下函数提前 return，故底部「返回/导出」按钮此时不存在）。

    预期结果：form_generated 为 False、filled_form 为空，且出现「🤖 AI 一键填写表单」按钮。
    """
    at = _stage3(make_app, build_product).run()

    find_button(at, "🔄 重新 AI 填写").click()
    at.run()

    assert not at.exception, at.exception[0].message
    pdd = at.session_state["product"]["stage3"]["pdd"]
    assert pdd["form_generated"] is False
    assert pdd["filled_form"] == {}
    assert find_button(at, "🤖 AI 一键填写表单")


def test_阶段三已填态_返回阶段二(make_app, build_product, find_button):
    """测试场景：已填态点「← 返回详细字段」。

    验证点：stage 置 2 并真实渲染阶段二已生成态。

    预期结果：stage 为 2，出现「重新 AI 生成」按钮。
    """
    at = _stage3(make_app, build_product).run()

    find_button(at, "← 返回详细字段").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 2
    assert find_button(at, "🔄 重新 AI 生成")


def test_阶段三一键填写解析失败与接口异常(make_app, build_product, find_button, monkeypatch):
    """测试场景：一键填写分别遇到 JSON 解析失败与接口异常。

    验证点：两种异常各自给出可读错误，且都不会把 form_generated 置 True。

    预期结果：先出现「AI 返回内容解析失败」，再出现「接口错误」，form_generated 保持 False。
    """
    import llm

    def bad_json(*args, **kwargs):
        """模拟 LLM 输出非 JSON：抛 ValueError，触发「解析失败」分支。"""
        raise ValueError("模型输出不是 JSON")

    monkeypatch.setattr(llm, "call_llm_json", bad_json)
    at = _stage3(make_app, build_product, form_generated=False).run()
    find_button(at, "🤖 AI 一键填写表单").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert any("解析失败" in e.value for e in at.error)
    assert at.session_state["product"]["stage3"]["pdd"]["form_generated"] is False

    def http_error(*args, **kwargs):
        """模拟 LLM 接口层 5xx：抛 RuntimeError，验证走通用「接口错误」分支而非解析分支。"""
        raise RuntimeError("500 Internal Server Error")

    monkeypatch.setattr(llm, "call_llm_json", http_error)
    find_button(at, "🤖 AI 一键填写表单").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert any("接口错误" in e.value for e in at.error)


def test_阶段三录入新类目_识图提取并写入tmp目录(make_app, build_product, find_button,
                                        find_uploader, png, sandbox, monkeypatch):
    """测试场景：点「➕ 录入新类目」，填类目名 + 上传截图后点「🔍 识图提取字段」。

    验证点：识图结果经 `platform_maps.capture` 落盘到重定向后的 maps 目录（不写仓库 platform_maps），
    同时页面给出「提取成功」提示。

    预期结果：tmp maps 下出现新类目 json，文件内容等于桩返回结构。
    """
    import llm

    maps = sandbox / "maps"
    (maps / "pdd").mkdir()
    real_map = Path(capture.MAPS_DIR) / "pdd" / "箱包皮具_女包_男包__女包__手提包.json"
    shutil.copy(real_map, maps / "pdd" / real_map.name)
    monkeypatch.setattr(capture, "MAPS_DIR", maps)
    monkeypatch.setattr(llm, "call_llm_vision_json", lambda **kwargs: dict(PARSED_CAPTURE))

    at = _stage3(make_app, build_product).run()
    at.button(key="s3_new_cat_btn").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert at.text_input(key="new_cat_name")

    at.text_input(key="new_cat_name").set_value(PARSED_CAPTURE["category"]).run()
    find_uploader(at, "new_cat_img").set_value(("form.png", png(), "image/png"))
    at.run()
    find_button(at, "🔍 识图提取字段").click()
    at.run()

    assert not at.exception, at.exception[0].message
    written = list((maps / "pdd").glob("*.json"))
    assert len(written) == 2
    new_file = next(p for p in written if "单肩包" in p.name)
    assert json.loads(new_file.read_text(encoding="utf-8"))["category"] == PARSED_CAPTURE["category"]


def test_阶段三录入新类目_缺类目名时提示先填名称(make_app, build_product, find_button,
                                          find_uploader, png, sandbox, monkeypatch):
    """测试场景：只上传截图、未填类目全名。

    验证点：不调用识图，直接给出「请先填写类目全名」警告。

    预期结果：出现该警告，tmp maps 下不新增文件。
    """
    maps = sandbox / "maps"
    (maps / "pdd").mkdir()
    monkeypatch.setattr(capture, "MAPS_DIR", maps)

    at = _stage3(make_app, build_product).run()
    at.button(key="s3_new_cat_btn").click()
    at.run()
    find_uploader(at, "new_cat_img").set_value(("form.png", png(), "image/png"))
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("请先填写类目全名" in w.value for w in at.warning)
    assert list((maps / "pdd").glob("*.json")) == []


def test_阶段三识图提取失败给出错误提示(make_app, build_product, find_button,
                                 find_uploader, png, sandbox, monkeypatch):
    """测试场景：录入新类目时识图 provider 抛错。

    验证点：异常被捕获为可读错误，不产生字段定义文件。

    预期结果：出现「识图失败」错误，tmp maps 下无 json。
    """
    import llm

    maps = sandbox / "maps"
    (maps / "pdd").mkdir()
    monkeypatch.setattr(capture, "MAPS_DIR", maps)

    def boom(**kwargs):
        """模拟识图 provider 抛错（限流），验证异常被捕获且不落盘字段定义文件。"""
        raise RuntimeError("模型限流")

    monkeypatch.setattr(llm, "call_llm_vision_json", boom)

    at = _stage3(make_app, build_product).run()
    at.button(key="s3_new_cat_btn").click()
    at.run()
    at.text_input(key="new_cat_name").set_value("箱包皮具/女包/男包 > 女包 > 新类目").run()
    find_uploader(at, "new_cat_img").set_value(("form.png", png(), "image/png"))
    at.run()
    find_button(at, "🔍 识图提取字段").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("识图失败" in e.value for e in at.error)
    assert list((maps / "pdd").glob("*.json")) == []
