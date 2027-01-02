"""
ui.stage1 — 阶段一：商品基础信息与 SKU 录入（B-6，2027-01-02 从 app.py 搬出，函数体逐字未改）

职责：类目选择 / 基本信息 / SKU 第一轴与第二轴 / SKU 行录入与存档操作。

输入：
    st.session_state["product"]["stage1"]（下称 s1，由 ziduan.empty_product() 初始化）、
    st.session_state["product"]["stage2"]（仅「加载存档」一处会整体覆盖它）、
    以及全局键 st.session_state["stage"] / ["ai_generated"]。
输出：
    只写 s1 内的字段与上述两个全局键；除用户点「保存」外不落盘，也不读取 stage3~stage5。
边界：
    本模块只依赖 ui.common / ui.sku_editor 与领域、集成层，禁止 import 其他 ui.stageN；
    渲染所用 widget key（s1_name_zh、s1_prod_sel、sku_del_N 等）是组件层 AppTest 的
    定位契约（tests/component/test_stage1_render.py 直接按键取值），改名即破坏用例。

约束：
1. 只允许依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN；
2. 路径一律用 ui.common.MAPS_ROOT，不得使用 `Path(__file__).parent`（搬到 ui/ 后会指错目录）；
3. `st.session_state["product"]["stage1"]` 仍是唯一状态载体。
"""
import logging

import streamlit as st


from listing import list_products, load_product_base, save_product
from ui.common import MAPS_ROOT, _s1
from ui.sku_editor import _render_sku_rows
from ziduan import CATEGORY_OPTIONS

logger = logging.getLogger(__name__)

def render_stage1():
    """
    阶段一入口：按原执行顺序调用 5 个区块（B-9，2027-01-02 拆分）。

    拆分原则：只做剪切，不改逻辑，不调整区块顺序，不新增 session_state 键；
    每个区块只依赖传入的 s1（= st.session_state.product["stage1"]）。

    Args:
        无。状态一律从 st.session_state 读取而不走参数注入，避免与 AppTest 预置的
        session_state 分叉。

    Returns:
        None。副作用：就地修改 s1 内字段，并可能改写
        st.session_state.product / stage / ai_generated（加载存档、新建、下一步）。

    Note:
        区块调用顺序即页面渲染顺序，调整会改变元素次序，组件层用例与人工操作路径都会受影响。
    """
    s1 = st.session_state.product["stage1"]

    _render_archive_bar(s1)
    _render_basic_info(s1)
    _render_sku_axis(s1)
    _render_sku_rows(s1)
    _render_supply_and_next(s1)


def _render_archive_bar(s1: dict):
    """商品存档快速操作区（选择/加载/保存）。

    Args:
        s1: product["stage1"]，本区块只通过「加载存档」整体替换它（原地不被逐字段修改）。

    Returns:
        None。副作用：可整体替换 st.session_state.product["stage1"] / ["stage2"]、
        重置 st.session_state.product 与 ai_generated，并触发 st.rerun()。
    """
    # ── 商品存档快速操作 ──
    # 只读列出 output/products 下的存档；组件层用例把该目录重定向到 tmp_path，
    # 因此这里不得假设目录一定存在或非空（空态走下面的 st.caption 分支）。
    products = list_products()
    pc1, pc2, pc3 = st.columns([4, 1, 1])
    with pc1:
        if products:
            # 显示名固定为「商品名 (保存时间前 16 位)」，格式被组件层用例按字面量断言
            # （如 set_value("旧款包 (2027-01-01 10:10)")），不可调整。
            opts = {f"{p['name']} ({p['saved_at'][:16]})": p["path"] for p in products}
            sel  = st.selectbox("选择已有商品", ["（新建）"] + list(opts.keys()),
                                key="s1_prod_sel", label_visibility="collapsed")
            if sel != "（新建）" and st.button("📂 加载", key="s1_load"):
                # 加载会整体覆盖 stage1/stage2（缺失键由 load_product_base 用空态补齐），
                # 而不是逐字段合并，避免上一份商品的残留字段混入。
                base = load_product_base(opts[sel])
                st.session_state.product["stage1"] = base["stage1"]
                st.session_state.product["stage2"] = base["stage2"]
                # 有核心标题即视为文案已生成过，回到阶段二会直接进「已生成」态。
                st.session_state.ai_generated = bool(base["stage2"].get("title_core"))
                st.success("已加载")
                # 立即重跑：提示随即被新页面替换，组件层用例因此只断言状态而不断言该提示。
                st.rerun()
        else:
            st.caption("暂无存档")
    with pc2:
        # 顶部保存与底部「💾 保存商品」是同一动作的两个入口，落盘失败统一走 st.error。
        if st.button("💾 保存", key="s1_save_top"):
            try:
                save_product(st.session_state.product)
                st.success("已保存")
            except Exception as e:
                st.error(str(e))
    with pc3:
        if st.button("🗑 新建", key="s1_new"):
            from ziduan import empty_product
            # 新建 = 清空当前会话的整个 product（不是删除磁盘存档），故 ai_generated 一并复位。
            st.session_state.product = empty_product()
            st.session_state.ai_generated = False
            st.rerun()



def _render_basic_info(s1: dict):
    """类目选择与产品基本信息（名称/品牌/尺寸重量）。"""
    st.divider()

    # ── 类目 ──
    st.subheader("类目")
    # 历史存档里的类目可能已不在候选表中，回退到最后一项「其他（自定义）」而不是抛 ValueError。
    cat_idx = CATEGORY_OPTIONS.index(s1["category"]) if s1["category"] in CATEGORY_OPTIONS else len(CATEGORY_OPTIONS) - 1
    # key 命名是硬契约：ui.common._s1(field) 用 f"s1_{field}" 反查控件，
    # 因此凡是 on_change=_s1 的控件，key 必须严格等于 "s1_" + 字段名。
    st.selectbox("产品类目 *", CATEGORY_OPTIONS, index=cat_idx,
                 key="s1_category", on_change=_s1, args=("category",))
    if s1["category"] == "其他（自定义）":
        # 自定义类目名以覆盖方式写回 category（优先级高于下拉选项），故用内联 lambda 而非 _s1。
        st.text_input("自定义类目名称", key="s1_category_custom",
                      on_change=lambda: st.session_state.product["stage1"].__setitem__(
                          "category", st.session_state.s1_category_custom))

    # ── 目标平台类目（与阶段三串联）──
    # 这里列出的类目名会作为阶段三「选择类目」的默认值（s3 侧读取 s1["target_category"]）。
    pdd_cats = []
    # B-6：原为 Path(__file__).parent / "platform_maps" / "pdd"，搬到 ui/ 后
    # __file__ 指向 ui/ 会找错目录，统一改用 ui.common.MAPS_ROOT。
    maps_dir = MAPS_ROOT / "pdd"
    if maps_dir.exists():
        import json as _json
        for f in sorted(maps_dir.glob("*.json")):
            try:
                d = _json.loads(f.read_text(encoding="utf-8"))
                pdd_cats.append(d.get("category", f.stem))
            except Exception as e:
                # B-4（2027-01-02）：原本是纯 pass，坏文件被静默吞掉；改为留下可追溯的告警，
                # 但仍跳过该文件——单个类目定义损坏不应让整个阶段一白屏。
                logger.warning(f"跳过无法解析的类目字段文件 {f.name}: {e}")

    if pdd_cats:
        cur_cat = s1.get("target_category", pdd_cats[0])
        idx = pdd_cats.index(cur_cat) if cur_cat in pdd_cats else 0
        # 该控件没有 on_change：直接把返回值写回 s1，靠本次渲染即可完成同步。
        s1["target_category"] = st.selectbox(
            "目标上架类目（用于阶段三自动填表）",
            pdd_cats, index=idx, key="s1_target_category",
        )
    else:
        st.caption("暂无已录入类目，请在阶段三录入")

    st.divider()

    # ── 产品基本信息 ──
    st.subheader("产品基本信息")
    c1, c2 = st.columns(2)
    with c1:
        st.text_input("产品名称（中文）*", value=s1["name_zh"],
                      key="s1_name_zh", on_change=_s1, args=("name_zh",))
        st.text_input("材质", value=s1["material"], placeholder="如：PU皮 / 真皮 / 帆布",
                      key="s1_material", on_change=_s1, args=("material",))
        st.text_input("货号前缀（选填）", value=s1["sku_prefix"],
                      placeholder="如：BAG，用于自动生成货号",
                      key="s1_sku_prefix", on_change=_s1, args=("sku_prefix",))
    with c2:
        st.text_input("产品名称（英文）", value=s1["name_en"],
                      key="s1_name_en", on_change=_s1, args=("name_en",))
        st.text_input("品牌（无则留空）", value=s1["brand"],
                      key="s1_brand", on_change=_s1, args=("brand",))
        st.selectbox("包装方式", ["单件", "套装", "礼盒", "袋装"],
                     index=["单件","套装","礼盒","袋装"].index(s1["packaging"])
                           if s1["packaging"] in ["单件","套装","礼盒","袋装"] else 0,
                     key="s1_packaging", on_change=_s1, args=("packaging",))

    st.markdown("**尺寸（cm）& 重量**")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.text_input("长", value=s1["size_l"], key="s1_size_l", on_change=_s1, args=("size_l",))
    with c2:
        st.text_input("宽", value=s1["size_w"], key="s1_size_w", on_change=_s1, args=("size_w",))
    with c3:
        st.text_input("高", value=s1["size_h"], key="s1_size_h", on_change=_s1, args=("size_h",))
    with c4:
        st.text_input("重量(g)", value=s1["weight_g"], key="s1_weight_g", on_change=_s1, args=("weight_g",))

    st.divider()


def _render_sku_axis(s1: dict):
    """SKU 规格设置：第一轴名称与可选的第二轴取值。"""
    # ── SKU 规格轴配置 ──
    st.subheader("SKU 规格设置")

    ca, cb, cc = st.columns([2, 2, 2])
    with ca:
        # 这三个控件都直接吃 selectbox/text_input 的返回值写回 s1（无 on_change 回调），
        # key 与字段名并不一一对应（s1_pin_diff ↔ pin_price_diff 为历史命名），
        # 但它们同样被组件层用例按 key 定位，改名会破坏契约。
        s1["sku_axis1_name"] = st.text_input(
            "第一规格轴名称", value=s1.get("sku_axis1_name","颜色"),
            key="s1_axis1_name", placeholder="如：颜色")
    with cb:
        s1["sku_axis2_name"] = st.text_input(
            "第二规格轴名称（留空=只有一轴）", value=s1.get("sku_axis2_name",""),
            key="s1_axis2_name", placeholder="如：尺寸/款式")
    with cc:
        s1["pin_price_diff"] = st.text_input(
            "拼单价 = 单买价 - N元", value=s1.get("pin_price_diff","1"),
            key="s1_pin_diff", placeholder="1")

    # 第二轴值（和第一轴一样，逐行填写）
    if s1.get("sku_axis2_name"):
        axis2_name = s1["sku_axis2_name"]
        axis2_vals = s1.get("sku_axis2_values", [])

        st.markdown(f"**{axis2_name}列表**")
        # 表头
        ah1, ah2 = st.columns([3, 1])
        ah1.markdown(f"**{axis2_name}**")
        ah2.markdown("**删除**")

        new_axis2 = []
        for j, val in enumerate(axis2_vals):
            ac1, ac2 = st.columns([3, 1])
            with ac1:
                # 逐行收集；控件 key 带行号（axis2_val_{j}），用例按 s1_axis2_values 的顺序断言。
                new_val = st.text_input(
                    axis2_name, value=val, key=f"axis2_val_{j}",
                    label_visibility="collapsed", placeholder="如：S / M / L",
                )
                new_axis2.append(new_val)
            with ac2:
                if st.button("🗑", key=f"axis2_del_{j}"):
                    # 直接改原列表再 rerun：删除后行号整体前移，故 new_axis2 必须以本次结果为准。
                    axis2_vals.pop(j)
                    st.rerun()

        if st.button(f"＋ 添加{axis2_name}", key="axis2_add"):
            axis2_vals.append("")
            st.rerun()

        # 整体回写：保证控件值（用户刚输入的）与 s1 始终一致，避免出现长度漂移。
        s1["sku_axis2_values"] = new_axis2
    else:
        # 第二轴名被清空时同步清空取值，否则隐藏的取值仍会被阶段三的笛卡尔积读到。
        s1["sku_axis2_values"] = []








def _render_supply_and_next(s1: dict):
    """供应链与服务信息 + 下一步校验。"""
    st.divider()

    # ── 供应链 ──
    st.subheader("供应链 & 服务")
    c1, c2 = st.columns(2)
    with c1:
        st.text_input("发货地（省市）*", value=s1["ship_from"], placeholder="如：广东省广州市",
                      key="s1_ship_from", on_change=_s1, args=("ship_from",))
        st.selectbox("发货时效", ["当日发", "24h", "48h", "72h"],
                     index=["当日发","24h","48h","72h"].index(s1["ship_time"])
                           if s1["ship_time"] in ["当日发","24h","48h","72h"] else 1,
                     key="s1_ship_time", on_change=_s1, args=("ship_time",))
        st.text_input("公司 / 卖家名", value=s1["company"],
                      key="s1_company", on_change=_s1, args=("company",))
    with c2:
        st.selectbox("退货政策", ["7天无理由退换", "运费险", "不支持退换"],
                     index=["7天无理由退换","运费险","不支持退换"].index(s1["return_policy"])
                           if s1["return_policy"] in ["7天无理由退换","运费险","不支持退换"] else 0,
                     key="s1_return_policy", on_change=_s1, args=("return_policy",))
        st.text_input("认证 / 合规（选填）", value=s1["certification"],
                      placeholder="CE / FCC / RoHS",
                      key="s1_certification", on_change=_s1, args=("certification",))
        # 该项未传 value=：首次渲染取第一个默认项，之后由 widget 自身状态承载，
        # 回调只负责把值写回 s1（重新进入页面不会回填历史选择）。
        st.selectbox("运费模板", ["默认包邮", "偏远加收", "自定义"],
                     key="s1_freight_template", on_change=_s1, args=("freight_template",))

    st.divider()

    # ── 下一步校验 ──
    c_save, c_next = st.columns([1, 3])
    with c_save:
        if st.button("💾 保存商品"):
            try:
                # 返回值（存档路径）未使用，直接丢弃（与拆分前行为一致）
                save_product(st.session_state.product)
                st.success("已保存")
            except Exception as e:
                st.error(str(e))
    with c_next:
        # 占位列：本阶段右下角留白，保持与上排"保存"按钮的栅格对齐（不是异常吞噬，勿改）。
        pass
    if st.button("下一步：AI 生成详细字段 →", type="primary", use_container_width=True):
        # 该按钮没有 key，组件层用例按可见文案定位，文案即契约。
        # 校验只拦「进入下一阶段」这一动作，不阻止保存草稿（上方保存按钮独立于校验）。
        missing = []
        if not s1["category"]:
            missing.append("产品类目")
        if not s1["name_zh"]:
            missing.append("产品名称（中文）")
        if not s1["ship_from"]:
            missing.append("发货地")
        if not s1["sku_rows"]:
            missing.append("至少添加一个颜色款式")
        has_price = any(r["price"] for r in s1["sku_rows"])
        if not has_price:
            missing.append("至少填写一个 SKU 价格")
        if missing:
            st.error(f"请填写：{'、'.join(missing)}")
        else:
            # 放行：只切阶段号并把「已生成」复位，让阶段二回到未生成态重新生成文案。
            st.session_state.stage = 2
            st.session_state.ai_generated = False
            st.rerun()
