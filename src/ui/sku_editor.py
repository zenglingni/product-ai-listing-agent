"""
ui.sku_editor — 阶段一的 SKU 行录入（2027-01-02 B-10 从 ui/stage1.py 拆出）

为什么单独成文件：`ui/stage1.py` 拆分后仍有 449 行，超出 M-03（单文件 ≤400）目标；
SKU 行录入是其中体量最大且内聚度最高的一块（参考图上传、合成图、货号/价格/库存、删除），
独立成模块后两个文件都在 400 行以内，且后续做"批量编辑/导入 SKU"时能直接复用。

约束：只依赖 ui.common 与领域/集成层，不改任何写入顺序（行为与拆出前逐字一致）。
"""
import logging

import streamlit as st

import image_gen
from ziduan import COLOR_MAP, DEFAULT_STOCK, build_sku_matrix, make_sku_row

logger = logging.getLogger(__name__)


def _render_sku_rows(s1: dict):
    """SKU 行录入：每行图片、货号、单买价、库存与删除。

    行数据保存在 s1["sku_rows"]（列表），本函数只负责渲染表格与"添加/删除"，
    单行的具体控件交给 _render_sku_row。第二轴存在时额外给一张矩阵预览表，
    让用户在进阶段三之前就能看到"第一轴 × 第二轴"的价格库存组合。

    Args:
        s1: product["stage1"]，读写其 sku_rows；轴名/货号前缀只读。
    """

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

    # 新增行需要立即 rerun，否则本帧的表格不会包含新行
    if st.button(f"＋ 添加{axis1_label}"):
        rows.append(make_sku_row("", s1.get("sku_prefix","")))
        st.rerun()

    # SKU 矩阵预览（有第二轴时展示）
    # 只读预览，不参与录入；矩阵由 ziduan.build_sku_matrix 按两轴笛卡尔积生成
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

    数据流：控件返回值直接写回 row（内存态），不写 session_state；
    row["sku_image"] 存单张 SKU 图的 bytes，row["composite"] 存合成图在磁盘上的路径。

    Args:
        s1: product["stage1"]，读写 sku_rows，只读轴名与货号前缀。
        i: 行下标，同时用作各控件 key 的后缀，保证同一行内控件互不冲突。
        row: 该行的字典，原地更新。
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
        # 改轴值时顺带重算货号，但只在"货号为空或还是自动生成的前缀格式"时才覆盖，
        # 避免冲掉用户手工改过的货号
        if new_val != row["color"]:
            row["color"] = new_val
            prefix = s1.get("sku_prefix","")
            if prefix and (not row["sku_code"] or row["sku_code"].startswith(prefix)):
                # COLOR_MAP 里没有该颜色名时退化为取前三个字符大写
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

    _render_sku_row_image(c3, i, row, s1)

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
                # 拼单价只做预览展示，真正落库时由 build_sku_matrix 重新计算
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
        # 删除必须 rerun：本帧已经渲染过的控件无法撤销，只能靠下一帧重建表格
        if st.button("🗑", key=f"sku_del_{i}", help="删除此行"):
            rows.pop(i)
            st.rerun()


def _render_sku_row_image(c3, i, row, s1):
    """SKU 单行图片区：参考图上传、合成图预览与清空。

    两种图片语义不同，分开存放：
        row["images"]    —— 参考图集，多张 bytes，仅内存态，供 AI 生图参考；
        row["composite"] —— 合成图，磁盘临时文件路径，可被识图/生图直接读取。

    Args:
        c3: 该行第三列的列容器（由调用方创建，本函数不自行分列）。
        i: 行下标，用于构造控件 key。
        row: 该行字典，读写成 images / composite。
        s1: product["stage1"]，只读，取产品名拼提示词。
    """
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
                        # 生图接口只接受文件路径，而参考图在内存里是 bytes，故先落盘；
                        # 临时文件用完即删，不清理会随上传次数堆积
                        tmp_paths = []
                        for j, b in enumerate(row["images"]):
                            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
                            tmp.write(b)
                            tmp.close()
                            tmp_paths.append(tmp.name)
                        # 提示词固定"多视角细节合成"，把用户的实拍图拼成一张可直接当首帧的图
                        prompt = (f"{row['color']}款{s1.get('name_zh','')}，"
                                  "多视角细节合成，展示正面侧面背面及细节特写，"
                                  "白色背景，电商产品摄影，高清真实质感")
                        # 合成图固定用 nano-banana-pro，与阶段四引擎设置无关（质量优先）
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
                            # rerun 让第三列直接显示新合成图
                            st.rerun()
                        else:
                            st.error("生成失败，请重试")
                    except Exception as e:
                        st.error(f"生成失败：{e}")
        # 上传或显示合成图
        # 也允许用户跳过 AI、直接上传自己的合成图（覆盖上一步的结果）
        comp_up = st.file_uploader(
            "上传合成图", type=["png","jpg","jpeg","webp"],
            key=f"sku_comp_up_{i}", label_visibility="collapsed",
        )
        if comp_up:
            import tempfile
            # 上传的合成图同样落成临时文件：composite 字段全程按"磁盘路径"语义使用
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
            tmp.write(comp_up.read())
            tmp.close()
            row["composite"] = tmp.name
        if row["composite"]:
            try:
                st.image(row["composite"], caption="合成参考图", width=80)
            except Exception:
                # 临时文件可能已被系统清理，退化为只显示路径文本
                st.caption(f"✅ {row['composite']}")
