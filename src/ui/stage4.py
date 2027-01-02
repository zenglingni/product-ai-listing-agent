"""
ui.stage4 — 阶段四：主图与详情图生成（B-7，2027-01-02 从 app.py 搬出，函数体逐字未改）

职责：按颜色为每个 SKU 生成 5 张主图、为整品生成 12 张详情图，并提供预览、失败重试与完整导出。

输入：
    product["stage1"]（参考图来源，composite 优先、其次 images bytes）、
    product["stage2"]（文案与 image_impression，用于拼提示词）、
    product["stage4"]（ratio / engine / wenan 与两块生成结果 state）、全局键 show_s4_export。
输出：
    只写 product["stage4"]（sku_main_images / detail_images 的 status、image_paths、error）
    与全局键 show_s4_export / stage；图片落盘由 image_gen 负责，本模块只在
    _save_ref_images 里把实拍图 bytes 写成临时参考图。

约束：只依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN；
      image_gen 与 llm 是组件层用例的打桩边界，调用点不要挪到别处。
"""
import json
import os

import llm

import streamlit as st

import image_gen
from prompt_pdd import (ZHUTU_SYSTEM_PROMPT, build_xiangxitu_prompts,
                        build_zhutu_prompts_llm)
from ziduan import export_sku_rows


# 详情图可选比例；必须包含 ziduan 空态默认值 "3:4"（契约测试锁死了该默认值）。
RATIO_OPTIONS  = ["1:1", "3:4", "4:3", "9:16", "16:9"]


# 生图引擎：取值直接作为 image_gen.generate_shot_images 的 backend 参数。
ENGINE_OPTIONS = ["sora", "banana"]


# 图床中转地址；未配置时为空串，表示不走中转。
UPLOAD_SERVER  = os.getenv("PT_IMAGE_RELAY_BASE_URL", "")


def _init_stage4_sku(s1: dict, s4: dict):
    """按阶段一的颜色列表重建 sku_main_images，已有颜色的生成结果原样保留。"""
    existing = {item["color"]: item for item in s4["sku_main_images"]}
    new_list = []
    for row in s1["sku_rows"]:
        color = row["color"]
        if color in existing:
            new_list.append(existing[color])
        else:
            # 新颜色补一条 idle 记录；status 是主图区状态机的唯一依据。
            new_list.append({
                "color":       color,
                "engine":      "sora",
                "status":      "idle",
                "image_paths": [],
                "image_urls":  [],
            })
    s4["sku_main_images"] = new_list


def _save_ref_images(sku_row: dict) -> list[str]:
    """
    返回参考图路径列表。
    优先用 composite（合成参考图），没有则把 images bytes 写临时文件。
    """
    import tempfile
    import os
    # 优先用合成参考图
    if sku_row.get("composite") and os.path.exists(sku_row["composite"]):
        return [sku_row["composite"]]
    # fallback：把 images bytes 写临时文件
    # delete=False：文件要交给生图后端按路径读取，生命周期由系统临时目录回收，此处不清理。
    paths = []
    for img_bytes in sku_row.get("images", []):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
        tmp.write(img_bytes)
        tmp.close()
        paths.append(tmp.name)
    return paths


def render_stage4():
    """阶段四入口：全局设置 → 各颜色主图区 → 详情图区 → 底部跳转与导出面板。

    Args:
        无。s1 / s2 / s4 均在函数内从 st.session_state 读取。

    Returns:
        None。副作用：修改 product["stage4"]（设置项与两处生成结果）、全局键
        show_s4_export / stage；生成过程中会经 image_gen 落盘图片文件。
    """
    s1 = st.session_state.product["stage1"]
    s2 = st.session_state.product["stage2"]
    s4 = st.session_state.product["stage4"]
    # 识图结果是提示词的加分项，没有就退化为纯文案驱动，故用空字典兜底。
    imp = s2.get("image_impression") or {}

    _init_stage4_sku(s1, s4)

    # ── 全局设置 ──
    st.subheader("图片生成设置")
    c1, c2, c3 = st.columns(3)
    with c1:
        # 存档里的比例可能已不在候选表中，回退到 "3:4"（下标 1）而不是抛 ValueError。
        ratio_idx  = RATIO_OPTIONS.index(s4["ratio"]) if s4["ratio"] in RATIO_OPTIONS else 1
        s4["ratio"] = st.selectbox("详情图比例", RATIO_OPTIONS, index=ratio_idx, key="s4_ratio")
    with c2:
        # 同理，非法引擎值回退到 sora（下标 0），组件层用例专门覆盖了这条回退。
        engine_idx = ENGINE_OPTIONS.index(s4.get("engine","sora")) if s4.get("engine","sora") in ENGINE_OPTIONS else 0
        s4["engine"] = st.selectbox("生图引擎", ENGINE_OPTIONS, index=engine_idx, key="s4_engine",
                                    help="sora=即梦  banana=纳米香蕉")
    with c3:
        wenan = st.text_input("主图海报文案（选填，如：HOT SALE）",
                              value=s4.get("wenan",""), key="s4_wenan",
                              placeholder="留空则自动发挥")
        s4["wenan"] = wenan

    st.divider()

    # ══ 主图 ══
    st.subheader("主图生成（按颜色，每色5张）")

    _render_sku_main_images(imp, s1, s2, s4)

    st.divider()

    # ══ 详情图 ══
    st.subheader(f"详情图生成（12张，比例 {s4['ratio']}）")

    detail = s4["detail_images"]
    # 详情图只需要一张参考图：取第一个「有合成图或实拍图」的颜色，都没有则 first_row 为 None
    # （详情图区据此显示「请先在阶段一上传」而不是报错）。
    import os as _os4
    first_row = next(
        (r for r in s1["sku_rows"]
         if (r.get("composite") and _os4.path.exists(r["composite"])) or r.get("images")),
        None
    )

    c1, c2 = st.columns([3, 5])
    _render_detail_image_controls(c1, c2, detail, first_row, imp, s1, s2, s4)

    st.divider()

    # ── 底部操作 ──
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("← 返回平台适配"):
            st.session_state.stage = 3
            st.rerun()
    with c2:
        if st.button("下一步：带货视频 →", type="primary"):
            st.session_state.stage = 5
            st.rerun()
    with c3:
        # 全局键 show_s4_export 控制下面的导出面板是否展开。
        if st.button("📥 导出完整 JSON", key="s4_export_btn"):
            st.session_state.show_s4_export = not st.session_state.get("show_s4_export", False)

    _render_stage4_export(detail, s1, s2, s4)


def _render_sku_main_images(imp, s1, s2, s4):
    """每个颜色 SKU 的主图生成与预览（含张数选择与重生成）。"""
    # 状态机：idle →(点按钮置 running 并 rerun)→ running 分支真正调模型 → done / error，
    # error 再经「重试」回 idle。因此真正的生图发生在「下一次渲染」而不是点击那一次。
    for i, item in enumerate(s4["sku_main_images"]):
        color = item["color"]
        sku_row = next((r for r in s1["sku_rows"] if r["color"] == color), {})
        import os as _os3
        has_images = (bool(sku_row.get("images")) or
                      bool(sku_row.get("composite") and _os3.path.exists(sku_row.get("composite",""))))

        with st.container(border=True):
            c1, c2, c3 = st.columns([2, 2, 4])

            with c1:
                st.markdown(f"**{color}**")
                # 三种参考图状态按优先级展示：合成图 > 实拍图 > 无图（无图时下方不给生成按钮）。
                if sku_row.get("composite") and _os3.path.exists(sku_row.get("composite","")):
                    st.caption("✅ 合成参考图")
                elif sku_row.get("images"):
                    st.caption(f"📷 {len(sku_row['images'])} 张实拍图")
                else:
                    st.caption("❌ 无图片")

            with c2:
                if has_images:
                    # key 带行号（s4_main_{i}）/（s4_main_retry_{i}），组件层用例按 key 定位。
                    btn_label = "▶ 生成主图" if item["status"] != "running" else "⏳ 生成中..."
                    if st.button(btn_label, key=f"s4_main_{i}",
                                 disabled=(item["status"] == "running"), type="primary"):
                        item["status"] = "running"
                        st.rerun()

                    # 只有 running 才会真正请求模型：提交与执行分离，避免 rerun 打断长耗时调用。
                    if item["status"] == "running":
                        with st.spinner(f"正在生成 {color} 主图（共5张）..."):
                            try:
                                # 1. LLM 生成5条提示词
                                prompt_user = build_zhutu_prompts_llm(s1, s2, imp, s4.get("wenan",""))
                                prompts = llm.call_llm_json(prompt_user, ZHUTU_SYSTEM_PROMPT)
                                if isinstance(prompts, dict):
                                    # 有时模型返回 {"prompts": [...]}
                                    prompts = next(iter(prompts.values()))
                                # 过滤空项并统一转字符串，交给后端时只保证是非空文本列表。
                                prompts = [str(p) for p in prompts if p]

                                # 2. 把实拍图写到本地作参考
                                ref_paths = _save_ref_images(sku_row)

                                # 3. 生图
                                # 主图固定 1:1；模型名随引擎走，避免把 sora 的模型名传给 banana。
                                paths = image_gen.generate_shot_images(
                                    prompts       = prompts,
                                    ref_chars     = ref_paths,
                                    ref_scene     = None,
                                    upload_server = UPLOAD_SERVER,
                                    backend       = s4["engine"],
                                    model         = "gpt-image-2" if s4["engine"]=="sora" else "nano-banana",
                                    size          = "1:1",
                                )
                                item["image_paths"] = [p for p in paths if p]
                                item["status"]      = "done"
                                st.rerun()
                            except Exception as e:
                                item["status"] = "error"
                                item["error"]  = str(e)
                                st.rerun()
                else:
                    st.caption("请先上传实拍图")

            with c3:
                if item["status"] == "done" and item["image_paths"]:
                    st.caption(f"✅ {len(item['image_paths'])} 张")
                    cols = st.columns(min(len(item["image_paths"]), 5))
                    for j, path in enumerate(item["image_paths"][:5]):
                        with cols[j]:
                            try:
                                   st.image(path, width="stretch")
                            except Exception:
                                st.caption(f"图{j+1}")
                elif item["status"] == "error":
                    st.error(item.get("error","生成失败")[:200])
                    if st.button("重试", key=f"s4_main_retry_{i}"):
                        item["status"] = "idle"
                        st.rerun()


def _render_detail_image_controls(c1, c2, detail, first_row, imp, s1, s2, s4):
    """详情图生成控件区（比例、张数、引擎与生成按钮）。"""
    with c1:
        if first_row:
            btn_label = "▶ 生成详情图" if detail["status"] != "running" else "⏳ 生成中..."
            if st.button(btn_label, key="s4_detail_run",
                         disabled=(detail["status"] == "running"), type="primary"):
                detail["status"] = "running"
                st.rerun()

            if detail["status"] == "running":
                with st.spinner("正在生成12张详情图..."):
                    try:
                        # 1. 直接拼接12条提示词
                        prompts = build_xiangxitu_prompts(s1, s2, imp)

                        # 2. 参考图（用第一个有图的颜色）
                        ref_paths = _save_ref_images(first_row)

                        # 3. 生图
                        paths = image_gen.generate_shot_images(
                            prompts       = prompts,
                            ref_chars     = ref_paths,
                            ref_scene     = None,
                            upload_server = UPLOAD_SERVER,
                            backend       = s4["engine"],
                            model         = "gpt-image-2" if s4["engine"]=="sora" else "nano-banana",
                            size          = s4["ratio"],
                        )
                        detail["image_paths"] = [p for p in paths if p]
                        detail["status"]      = "done"
                        st.rerun()
                    except Exception as e:
                        detail["status"] = "error"
                        detail["error"]  = str(e)
                        st.rerun()
        else:
            st.caption("请先在阶段一上传任意颜色的实拍图")

        if detail["status"] == "error":
            st.error(detail.get("error","生成失败")[:200])
            if st.button("重试详情图"):
                detail["status"] = "idle"
                st.rerun()

    with c2:
        if detail["status"] == "done" and detail["image_paths"]:
            st.caption(f"✅ {len(detail['image_paths'])} 张")
            cols_per_row = 4
            paths = detail["image_paths"]
            for row_start in range(0, len(paths), cols_per_row):
                thumb_cols = st.columns(cols_per_row)
                for j, path in enumerate(paths[row_start:row_start+cols_per_row]):
                    with thumb_cols[j]:
                        try:
                               st.image(path, width="stretch")
                        except Exception:
                            st.caption(f"图{row_start+j+1}")


def _render_stage4_export(detail, s1, s2, s4):
    """阶段四导出面板。"""
    if st.session_state.get("show_s4_export"):
        s4_export = {
            "ratio":           s4["ratio"],
            "engine":          s4["engine"],
            "sku_main_images": [
                {k: v for k, v in item.items() if k != "error"}
                for item in s4["sku_main_images"]
            ],
            "detail_images": {k: v for k, v in detail.items() if k != "error"},
        }
        export_data = {
            "stage1": {**s1, "sku_rows": export_sku_rows(s1["sku_rows"])},
            "stage2": {k: v for k, v in s2.items() if k != "image_impression"},
            "stage3": st.session_state.product["stage3"],
            "stage4": s4_export,
        }
        payload = json.dumps(export_data, ensure_ascii=False, indent=2)
        st.code(payload, language="json")
        st.download_button("⬇ 下载 product_data.json", data=payload,
                           file_name="product_data.json", mime="application/json")
