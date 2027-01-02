"""
ui.pipeline — 应用入口编排（2027-01-02 B-8 从 app.py 搬出）

职责：页面配置、会话状态初始化、侧边栏导航、存档区、一键全流程。
app.py 只保留 `.env` 加载、日志配置与对本模块 main() 的调用，成为真正的入口文件。
"""
import logging

import streamlit as st

import image_gen
import llm
import video_gen

from config import format_missing_report, missing_config
from listing import (list_listings, list_products, load_product_base, save_product)
from prompt import (SYSTEM_PROMPT, VISION_SYSTEM_PROMPT,
                    build_image_analysis_prompt, build_stage2_prompt)
from prompt_video import (VIDEO_SCRIPT_SYSTEM_PROMPT, build_video_script_prompt,
                          parse_two_scripts)
from ui.stage1 import render_stage1
from ui.stage2 import render_stage2
from ui.stage3 import _load_field_map_by_category, render_stage3
from ui.stage4 import UPLOAD_SERVER, _init_stage4_sku, _save_ref_images, render_stage4
from ui.stage5 import render_stage5
from ziduan import OUTPUT_FIELDS, empty_product, export_product, load_product

logger = logging.getLogger(__name__)


def init_state():
    if "product"      not in st.session_state:
        st.session_state.product      = empty_product()
    if "stage"        not in st.session_state:
        st.session_state.stage        = 1
    if "ai_generated" not in st.session_state:
        st.session_state.ai_generated = False
    if "ai_raw_error" not in st.session_state:
        st.session_state.ai_raw_error = ""


def _render_config_status():
    """启动即提示缺失的 AI 服务配置。非阻断：只提示，不阻止录入/查看/导出。"""
    missing = missing_config()
    if not missing:
        return
    names = "、".join(m["feature"] for m in missing)
    st.warning(f"检测到 {len(missing)} 项 AI 服务未配置：{names}（数据录入、查看、导出不受影响）")
    with st.expander("查看缺失的配置项"):
        st.text(format_missing_report(missing))
        st.caption("在项目根目录 .env 中补齐后刷新页面即可，可参考 .env.example。")


def main():
    st.set_page_config(page_title="跨境电商系统", page_icon="🛍️", layout="wide")
    init_state()

    st.title("🛍️ 多平台跨境电商 · 商品录入")
    _render_config_status()

    # ── 存档加载区 ──
    _render_archive_panel()

    # ── 一键生成区 ──
    _render_onestep_panel()

    STAGES = ["阶段一：基础字段", "阶段二：AI 详细字段", "阶段三：平台适配", "阶段四：图片生成", "阶段五：带货视频"]
    cur = st.session_state.stage
    cols = st.columns(len(STAGES))
    _render_stage_nav(STAGES, cols, cur)


def _render_archive_panel():
    """侧边栏存档区：商品存档与上架数据的加载/保存/删除入口。"""
    with st.expander("📂 商品存档 / 上架数据", expanded=False):
        tab_prod, tab_listing, tab_export = st.tabs(["📦 商品存档", "📋 上架存档", "💾 导出"])

        with tab_prod:
            # 保存当前商品
            if st.button("💾 保存当前商品", type="primary"):
                try:
                    p = save_product(st.session_state.product)
                    st.success(f"已保存：{p}")
                except Exception as e:
                    st.error(f"保存失败：{e}")
            st.divider()
            # 加载已有商品
            products = list_products()
            if products:
                opts = {f"{p['name']} ({p['saved_at'][:16]})": p["path"] for p in products}
                sel  = st.selectbox("加载商品存档", list(opts.keys()), key="prod_select")
                if st.button("✅ 加载商品"):
                    try:
                        base = load_product_base(opts[sel])
                        # 合并到当前 product（保留 stage3-5）
                        st.session_state.product["stage1"] = base["stage1"]
                        st.session_state.product["stage2"] = base["stage2"]
                        st.session_state.ai_generated = bool(base["stage2"].get("title_core"))
                        st.success("商品已加载，实拍图需重新上传")
                        st.rerun()
                    except Exception as e:
                        st.error(f"加载失败：{e}")
            else:
                st.caption("暂无商品存档")

        with tab_listing:
            listings = list_listings()
            if listings:
                opts2 = {f"{row['name']} · {row['platform']} · {row['category']} ({row['saved_at'][:16]})": row["path"]
                         for row in listings}
                sel2  = st.selectbox("上架存档", list(opts2.keys()), key="listing_select")
                if st.button("✅ 查看上架数据"):
                    from listing import load_listing
                    data = load_listing(opts2[sel2])
                    st.json(data)
            else:
                st.caption("暂无上架存档，在阶段三生成后可保存")

        with tab_export:
            # 旧版完整导出（JSON文件）
            uploaded_json = st.file_uploader("上传 product_data.json 恢复", type="json",
                                              key="json_uploader", label_visibility="collapsed")
            if uploaded_json and st.button("✅ 确认恢复"):
                try:
                    product = load_product(uploaded_json.read().decode("utf-8"))
                    st.session_state.product      = product
                    st.session_state.ai_generated = bool(product["stage2"].get("title_core"))
                    st.success("已恢复！")
                    st.rerun()
                except ValueError as e:
                    st.error(f"失败：{e}")
            if st.button("📥 导出完整 JSON", key="s5_export_btn"):
                payload = export_product(st.session_state.product)
                st.download_button("⬇ 下载", data=payload,
                                   file_name="product_data.json", mime="application/json",
                                   key="top_export_btn")


def _render_onestep_panel():
    """一键生成全流程面板（含各阶段勾选与串行执行）。"""
    with st.expander("🚀 一键生成全流程", expanded=False):
        s1 = st.session_state.product["stage1"]
        s2 = st.session_state.product["stage2"]
        import os as _osq

        # 前置检查
        checks = []
        checks.append(("产品名", bool(s1.get("name_zh"))))
        checks.append(("目标类目", bool(s1.get("target_category"))))
        has_composite = any(
            r.get("composite") and _osq.path.exists(r["composite"])
            for r in s1.get("sku_rows", [])
        )
        has_img = has_composite or any(r.get("images") for r in s1.get("sku_rows", []))
        checks.append(("合成图或参考图", has_img))

        cc = st.columns(len(checks))
        all_ok = True
        for i, (label, ok) in enumerate(checks):
            with cc[i]:
                st.markdown(f"{'✅' if ok else '⚠️'} {label}")
            if not ok:
                all_ok = False

        if not all_ok:
            st.warning("请先完成阶段一：填写产品名、选择目标类目、上传参考图")
        else:
            gen_video = st.checkbox("同时生成带货视频", value=True, key="onestep_video")
            if st.button("🚀 开始一键生成", type="primary", use_container_width=True):
                import threading

                prog   = st.progress(0)
                status = st.empty()
                errors = []

                # ── 工具函数 ──────────────────────────────────────
                def get_ref_img():
                    """取第一张合成图或参考图，返回 (bytes, filename)"""
                    for row in s1["sku_rows"]:
                        if row.get("composite") and _osq.path.exists(row["composite"]):
                            return open(row["composite"],"rb").read(), f"{row['color']}.jpg"
                        elif row.get("images"):
                            return row["images"][0], f"{row['color']}.jpg"
                    return None, None

                # ── ① 识图（带30秒超时，失败跳过）────────────────
                status.info("① 识图分析（最多30秒，超时跳过）...")
                if not s2.get("image_impression"):
                    imgs, fnames = [], []
                    for row in s1["sku_rows"]:
                        if row.get("composite") and _osq.path.exists(row["composite"]):
                            imgs.append(open(row["composite"],"rb").read())
                            fnames.append(f"{row['color']}_composite.jpg")
                        else:
                            for j, b in enumerate(row.get("images",[])):
                                imgs.append(b)
                                fnames.append(f"{row['color']}_{j}.png")
                    if imgs:
                        imp_result = {}
                        def _do_vision():
                            try:
                                imp_result["data"] = llm.call_llm_vision_json(
                                    build_image_analysis_prompt(), imgs,
                                    VISION_SYSTEM_PROMPT, fnames)
                            except Exception as e:
                                imp_result["error"] = str(e)
                        t = threading.Thread(target=_do_vision, daemon=True)
                        t.start()
                        t.join(timeout=30)
                        if "data" in imp_result:
                            s2["image_impression"] = imp_result["data"]
                prog.progress(12)

                # ── ② 生成 stage2 ────────────────────────────────
                status.info("② 生成产品详细字段...")
                try:
                    data = llm.call_llm_json(build_stage2_prompt(s1, s2.get("image_impression")), SYSTEM_PROMPT)
                    for f in OUTPUT_FIELDS["str"]:
                        if f in data:
                            s2[f] = str(data[f])
                    for f in OUTPUT_FIELDS["list"]:
                        if f in data and isinstance(data[f], list):
                            s2[f] = data[f]
                    st.session_state.ai_generated = True
                except Exception as e:
                    errors.append(f"stage2: {e}")
                prog.progress(25)

                # ── ③ 平台表单 ───────────────────────────────────
                status.info("③ AI 填写平台表单...")
                s3  = st.session_state.product["stage3"]
                cat = s1.get("target_category","")
                if cat:
                    try:
                        field_map = _load_field_map_by_category("pdd", cat)
                        if field_map:
                            from prompt_pdd import build_pdd_form_prompt, FORM_FILL_SYSTEM_PROMPT
                            pdd = s3["pdd"]
                            pdd["filled_form"]    = llm.call_llm_json(
                                build_pdd_form_prompt(s1, s2, pdd, field_map), FORM_FILL_SYSTEM_PROMPT)
                            pdd["form_generated"] = True
                            s3["platform"]        = "pdd"
                            s3["pdd_category"]    = cat
                    except Exception as e:
                        errors.append(f"表单: {e}")
                prog.progress(38)

                # ── ④⑤ 主图 + 详情图并发 ────────────────────────
                status.info("④⑤ 并发生成主图 + 详情图...")
                s4  = st.session_state.product["stage4"]
                _init_stage4_sku(s1, s4)
                imp = s2.get("image_impression") or {}
                from prompt_pdd import build_zhutu_prompts_llm, ZHUTU_SYSTEM_PROMPT, build_xiangxitu_prompts
                engine    = s4.get("engine","gptimage2")
                model_str = "gpt-image-2" if engine == "gptimage2" else "nano-banana"

                def _gen_main():
                    for item in s4["sku_main_images"]:
                        sku_row = next((r for r in s1["sku_rows"] if r["color"]==item["color"]),{})
                        ref_paths = _save_ref_images(sku_row)
                        if not ref_paths:
                            continue
                        try:
                            prompts = llm.call_llm_json(
                                build_zhutu_prompts_llm(s1, s2, imp, s4.get("wenan","")), ZHUTU_SYSTEM_PROMPT)
                            if isinstance(prompts, dict):
                                prompts = next(iter(prompts.values()))
                            prompts = [str(p) for p in prompts if p]
                            paths = image_gen.generate_shot_images(
                                prompts=prompts, ref_chars=ref_paths, ref_scene=None,
                                upload_server=UPLOAD_SERVER, backend=engine,
                                model=model_str, size="1:1")
                            item["image_paths"] = [p for p in paths if p]
                            item["status"]      = "done"
                        except Exception as e:
                            item["status"] = "error"
                            item["error"] = str(e)

                first_row = next((r for r in s1["sku_rows"]
                                  if (r.get("composite") and _osq.path.exists(r.get("composite","")))
                                  or r.get("images")), None)
                def _gen_detail():
                    if not first_row:
                        return
                    try:
                        prompts   = build_xiangxitu_prompts(s1, s2, imp)
                        ref_paths = _save_ref_images(first_row)
                        paths = image_gen.generate_shot_images(
                            prompts=prompts, ref_chars=ref_paths, ref_scene=None,
                            upload_server=UPLOAD_SERVER, backend=engine,
                            model=model_str, size=s4.get("ratio","3:4"))
                        s4["detail_images"]["image_paths"] = [p for p in paths if p]
                        s4["detail_images"]["status"]      = "done"
                    except Exception as e:
                        s4["detail_images"]["status"] = "error"
                        errors.append(f"详情图: {e}")

                # 主图+详情图串行（内部已并发，避免API限流）
                status.info("④ 生成主图...")
                _gen_main()
                prog.progress(58)
                status.info("⑤ 生成详情图...")
                _gen_detail()
                prog.progress(70)

                # ── ⑥ 普通带货视频 ───────────────────────────────
                if gen_video:
                    status.info("⑥ 生成普通带货视频...")
                    s5 = st.session_state.product["stage5"]
                    ref_bytes, ref_name = get_ref_img()

                    def _gen_normal():
                        if not ref_bytes:
                            return
                        try:
                            raw = llm.call_llm(build_video_script_prompt(s1, s2), VIDEO_SCRIPT_SYSTEM_PROMPT)
                            s5["script1"], s5["script2"] = parse_two_scripts(raw)
                            s5["task_id1"]     = video_gen.create_video(s5["script1"], ref_bytes, ref_name)
                            s5["task_id2"]     = video_gen.create_video(s5["script2"], ref_bytes, ref_name)
                            s5["video_status"] = "running"
                        except Exception as e:
                            errors.append(f"普通视频: {e}")

                    _gen_normal()
                prog.progress(100)

                save_product(st.session_state.product)
                if errors:
                    status.warning(f"完成（部分失败）：{'；'.join(errors)}")
                else:
                    status.success("✅ 全流程完成！点击导航栏查看各阶段结果")


def _render_stage_nav(STAGES, cols, cur):
    """底部五阶段进度条与回退按钮。"""
    for i, (col, label) in enumerate(zip(cols, STAGES)):
        n = i + 1
        if n == cur:
            col.button(f"▶ {label}", key=f"nav_{n}", disabled=True,
                       use_container_width=True, type="primary")
        else:
            if col.button(label, key=f"nav_{n}", use_container_width=True):
                st.session_state.stage = n
                st.rerun()

    st.progress(cur / len(STAGES))
    st.divider()

    if cur == 1:
        render_stage1()
    elif cur == 2:
        render_stage2()
    elif cur == 3:
        render_stage3()
    elif cur == 4:
        render_stage4()
    elif cur == 5:
        render_stage5()
