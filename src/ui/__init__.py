"""
ui — Streamlit 表现层包（2027-01-02 B-5 建立）

拆分依据见 docs/design.md §1.2：app.py 只保留入口与导航，各阶段渲染搬到本包，
禁止 stage 之间互相 import，跨阶段共享一律经 ui.common。
"""
