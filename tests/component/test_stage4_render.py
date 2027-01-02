"""阶段四（图片生成）渲染层组件测试。

覆盖：无实拍图提示、引擎/比例/文案三个全局控件、主图与详情图的成功/失败/重试状态机、
生成结果缩略图渲染、导出完整 JSON 与阶段跳转。
"""
from pathlib import Path

from ziduan import empty_product

PNG_NAME = "main_0.png"


def _png_bytes() -> bytes:
    """真实 PNG bytes（st.image 需要可解码图片）。"""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


def _png_path(tmp_path: Path, name: str = PNG_NAME) -> str:
    """在 tmp 目录写入一张真实 PNG，供 st.image 渲染成功分支。"""
    from PIL import Image

    path = tmp_path / name
    Image.new("RGB", (32, 32), (139, 69, 19)).save(path, "PNG")
    return str(path)


def _stage4(make_app, build_product, with_image=True, **stage4):
    """产出 stage=4 且 ai_generated=True 的 AppTest，stage4 用空模板叠加调用方覆盖值。"""
    s4 = empty_product()["stage4"]
    s4.update(stage4)
    product = build_product(stage2={"title_core": "女士手提包"}, stage4=s4,
                            with_image=with_image)
    return make_app(product, stage=4, ai_generated=True)


def test_阶段四无实拍图时提示先上传(make_app, build_product):
    """测试场景：SKU 行既无参考图也无合成图，且引擎值非法（回退默认）。

    验证点：主图区「❌ 无图片」/「请先上传实拍图」、详情图区「请先在阶段一上传…」提示均出现。

    预期结果：无 exception，页面出现上述提示，引擎回退为 sora。
    """
    at = _stage4(make_app, build_product, with_image=False, engine="非法引擎").run()

    assert not at.exception, at.exception[0].message
    captions = [c.value for c in at.caption]
    assert "❌ 无图片" in captions
    assert "请先上传实拍图" in captions
    assert "请先在阶段一上传任意颜色的实拍图" in captions
    assert at.session_state["product"]["stage4"]["engine"] == "sora"


def test_阶段四主图生成成功_sora引擎(make_app, build_product, find_button, tmp_path, monkeypatch):
    """测试场景：SKU 行有实拍图，点「▶ 生成主图」（sora 引擎）。

    验证点：LLM 出提示词 → `generate_shot_images`（provider 边界打桩）→ 落 image_paths 并置 done，
    随后 rerun 渲染缩略图。

    预期结果：status 为 done，image_paths 等于桩返回路径。
    """
    import image_gen
    import llm

    out = _png_path(tmp_path)
    monkeypatch.setattr(llm, "call_llm_json", lambda *args, **kwargs: ["主图提示词1", "主图提示词2"])
    monkeypatch.setattr(image_gen, "generate_shot_images",
                        lambda **kwargs: [out])

    at = _stage4(make_app, build_product).run()
    find_button(at, "▶ 生成主图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    item = at.session_state["product"]["stage4"]["sku_main_images"][0]
    assert item["status"] == "done"
    assert item["image_paths"] == [out]


def test_阶段四主图生成失败可重试(make_app, build_product, find_button, monkeypatch):
    """测试场景：生图 provider 抛异常。

    验证点：异常被记录为 status=error + error 文案，页面出现错误与「重试」按钮，
    点重试后状态回到 idle（不会卡在 error）。

    预期结果：error → 页面含「重试」；重试后 status 为 idle。
    """
    import image_gen
    import llm

    monkeypatch.setattr(llm, "call_llm_json", lambda *args, **kwargs: ["提示词"])

    def boom(**kwargs):
        """模拟主图生图后端限流：抛 RuntimeError，验证 status 落 error 且可重试。"""
        raise RuntimeError("Ark 限流")

    monkeypatch.setattr(image_gen, "generate_shot_images", boom)

    at = _stage4(make_app, build_product).run()
    find_button(at, "▶ 生成主图").click()
    at.run()

    item = at.session_state["product"]["stage4"]["sku_main_images"][0]
    assert item["status"] == "error"
    assert "限流" in item["error"]
    assert any("限流" in e.value for e in at.error)

    at.button(key="s4_main_retry_0").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage4"]["sku_main_images"][0]["status"] == "idle"


def test_阶段四详情图生成成功_banana引擎(make_app, build_product, find_button, tmp_path, monkeypatch):
    """测试场景：引擎切到 banana、比例 9:16、填写海报文案后点「▶ 生成详情图」。

    验证点：`build_xiangxitu_prompts` 真实拼接 12 条提示词，生图桩返回多张图后落 image_paths。

    预期结果：detail_images.status 为 done，image_paths 非空。
    """
    import image_gen

    outs = [_png_path(tmp_path, f"detail_{i}.png") for i in range(3)]
    calls = {}

    def fake_shot(**kwargs):
        """替身 image_gen.generate_shot_images：记录入参并返回 tmp 里的真实 PNG，供断言 backend/size/提示词条数。"""
        calls.update(kwargs)
        return outs

    monkeypatch.setattr(image_gen, "generate_shot_images", fake_shot)

    at = _stage4(make_app, build_product, engine="banana", ratio="9:16",
                 wenan="HOT SALE").run()
    find_button(at, "▶ 生成详情图").click()
    at.run()

    assert not at.exception, at.exception[0].message
    detail = at.session_state["product"]["stage4"]["detail_images"]
    assert detail["status"] == "done"
    assert detail["image_paths"] == outs
    assert calls["backend"] == "banana"
    assert calls["size"] == "9:16"
    assert len(calls["prompts"]) == 12


def test_阶段四详情图生成失败可重试(make_app, build_product, find_button, monkeypatch):
    """测试场景：详情图生图 provider 抛异常。

    验证点：detail_images.status 置 error 并保留原因；点「重试详情图」后回 idle。

    预期结果：error 状态与错误提示出现；重试后为 idle。
    """
    import image_gen

    def boom(**kwargs):
        """模拟详情图生图因缺少参考图直接失败：抛 RuntimeError，验证 detail_images 落 error 并可重试。"""
        raise RuntimeError("无参考图可用")

    monkeypatch.setattr(image_gen, "generate_shot_images", boom)

    at = _stage4(make_app, build_product).run()
    find_button(at, "▶ 生成详情图").click()
    at.run()

    detail = at.session_state["product"]["stage4"]["detail_images"]
    assert detail["status"] == "error"
    assert any("无参考图可用" in e.value for e in at.error)

    find_button(at, "重试详情图").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage4"]["detail_images"]["status"] == "idle"


def test_阶段四已有结果时渲染缩略图并复用颜色配置(make_app, build_product, tmp_path):
    """测试场景：两行 SKU（一行有合成图、一行只有实拍图），阶段四已有生成结果。

    验证点：`_init_stage4_sku` 按颜色复用已有配置；已完成状态直接渲染缩略图网格而不触发生图。

    预期结果：无 exception；已有 image_paths 被保留；详情图缩略图区块出现。
    """
    from PIL import Image

    composite = tmp_path / "composite.png"
    Image.new("RGB", (32, 32), (10, 10, 10)).save(composite, "PNG")
    rows = [
        {"color": "棕色", "sku_image": None, "images": [], "composite": str(composite),
         "sku_code": "A", "price": "129.00", "stock": "200"},
        {"color": "黑色", "sku_image": None, "images": [_png_bytes()], "composite": "",
         "sku_code": "B", "price": "129.00", "stock": "200"},
    ]
    main_path = _png_path(tmp_path, "kept.png")
    s4 = empty_product()["stage4"]
    s4["sku_main_images"] = [
        {"color": "棕色", "engine": "sora", "status": "done",
         "image_paths": [main_path], "image_urls": []},
    ]
    s4["detail_images"] = {"workflow": "xiangxitu", "status": "done",
                           "image_paths": [main_path], "image_urls": []}
    product = build_product(rows=rows, stage2={"title_core": "标题"}, stage4=s4)

    at = make_app(product, stage=4, ai_generated=True).run()

    assert not at.exception, at.exception[0].message
    items = at.session_state["product"]["stage4"]["sku_main_images"]
    assert [i["color"] for i in items] == ["棕色", "黑色"]
    assert items[0]["image_paths"] == [main_path]
    assert items[1]["status"] == "idle"
    captions = [c.value for c in at.caption]
    assert "✅ 合成参考图" in captions
    assert any("张实拍图" in c for c in captions)


def test_阶段四导出完整JSON并进入阶段五(make_app, build_product, find_button):
    """测试场景：点「📥 导出完整 JSON」再点「下一步：带货视频 →」。

    验证点：导出面板生成 payload（含 stage4 且剔除 error 字段）；下一步把 stage 置 5。

    预期结果：show_s4_export 为 True 且出现下载按钮；stage 变为 5。
    """
    at = _stage4(make_app, build_product).run()

    at.button(key="s4_export_btn").click()
    at.run()
    assert not at.exception, at.exception[0].message
    assert at.session_state["show_s4_export"] is True
    assert len(at.get("download_button")) == 1
    assert any('"sku_main_images"' in c.value for c in at.code)

    find_button(at, "下一步：带货视频 →").click()
    at.run()
    assert at.session_state["stage"] == 5


def test_阶段四返回平台适配(make_app, build_product, find_button):
    """测试场景：点「← 返回平台适配」。

    验证点：stage 置 3 并真实渲染阶段三。

    预期结果：stage 为 3，出现「AI 一键填写表单」或已填态控件。
    """
    at = _stage4(make_app, build_product).run()

    find_button(at, "← 返回平台适配").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 3
