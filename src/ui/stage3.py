"""
ui.stage3 — 阶段三：平台 & 类目适配与外发表单填写（B-7，2027-01-02 从 app.py 搬出，函数体逐字未改）

职责：选择平台与平台类目（默认取阶段一的 target_category）→ 读取该类目的字段定义 →
      交给 ui.pdd_form 渲染平台表单；并在类目缺失时提供「上传截图录入新类目」入口。

输入：
    product["stage1"]（只读：target_category 等）、product["stage2"]（只读：文案）、
    product["stage3"]（读写：platform / pdd_category / pdd.* 与生成标记）、
    src/platform_maps/{platform}/*.json（只读，类目字段定义）、全局键 show_capture。
输出：
    只写 product["stage3"] 与全局键 show_capture / stage；写入新类目字段定义时会落盘到
    platform_maps（由 platform_maps.capture 负责，组件层用例把该目录重定向到 tmp）。

约束：只依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN。
"""
import json
import logging

import streamlit as st

from ui.common import MAPS_ROOT
from ui.pdd_form import _render_pdd

logger = logging.getLogger(__name__)


# 界面显示名 → 存档里的平台键；新增平台只需在这里登记，s3["platform"] 存的始终是键。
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
            # 文件里没写 category 时回落文件名（去后缀），保证被人工改坏的档案仍可选。
            categories.append(data.get("category", f.stem))
        except Exception as e:
            # B-4（2027-01-02）：同"阶段一读取类目列表"，坏文件跳过但必须留痕。
            logger.warning(f"跳过无法解析的类目字段文件 {f.name}: {e}")
    return categories


def _load_field_map_by_category(platform_key: str, category: str) -> dict | None:
    """根据类目全名读取字段定义。"""
    # 延迟导入：platform_maps.capture 会触发 LLM 相关依赖，放到函数内可让本模块导入保持轻量；
    # pipeline 编排层也复用这个函数，故不要把它内联回 render_stage3。
    from platform_maps.capture import load_field_map
    return load_field_map(platform_key, category)


def render_stage3():
    """阶段三入口：平台/类目选择 → 加载字段定义 → 渲染平台表单；类目缺失时先走录入面板。

    Args:
        无。s1 / s2 / s3 均在函数内从 st.session_state 读取。

    Returns:
        None。副作用：修改 product["stage3"]（platform / pdd_category / pdd.* 生成标记）、
        全局键 show_capture / stage；在两处提前 return（无类目、字段定义读取失败），
        该分支下本阶段不渲染表单，也不产生任何写入。
    """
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
        # 切平台即作废旧平台的生成结果：三个标记一起清，防止把拼多多的表单串到别的平台。
        s3["platform"]                = chosen_key
        s3["pdd"]["generated"]        = False
        s3["pdd"]["form_generated"]   = False
        s3["pdd"]["filled_form"]      = {}

    # ── 类目选择（优先读阶段一的 target_category，可手动覆盖）──
    available_cats = _get_available_categories(chosen_key)

    if not available_cats:
        # 空态：直接把录入面板摆在页面上，不再渲染类目下拉（提前 return，无表单区）。
        st.warning("暂无已录入的类目，请上传平台表单截图录入新类目。")
        _render_capture_new(chosen_key)
        return

    cat_options = available_cats + ["➕ 录入新类目（上传截图）"]

    # 优先用阶段一设置的目标类目
    # 优先级：s3 已选的类目 > 阶段一的 target_category（且必须真实存在）> 第一个可用类目。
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
        # 换类目等同换字段集：四个生成结果一并作废（field_values 是逐字段的临时编辑态），
        # 否则旧类目的字段值会带到新类目的同名控件上。
        s3["pdd_category"]          = chosen_cat
        s3["pdd"]["generated"]      = False
        s3["pdd"]["form_generated"] = False
        s3["pdd"]["filled_form"]    = {}
        s3["pdd"]["field_values"]   = {}

    st.caption(f"当前类目：`{chosen_cat}`")
    col_new, _ = st.columns([1, 3])
    with col_new:
        # 该开关是「录入面板是否展开」的全局键，class 层用例按 key=s3_new_cat_btn 点击。
        if st.button("➕ 录入新类目", key="s3_new_cat_btn"):
            st.session_state.show_capture = not st.session_state.get("show_capture", False)
    if st.session_state.get("show_capture"):
        _render_capture_new(chosen_key)
    st.divider()

    # ── 加载字段定义 ──
    field_map = _load_field_map_by_category(chosen_key, chosen_cat)
    if not field_map:
        # 字段定义读不到就没有可渲染的表单，直接结束本阶段（页面只剩上面的类目区）。
        st.error("字段定义文件读取失败，请重新录入类目。")
        return

    # 平台分发：目前只有 pdd 一个实现；新平台在此加分支，保持 render_stage3 不做平台细节。
    if chosen_key == "pdd":
        _render_pdd(s1, s2, s3, field_map)










def _render_capture_new(platform_key: str):
    """录入新类目：上传截图 → 识图提取字段 → 保存。"""
    st.subheader("录入新类目")
    st.caption("上传平台发布商品的表单截图，AI 自动提取字段定义并保存。")

    # 两个控件的 key（new_cat_name / new_cat_img）是组件层用例的定位契约；
    # file_uploader 不支持按 key 索引，用例靠遍历 at.get("file_uploader") 匹配。
    new_cat = st.text_input("类目全名（如：箱包皮具/女包/男包 > 女包 > 单肩包）",
                             key="new_cat_name")
    uploaded = st.file_uploader("上传表单截图", type=["png","jpg","jpeg"],
                                 key="new_cat_img")

    # 三个分支互斥：图 + 名称齐全才给识图按钮；只有图缺名称时只提示，不调用模型。
    if uploaded and new_cat:
        if st.button("🔍 识图提取字段", type="primary"):
            with st.spinner("识图中..."):
                try:
                    from platform_maps.capture import capture_fields_from_image
                    img_bytes = uploaded.read()
                    result = capture_fields_from_image(img_bytes, platform_key, new_cat, uploaded.name)
                    # 统计字段数仅用于成功提示；保存动作已由 capture_fields_from_image 完成。
                    field_count = sum(len(s.get("fields",[])) for s in result.get("sections",[]))
                    st.success(f"✅ 提取成功！共 {field_count} 个字段，已保存为「{new_cat}」")
                    # rerun 后类目列表会重新扫描目录，新类目即刻出现在下拉里。
                    st.rerun()
                except Exception as e:
                    # 识图/落盘失败一律收敛成一条可读错误，不向上抛以免整页白屏。
                    st.error(f"识图失败：{e}")
    elif uploaded and not new_cat:
        st.warning("请先填写类目全名")

