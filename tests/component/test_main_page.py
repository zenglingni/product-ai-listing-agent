"""主页面（app.main）组件测试：存档区、一键全流程、导航切换。

覆盖：配置齐全时不提示、商品保存/加载、上架存档查看、上传 JSON 恢复、完整导出、
一键生成的前置检查与全流程（provider 全部走打桩边界）、导航栏切阶段。
"""
import json
from pathlib import Path

from ziduan import empty_product, export_product

PDD_CATEGORY = "箱包皮具/女包/男包 > 女包 > 手提包"


def _archive(sandbox: Path, name: str = "旧款包") -> Path:
    """在 tmp 的 products 目录写入一份结构完整的商品存档。"""
    path = sandbox / "products" / f"product_{name}_20270101_101010.json"
    path.write_text(json.dumps({
        "saved_at": "2027-01-01 10:10:10",
        "stage1": {**empty_product()["stage1"], "name_zh": name},
        "stage2": {"title_core": "旧标题"},
    }, ensure_ascii=False), encoding="utf-8")
    return path


def test_主页配置齐全时不提示缺失配置(make_app, monkeypatch):
    """测试场景：所有 AI 服务配置齐全（`config.missing_config` 返回空）。

    验证点：`_render_config_status` 走「无缺失」分支，不渲染任何缺失告警。

    预期结果：无 exception，页面没有「AI 服务未配置」告警。

    C-4（2027-01-02 CI 失败修复）：本用例曾在 CI 上失败、本机却通过 ——
    原因是渲染端用 `from config import missing_config` 把函数绑死了，打桩不生效，
    本机又因存在 `.env`、缺失列表天然为空而"碰巧绿"。除了把渲染端改为调用时读模块属性，
    这里追加一段"补丁必须生效"的反向断言：打桩成有缺失时横幅必须出现。
    这样即使将来有人再写回值导入，本用例会立刻变红，而不是靠环境侥幸。
    """
    import config

    monkeypatch.setattr(config, "missing_config", lambda: [])

    at = make_app().run()

    assert not at.exception, at.exception[0].message
    assert not any("未配置" in w.value for w in at.warning)

    # 反向验证：同一打桩点改为返回 1 项缺失，横幅必须出现（证明打桩点确实被读取）
    # 桩数据照 config.missing_config 的真实 schema 构造（feature/purpose/missing 三键）
    monkeypatch.setattr(config, "missing_config", lambda: [
        {"feature": "文案生成",
         "purpose": "打桩用：验证横幅渲染路径",
         "missing": ["DEEPSEEK_API_KEY"]},
    ])
    at2 = make_app().run()

    assert not at2.exception, at2.exception[0].message
    assert any("未配置" in w.value for w in at2.warning), "打桩未生效：渲染端没有读取 config.missing_config"


def test_主页保存当前商品(make_app, build_product, sandbox):
    """测试场景：点存档区「💾 保存当前商品」。

    验证点：`listing.save_product` 写入重定向后的 products 目录，并提示保存路径。

    预期结果：products 目录新增 1 个 json，页面出现「已保存」。
    """
    at = make_app(build_product()).run()

    next(b for b in at.button if b.label == "💾 保存当前商品").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("已保存" in s.value for s in at.success)
    assert len(list((sandbox / "products").glob("product_*.json"))) == 1


def test_主页加载商品存档(make_app, build_product, sandbox):
    """测试场景：存在商品存档，选中后点「✅ 加载商品」。

    验证点：`load_product_base` 覆盖 stage1/stage2，并按 title_core 置 ai_generated。

    预期结果：stage1.name_zh 变为存档名，ai_generated 为 True。
    """
    _archive(sandbox)
    at = make_app(build_product(rows=[])).run()

    at.selectbox(key="prod_select").set_value("旧款包 (2027-01-01 10:10)").run()
    next(b for b in at.button if b.label == "✅ 加载商品").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage1"]["name_zh"] == "旧款包"
    assert at.session_state["ai_generated"] is True


def test_主页查看上架存档(make_app, sandbox):
    """测试场景：存在上架存档，选中后点「✅ 查看上架数据」。

    验证点：`load_listing` 读取的 JSON 以 `st.json` 展示。

    预期结果：页面出现含 filled_form 的 JSON 元素，无 exception。
    """
    listing_file = sandbox / "listings" / "pdd_箱包皮具_女包_20270101.json"
    listing_file.write_text(json.dumps({
        "saved_at": "2027-01-01 12:00:00",
        "product_name": "女士手提包",
        "platform": "pdd",
        "category": PDD_CATEGORY,
        "filled_form": {"商品标题": "女士手提包"},
        "sku_matrix": [],
    }, ensure_ascii=False), encoding="utf-8")

    at = make_app().run()
    at.selectbox(key="listing_select").set_value(
        f"女士手提包 · pdd · {PDD_CATEGORY} (2027-01-01 12:00)").run()
    next(b for b in at.button if b.label == "✅ 查看上架数据").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("filled_form" in item.value for item in at.json)


def test_主页上传JSON恢复商品(make_app, find_uploader):
    """测试场景：在导出 tab 上传 product_data.json 后点「✅ 确认恢复」。

    验证点：`load_product` 复原 product，并按 stage2.title_core 置 ai_generated。

    预期结果：stage1.name_zh 为上传内容里的名称，无 exception。
    """
    payload = export_product(empty_product() | {
        "stage1": {**empty_product()["stage1"], "name_zh": "上传恢复的商品"},
    }).encode("utf-8")

    at = make_app().run()
    find_uploader(at, "json_uploader").set_value(("p.json", payload, "application/json"))
    at.run()
    next(b for b in at.button if b.label == "✅ 确认恢复").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage1"]["name_zh"] == "上传恢复的商品"


def test_主页导出完整JSON(make_app, build_product):
    """测试场景：点「📥 导出完整 JSON」。

    验证点：`export_product` 结果直接作为下载按钮数据，控件出现。

    预期结果：出现 1 个下载按钮，无 exception。
    """
    at = make_app(build_product()).run()

    at.button(key="s5_export_btn").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert len(at.get("download_button")) == 1


def test_一键生成前置检查不足时只提示不渲染按钮(make_app):
    """测试场景：全新商品（无名称/无参考图）展开「🚀 一键生成全流程」。

    验证点：前置检查未通过时给出提示，且不渲染「🚀 开始一键生成」按钮。

    预期结果：出现「请先完成阶段一」警告，按钮不存在。
    """
    at = make_app().run()

    assert not at.exception, at.exception[0].message
    assert any("请先完成阶段一" in w.value for w in at.warning)
    assert not any(b.label == "🚀 开始一键生成" for b in at.button)


def test_一键生成全流程跑通(make_app, build_product, sandbox, tmp_path, monkeypatch):
    """测试场景：商品信息完整，点「🚀 开始一键生成」，全部 provider 走打桩边界。

    验证点：识图 → stage2 文案 → 平台表单 → 主图/详情图 → 普通带货视频 五步串起来，
    全程无未捕获异常，末端自动保存商品存档。

    预期结果：stage2 文案被回填、stage3 表单已生成、stage4 主图/详情图状态为 done、
    stage5 两个任务号已写入，products 目录新增存档。
    """
    import image_gen
    import llm
    import video_gen

    from PIL import Image

    ref = tmp_path / "ref.png"
    Image.new("RGB", (32, 32), (139, 69, 19)).save(ref, "PNG")
    shot = tmp_path / "shot.png"
    Image.new("RGB", (32, 32), (0, 0, 0)).save(shot, "PNG")

    payload = {
        "title_core": "女士手提包",
        "description": "描述",
        "selling_points": ["头层质感", "大容量"],
        "prompts": ["主图提示词1", "主图提示词2"],
        "商品标题": "女士手提包",
    }
    monkeypatch.setattr(llm, "call_llm_json", lambda *args, **kwargs: dict(payload))
    monkeypatch.setattr(llm, "call_llm_vision_json", lambda *args, **kwargs: {"colors_detected": ["棕色"]})
    monkeypatch.setattr(llm, "call_llm", lambda *args, **kwargs: "第一段\n===\n第二段")
    monkeypatch.setattr(image_gen, "generate_shot_images", lambda **kwargs: [str(shot)])
    monkeypatch.setattr(video_gen, "create_video", lambda *args, **kwargs: "task-one")

    product = build_product(stage2={})
    product["stage1"]["sku_rows"][0]["composite"] = str(ref)
    product["stage1"]["sku_rows"][0]["images"] = []
    at = make_app(product).run()

    next(b for b in at.button if b.label == "🚀 开始一键生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    state = at.session_state["product"]
    assert state["stage2"]["title_core"] == "女士手提包"
    assert state["stage3"]["pdd"]["form_generated"] is True
    assert all(i["status"] == "done" for i in state["stage4"]["sku_main_images"])
    assert state["stage4"]["detail_images"]["status"] == "done"
    assert state["stage5"]["task_id1"] == "task-one"
    assert len(list((sandbox / "products").glob("product_*.json"))) == 1


def test_导航栏可切换到其他阶段(make_app):
    """测试场景：点导航栏的「阶段二」按钮。

    验证点：导航按钮把 `stage` 置 2 并 rerun 到阶段二。

    预期结果：stage 为 2，出现「🤖 一键 AI 生成」按钮。
    """
    at = make_app().run()

    at.button(key="nav_2").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 2
    assert any(b.label == "🤖 一键 AI 生成" for b in at.button)
