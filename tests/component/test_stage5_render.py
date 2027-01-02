"""阶段五（带货视频）渲染层组件测试。

覆盖：普通带货单容器渲染、参考图勾选、口播文案生成、
普通视频状态机（idle → running → done / 失败 / 无地址 / 重新生成）、
手动查询任务与阶段返回。
"""
import io

from PIL import Image

from ziduan import empty_product

TWO_SCRIPTS = "第一段：外观材质\n===脚本分隔===\n第二段：场景功能"


def _png_bytes() -> bytes:
    """真实 PNG bytes（st.image 需要可解码图片）。"""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


PNG_BYTES = _png_bytes()


def _stage5(make_app, build_product, with_image=True, **stage5):
    """产出 stage=5 且 ai_generated=True 的 AppTest，stage2 预置标题与卖点、stage5 可被覆盖。"""
    s5 = empty_product()["stage5"]
    s5.update(stage5)
    product = build_product(stage2={"title_core": "女士手提包", "selling_points": ["头层质感", "大容量"]},
                            stage5=s5, with_image=with_image)
    return make_app(product, stage=5, ai_generated=True)


def test_阶段五无参考图与无合成图时给出提示(make_app, build_product):
    """测试场景：阶段一既没有实拍图也没有合成图。

    验证点：带货视频区给出「请先在阶段一…」提示，且不渲染生成按钮；
             精品带货（15秒）整块入口（tab / 文案 / 视频按钮）已下线。

    预期结果：无 exception，普通视频提示出现，页面无任何精品/精致控件。
    """
    at = _stage5(make_app, build_product, with_image=False).run()

    assert not at.exception, at.exception[0].message
    warnings = [w.value for w in at.warning]
    assert "请先在阶段一上传实拍图或生成合成图" in warnings
    assert "请先在阶段一生成合成图" not in warnings
    labels = [b.label for b in at.button]
    assert not any("精品" in x or "精致" in x for x in labels), labels


def test_阶段五勾选参考图写回selected_images(make_app, build_product):
    """测试场景：实拍图存在时勾选第一张参考图。

    验证点：勾选状态每轮都重建 `stage5.selected_images`（未勾选即为空）。

    预期结果：勾选后 selected_images 长度为 1，且 label 为「棕色 参考图1」。
    """
    at = _stage5(make_app, build_product).run()
    assert not at.exception, at.exception[0].message
    assert at.session_state["product"]["stage5"]["selected_images"] == []

    at.checkbox(key="s5_sel_0").check()
    at.run()

    selected = at.session_state["product"]["stage5"]["selected_images"]
    assert len(selected) == 1
    assert selected[0]["label"] == "棕色 参考图1"


def test_阶段五生成两段口播文案(make_app, build_product, find_button, monkeypatch):
    """测试场景：点「🤖 生成两段口播文案」。

    验证点：`llm.call_llm`（provider 边界）返回双段文本，经 `parse_two_scripts` 拆分后写入
    script1/script2，并把 script_status 置 done。

    预期结果：两段脚本非空且不相同，出现两个可编辑文本框。
    """
    import llm

    monkeypatch.setattr(llm, "call_llm", lambda *args, **kwargs: TWO_SCRIPTS)

    at = _stage5(make_app, build_product).run()
    find_button(at, "🤖 生成两段口播文案").click()
    at.run()

    assert not at.exception, at.exception[0].message
    s5 = at.session_state["product"]["stage5"]
    assert s5["script_status"] == "done"
    assert s5["script1"] and s5["script2"]
    assert s5["script1"] != s5["script2"]
    assert at.text_area(key="s5_sc1")


def test_阶段五口播文案生成失败提示(make_app, build_product, find_button, monkeypatch):
    """测试场景：口播文案 provider 抛异常。

    验证点：错误被捕获为「生成失败」，script1 保持为空。

    预期结果：出现错误提示，script1 为空。
    """
    import llm

    def boom(*args, **kwargs):
        """模拟口播文案 LLM 调用失败（余额不足）：抛 RuntimeError，验证提示「生成失败」且脚本保持空。"""
        raise RuntimeError("模型余额不足")

    monkeypatch.setattr(llm, "call_llm", boom)

    at = _stage5(make_app, build_product).run()
    find_button(at, "🤖 生成两段口播文案").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("生成失败" in e.value for e in at.error)
    assert at.session_state["product"]["stage5"]["script1"] == ""


def test_阶段五普通视频成功状态机(make_app, build_product, find_button, monkeypatch):
    """测试场景：已有脚本与勾选参考图，点「🎬 生成两段视频」，两个任务都返回 SUCCESS。

    验证点：提交任务 → 轮询 → 下载 → 标记 done，且 path1/path2 落盘。

    预期结果：video_status 为 done，path1/path2 指向下载结果。
    """
    import video_gen

    monkeypatch.setattr(video_gen, "create_video", lambda prompt, image_bytes, filename="x.png": "task-1")
    monkeypatch.setattr(video_gen, "query_task", lambda tid: {
        "task_status": "SUCCESS", "video_result": [{"url": f"https://cdn.fake/{tid}.mp4"}],
    })
    monkeypatch.setattr(video_gen, "download_video",
                        lambda url: f"/tmp/{url.rsplit('/', 1)[-1]}")

    png_bytes = Image.new("RGB", (8, 8)).tobytes()
    at = _stage5(make_app, build_product, script1="脚本1", script2="脚本2",
                 selected_images=[{"color": "棕色", "label": "棕色 参考图1", "img_idx": 0,
                                   "bytes": png_bytes}]).run()

    find_button(at, "🎬 生成两段视频").click()
    at.run()

    assert not at.exception, at.exception[0].message
    s5 = at.session_state["product"]["stage5"]
    assert s5["video_status"] == "done"
    assert s5["path1"] and s5["path2"]


def test_阶段五普通视频失败分支(make_app, build_product, find_button, monkeypatch):
    """测试场景：轮询返回终态失败（FAIL）。

    验证点：`FINAL_STATUSES` 命中后不再等待、不触发下载，直接结束状态机。
    注：结束时会 `st.rerun()`，故「生成失败」警告不可见，只能断言状态与下载调用次数。

    预期结果：video_status 为 done，path1/path2 为空，download_video 零调用。
    """
    import video_gen

    downloads = []
    monkeypatch.setattr(video_gen, "create_video", lambda *args, **kwargs: "task-fail")
    monkeypatch.setattr(video_gen, "query_task", lambda tid: {"task_status": "FAIL"})
    monkeypatch.setattr(video_gen, "download_video", lambda url: downloads.append(url))

    at = _stage5(make_app, build_product, script1="脚本1", script2="脚本2",
                 selected_images=[{"color": "棕色", "label": "棕色 参考图1", "img_idx": 0,
                                   "bytes": PNG_BYTES}]).run()

    find_button(at, "🎬 生成两段视频").click()
    at.run()

    assert not at.exception, at.exception[0].message
    s5 = at.session_state["product"]["stage5"]
    assert s5["video_status"] == "done"
    assert not s5["path1"] and not s5["path2"]
    assert downloads == []


def test_阶段五成功状态但无视频地址时告警(make_app, build_product, find_button, monkeypatch):
    """测试场景：任务返回 SUCCESS 但响应里没有可下载地址。

    验证点：`extract_video_url` 返回 None 时只告警、不下载、不抛异常。

    预期结果：video_status 为 done，path1/path2 为空，download_video 零调用。
    """
    import video_gen

    downloads = []
    monkeypatch.setattr(video_gen, "create_video", lambda *args, **kwargs: "task-nourl")
    monkeypatch.setattr(video_gen, "query_task", lambda tid: {"task_status": "SUCCESS"})
    monkeypatch.setattr(video_gen, "download_video", lambda url: downloads.append(url))

    at = _stage5(make_app, build_product, script1="脚本1", script2="脚本2",
                 selected_images=[{"color": "棕色", "label": "棕色 参考图1", "img_idx": 0,
                                   "bytes": PNG_BYTES}]).run()

    find_button(at, "🎬 生成两段视频").click()
    at.run()

    assert not at.exception, at.exception[0].message
    s5 = at.session_state["product"]["stage5"]
    assert s5["video_status"] == "done"
    assert not s5["path1"] and not s5["path2"]
    assert downloads == []


def test_阶段五完成后可重新生成(make_app, build_product, find_button):
    """测试场景：已处于 done 态（含两条视频与合并结果），点「🔄 重新生成」。

    验证点：清空 task_id/path/merged_path 并把状态置回 idle。

    预期结果：video_status 为 idle，四个路径字段为空。
    """
    at = _stage5(make_app, build_product, script1="脚本1", script2="脚本2",
                 video_status="done", task_id1="t1", task_id2="t2",
                 path1="/tmp/a.mp4", path2="/tmp/b.mp4", merged_path="/tmp/m.mp4",
                 selected_images=[{"color": "棕色", "label": "棕色 参考图1", "img_idx": 0,
                                   "bytes": PNG_BYTES}]).run()
    assert not at.exception, at.exception[0].message

    find_button(at, "🔄 重新生成").click()
    at.run()

    s5 = at.session_state["product"]["stage5"]
    assert s5["video_status"] == "idle"
    assert s5["task_id1"] == "" and s5["path1"] == "" and s5["merged_path"] == ""


def test_阶段五手动查询任务(make_app, build_product, find_button, monkeypatch):
    """测试场景：在「🔍 手动查询任务」里填任务 ID 并点查询。

    验证点：`query_task` 结果以 json 展示，含 video_url 时额外渲染视频。

    预期结果：无 exception，页面出现该任务 ID 对应的原始响应。
    """
    import video_gen

    monkeypatch.setattr(video_gen, "query_task",
                        lambda tid: {"task_status": "SUCCESS", "video_url": "https://cdn.fake/x.mp4"})

    at = _stage5(make_app, build_product).run()
    at.text_input(key="s5_mid").set_value("task-manual").run()
    at.button(key="s5_q").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert any("task_status" in j.value for j in at.json)


def test_阶段五返回图片生成(make_app, build_product, find_button):
    """测试场景：点「← 返回图片生成」。

    验证点：stage 置 4 并真实渲染阶段四。

    预期结果：stage 为 4，出现「生成详情图」按钮。
    """
    at = _stage5(make_app, build_product).run()

    find_button(at, "← 返回图片生成").click()
    at.run()

    assert not at.exception, at.exception[0].message
    assert at.session_state["stage"] == 4
    assert find_button(at, "▶ 生成详情图")
