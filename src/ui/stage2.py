"""
ui.stage2 — 阶段二：AI 识图分析与文案生成（B-7，2027-01-02 从 app.py 搬出，函数体逐字未改）

职责：收集阶段一的实拍图/合成图 → 可选地先做一次识图 → 生成标题/卖点/描述/SEO →
      提供只读 SKU 汇总与 product_data.json 导出。

输入：
    product["stage1"]（取 sku_rows 的 images / composite，只读不改）、
    product["stage2"]（文案落点）、全局键 ai_generated / ai_raw_error / show_export。
输出：
    只写 product["stage2"] 与上述全局键；识图结果存 stage2["image_impression"]，
    该键属于中间产物，导出与存档时都会被剔除（契约见 tests/contract/test_contract_product_json.py）。
边界：
    只依赖 ui.common 与领域/集成层，禁止 import 其他 ui.stageN；LLM 调用统一走 llm 模块，
    组件层用例正是在 llm 这一层打桩，因此不得把 call_llm* 的调用挪进业务辅助函数。
"""
import json
import os

import streamlit as st

import llm
from prompt import (SYSTEM_PROMPT, VISION_SYSTEM_PROMPT,
                    build_image_analysis_prompt, build_stage2_prompt)
from ui.common import _s2, _s2_list, _selling_point
from ziduan import DEFAULT_STOCK, OUTPUT_FIELDS, export_sku_rows


def render_stage2():
    """阶段二入口：识图区 → AI 生成区 → 文案编辑区 → 导出面板，自上而下依次渲染。

    Args:
        无。s1 / s2 均在函数内从 st.session_state 取，保持与 AppTest 预置状态同源。

    Returns:
        None。副作用：修改 product["stage2"] 与 ai_generated / ai_raw_error / stage 等
        全局键；不落盘，导出仅生成本地下载内容。
    """
    s1 = st.session_state.product["stage1"]
    s2 = st.session_state.product["stage2"]

    # ── 识图区（有图才显示，优先合成图，其次参考图集）──
    _render_image_impression(s1, s2)

    st.divider()

    # ── AI 文案生成区 ──
    _render_ai_actions(s1, s2)

    # ── SKU 汇总（只读展示）──
    _render_copy_fields(s1, s2)

    _render_stage2_export(s1, s2)


def _render_image_impression(s1, s2):
    """识图区：收集实拍图/合成图、触发 AI 识图、展示分析印象。"""
    # 取图优先级：有合成图（composite 落盘文件）就用合成图，否则退回该颜色的全部实拍图，
    # 与阶段四/阶段五的参考图取用顺序保持一致。
    all_images = []
    all_filenames = []
    for row in s1["sku_rows"]:
        if row.get("composite") and os.path.exists(row["composite"]):
            # 直接 open 读 bytes 未显式关闭（拆分前既有行为），交给 GC 回收。
            all_images.append(open(row["composite"], "rb").read())
            all_filenames.append(f"{row['color']}_composite.jpg")
        else:
            for j, img_bytes in enumerate(row.get("images", [])):
                all_images.append(img_bytes)
                # 文件名随图片一起传给多模态接口，仅作标识用途，不落盘。
                all_filenames.append(f"{row['color']}_{j}.png")

    # 已有识图结果时不再展示按钮，避免误触覆盖（重新识图入口在下方折叠面板里）。
    if all_images and not s2.get("image_impression"):
        st.info(f"检测到 {len(all_images)} 张实拍图，可先让 AI 分析图片提升文案质量。")
        if st.button("🔍 AI 分析实拍图", use_container_width=True):
            with st.spinner("识图分析中..."):
                try:
                    impression = llm.call_llm_vision_json(
                        user_prompt=build_image_analysis_prompt(),
                        images=all_images,
                        system_prompt=VISION_SYSTEM_PROMPT,
                        filenames=all_filenames,
                    )
                    s2["image_impression"] = impression
                    st.rerun()
                except ValueError as e:
                    # ValueError 专指「模型输出不是合法 JSON」（llm 层统一抛），
                    # 与其他网络/接口异常分开提示，便于用户判断是重试还是改提示词。
                    st.error("识图结果解析失败")
                    with st.expander("查看原始输出"):
                        st.text(str(e))
                except Exception as e:
                    st.error(f"识图失败：{e}")

    # 显示识图结果摘要
    if s2.get("image_impression"):
        imp = s2["image_impression"]
        with st.expander("📷 图片分析结果（点击展开/收起）", expanded=False):
            c1, c2 = st.columns(2)
            with c1:
                if imp.get("colors_detected"):
                    st.write(f"**识别颜色**：{'、'.join(imp['colors_detected'])}")
                if imp.get("material_guess"):
                    st.write(f"**材质判断**：{imp['material_guess']}")
                if imp.get("style_tags"):
                    st.write(f"**风格标签**：{'、'.join(imp['style_tags'])}")
            with c2:
                if imp.get("texture_detail"):
                    st.write(f"**质感细节**：{imp['texture_detail']}")
                if imp.get("hardware_detail"):
                    st.write(f"**五金细节**：{imp['hardware_detail']}")
                if imp.get("structure_detail"):
                    st.write(f"**结构细节**：{imp['structure_detail']}")
            if st.button("🔄 重新识图"):
                # 置空即回到「未识图」分支，下次渲染重新出现「🔍 AI 分析实拍图」按钮。
                s2["image_impression"] = {}
                st.rerun()


def _render_ai_actions(s1, s2):
    """AI 文案生成按钮与最近一次失败原因提示。"""
    # ai_generated 是「文案是否已生成」的全局开关：未生成只渲染入口按钮，
    # 已生成则整块让位给下方的编辑区，这里仅补一条上次失败原因的折叠提示。
    if not st.session_state.ai_generated:
        impression = s2.get("image_impression") or None
        has_imp = bool(impression)
        st.info(
            f"将根据「{s1['category']} · {s1['name_zh']}」"
            f"{'+ 实拍图分析 ' if has_imp else ''}"
            f"生成详细字段。"
        )
        if st.button("🤖 一键 AI 生成", type="primary", use_container_width=True):
            with st.spinner("AI 生成中，约 30-60 秒..."):
                try:
                    data = llm.call_llm_json(
                        build_stage2_prompt(s1, impression),
                        SYSTEM_PROMPT,
                    )
                    for field in OUTPUT_FIELDS["str"]:
                        if field in data:
                            s2[field] = str(data[field])
                    # 只覆盖模型确实返回的键：缺失字段保留旧值，不给「重新生成」清零的机会；
                    # list 字段额外做类型校验，防止模型返回字符串把下游 '' .join 打崩。
                    for field in OUTPUT_FIELDS["list"]:
                        if field in data and isinstance(data[field], list):
                            s2[field] = data[field]
                    st.session_state.ai_generated = True
                    st.session_state.ai_raw_error = ""
                    st.rerun()
                except ValueError as e:
                    # 解析失败要把原始输出留到下次渲染，否则 st.error 会随重跑消失。
                    st.session_state.ai_raw_error = str(e)
                    st.error("AI 返回内容无法解析为 JSON")
                    with st.expander("查看原始输出"):
                        st.text(st.session_state.ai_raw_error)
                except Exception as e:
                    st.error(f"网络或接口错误：{e}")
        return

    if st.session_state.ai_raw_error:
        with st.expander("上次生成有解析错误"):
            st.text(st.session_state.ai_raw_error)


def _render_copy_fields(s1, s2):
    """文案结果编辑区（标题/卖点/SEO 与图片提示词）。"""
    st.subheader("SKU 汇总")
    sku_display = []
    for row in s1["sku_rows"]:
        # 只读派生表：库存为空时按 DEFAULT_STOCK 展示，与落盘时的库存默认值保持一致。
        sku_display.append({
            "颜色":   row["color"],
            "货号":   row["sku_code"] or "—",
            "价格(¥)": row["price"],
            "库存":   row["stock"] or str(DEFAULT_STOCK),
            "图片数": len(row.get("images", [])),
        })
    st.dataframe(sku_display, use_container_width=True, hide_index=True)

    st.divider()

    # ── 文案 ──
    st.subheader("文案")
    st.text_input("核心标题（60字内）", value=s2["title_core"],
                  key="s2_title_core", on_change=_s2, args=("title_core",))

    st.markdown("**产品卖点（5条）**")
    pts = s2["selling_points"]
    # 先补齐到 5 条（就地扩列表，写回 s2），再按下标固定渲染 5 个输入框，
    # 保证「重新生成」前后控件数量与 key（s2_sp_<i>）稳定。
    while len(pts) < 5:
        pts.append("")
    for i in range(5):
        st.text_input(f"卖点 {i+1}", value=pts[i], key=f"s2_sp_{i}",
                      on_change=_selling_point, args=(i,), label_visibility="visible")

    st.text_area("详细描述（300-500字）", value=s2["description"], height=160,
                 key="s2_description", on_change=_s2, args=("description",))

    c1, c2 = st.columns(2)
    with c1:
        st.text_input("使用场景（逗号分隔）", value="，".join(s2["use_scenes"]),
                      key="s2_use_scenes",
                      on_change=_s2_list, args=("use_scenes", "s2_use_scenes"))
        st.text_area("差异化优势", value=s2["differentiation"], height=100,
                     key="s2_differentiation", on_change=_s2, args=("differentiation",))
    with c2:
        st.text_area("详情页结构规划", value=s2["detail_page_structure"], height=100,
                     key="s2_detail_page_structure", on_change=_s2, args=("detail_page_structure",))
        st.text_area("注意事项 / 售后说明", value=s2["after_sale_notes"], height=100,
                     key="s2_after_sale_notes", on_change=_s2, args=("after_sale_notes",))

    st.divider()

    # ── SEO ──
    st.subheader("SEO / 搜索索引")
    # 逗号分隔的列表字段统一用全角「，」回显；ui.common._s2_list 解析时会把中英文逗号
    # 都替换成半角再 split，因此用户输入任一种分隔符都不会出错。
    c1, c2 = st.columns(2)
    with c1:
        st.text_input("核心关键词（逗号分隔，5-10个）", value="，".join(s2["keywords_core"]),
                      key="s2_keywords_core",
                      on_change=_s2_list, args=("keywords_core", "s2_keywords_core"))
        st.text_input("长尾关键词（逗号分隔，10-20个）", value="，".join(s2["keywords_longtail"]),
                      key="s2_keywords_longtail",
                      on_change=_s2_list, args=("keywords_longtail", "s2_keywords_longtail"))
    with c2:
        st.text_area("后台搜索词（不展示给买家）", value=s2["keywords_backend"], height=80,
                     key="s2_keywords_backend", on_change=_s2, args=("keywords_backend",))
        st.text_input("适用人群标签（逗号分隔）", value="，".join(s2["target_audience"]),
                      key="s2_target_audience",
                      on_change=_s2_list, args=("target_audience", "s2_target_audience"))

    st.divider()

    # ── 底部操作 ──
    # 这四个按钮都没有 key，组件层用例按可见文案定位（find_button），文案即契约。
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        if st.button("← 返回基础字段"):
            st.session_state.stage = 1
            st.rerun()
    with c2:
        if st.button("🔄 重新 AI 生成"):
            # 只复位开关、不动已有文案：回到未生成态即可重新点击「一键 AI 生成」。
            st.session_state.ai_generated = False
            st.rerun()
    with c3:
        # show_export 是「导出面板是否展开」的全局开关，由 _render_stage2_export 消费。
        if st.button("📥 导出 JSON"):
            st.session_state.show_export = not st.session_state.get("show_export", False)
    with c4:
        if st.button("下一步：平台适配 →", type="primary"):
            st.session_state.stage = 3
            st.rerun()


def _render_stage2_export(s1, s2):
    """阶段二导出面板。"""
    if st.session_state.get("show_export"):
        # 导出时 sku_rows 去掉 images（bytes不可序列化），stock补默认值；
        # image_impression 属中间产物，按导出契约一并剔除（见 test_contract_product_json）。
        export_data = {
            "stage1": {**st.session_state.product["stage1"],
                       "sku_rows": export_sku_rows(s1["sku_rows"])},
            "stage2": {k: v for k, v in s2.items() if k != "image_impression"},
        }
        payload = json.dumps(export_data, ensure_ascii=False, indent=2)
        st.code(payload, language="json")
        st.download_button("⬇ 下载 product_data.json", data=payload,
                           file_name="product_data.json", mime="application/json")
