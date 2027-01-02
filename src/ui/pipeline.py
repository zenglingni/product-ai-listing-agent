"""
ui.pipeline — 应用入口编排（2027-01-02 B-8 从 app.py 搬出）

职责：页面配置、会话状态初始化、侧边栏导航、存档区、一键全流程。
app.py 只保留 `.env` 加载、日志配置与对本模块 main() 的调用，成为真正的入口文件。

设计约束（docs/design.md §1.2）：
1. 本模块是 ui 包内唯一允许把各阶段串起来的地方：其余 `ui.stageN` 之间禁止互相
   import，只能依赖 ui.common；这里对 stage1..5 的依赖属于"编排"而非"横向复用"；
2. `st.session_state["product"]` 仍是唯一状态载体。本模块只初始化四个会话键
   （product / stage / ai_generated / ai_raw_error），不新增数据键；
3. main() 在每次 Streamlit rerun 时都会整段重跑，因此所有渲染函数都必须
   幂等——读写 session_state、不依赖模块级可变全局；
4. 一键全流程（`_render_onestep_panel`）的步骤编号与阶段无关，是"一次点击内"
   的执行顺序：识图 → 文案 → 表单 → 主图 → 详情图 → 普通视频，每一步都是
   失败可降级（错误汇总后仍继续下一步与存档）。

注意（C-4）：`config` 用 `import config as _config` 形式做模块级属性访问，
不要改成 `from config import missing_config`，原因见下方导入处的注释。
"""
import logging
import os
import threading

import streamlit as st

import image_gen
import llm
import video_gen

# C-4（2027-01-02 CI 修复）：这里**必须**用模块级属性访问，不能 `from config import missing_config`。
# 原因：值导入会在本模块导入时就把函数对象绑定住，`monkeypatch.setattr(config, "missing_config", ...)`
# 改的是 config 模块属性，本模块仍指向旧对象，打桩静默失效。
# 该缺陷曾被本机 `.env` 配置齐全掩盖（缺失列表天然为空），在无 `.env` 的 CI 上才暴露为
# `test_主页配置齐全时不提示缺失配置` 失败。
import config as _config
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
    """首次运行时的会话状态初始化（只补缺失键，不覆盖已有值）。

    四个会话键的约定：
        product       —— 唯一数据载体，结构见 ziduan.empty_product()；
        stage         —— 当前阶段号 1..5，导航栏与回退按钮都读写它；
        ai_generated  —— 阶段二文案是否已生成，用于控制"重新生成"等按钮；
        ai_raw_error  —— 最近一次 AI 原始返回的报错文本，没有则为空串。

    这里全部用 `not in st.session_state` 判断，保证 rerun 与 AppTest 预置
    session_state 的场景都不会被重置。无参数、无返回值。
    """
    if "product"      not in st.session_state:
        st.session_state.product      = empty_product()
    if "stage"        not in st.session_state:
        st.session_state.stage        = 1
    if "ai_generated" not in st.session_state:
        st.session_state.ai_generated = False
    if "ai_raw_error" not in st.session_state:
        st.session_state.ai_raw_error = ""


def _render_config_status():
    """启动即提示缺失的 AI 服务配置。非阻断：只提示，不阻止录入/查看/导出。

    C-4：`missing_config` / `format_missing_report` 均在**调用时**从 `config` 模块属性取，
    保证测试可以用 monkeypatch 控制这两者，不受本机 `.env` 是否存在的影响。
    """
    missing = _config.missing_config()
    if not missing:
        return
    names = "、".join(m["feature"] for m in missing)
    st.warning(f"检测到 {len(missing)} 项 AI 服务未配置：{names}（数据录入、查看、导出不受影响）")
    with st.expander("查看缺失的配置项"):
        st.text(_config.format_missing_report(missing))
        st.caption("在项目根目录 .env 中补齐后刷新页面即可，可参考 .env.example。")


def main():
    """Streamlit 入口：页面配置 → 状态初始化 → 存档区 → 一键生成区 → 阶段导航与渲染。

    调用顺序即页面自上而下的布局顺序，改动顺序会直接改变界面，故与拆出前保持一致。
    `st.set_page_config` 只允许在每次脚本执行的**最前**调用一次，所以必须留在本函数首行，
    不能下移到各渲染函数里。无参数、无返回值。
    """
    st.set_page_config(page_title="跨境电商系统", page_icon="🛍️", layout="wide")
    init_state()

    st.title("🛍️ 多平台跨境电商 · 商品录入")
    _render_config_status()

    # ── 存档加载区 ──
    _render_archive_panel()

    # ── 一键生成区 ──
    _render_onestep_panel()

    # 五个阶段的显示名：既是导航按钮文案，也决定底部进度条的分母
    STAGES = ["阶段一：基础字段", "阶段二：AI 详细字段", "阶段三：平台适配", "阶段四：图片生成", "阶段五：带货视频"]
    cur = st.session_state.stage
    cols = st.columns(len(STAGES))
    _render_stage_nav(STAGES, cols, cur)


def _render_archive_panel():
    """侧边栏存档区：商品存档与上架数据的加载/保存/删除入口。

    三个 tab 各自独立，互不共享状态：商品存档走 listing/product JSON，
    上架存档只读展示（阶段三才生成），导出 tab 兼容旧版整包 JSON 的恢复与下载。
    所有按钮都需要 rerun 才能让新状态生效，故成功后统一调用 st.rerun()。
    """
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
                # 下拉框展示"名称 + 存档时间"，值映射到磁盘路径：用户看到的是可读标签，
                # 程序用的是 path，故需保留这份 dict 做反查。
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
            # 上架存档只做只读查看：这些数据由阶段三写盘，此处不提供编辑
            listings = list_listings()
            if listings:
                opts2 = {f"{row['name']} · {row['platform']} · {row['category']} ({row['saved_at'][:16]})": row["path"]
                         for row in listings}
                sel2  = st.selectbox("上架存档", list(opts2.keys()), key="listing_select")
                if st.button("✅ 查看上架数据"):
                    # 局部导入：load_listing 只在这个按钮被点击时才用到，避免在模块顶部
                    # 扩大 listing 的导入面（其余调用点都在阶段三）。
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
                    # 整包恢复会替换 product 全部阶段，属于预期行为（与"加载商品"只覆盖 stage1/2 不同）
                    st.session_state.product      = product
                    st.session_state.ai_generated = bool(product["stage2"].get("title_core"))
                    st.success("已恢复！")
                    st.rerun()
                except ValueError as e:
                    st.error(f"失败：{e}")
            # key `s5_export_btn` 为历史沿用命名（该按钮曾是阶段五的导出入口），
            # 已有 AppTest 用例按此 key 定位，改名会破坏测试契约。
            if st.button("📥 导出完整 JSON", key="s5_export_btn"):
                payload = export_product(st.session_state.product)
                st.download_button("⬇ 下载", data=payload,
                                   file_name="product_data.json", mime="application/json",
                                   key="top_export_btn")


def _render_onestep_panel():
    """一键生成全流程面板（含各阶段勾选与串行执行）。

    先做前置检查（产品名 / 目标类目 / 有图可用），全部满足才允许点击；
    点击后按"识图 → 文案 → 表单 → 主图 → 详情图 → 普通视频"串行执行，
    每步的异常由各步骤函数自行收集进 errors，不中断后续步骤。
    注意：本函数只在按钮被点击的那一次 rerun 里真正执行全流程，
    模态进度条（prog）与状态文本（status）都是本次渲染期的临时对象。
    """
    with st.expander("🚀 一键生成全流程", expanded=False):
        s1 = st.session_state.product["stage1"]
        s2 = st.session_state.product["stage2"]

        # 前置检查：三项都是 AI 链路的最小输入，缺任一项后续步骤必然失败或浪费调用
        checks = []
        checks.append(("产品名", bool(s1.get("name_zh"))))
        checks.append(("目标类目", bool(s1.get("target_category"))))
        # 合成图优先（质量最高），没有合成图时任意一张参考图也能推进
        has_composite = any(
            r.get("composite") and os.path.exists(r["composite"])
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

                # prog 与 status 是本次渲染的临时占位符，供各步骤函数就地更新进度百分比
                prog   = st.progress(0)
                status = st.empty()
                errors = []

                # ── 工具函数 ──────────────────────────────────────
                _onestep_step_vision(prog, s1, s2, status)

                # ── ② 生成 stage2 ────────────────────────────────
                _onestep_step_copy_form(errors, prog, s1, s2, status)

                # ── ④⑤ 主图 + 详情图并发 ────────────────────────
                _onestep_step_images(errors, prog, s1, s2, status)

                # ── ⑥ 普通带货视频 ───────────────────────────────
                _onestep_step_video_tail(errors, gen_video, prog, s1, s2, status)


def _render_stage_nav(STAGES, cols, cur):
    """底部五阶段进度条与回退按钮。

    每个导航按钮的 widget key 固定为 `nav_<阶段号>`：当前阶段用 disabled 的
    高亮按钮占位（而不是不渲染），保证按钮数量与列数恒定，避免 layout 抖动。
    切换阶段只改 session_state.stage 并 rerun，不在本函数内做任何数据加载。

    Args:
        STAGES: 五个阶段的显示名列表，长度须与 cols 一致。
        cols: st.columns() 返回的列容器列表，按阶段顺序一一对应。
        cur: 当前阶段号（1..5），等于下标 + 1。
    """
    for i, (col, label) in enumerate(zip(cols, STAGES)):
        n = i + 1
        if n == cur:
            col.button(f"▶ {label}", key=f"nav_{n}", disabled=True,
                       use_container_width=True, type="primary")
        else:
            if col.button(label, key=f"nav_{n}", use_container_width=True):
                st.session_state.stage = n
                st.rerun()

    # 进度 = 当前阶段号 / 总阶段数，cur 已是 1 起始，故无需 +1
    st.progress(cur / len(STAGES))
    st.divider()

    # 阶段分发：只调渲染入口，不在分发处做业务逻辑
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


def _onestep_step_vision(prog, s1, s2, status):
    """一键流程①：实拍图识图（30 秒超时探针，失败不阻断后续）。

    已存在 image_impression 时整步跳过，避免重复调用视觉模型（按张计费）。
    结果直接写入 s2["image_impression"]，后续文案/表单/生图都从该键取用。

    Args:
        prog: st.progress 进度占位符，本步结束时推进到 12%。
        s1: product["stage1"]，只读，取 sku_rows 里的合成图或参考图。
        s2: product["stage2"]，被写入 image_impression。
        status: st.empty 状态文本占位符，用于展示"正在识图"。
    """
    # ── ① 识图（带30秒超时，失败跳过）────────────────
    status.info("① 识图分析（最多30秒，超时跳过）...")
    if not s2.get("image_impression"):
        imgs, fnames = [], []
        for row in s1["sku_rows"]:
            # 有合成图就只发合成图（视角信息最全），否则回退到该行全部参考图
            if row.get("composite") and os.path.exists(row["composite"]):
                imgs.append(open(row["composite"],"rb").read())
                fnames.append(f"{row['color']}_composite.jpg")
            else:
                for j, b in enumerate(row.get("images",[])):
                    imgs.append(b)
                    fnames.append(f"{row['color']}_{j}.png")
        if imgs:
            # 线程边界：Streamlit 脚本线程无法中断阻塞中的 HTTP 调用，
            # 故用 daemon 线程跑识图、主线程 join(timeout=30) 到点就放弃。
            # 跨线程不 return 值，靠 imp_result 这个可变 dict 回传结果/异常。
            imp_result = {}
            def _do_vision():
                """daemon 线程任务体：调识图，成功写 data、失败写 error，不向上抛。"""
                try:
                    imp_result["data"] = llm.call_llm_vision_json(
                        build_image_analysis_prompt(), imgs,
                        VISION_SYSTEM_PROMPT, fnames)
                except Exception as e:
                    imp_result["error"] = str(e)
            t = threading.Thread(target=_do_vision, daemon=True)
            t.start()
            t.join(timeout=30)
            # 超时或异常时 dict 里没有 "data"，本步静默跳过（后续步骤可用空印象继续）
            if "data" in imp_result:
                s2["image_impression"] = imp_result["data"]
    prog.progress(12)


def _onestep_step_copy_form(errors, prog, s1, s2, status):
    """一键流程②③：生成产品详细字段并让 AI 填写平台表单。

    第 ② 步把模型返回的字段按 ziduan.OUTPUT_FIELDS 的 str/list 分组写回 s2，
    第 ③ 步按 pdd 类目字段定义生成 filled_form 并置 form_generated=True。
    两步互不依赖：文案失败只影响第 ③ 步的输入完整度，不会中断流程。

    Args:
        errors: 错误收集列表（原地 append，供收尾统一展示）。
        prog: st.progress 进度占位符，本函数推进到 25% / 38%。
        s1: product["stage1"]，只读，提供类目与文案输入。
        s2: product["stage2"]，被写入生成结果。
        status: st.empty 状态文本占位符。
    """
    status.info("② 生成产品详细字段...")
    try:
        data = llm.call_llm_json(build_stage2_prompt(s1, s2.get("image_impression")), SYSTEM_PROMPT)
        # 只接受的键在 OUTPUT_FIELDS 内，且类型要对得上，防止脏写污染契约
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
            # 字段定义按类目从 platform_maps 读取，读不到 field_map 就无法填表，直接跳过
            field_map = _load_field_map_by_category("pdd", cat)
            if field_map:
                # 局部导入：prompt_pdd 体量大且仅此处用，放缓加载时机
                from prompt_pdd import build_pdd_form_prompt, FORM_FILL_SYSTEM_PROMPT
                pdd = s3["pdd"]
                pdd["filled_form"]    = llm.call_llm_json(
                    build_pdd_form_prompt(s1, s2, pdd, field_map), FORM_FILL_SYSTEM_PROMPT)
                pdd["form_generated"] = True
                # 平台与类目一并落进 stage3，阶段三页面据此决定渲染哪个表单
                s3["platform"]        = "pdd"
                s3["pdd_category"]    = cat
        except Exception as e:
            errors.append(f"表单: {e}")
    prog.progress(38)


def _onestep_step_images(errors, prog, s1, s2, status):
    """一键流程④⑤：串行生成主图与详情图（含各自的提示词构建）。

    两个闭包分别处理"每个 SKU 的主图"与"首行的详情图"。虽然状态文本写着
    "并发"，实际是**串行**执行：生图 API 有限流，内部已并发，外层再并发会被拒绝。
    失败只记录到 item 状态或 errors，不影响另一个分支。

    Args:
        errors: 错误收集列表（原地 append）。
        prog: st.progress 进度占位符，本函数推进到 58% / 70%。
        s1: product["stage1"]，只读，按 color 匹配 SKU 行取参考图。
        s2: product["stage2"]，只读取文案与 image_impression 构建提示词。
        status: st.empty 状态文本占位符。
    """
    status.info("④⑤ 并发生成主图 + 详情图...")
    s4  = st.session_state.product["stage4"]
    # 按当前 sku_rows 重建 sku_main_images（行数变化时会重建，已有结果按 color 保留）
    _init_stage4_sku(s1, s4)
    imp = s2.get("image_impression") or {}
    from prompt_pdd import build_zhutu_prompts_llm, ZHUTU_SYSTEM_PROMPT, build_xiangxitu_prompts
    # engine/model 成对映射：s4 存的是后端代号，image_gen 需要具体模型名
    engine    = s4.get("engine","gptimage2")
    model_str = "gpt-image-2" if engine == "gptimage2" else "nano-banana"

    def _gen_main():
        """逐 SKU 串行生成主图（单行失败只标该行 error，不污染 errors 汇总）。"""
        for item in s4["sku_main_images"]:
            sku_row = next((r for r in s1["sku_rows"] if r["color"]==item["color"]),{})
            ref_paths = _save_ref_images(sku_row)
            # 该行没有可用参考图则跳过，保持 item 的初始状态不变
            if not ref_paths:
                continue
            try:
                prompts = llm.call_llm_json(
                    build_zhutu_prompts_llm(s1, s2, imp, s4.get("wenan","")), ZHUTU_SYSTEM_PROMPT)
                # 模型可能返回 {"xxx": [...]} 这种包了一层的结构，取第一个值兜底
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
                # 单 SKU 失败只标记该行，不 append errors，避免刷屏
                item["status"] = "error"
                item["error"] = str(e)

    # 详情图只做一套，取第一张"可用"的 SKU 行（合成图优先，其次参考图）
    first_row = next((r for r in s1["sku_rows"]
                      if (r.get("composite") and os.path.exists(r.get("composite","")))
                      or r.get("images")), None)
    def _gen_detail():
        """用首张可用 SKU 图生成一套详情图；无可用参考图时直接返回。"""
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


def _onestep_step_video_tail(errors, gen_video, prog, s1, s2, status):
    """一键流程收尾：可选生成带货视频、保存存档并汇总错误。

    视频不是必需产物，gen_video 为 False 时整步跳过；无论是否生成视频，
    最后都会把 product 存盘一次，并用 status 汇总本次执行的失败项。

    Args:
        errors: 错误收集列表（原地 append + 末尾统一展示）。
        gen_video: 是否生成普通带货视频，来自面板复选框。
        prog: st.progress 进度占位符，收尾推进到 100%。
        s1: product["stage1"]，只读，取首张参考图作为视频首帧。
        s2: product["stage2"]，只读，用于生成口播脚本。
        status: st.empty 状态文本占位符。
    """
    if gen_video:
        status.info("⑥ 生成普通带货视频...")
        s5 = st.session_state.product["stage5"]
        ref_bytes, ref_name = _first_ref_image(s1)

        def _gen_normal():
            """生成两段口播脚本并提交两个视频任务；失败只记 error 不中断收尾。"""
            # 没有参考图就不提交任务：视频接口需要首帧图，提交也必然失败
            if not ref_bytes:
                return
            try:
                raw = llm.call_llm(build_video_script_prompt(s1, s2), VIDEO_SCRIPT_SYSTEM_PROMPT)
                # 一次返回两段脚本，分别提交两个任务；video_status 置 running
                # 表示异步任务已提交，真正结果由阶段五轮询
                s5["script1"], s5["script2"] = parse_two_scripts(raw)
                s5["task_id1"]     = video_gen.create_video(s5["script1"], ref_bytes, ref_name)
                s5["task_id2"]     = video_gen.create_video(s5["script2"], ref_bytes, ref_name)
                s5["video_status"] = "running"
            except Exception as e:
                errors.append(f"普通视频: {e}")

        _gen_normal()
    prog.progress(100)

    # 无条件存档：即使中途有失败，已完成的部分也要落盘，避免用户重跑全部步骤
    save_product(st.session_state.product)
    if errors:
        status.warning(f"完成（部分失败）：{'；'.join(errors)}")
    else:
        status.success("✅ 全流程完成！点击导航栏查看各阶段结果")


def _first_ref_image(s1: dict):
    """取第一张合成图或参考图，返回 (bytes, filename)；都没有时返回 (None, None)。

    B-11（2027-01-02）：原为一键流程里的闭包 `get_ref_img`，被拆出的两个阶段函数
    共用后必须提升到模块级，否则调用点会找不到名字。

    合成图（磁盘路径）优先于内存里的参考图 bytes：前者是用户特意合成的多视角图，
    用作视频首帧效果更好。

    Args:
        s1: product["stage1"]，只读，按 sku_rows 顺序找图。

    Returns:
        (bytes, filename) 二元组；没有任何可用图片时为 (None, None)。
    """
    for row in s1["sku_rows"]:
        if row.get("composite") and os.path.exists(row["composite"]):
            return open(row["composite"], "rb").read(), f"{row['color']}.jpg"
        elif row.get("images"):
            return row["images"][0], f"{row['color']}.jpg"
    return None, None
