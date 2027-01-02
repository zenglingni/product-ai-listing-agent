"""
ui.common — 各阶段共享的路径常量与会话状态读取器（B-5，2027-01-02）

设计约束（docs/design.md §1.2）：
1. 这是唯一允许被 ui.stageN 共同依赖的模块，禁止 stage 之间互相 import；
2. REPO_ROOT / MAPS_ROOT 取代各阶段里的 `Path(__file__).parent`：模块搬到 ui/ 之后
   `__file__` 会指向 ui/，直接沿用会让 platform_maps 目录找错位置（本次拆分唯一的
   语义陷阱，用常量一次性收敛）；
3. `st.session_state["product"]` 仍是唯一状态载体，本模块只提供只读访问器，
   不新增状态键，保证既有 AppTest 预置 session_state 的用例继续有效。
"""
import logging
from pathlib import Path

import streamlit as st

logger = logging.getLogger(__name__)

# ui/common.py 的上一级即仓库根目录（与 app.py 同级语义）
REPO_ROOT = Path(__file__).resolve().parents[1]
MAPS_ROOT = REPO_ROOT / "platform_maps"


def _s1(field):
    st.session_state.product["stage1"][field] = st.session_state[f"s1_{field}"]


def _s2(field):
    st.session_state.product["stage2"][field] = st.session_state[f"s2_{field}"]


def _s2_list(field, widget_key):
    raw = st.session_state.get(widget_key, "")
    st.session_state.product["stage2"][field] = [
        x.strip() for x in raw.replace("，", ",").split(",") if x.strip()
    ]


def _selling_point(idx):
    pts = st.session_state.product["stage2"]["selling_points"]
    while len(pts) <= idx:
        pts.append("")
    pts[idx] = st.session_state.get(f"s2_sp_{idx}", "")
