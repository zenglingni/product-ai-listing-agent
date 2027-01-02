"""
阶段三：平台适配（2027-01-02 B-7 从 app.py 搬出，函数体逐字未改）

约束：只依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN。
"""
import json
import logging

import streamlit as st

from listing import save_listing
import llm
from ui.common import MAPS_ROOT
from ziduan import build_sku_matrix, export_sku_rows

logger = logging.getLogger(__name__)


PLATFORM_OPTIONS = {"拼多多": "pdd"}


def _get_available_categories(platform_key: str) -> list[str]:
    """从 platform_maps/{platform}/ 目录读取已录入的类目列表。"""
    import json
    # B-7：原为 Path(__file__).parent / "platform_maps" / platform_key；搬到 ui/ 后
    # __file__ 指向 ui/，会去 ui/platform_maps 找目录（必然不存在）。统一用 MAPS_ROOT。
    maps_dir = MAPS_ROOT / platform_key
    if not maps_dir.exists():
        return []
    categories = []
    for f in sorted(maps_dir.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            categories.append(data.get("category", f.stem))
        except Exception as e:
            # B-4（2027-01-02）：同"阶段一读取类目列表"，坏文件跳过但必须留痕。
            logger.warning(f"跳过无法解析的类目字段文件 {f.name}: {e}")
    return categories


def _load_field_map_by_category(platform_key: str, category: str) -> dict | None:
    """根据类目全名读取字段定义。"""
    from platform_maps.capture import load_field_map
    return load_field_map(platform_key, category)


def render_stage3():
    s1 = st.session_state.product["stage1"]
    s2 = st.session_state.product["stage2"]
    s3 = st.session_state.product["stage3"]

    # ── 平台选择 ──
    st.subheader("平台 & 类目")
    platform_labels = list(PLATFORM_OPTIONS.keys())
    cur_label = next((k for k, v in PLATFORM_OPTIONS.items() if v == s3["platform"]), platform_labels[0])
    chosen_label = st.radio("平台", platform_labels, index=platform_labels.index(cur_label),
                            horizontal=True, label_visibility="collapsed")
    chosen_key = PLATFORM_OPTIONS[chosen_label]
    if chosen_key != s3["platform"]:
        s3["platform"]                = chosen_key
        s3["pdd"]["generated"]        = False
        s3["pdd"]["form_generated"]   = False
        s3["pdd"]["filled_form"]      = {}

    # ── 类目选择（优先读阶段一的 target_category，可手动覆盖）──
    available_cats = _get_available_categories(chosen_key)

    if not available_cats:
        st.warning("暂无已录入的类目，请上传平台表单截图录入新类目。")
        _render_capture_new(chosen_key)
        return

    cat_options = available_cats + ["➕ 录入新类目（上传截图）"]

    # 优先用阶段一设置的目标类目
    s1_target = s1.get("target_category", "")
    cur_cat   = s3.get("pdd_category") or (s1_target if s1_target in available_cats else available_cats[0])

    chosen_cat = st.selectbox(
        "选择类目", cat_options,
        index=cat_options.index(cur_cat) if cur_cat in cat_options else 0,
        key="s3_category_select",
    )

    if chosen_cat == "➕ 录入新类目（上传截图）":
        _render_capture_new(chosen_key)
        return

    if chosen_cat != s3.get("pdd_category"):
        s3["pdd_category"]          = chosen_cat
        s3["pdd"]["generated"]      = False
        s3["pdd"]["form_generated"] = False
        s3["pdd"]["filled_form"]    = {}
        s3["pdd"]["field_values"]   = {}

    st.caption(f"当前类目：`{chosen_cat}`")
    col_new, _ = st.columns([1, 3])
    with col_new:
        if st.button("➕ 录入新类目", key="s3_new_cat_btn"):
            st.session_state.show_capture = not st.session_state.get("show_capture", False)
    if st.session_state.get("show_capture"):
        _render_capture_new(chosen_key)
    st.divider()

    # ── 加载字段定义 ──
    field_map = _load_field_map_by_category(chosen_key, chosen_cat)
    if not field_map:
        st.error("字段定义文件读取失败，请重新录入类目。")
        return

    if chosen_key == "pdd":
        _render_pdd(s1, s2, s3, field_map)


def _render_pdd(s1, s2, s3, field_map: dict):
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
                    st.rerun()
                except ValueError as e:
                    st.error("AI 返回内容解析失败")
                    with st.expander("查看原始输出"):
                        st.text(str(e))
                except Exception as e:
                    st.error(f"接口错误：{e}")
        return

    # ══ 第二步：展示并允许用户修改 ══
    filled = pdd["filled_form"]

    for section in field_map.get("sections", []):
        sec_name = section["name"]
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
                if field["type"] == "sku_axis":
                    continue
                fname    = field["name"]
                ftype    = field["type"]
                required = field.get("required", False)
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
                if isinstance(cur_val, list):
                    cur_val = "，".join(cur_val)
                cur_val = str(cur_val)
                label = fname + (" *" if required else "")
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

    # ── 缺失必填字段提示 ──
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
            st.session_state.stage = 2
            st.rerun()
    with c2:
        if st.button("🔄 重新 AI 填写"):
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

    if st.session_state.get("show_s3_export"):
        export_data = {
            "stage1": {**s1, "sku_rows": export_sku_rows(s1["sku_rows"])},
            "stage2": {k: v for k, v in st.session_state.product["stage2"].items()
                       if k != "image_impression"},
            "stage3": s3,
        }
        payload = json.dumps(export_data, ensure_ascii=False, indent=2)
        st.code(payload, language="json")
        st.download_button("⬇ 下载 product_data.json", data=payload,
                           file_name="product_data.json", mime="application/json")


def _render_pdd_sku(s1: dict, pdd: dict):
    """渲染 SKU 规格与库存表格，使用 build_sku_matrix 生成。"""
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

    # 表头
    col_widths = [2, 2, 2, 1.5, 1.5, 1.5, 1] if has_ax2 else [2, 2, 1.5, 1.5, 1.5, 1]
    headers    = ([axis1, axis2] if has_ax2 else [axis1]) + ["规格编码","单买价(¥)","拼单价(¥)","库存","状态"]
    h_cols = st.columns(col_widths)
    for col, label in zip(h_cols, headers):
        col.markdown(f"**{label}**")

    for i, sku in enumerate(filled["sku_matrix"]):
        cols = st.columns(col_widths)
        ci = 0
        with cols[ci]:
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
            sku["库存"]   = st.text_input("库存", value=str(sku["库存"]),
                                                            key=f"s3_sk_stock_{i}", label_visibility="collapsed")
        ci += 1
        with cols[ci]:
            st.markdown("✅")


def _render_capture_new(platform_key: str):
    """录入新类目：上传截图 → 识图提取字段 → 保存。"""
    st.subheader("录入新类目")
    st.caption("上传平台发布商品的表单截图，AI 自动提取字段定义并保存。")

    new_cat = st.text_input("类目全名（如：箱包皮具/女包/男包 > 女包 > 单肩包）",
                             key="new_cat_name")
    uploaded = st.file_uploader("上传表单截图", type=["png","jpg","jpeg"],
                                 key="new_cat_img")

    if uploaded and new_cat:
        if st.button("🔍 识图提取字段", type="primary"):
            with st.spinner("识图中..."):
                try:
                    from platform_maps.capture import capture_fields_from_image
                    img_bytes = uploaded.read()
                    result = capture_fields_from_image(img_bytes, platform_key, new_cat, uploaded.name)
                    field_count = sum(len(s.get("fields",[])) for s in result.get("sections",[]))
                    st.success(f"✅ 提取成功！共 {field_count} 个字段，已保存为「{new_cat}」")
                    st.rerun()
                except Exception as e:
                    st.error(f"识图失败：{e}")
    elif uploaded and not new_cat:
        st.warning("请先填写类目全名")
