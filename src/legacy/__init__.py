"""
legacy — 历史归档模块（2027-01-02 B-1 建立）

这里放的是 docs/AGENTS.md §9.1 决策「移入 legacy/ 归档，不删除」的模块：
  - mapper.py     平台字段映射器：全仓库零业务引用，仅 tests/unit/test_platform_maps.py
                  导入其 _map_ship_time 做纯函数校验；sku_rows[] 分支为残缺实现
  - xj.py         生图试验台（独立 Streamlit 脚本，与主应用无引用关系）
  - grok.py       视频试验台（同上）
  - yunwugpt2.py  最小 yunwu 调用试验脚本（同上）

约定：
1. 本目录**不参与**质量门禁：ruff 在 ruff.toml 的 extend-exclude 中排除，
   覆盖率分母 A 也不包含这些文件（见 docs/test-plan.md §1.2）。
2. 不在这里新增代码；若要复活其中某个模块，先回到 docs/AGENTS.md §8 提决策请求。
3. 保留 __init__.py 是为了让 tests 仍能以 `legacy.mapper` 形式导入被保留的纯函数，
   从而不删除既有测试（AGENTS §0-4：测试即完成定义）。
"""
