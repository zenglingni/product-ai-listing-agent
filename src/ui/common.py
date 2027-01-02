"""
ui.common — 各阶段共享的路径常量与会话状态读取器（B-5，2027-01-02）

设计约束（docs/design.md §1.2）：
1. 这是唯一允许被 ui.stageN 共同依赖的模块，禁止 stage 之间互相 import；
2. SRC_ROOT / MAPS_ROOT 取代各阶段里的 `Path(__file__).parent`：模块搬到 ui/ 之后
   `__file__` 会指向 ui/，直接沿用会让 platform_maps 目录找错位置（本次拆分唯一的
   语义陷阱，用常量一次性收敛）；
   2027-01-02 目录重构后 `parents[1]` 的语义是 src/（源码根），不再是仓库根，
   platform_maps 已随之移入 src/，故 MAPS_ROOT 仍然成立；运行期产物目录
   （output/、images/）仍在仓库根，且它们由 listing.py 以相对 CWD 的方式定位，
   不经由本模块，故此处不引入仓库根常量；
3. `st.session_state["product"]` 仍是唯一状态载体，本模块只提供只读访问器，
   不新增状态键，保证既有 AppTest 预置 session_state 的用例继续有效。
"""
import logging
from pathlib import Path

import streamlit as st

logger = logging.getLogger(__name__)

# ui/common.py 的上一级即 src/（源码根，与 app.py 同级语义）
SRC_ROOT = Path(__file__).resolve().parents[1]
MAPS_ROOT = SRC_ROOT / "platform_maps"


def _s1(field):
    """把阶段一控件 `s1_<field>` 的当前值回写到 product["stage1"][field]。

    控件 key 与字段名同名同前缀（`s1_`）是阶段一约定，故只需传字段名，
    不用再显式传 key；这样每个字段的同步都是零样板的一行调用。
    """
    st.session_state.product["stage1"][field] = st.session_state[f"s1_{field}"]


def _s2(field):
    """把阶段二控件 `s2_<field>` 的当前值回写到 product["stage2"][field]。

    与 _s1 同构，前缀换成 `s2_`；阶段二字段（标题、卖点、描述等）逐个调用。
    """
    st.session_state.product["stage2"][field] = st.session_state[f"s2_{field}"]


def _s2_list(field, widget_key):
    """把逗号分隔的文本控件值拆成列表，回写到 product["stage2"][field]。

    用户输入习惯不统一，故同时兼容中文逗号 `，` 与英文逗号 `,`；
    拆分后逐项 strip 并丢弃空项，避免产生 `["", ...]` 这类脏元素。
    与 _s1/_s2 不同，这里的控件 key 不与字段名绑定（由调用方传 widget_key），
    因为同一字段可能同时存在多个列表类控件。
    Args:
        field: 目标字段名，写入 product["stage2"][field]。
        widget_key: 源控件在 session_state 中的 key。
    """
    raw = st.session_state.get(widget_key, "")
    st.session_state.product["stage2"][field] = [
        x.strip() for x in raw.replace("，", ",").split(",") if x.strip()
    ]


def _selling_point(idx):
    """把第 idx 条卖点控件 `s2_sp_<idx>` 的值写回 stage2.selling_points[idx]。

    卖点按条编辑，控件 key 用下标而非字段名，故单独处理；写入前先把
    列表长度补齐到 idx（补空串），保证越界下标也能安全落位，
    不依赖调用方先扩好列表。
    """
    pts = st.session_state.product["stage2"]["selling_points"]
    while len(pts) <= idx:
        pts.append("")
    pts[idx] = st.session_state.get(f"s2_sp_{idx}", "")
