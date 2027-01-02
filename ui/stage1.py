"""
ui.stage1 — 阶段一：基础字段录入（2027-01-02 B-6 从 app.py 搬出，函数体逐字未改）

职责：类目选择 / 基本信息 / SKU 第一轴与第二轴 / SKU 行录入与存档操作。
约束：
1. 只允许依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN；
2. 路径一律用 ui.common.MAPS_ROOT，不得使用 `Path(__file__).parent`（搬到 ui/ 后会指错目录）；
3. `st.session_state["product"]["stage1"]` 仍是唯一状态载体。
"""
import logging

import streamlit as st

import image_gen

from listing import list_products, load_product_base, save_product
from ui.common import MAPS_ROOT, _s1
from ziduan import CATEGORY_OPTIONS, DEFAULT_STOCK, build_sku_matrix, make_sku_row

logger = logging.getLogger(__name__)

def render_stage1():
    """
    阶段一入口：按原执行顺序调用 5 个区块（B-9，2027-01-02 拆分）。

    拆分原则：只做剪切，不改逻辑，不调整区块顺序，不新增 session_state 键；
    每个区块只依赖传入的 s1（= st.session_state.product["stage1"]）。
    """
    s1 = st.session_state.product["stage1"]

    _render_archive_bar(s1)
    _render_basic_info(s1)
    _render_sku_axis(s1)
    _render_sku_rows(s1)
    _render_supply_and_next(s1)


def _render_archive_bar(s1: dict):
    """商品存档快速操作区（选择/加载/保存）。"""
    # ── 商品存档快速操作 ──
    products = list_products()
    pc1, pc2, pc3 = st.columns([4, 1, 1])
    with pc1:
        if products:
            opts = {f"{p['name']} ({p['saved_at'][:16]})": p["path"] for p in products}
            sel  = st.selectbox("选择已有商品", ["（新建）"] + list(opts.keys()),
                                key="s1_prod_sel", label_visibility="collapsed")
            if sel != "（新建）" and st.button("📂 加载", key="s1_load"):
                base = load_product_base(opts[sel])
                st.session_state.product["stage1"] = base["stage1"]
                st.session_state.product["stage2"] = base["stage2"]
                st.session_state.ai_generated = bool(base["stage2"].get("title_core"))
                st.success("已加载")
                st.rerun()
        else:
            st.caption("暂无存档")
    with pc2:
        if st.button("💾 保存", key="s1_save_top"):
            try:
                save_product(st.session_state.product)
                st.success("已保存")
            except Exception as e:
                st.error(str(e))
    with pc3:
        if st.button("🗑 新建", key="s1_new"):
            from ziduan import empty_product
            st.session_state.product = empty_product()
            st.session_state.ai_generated = False
            st.rerun()


def _render_basic_info(s1: dict):
    """类目选择与产品基本信息（名称/品牌/尺寸重量）。"""
    st.divider()

    # ── 类目 ──
    st.subheader("类目")
    cat_idx = CATEGORY_OPTIONS.index(s1["category"]) if s1["category"] in CATEGORY_OPTIONS else len(CATEGORY_OPTIONS) - 1
    st.selectbox("产品类目 *", CATEGORY_OPTIONS, index=cat_idx,
                 key="s1_category", on_change=_s1, args=("category",))
    if s1["category"] == "其他（自定义）":
        st.text_input("自定义类目名称", key="s1_category_custom",
                      on_change=lambda: st.session_state.product["stage1"].__setitem__(
                          "category", st.session_state.s1_category_custom))

    # ── 目标平台类目（与阶段三串联）──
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
                new_val = st.text_input(
                    axis2_name, value=val, key=f"axis2_val_{j}",
                    label_visibility="collapsed", placeholder="如：S / M / L",
                )
                new_axis2.append(new_val)
            with ac2:
                if st.button("🗑", key=f"axis2_del_{j}"):
                    axis2_vals.pop(j)
                    st.rerun()

        if st.button(f"＋ 添加{axis2_name}", key="axis2_add"):
            axis2_vals.append("")
            st.rerun()

        s1["sku_axis2_values"] = new_axis2
    else:
        s1["sku_axis2_values"] = []


def _render_sku_rows(s1: dict):
    """SKU 行录入：每行图片、货号、单买价、库存与删除。"""

    # ── 第一轴行表格 ──
    axis1_label = s1.get("sku_axis1_name","颜色")
    st.subheader(f"{axis1_label}款式（每行含图片和单买价）")
    st.caption(f"货号留空则不填，库存留空默认 {DEFAULT_STOCK}，拼单价自动 = 单买价 - {s1.get('pin_price_diff','1')}元")

    rows = s1["sku_rows"]

    # 表头
    h1, h2, h3, h4, h5, h6, h7 = st.columns([2, 1.5, 3, 2, 1.5, 1.5, 0.8])
    h1.markdown(f"**{axis1_label}**")
    h2.markdown("**SKU图**")
    h3.markdown("**参考图集 + 合成**")
    h4.markdown("**货号**")
    h5.markdown("**单买价(¥)**")
    h6.markdown(f"**库存**（空={DEFAULT_STOCK}）")
    h7.markdown("**删除**")

    for i, row in enumerate(rows):
        # 确保新字段存在（兼容旧数据）
        _render_sku_row(s1, i, row)

    if st.button(f"＋ 添加{axis1_label}"):
        rows.append(make_sku_row("", s1.get("sku_prefix","")))
        st.rerun()

    # SKU 矩阵预览（有第二轴时展示）
    if s1.get("sku_axis2_name") and s1.get("sku_axis2_values") and rows:
        with st.expander(f"SKU 矩阵预览（{axis1_label}×{s1['sku_axis2_name']}）"):
            matrix = build_sku_matrix(s1)
            st.dataframe(
                [{
                    s1["sku_axis1_name"]: m["axis1"],
                    s1["sku_axis2_name"]: m["axis2"],
                    "单买价(¥)": m["price"],
                    "拼单价(¥)": m["pin_price"],
                    "库存":      m["stock"],
                } for m in matrix],
                use_container_width=True, hide_index=True,
            )


def _render_sku_row(s1: dict, i: int, row: dict):
    """单个 SKU 行的录入控件（图片/货号/单买价/库存/删除）。

    B-9：从 _render_sku_rows 的循环体原样抽出，行为不变。
    axis1_label / rows 原先取自外层作用域，这里从同一个 s1 重新取得（值完全一致）。
    """
    axis1_label = s1.get("sku_axis1_name", "颜色")
    rows = s1["sku_rows"]
    row.setdefault("sku_image", None)
    row.setdefault("composite", "")

    c1, c2, c3, c4, c5, c6, c7 = st.columns([2, 1.5, 3, 2, 1.5, 1.5, 0.8])

    with c1:
        new_val = st.text_input(
            axis1_label, value=row["color"], key=f"sku_color_{i}",
            label_visibility="collapsed", placeholder="如：黑色",
        )
        if new_val != row["color"]:
            row["color"] = new_val
            prefix = s1.get("sku_prefix","")
            if prefix and (not row["sku_code"] or row["sku_code"].startswith(prefix)):
                from ziduan import COLOR_MAP
                c_code = COLOR_MAP.get(new_val, new_val[:3].upper() if new_val else "")
                row["sku_code"] = f"{prefix}-{c_code}" if c_code else ""

    with c2:
        # SKU预览图（单张，平台上架用）
        sku_up = st.file_uploader(
            "SKU图", type=["png","jpg","jpeg","webp"],
            key=f"sku_single_{i}", label_visibility="collapsed",
        )
        if sku_up:
            row["sku_image"] = sku_up.read()
        if row["sku_image"]:
            st.image(row["sku_image"], width=50)

    with c3:
        # 参考图集（多张，AI生成用）
        refs_up = st.file_uploader(
            "参考图集", type=["png","jpg","jpeg","webp"],
            accept_multiple_files=True,
            key=f"sku_img_{i}", label_visibility="collapsed",
        )
        if refs_up:
            row["images"] = [f.read() for f in refs_up]
        if row["images"]:
            st.caption(f"📷 {len(row['images'])} 张参考图")
            # 生成合成参考图按钮
            if st.button("🔍 生成合成图", key=f"sku_composite_{i}"):
                with st.spinner("生成中..."):
                    try:
                        import tempfile
                        import os
                        # 把 bytes 写到临时文件
                        tmp_paths = []
                        for j, b in enumerate(row["images"]):
                            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
                            tmp.write(b)
                            tmp.close()
                            tmp_paths.append(tmp.name)
                        prompt = (f"{row['color']}款{s1.get('name_zh','')}，"
                                  "多视角细节合成，展示正面侧面背面及细节特写，"
                                  "白色背景，电商产品摄影，高清真实质感")
                        paths = image_gen.generate_shot_images(
                            prompts=[prompt],
                            ref_chars=tmp_paths,
                            ref_scene=None,
                            upload_server=os.getenv("PT_IMAGE_RELAY_BASE_URL", ""),
                            backend="banana",
                            model="nano-banana-pro",
                            size="1:1",
                        )
                        for p in tmp_paths:
                            # B-4（2027-01-02）：原为裸 `except: pass`，既吞掉
                            # KeyboardInterrupt，也让清理失败无从排查。收窄为 OSError
                            # 并留 debug 日志：临时文件清理失败不影响主流程。
                            try:
                                os.unlink(p)
                            except OSError as e:
                                logger.debug(f"清理临时参考图失败 {p}: {e}")
                        if paths and paths[0]:
                            row["composite"] = paths[0]
                            st.rerun()
                        else:
                            st.error("生成失败，请重试")
                    except Exception as e:
                        st.error(f"生成失败：{e}")
        # 上传或显示合成图
        comp_up = st.file_uploader(
            "上传合成图", type=["png","jpg","jpeg","webp"],
            key=f"sku_comp_up_{i}", label_visibility="collapsed",
        )
        if comp_up:
            import tempfile
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
            tmp.write(comp_up.read())
            tmp.close()
            row["composite"] = tmp.name
        if row["composite"]:
            try:
                st.image(row["composite"], caption="合成参考图", width=80)
            except Exception:
                st.caption(f"✅ {row['composite']}")

    with c4:
        row["sku_code"] = st.text_input(
            "货号", value=row["sku_code"], key=f"sku_code_{i}",
            label_visibility="collapsed", placeholder="留空则不填",
        )

    with c5:
        row["price"] = st.text_input(
            "单买价", value=row["price"], key=f"sku_price_{i}",
            label_visibility="collapsed", placeholder="如：89.00",
        )
        if row["price"]:
            try:
                diff = float(s1.get("pin_price_diff","1"))
                pin  = round(max(float(row["price"]) - diff, 0), 2)
                st.caption(f"拼单价：¥{pin}")
            except Exception:
                # B-4（2027-01-02）：价格没填完是录入过程的常态，不打扰用户；
                # 但不再静默丢弃，留 debug 级便于排查"为什么拼单价没显示"。
                logger.debug("拼单价预览跳过：当前价格不可解析")

    with c6:
        row["stock"] = st.text_input(
            "库存", value=row["stock"], key=f"sku_stock_{i}",
            label_visibility="collapsed", placeholder=str(DEFAULT_STOCK),
        )

    with c7:
        if st.button("🗑", key=f"sku_del_{i}", help="删除此行"):
            rows.pop(i)
            st.rerun()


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
            st.session_state.stage = 2
            st.session_state.ai_generated = False
            st.rerun()
