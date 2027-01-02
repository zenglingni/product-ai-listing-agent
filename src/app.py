# Streamlit 主应用入口：串起商品信息、AI 文案、平台适配、图片与视频生成流程。
"""
多平台跨境电商系统 — 应用入口（2027-01-02 B-8）

本文件只做三件事：加载 .env、配置日志、调用 ui.pipeline.main()。
所有界面与编排逻辑都在 ui/ 包内（拆分依据见 docs/design.md §1.2）：
    ui/common.py    共享路径常量与会话状态读取器
    ui/stage1..5.py 各阶段渲染
    ui/pipeline.py  页面配置、导航、存档区、一键全流程
保留 app.py 作为 Streamlit 入口是刻意设计：组件层用例用
`AppTest.from_file(...)` 驱动，文件路径属于对外契约（2027-01-02 目录重构后
该路径变为 `src/app.py`，5 处测试常量已同步）。
启动方式：`streamlit run src/app.py` —— streamlit 会把入口脚本所在目录
（src/）插到 sys.path 首位，故 ui/*、ziduan 等平铺模块照常可导入。
"""
import logging

from dotenv import load_dotenv

load_dotenv()

# 统一日志入口：各模块内部一律用 logging，不再用 print 当日志；
# basicConfig 在已有 handler 时是空操作，Streamlit 每次 rerun 都安全。
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

from ui.pipeline import main  # noqa: E402  必须在 load_dotenv 之后导入，才能读到 .env


# 仅以脚本方式（`streamlit run src/app.py` / `python src/app.py`）启动时进入；
# 被测试 `AppTest.from_file` 导入时不会走到这里，界面由 AppTest 自行驱动渲染。
if __name__ == "__main__":
    main()
