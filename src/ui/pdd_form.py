"""
ui.pdd_form — 阶段三的 PDD 表单渲染（2027-01-02 B-10 从 ui/stage3.py 拆出）

为什么单独成文件：`ui/stage3.py` 拆分后仍有 418 行，超出 M-03（单文件 ≤400）；
PDD 表单（字段逐个渲染 + 规格表 + 缺失提示 + 保存）是最大且最内聚的一块，
且与"平台绑定"，独立成模块后未来加多平台表单时可按平台分文件。

约束：只依赖 ui.common 与领域/集成层，写入 `filled_form` 的顺序与拆出前逐字一致。
"""
import json
import logging

import streamlit as st

import llm

from listing import save_listing
from ziduan import build_sku_matrix, export_sku_rows

logger = logging.getLogger(__name__)


def _render_pdd(s1, s2, s3, field_map: dict):
    """阶段三的 PDD 表单主体：AI 一键填写 → 逐字段渲染 → 缺失提示与保存操作。

    两段式状态机（PDD 特有，其它平台表单未必需要）：
        form_generated=False → 只显示"AI 一键填写"按钮，填完置 True 并 rerun；
        form_generated=True  → 进入字段编辑态，同时允许"重新 AI 填写"退回第一态。

    旧字段 `generated` 不再参与判断，只有 form_generated 决定分支，
    避免历史存档里残留的 generated 键导致状态错乱。

    Args:
        s1: product["stage1"]，只读，SKU 规格表与文案来源。
        s2: product["stage2"]，只读，作为提示词输入。
        s3: product["stage3"]，被写入 pdd.filled_form / pdd.form_generated。
        field_map: 该类目的平台字段定义（来自 platform_maps/pdd/*.json）。
    """
    from prompt_pdd import build_pdd_form_prompt, FORM_FILL_SYSTEM_PROMPT
    pdd = s3["pdd"]

    # ── 强制初始化新字段，清除旧版干扰 ──
    if "form_generated" not in pdd:
        pdd["form_generated"] = False
    if "filled_form" not in pdd:
        pdd["filled_form"] = {}
    # generated 是旧字段，不再使用，强制忽略
    # 只看 form_generated

    # ══ 第一步：AI 一键填写表单 ══
    if not pdd["form_generated"]:
        st.info(f"AI 将根据阶段一、二的内容，按照「{field_map.get('category','')}」类目表单1:1填写所有字段。")
        if st.button("🤖 AI 一键填写表单", type="primary", use_container_width=True):
            with st.spinner("AI 填写中，约 20-40 秒..."):
                try:
                    prompt = build_pdd_form_prompt(s1, s2, pdd, field_map)
                    data   = llm.call_llm_json(prompt, FORM_FILL_SYSTEM_PROMPT)
                    pdd["filled_form"]    = data
                    pdd["form_generated"] = True
                    # rerun 后 form_generated 已为 True，本次渲染自然进入第二步
                    st.rerun()
                except ValueError as e:
                    # ValueError 专指"返回内容不是合法 JSON"，属模型输出问题，把原文摊开给用户
                    st.error("AI 返回内容解析失败")
                    with st.expander("查看原始输出"):
                        st.text(str(e))
                except Exception as e:
                    st.error(f"接口错误：{e}")
        return

    # ══ 第二步：展示并允许用户修改 ══
    filled = pdd["filled_form"]

    _render_form_sections(field_map, filled, pdd, s1)

    # ── 缺失必填字段提示 ──
    _render_pdd_actions(field_map, filled, pdd, s1, s3)


def _render_form_sections(field_map, filled, pdd, s1):
    """按平台字段定义逐个 section 渲染表单控件并回写 filled_form。

    每个控件都是"受控"的：读取 filled.get(fname) 作为初值，渲染后立刻把
    widget 返回值写回 filled[fname]，因此同一次渲染内 filled 始终是最新值，
    后续的缺失检查与保存无需再读 session_state。
    控件 key 统一为 `pdd_f_<字段名>`，字段名含中文，靠 key 在 rerun 间保留输入。

    Args:
        field_map: 平台字段定义，含 sections[].fields[]。
        filled: pdd["filled_form"]，逐字段被原地更新。
        pdd: s3["pdd"]，本函数只读取，不写入。
        s1: product["stage1"]，传给 SKU 表格渲染使用。
    """
    for section in field_map.get("sections", []):
        sec_name = section["name"]
        # upload 类字段（图片上传）在平台后台上传，本工具不渲染
        fields   = [f for f in section.get("fields", [])
                    if f.get("type") not in ("upload",)]

        if not fields:
            continue

        st.subheader(sec_name)

        if sec_name == "规格与库存":
            # SKU 表格
            _render_pdd_sku(s1, pdd)
            st.divider()
            continue

        if sec_name == "服务与承诺":
            # 服务字段（radio/checkbox）
            for field in fields:
                # 第二轴字段在"规格与库存"里以表格列展开，这里跳过避免重复录入
                if field["type"] == "sku_axis":
                    continue
                fname    = field["name"]
                ftype    = field["type"]
                required = field.get("required", False)
                # 必填以标签后缀 ` *` 呈现（平台字段名本身不可改，故不做前缀）
                label    = fname + (" *" if required else "")
                cur_val  = filled.get(fname, "")

                if ftype == "radio":
                    options = field.get("options", [])
                    # 没有值时用 default
                    if not cur_val:
                        cur_val = field.get("default", options[0] if options else "")
                    idx = options.index(cur_val) if cur_val in options else 0
                    filled[fname] = st.radio(label, options, index=idx,
                                             horizontal=True, key=f"pdd_f_{fname}")
                elif ftype == "checkbox":
                    default_val = field.get("default", False)
                    # 空串表示"从未填过"，此时才回退到 default；用户主动取消勾选（False）要保留
                    filled[fname] = st.checkbox(label,
                                                value=bool(cur_val) if cur_val != "" else default_val,
                                                key=f"pdd_f_{fname}")
                else:
                    filled[fname] = st.text_input(label, value=str(cur_val),
                                                   key=f"pdd_f_{fname}")
            st.divider()
            continue

        # 基本信息：分四类渲染
        # 1. select → 三列下拉
        # 2. 普通text（非全宽）→ 两列输入
        # 3. 全宽text（搜索关键词等长字段）→ 全宽
        # 4. richtext → 全宽文本框
        FULLWIDTH_TEXT = {"搜索关键词", "商品货号", "品牌"}  # 这些全宽展示

        select_fields   = [f for f in fields if f["type"] == "select"]
        fullwidth_text  = [f for f in fields if f["type"] == "text" and f["name"] in FULLWIDTH_TEXT]
        normal_text     = [f for f in fields if f["type"] in ("text","number") and f["name"] not in FULLWIDTH_TEXT]
        rich_fields     = [f for f in fields if f["type"] == "richtext"]

        # select 三列
        if select_fields:
            cols = st.columns(3)
            for idx, field in enumerate(select_fields):
                fname    = field["name"]
                # "（请选择）"是占位项，落库时必须还原成空串，否则会把占位文案提交给平台
                options  = ["（请选择）"] + field.get("options", [])
                required = field.get("required", False)
                label    = fname + (" *" if required else "")
                cur_val  = filled.get(fname, "")
                cur_idx  = options.index(cur_val) if cur_val in options else 0
                with cols[idx % 3]:
                    sel = st.selectbox(label, options, index=cur_idx, key=f"pdd_f_{fname}")
                    filled[fname] = "" if sel == "（请选择）" else sel

        # 普通text 两列
        if normal_text:
            left_col, right_col = st.columns(2)
            for idx, field in enumerate(normal_text):
                fname    = field["name"]
                required = field.get("required", False)
                max_len  = field.get("max_length")
                cur_val  = filled.get(fname, "")
                # 模型偶尔把短字段返回成数组，这里统一折成中文逗号分隔的字符串
                if isinstance(cur_val, list):
                    cur_val = "，".join(cur_val)
                cur_val = str(cur_val)
                label = fname + (" *" if required else "")
                # 有长度限制时在标签里实时显示"已用/上限"，与平台后台的计数一致
                if max_len:
                    label += f"（{len(cur_val)}/{max_len}字）"
                col = left_col if idx % 2 == 0 else right_col
                with col:
                    val = st.text_input(label, value=cur_val, key=f"pdd_f_{fname}")
                    filled[fname] = val
                    if max_len and len(val) > max_len:
                        st.warning(f"{fname} 超出 {max_len} 字限制")

        # 全宽text（搜索关键词等）
        for field in fullwidth_text:
            fname    = field["name"]
            required = field.get("required", False)
            max_len  = field.get("max_length")
            cur_val  = filled.get(fname, "")
            if isinstance(cur_val, list):
                cur_val = "，".join(cur_val)
            cur_val = str(cur_val)
            label = fname + (" *" if required else "")
            if max_len:
                label += f"（{len(cur_val)}/{max_len}字）"
            val = st.text_input(label, value=cur_val, key=f"pdd_f_{fname}")
            filled[fname] = val

        # richtext 全宽
        for field in rich_fields:
            fname    = field["name"]
            required = field.get("required", False)
            cur_val  = str(filled.get(fname, ""))
            label    = fname + (" *" if required else "")
            filled[fname] = st.text_area(label, value=cur_val, height=200,
                                          key=f"pdd_f_{fname}")

        st.divider()


def _render_pdd_actions(field_map, filled, pdd, s1, s3):
    """缺失字段提示、复制/保存/导出操作区。

    只校验 required 且非 upload/sku_axis 的字段（前两者不在本页录入），
    缺项仅警告不阻断保存——平台侧仍有校验，工具不做第二道强制。

    Args:
        field_map: 平台字段定义，用于收集 required 字段。
        filled: pdd["filled_form"]，只读，用于判断是否已填。
        pdd: s3["pdd"]，"重新 AI 填写"会重置其 form_generated / filled_form。
        s1: product["stage1"]，导出 payload 时使用。
        s3: product["stage3"]，保存上架数据时整块写入。
    """
    missing = []
    for section in field_map.get("sections", []):
        for field in section.get("fields", []):
            if field.get("required") and field["type"] not in ("upload","sku_axis"):
                fname = field["name"]
                if not filled.get(fname):
                    missing.append(fname)
    if missing:
        st.warning(f"以下必填字段未填写：{'、'.join(missing)}")

    # ── 底部操作 ──
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        if st.button("← 返回详细字段"):
            # 阶段间跳转只改 stage 后 rerun，数据留在 product 里，不丢失已填内容
            st.session_state.stage = 2
            st.rerun()
    with c2:
        if st.button("🔄 重新 AI 填写"):
            # 两个键必须一起清：只清 filled_form 会停在编辑态，只清 form_generated 会留下旧值
            pdd["form_generated"] = False
            pdd["filled_form"]    = {}
            st.rerun()
    with c3:
        if st.button("💾 保存上架数据"):
            try:
                # B-7：返回值此前赋给未使用的 p，直接丢弃（行为不变）
                save_listing(st.session_state.product, s3)
                st.success("已保存")
            except Exception as e:
                st.error(str(e))
    with c4:
        if st.button("下一步：图片生成 →", type="primary"):
            st.session_state.stage = 4
            st.rerun()

    # 导出区块由阶段三的"生成 JSON"按钮置位，本页只负责展示，不自己开合
    if st.session_state.get("show_s3_export"):
        export_data = {
            # 导出前先用 export_sku_rows 归一化（价格恒为 str、库存按契约转换）
            "stage1": {**s1, "sku_rows": export_sku_rows(s1["sku_rows"])},
            # image_impression 是视觉模型的原始返回，体积大且非业务字段，导出时剔除
            "stage2": {k: v for k, v in st.session_state.product["stage2"].items()
                       if k != "image_impression"},
            "stage3": s3,
        }
        payload = json.dumps(export_data, ensure_ascii=False, indent=2)
        st.code(payload, language="json")
        st.download_button("⬇ 下载 product_data.json", data=payload,
                           file_name="product_data.json", mime="application/json")


def _render_pdd_sku(s1: dict, pdd: dict):
    """渲染 SKU 规格与库存表格，使用 build_sku_matrix 生成。

    表格行由 s1 的轴定义决定（第一轴 × 可选第二轴），只有行数变化时才整表重建，
    否则保留用户在 filled["sku_matrix"] 里的手工改动（价格、库存等）。

    Args:
        s1: product["stage1"]，只读，提供轴名/轴值与价格库存默认值。
        pdd: s3["pdd"]，读写其 filled_form.sku_matrix。
    """
    filled   = pdd["filled_form"]
    matrix   = build_sku_matrix(s1)
    axis1    = s1.get("sku_axis1_name","颜色")
    axis2    = s1.get("sku_axis2_name","")
    has_ax2  = bool(axis2 and s1.get("sku_axis2_values"))

    # 初始化或重建（行数变化时重建）
    if "sku_matrix" not in filled or len(filled["sku_matrix"]) != len(matrix):
        # A-3（BUG-5 修复，2027-01-02）：只有真正存在第二轴时才写第二轴键。
        # 修复前无论 has_ax2 与否都用 axis2（无第二轴时为 ""）做键，导致每行规格
        # 都带一个 `"": ""` 脏键，save_listing 会把它原样写进上架存档，
        # 平台表单因此多出一个无名空字段。
        rows = []
        for m in matrix:
            row = {axis1: m["axis1"]}
            if has_ax2:
                row[axis2] = m["axis2"]
            row.update({
                "规格编码": m["sku_code"],
                "单买价":   m["price"],
                "拼单价":   m["pin_price"],
                "库存":     m["stock"],
            })
            rows.append(row)
        filled["sku_matrix"] = rows

    st.caption(f"拼单价 = 单买价 - {s1.get('pin_price_diff','1')}元（可单独修改）")

    # 表头：列宽按是否有第二轴切换，与下方每行的列数必须严格对应
    col_widths = [2, 2, 2, 1.5, 1.5, 1.5, 1] if has_ax2 else [2, 2, 1.5, 1.5, 1.5, 1]
    headers    = ([axis1, axis2] if has_ax2 else [axis1]) + ["规格编码","单买价(¥)","拼单价(¥)","库存","状态"]
    h_cols = st.columns(col_widths)
    for col, label in zip(h_cols, headers):
        col.markdown(f"**{label}**")

    # 每行控件 key 用 `s3_sk_<列名>_<行号>`：列名区分字段、行号区分行，
    # 保证表格内任意两个控件的 key 不冲突（同一页面还有阶段三其它控件）。
    for i, sku in enumerate(filled["sku_matrix"]):
        cols = st.columns(col_widths)
        ci = 0
        with cols[ci]:
            # 轴值来自阶段一，这里只读展示（disabled）不可编辑
            st.text_input(axis1, value=sku[axis1], disabled=True,
                                          key=f"s3_sk_a1_{i}", label_visibility="collapsed")
        ci += 1
        if has_ax2:
            with cols[ci]:
                st.text_input(axis2, value=sku.get(axis2,""), disabled=True,
                                              key=f"s3_sk_a2_{i}", label_visibility="collapsed")
            ci += 1
        with cols[ci]:
            sku["规格编码"] = st.text_input("规格编码", value=sku["规格编码"],
                                                             key=f"s3_sk_code_{i}", label_visibility="collapsed")
        ci += 1
        with cols[ci]:
            sku["单买价"] = st.text_input("单买价", value=sku["单买价"],
                                                            key=f"s3_sk_single_{i}", label_visibility="collapsed")
        ci += 1
        with cols[ci]:
            sku["拼单价"] = st.text_input("拼单价", value=sku["拼单价"],
                                                            key=f"s3_sk_pin_{i}", label_visibility="collapsed")
        ci += 1
        with cols[ci]:
            # 库存按契约存字符串，读的时候可能还是数字，故显式 str()
            sku["库存"]   = st.text_input("库存", value=str(sku["库存"]),
                                                            key=f"s3_sk_stock_{i}", label_visibility="collapsed")
        ci += 1
        with cols[ci]:
            # 状态列固定显示完成标记（占位列，保持表头与数据列数一致）
            st.markdown("✅")
