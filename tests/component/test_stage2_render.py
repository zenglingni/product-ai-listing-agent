"""阶段二（AI 详细字段）渲染层组件测试。

覆盖：未生成态/已生成态两态、识图入口与结果回填、识图失败两种异常分支、
文案一键生成与字段回填、几种生成失败分支、导出 JSON 与阶段跳转、on_change 回调。
"""
from ziduan import empty_product

IMPRESSION = {
    "colors_detected": ["棕色", "黑色"],
    "material_guess": "PU皮革",
    "style_tags": ["通勤", "简约"],
    "texture_detail": "细纹压花",
    "hardware_detail": "古铜色五金",
    "structure_detail": "单肩/斜挎两用",
}

LLM_PAYLOAD = {
    "title_core": "女士手提包通勤大容量",
    "description": "头层质感 PU 皮，通勤百搭。",
    "differentiation": "轻量减负",
    "detail_page_structure": "场景图→细节图→尺寸图",
    "after_sale_notes": "7天无理由退换",
    "keywords_backend": "女包 手提包",
    "selling_points": ["头层质感", "大容量", "通勤百搭", "轻量", "耐磨"],
    "use_scenes": ["通勤", "约会"],
    "keywords_core": ["女包", "手提包"],
    "keywords_longtail": ["女士手提包大容量"],
    "target_audience": ["上班族"],
}


def test_阶段二未生成态_显示识图与生成入口(make_app, build_product, find_button):
    """测试场景：stage=2、已有实拍图但未识图、未生成文案。

    验证点：渲染「检测到 N 张实拍图」提示 + AI 分析实拍图按钮 + 一键 AI 生成按钮。

    预期结果：无 exception，两个按钮都存在，页面仍停留在 stage 2。
    """
    at = make_app(build_product(), stage=2).run()

    assert not at.exception, at.exception[0].message
    assert any("张实拍图" in i.value for i in at.info)
    assert find_button(at, "🔍 AI 分析实拍图")
    assert find_button(at, "🤖 一键 AI 生成")
    assert at.session_state["stage"] == 2


def test_阶段二识图成功回填并展示摘要(make_app, build_product, find_button, monkeypatch):
    """测试场景：点击「🔍 AI 分析实拍图」，provider 返回完整识图结构。

    验证点：`llm.call_llm_vision_json` 在 provider 边界被打桩；结果写入 `stage2.image_impression`
    并 rerun 展示颜色/材质/风格/质感等摘要。

    预期结果：impression 等于桩返回值，摘要展开区出现「识别颜色」等文案。
    """
    import llm

    monkeypatch.setattr(llm, "call_llm_vision_json", lambda **kwargs: IMPRESSION)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🔍 AI 分析实拍图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage2"]["image_impression"] == IMPRESSION
    texts = [m.value for m in at.markdown] + [w.value for w in at.get("text")]
    assert any("识别颜色" in t for t in texts)


def test_阶段二识图解析失败给出可读错误(make_app, build_product, find_button, monkeypatch):
    """测试场景：识图返回无法解析为 JSON（provider 抛 ValueError）。

    验证点：走 ValueError 分支，提示「识图结果解析失败」并展示原始输出。

    预期结果：出现错误提示，impression 仍为空。
    """
    import llm

    def boom(**kwargs):
        """模拟识图返回非 JSON 文本：抛 ValueError，触发 app.py 的「解析失败」分支。"""
        raise ValueError("模型多输出了一句解释")

    monkeypatch.setattr(llm, "call_llm_vision_json", boom)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🔍 AI 分析实拍图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("识图结果解析失败" in e.value for e in at.error)
    assert at.session_state["product"]["stage2"]["image_impression"] == {}


def test_阶段二识图接口异常给出错误提示(make_app, build_product, find_button, monkeypatch):
    """测试场景：识图 HTTP 层异常（非 JSON 解析问题）。

    验证点：走 Exception 分支，错误文案带「识图失败」。

    预期结果：出现「识图失败：...」错误，页面无未捕获异常。
    """
    import llm

    def boom(**kwargs):
        """模拟识图接口层故障：抛 RuntimeError，触发「识图失败」通用异常分支。"""
        raise RuntimeError("连接超时")

    monkeypatch.setattr(llm, "call_llm_vision_json", boom)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🔍 AI 分析实拍图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("识图失败" in e.value for e in at.error)


def test_阶段二已识图时可重新识图清空结果(make_app, build_product, find_button):
    """测试场景：已有识图结果，用户点「🔄 重新识图」。

    验证点：清空 `stage2.image_impression` 后 rerun 回到未识图态。

    预期结果：impression 变为空 dict。
    """
    at = make_app(build_product(stage2={"image_impression": IMPRESSION}), stage=2).run()
    assert not at.exception, at.exception[0].message

    find_button(at, "🔄 重新识图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage2"]["image_impression"] == {}


def test_阶段二文案生成成功并回填所有字段(make_app, build_product, find_button, monkeypatch):
    """测试场景：点击「🤖 一键 AI 生成」，LLM 返回完整的 stage2 字段。

    验证点：str 字段与 list 字段分别写回，`ai_generated` 置 True 并 rerun 展示编辑区。

    预期结果：title_core / selling_points 与桩返回一致，出现「重新 AI 生成」按钮。
    """
    import llm

    monkeypatch.setattr(llm, "call_llm_json", lambda *args, **kwargs: LLM_PAYLOAD)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🤖 一键 AI 生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["ai_generated"] is True
    s2 = at.session_state["product"]["stage2"]
    assert s2["title_core"] == LLM_PAYLOAD["title_core"]
    assert s2["selling_points"] == LLM_PAYLOAD["selling_points"]
    assert at.text_input(key="s2_title_core")


def test_阶段二文案生成解析失败记录原始输出(make_app, build_product, find_button, monkeypatch):
    """测试场景：LLM 返回非 JSON 文本（provider 抛 ValueError）。

    验证点：`ai_raw_error` 落盘、`ai_generated` 保持 False、页面提示无法解析。

    预期结果：出现「AI 返回内容无法解析为 JSON」错误，ai_raw_error 非空。
    """
    import llm

    def boom(*args, **kwargs):
        """模拟 LLM 返回不可解析文本：抛 ValueError，让 ai_raw_error 记录原始输出。"""
        raise ValueError("原始输出：抱歉，我无法完成")

    monkeypatch.setattr(llm, "call_llm_json", boom)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🤖 一键 AI 生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["ai_generated"] is False
    assert "抱歉" in at.session_state["ai_raw_error"]
    assert any("无法解析" in e.value for e in at.error)


def test_阶段二文案生成接口异常(make_app, build_product, find_button, monkeypatch):
    """测试场景：LLM 调用发生网络/接口错误。

    验证点：走通用 Exception 分支，提示「网络或接口错误」。

    预期结果：出现该错误文案，ai_generated 仍为 False。
    """
    import llm

    def boom(*args, **kwargs):
        """模拟 LLM 调用网络/接口层故障：抛 RuntimeError，触发「网络或接口错误」分支。"""
        raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(llm, "call_llm_json", boom)

    at = make_app(build_product(), stage=2).run()
    find_button(at, "🤖 一键 AI 生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("网络或接口错误" in e.value for e in at.error)
    assert at.session_state["ai_generated"] is False


def test_阶段二已生成态展示全部编辑区并可导出(make_app, build_product, find_button):
    """测试场景：文案已生成（ai_generated=True），用户点「📥 导出 JSON」。

    验证点：SKU 汇总表、文案区、SEO 区全部渲染；导出后 `show_export` 打开并生成下载按钮。

    预期结果：无 exception，`show_export` 为 True，下载按钮存在。
    """
    product = build_product(stage2={
        "title_core": "女士手提包",
        "selling_points": ["头层质感"],
        "description": "描述",
        "use_scenes": ["通勤"],
        "keywords_core": ["女包"],
        "target_audience": ["上班族"],
    })
    at = make_app(product, stage=2, ai_generated=True).run()
    assert not at.exception, at.exception[0].message

    find_button(at, "📥 导出 JSON").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["show_export"] is True
    assert len(at.get("download_button")) == 1
    assert any('"title_core"' in c.value for c in at.code)


def test_阶段二已生成态可返回阶段一(make_app, build_product, find_button):
    """测试场景：已生成态下点「← 返回基础字段」。

    验证点：stage 置 1 并真实渲染阶段一。

    预期结果：stage 为 1，阶段一的「下一步」按钮存在。
    """
    at = make_app(build_product(stage2={"title_core": "标题"}), stage=2, ai_generated=True).run()

    find_button(at, "← 返回基础字段").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 1
    assert find_button(at, "下一步：AI 生成详细字段 →")


def test_阶段二已生成态可重新生成回到未生成态(make_app, build_product, find_button):
    """测试场景：已生成态下点「🔄 重新 AI 生成」。

    验证点：`ai_generated` 置回 False，页面回到「一键 AI 生成」入口（编辑区收起）。

    预期结果：ai_generated 为 False，且出现「🤖 一键 AI 生成」按钮。
    """
    at = make_app(build_product(stage2={"title_core": "标题"}), stage=2, ai_generated=True).run()

    find_button(at, "🔄 重新 AI 生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["ai_generated"] is False
    assert find_button(at, "🤖 一键 AI 生成")


def test_阶段二已生成态可进入阶段三(make_app, build_product, find_button):
    """测试场景：文案确认无误，点「下一步：平台适配 →」。

    验证点：stage 置 3 并真实渲染阶段三（表单未填态）。

    预期结果：stage 为 3，出现「AI 一键填写表单」按钮。
    """
    at = make_app(build_product(stage2={"title_core": "标题"}), stage=2, ai_generated=True).run()

    find_button(at, "下一步：平台适配 →").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 3
    assert find_button(at, "🤖 AI 一键填写表单")


def test_阶段二回调_单值与列表字段都能写回(make_app, build_product):
    """测试场景：修改标题（_s2）、卖点 1（_selling_point）、使用场景（_s2_list）。

    验证点：三种 on_change 回调分别写入 str / list[idx] / 逗号拆分后的 list。

    预期结果：title_core 为输入值；selling_points[0] 为输入值；use_scenes 被中英文逗号拆分。
    """
    at = make_app(build_product(stage2=empty_product()["stage2"]), stage=2,
                  ai_generated=True).run()

    at.text_input(key="s2_title_core").set_value("新标题").run()
    at.text_input(key="s2_sp_0").set_value("新卖点").run()
    at.text_input(key="s2_use_scenes").set_value("通勤，约会, 出差").run()

    assert not at.exception, at.exception[0].message
    s2 = at.session_state["product"]["stage2"]
    assert s2["title_core"] == "新标题"
    assert s2["selling_points"][0] == "新卖点"
    assert s2["use_scenes"] == ["通勤", "约会", "出差"]
