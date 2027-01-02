"""
阶段三：平台适配（2027-01-02 B-7 从 app.py 搬出，函数体逐字未改）

约束：只依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN。
"""
import json
import logging

import streamlit as st

from ui.common import MAPS_ROOT
from ui.pdd_form import _render_pdd

logger = logging.getLogger(__name__)


PLATFORM_OPTIONS = {"拼多多": "pdd"}


def _get_available_categories(platform_key: str) -> list[str]:
    """从 platform_maps/{platform}/ 目录读取已录入的类目列表。"""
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
