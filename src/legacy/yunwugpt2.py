"""
legacy/yunwugpt2.py — yunwu.ai 最小生图/改图调用脚本（已弃用，仅作历史参考）

已弃用：2027-01-02 B-1 归档（决策见 docs/AGENTS.md §9.1）。主链路生图已改走火山方舟
Ark（src/image_gen.py），本脚本与主应用无任何引用关系，也不会被任何模块 import。

注意：
1. 本文件是 Streamlit 顶层脚本（import 即执行），不要在任何模块里 import 它；
2. 原首行注释写的是"云雾视频生成界面"，与实际内容（/images/edits、/images/generations
   两个生图接口）不符，此处按实际接口更正，不改动脚本逻辑；
3. 本文件不参与 ruff / 覆盖率门禁（见 docs/test-plan.md §1.2），不在此新增代码。
"""
import streamlit as st
import os
import requests
import base64

API_KEY = os.getenv("YUNWU_API_KEY", "")

st.title("Image 生成 & 编辑")

model = st.selectbox("模型", ["grok-3-image", "gpt-image-2", "gpt-image-2-all"], label_visibility="visible")
image_files = st.file_uploader("上传参考图（可选，最多16张，有图则编辑，无图则生成）", type=["jpg", "jpeg", "png", "webp"], accept_multiple_files=True, label_visibility="visible")
prompt = st.text_area("提示词", label_visibility="visible")

if image_files and len(image_files) > 16:
    st.warning("最多上传16张图片")

if st.button("生成"):
    if not prompt:
        st.warning("请填写提示词")
    elif image_files and len(image_files) > 16:
        st.warning("最多上传16张图片")
    else:
        with st.spinner("处理中..."):
            if image_files:
                files = [("image[]", (f.name, f.getvalue(), f.type)) for f in image_files]
                resp = requests.post(
                    "https://yunwu.ai/v1/images/edits",
                    headers={"Authorization": f"Bearer {API_KEY}"},
                    data={"model": model, "prompt": prompt},
                    files=files,
                )
            else:
                resp = requests.post(
                    "https://yunwu.ai/v1/images/generations",
                    headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
                    json={"model": model, "prompt": prompt, "size": "1024x1024"},
                )
            data = resp.json()
            if "data" in data:
                url = data["data"][0].get("url")
                b64 = data["data"][0].get("b64_json")
                if url:
                    st.image(url)
                elif b64:
                    st.image(base64.b64decode(b64))
            else:
                st.error(str(data))
