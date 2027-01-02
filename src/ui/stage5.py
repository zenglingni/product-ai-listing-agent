"""
阶段五：带货视频（2027-01-02 B-7 从 app.py 搬出，函数体逐字未改）

约束：只依赖 ui.common 与领域/集成层，禁止依赖其他 ui.stageN。
"""
import os
import subprocess
import time

import streamlit as st

import llm
import video_gen
from prompt_video import (VIDEO_SCRIPT_SYSTEM_PROMPT, build_video_script_prompt,
                          parse_two_scripts)


def render_stage5():
    """阶段五入口：渲染普通带货视频面板（精品/Coze 入口已随功能下线删除）。"""
    s1 = st.session_state.product["stage1"]
    s2 = st.session_state.product["stage2"]
    s5 = st.session_state.product["stage5"]

    _render_normal_video(s1, s2, s5)


def _render_normal_video(s1, s2, s5):
    """普通带货视频面板：选参考图 → 生成两段口播 → 提交/轮询任务 → 拼接下载。

    只从 s1["sku_rows"] 里收集已上传的实拍图或合成图作为参考图，不读磁盘其它目录；
    生成结果与状态一律写回 s5（selected_images / script1 / task_id1 / video_status），
    保持 session_state 为唯一状态载体。
    """

    # ── 选图 ──
    st.subheader("选择参考图")
    all_imgs = []
    for row in s1["sku_rows"]:
        if row.get("composite") and os.path.exists(row["composite"]):
            all_imgs.append({"color": row["color"], "label": f"{row['color']}（合成图）",
                              "bytes": open(row["composite"], "rb").read()})
        elif row.get("images"):
            for j, b in enumerate(row["images"]):
                all_imgs.append({"color": row["color"], "label": f"{row['color']} 参考图{j+1}",
                                  "img_idx": j, "bytes": b})

    if not all_imgs:
        st.warning("请先在阶段一上传实拍图或生成合成图")
        return

    selected_keys = {i.get("label","") for i in s5["selected_images"]}
    cols = st.columns(min(len(all_imgs), 5))
    new_selected = []
    for i, img in enumerate(all_imgs):
        with cols[i % 5]:
            st.image(img["bytes"], caption=img["label"], width="stretch")
            if st.checkbox("选", key=f"s5_sel_{i}", value=(img["label"] in selected_keys)):
                new_selected.append(img)
    s5["selected_images"] = new_selected

    st.divider()

    # ── 生成脚本 ──
    st.subheader("口播文案")
    if st.button("🤖 生成两段口播文案", type="primary"):
        with st.spinner("生成中..."):
            try:
                raw = llm.call_llm(build_video_script_prompt(s1, s2), VIDEO_SCRIPT_SYSTEM_PROMPT)
                s5["script1"], s5["script2"] = parse_two_scripts(raw)
                s5["script_status"] = "done"
                st.rerun()
            except Exception as e:
                st.error(f"生成失败：{e}")

    if s5.get("script1"):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**视频1：外观/材质/颜值**")
            s5["script1"] = st.text_area("视频1脚本", value=s5["script1"], height=180,
                                          key="s5_sc1", label_visibility="collapsed")
        with c2:
            st.markdown("**视频2：场景/功能/痛点**")
            s5["script2"] = st.text_area("视频2脚本", value=s5["script2"], height=180,
                                          key="s5_sc2", label_visibility="collapsed")

    st.divider()

    # ── 生成视频 ──
    st.subheader("生成带货视频")
    _render_video_generation(new_selected, s5)

    st.divider()
    with st.expander("🔍 手动查询任务"):
        mid = st.text_input("任务ID", key="s5_mid")
        if st.button("查询", key="s5_q"):
            if mid:
                data = video_gen.query_task(mid)
                st.json(data)
                if data.get("video_url"):
                    st.video(data["video_url"])

    if st.button("← 返回图片生成"):
        st.session_state.stage = 4
        st.rerun()


def _render_video_generation(new_selected, s5):
    """两段视频的提交、轮询、拼接与结果展示（未生成脚本时）。"""
    if not s5.get("script1"):
        st.info("请先生成口播文案")
    elif not new_selected:
        st.info("请先选择参考图")
    else:
        img_bytes = new_selected[0].get("bytes")
        img_name  = new_selected[0].get("label", "ref").replace(" ", "_") + ".jpg"

        _render_video_idle(img_bytes, img_name, s5)

        _render_video_running(s5)

        _render_video_done(s5)


def _render_video_idle(img_bytes, img_name, s5):
    """视频任务尚未提交：展示提交按钮与两段提示词预览。"""
    if s5["video_status"] == "idle":
        if st.button("🎬 生成两段视频", type="primary", use_container_width=True):
            if not img_bytes:
                st.error("图片数据丢失")
            else:
                with st.spinner("提交任务..."):
                    try:
                        s5["task_id1"] = video_gen.create_video(s5["script1"], img_bytes, img_name)
                        s5["task_id2"] = video_gen.create_video(s5["script2"], img_bytes, img_name)
                        s5["video_status"] = "running"
                        st.rerun()
                    except Exception as e:
                        st.error(f"提交失败：{e}")


def _render_video_running(s5):
    """视频任务进行中：轮询状态、展示进度、失败重试入口。"""
    if s5["video_status"] == "running":
        st.info(f"任务1：`{s5['task_id1']}`  任务2：`{s5['task_id2']}`")
        prog_map = {"pending":10,"image_downloading":20,"video_generating":50,
                    "video_generation_completed":70,"video_upsampling":85,
                    "video_upsampling_completed":95,"completed":100,
                    # 智谱（CogVideoX）用 task_status + 大写状态
                    "PROCESSING":50,"SUCCESS":100}
        bar1, bar2 = st.empty(), st.empty()
        with st.spinner("视频生成中..."):
            done1 = done2 = False
            for _ in range(video_gen.POLL_TIMEOUT):
                time.sleep(video_gen.POLL_INTERVAL)
                try:
                    if not done1:
                        d1 = video_gen.query_task(s5["task_id1"])
                        st1 = d1.get("status") or d1.get("task_status", "")
                        bar1.progress(prog_map.get(st1,5), text=f"视频1：{st1}")
                        if st1 in video_gen.SUCCESS_STATUSES:
                            url1 = video_gen.extract_video_url(d1)
                            if url1:
                                s5["path1"] = video_gen.download_video(url1)
                            else:
                                st.warning(f"视频1 已完成但未返回地址：{str(d1)[:200]}")
                            done1 = True
                        elif st1 in video_gen.FINAL_STATUSES:
                            st.warning(f"视频1 生成失败，状态：{st1}")
                            done1 = True
                    if not done2:
                        d2 = video_gen.query_task(s5["task_id2"])
                        st2 = d2.get("status") or d2.get("task_status", "")
                        bar2.progress(prog_map.get(st2,5), text=f"视频2：{st2}")
                        if st2 in video_gen.SUCCESS_STATUSES:
                            url2 = video_gen.extract_video_url(d2)
                            if url2:
                                s5["path2"] = video_gen.download_video(url2)
                            else:
                                st.warning(f"视频2 已完成但未返回地址：{str(d2)[:200]}")
                            done2 = True
                        elif st2 in video_gen.FINAL_STATUSES:
                            st.warning(f"视频2 生成失败，状态：{st2}")
                            done2 = True
                except Exception as e:
                    st.warning(f"查询异常：{e}")
                if done1 and done2:
                    if s5["path1"] and s5["path2"]:
                        from pathlib import Path as _Path
                        merged   = str(_Path(video_gen.SAVE_DIR) / "merged_video.mp4")
                        listfile = str(_Path(video_gen.SAVE_DIR) / "concat_list.txt")
                        try:
                            p1, p2 = s5["path1"], s5["path2"]
                            lines = ["file '" + p1 + "'", "file '" + p2 + "'"]
                            # ffmpeg concat 清单要求每条 file 指令独占一行，粘成一行会解析失败
                            with open(listfile, "w") as lf:
                                lf.write("\n".join(lines) + "\n")

                            subprocess.run([
                                "ffmpeg", "-y", "-f", "concat", "-safe", "0",
                                "-i", listfile,
                                "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2",
                                "-c:v", "libx264", "-preset", "fast",
                                "-c:a", "aac", "-ar", "44100", merged
                            ], check=True, capture_output=True)
                            s5["merged_path"] = merged
                        except Exception as e:
                            st.warning(f"拼接失败：{e}")
                    s5["video_status"] = "done"
                    st.rerun()
                    break
            else:
                st.warning("轮询超时")


def _render_video_done(s5):
    """视频已完成：展示成片、下载与重新生成入口。"""
    if s5["video_status"] == "done":
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**视频1**")
            if s5.get("path1"):
                try:
                    st.video(s5["path1"])
                except Exception:
                    st.caption(s5["path1"])
        with c2:
            st.markdown("**视频2**")
            if s5.get("path2"):
                try:
                    st.video(s5["path2"])
                except Exception:
                    st.caption(s5["path2"])
        if s5.get("merged_path"):
            st.markdown("**合并视频（20秒）**")
            try:
                st.video(s5["merged_path"])
            except Exception:
                st.caption(s5["merged_path"])
        if st.button("🔄 重新生成"):
            for k in ("task_id1","task_id2","path1","path2","merged_path"):
                s5[k] = ""
            s5["video_status"] = "idle"
            st.rerun()
