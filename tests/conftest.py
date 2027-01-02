"""测试运行环境准备：把 src/ 加入 sys.path，使模块可被直接导入；
并注册 L7 性能层的 `--perf-record` 开关。

为什么 `--perf-record` 在这里注册、而不是只在 `tests/perf/conftest.py`
------------------------------------------------------------------
`pytest_addoption` 只在「命令行解析之前已被加载的 conftest」中才生效。pytest
的初始锚点是 pytest.ini 的 `testpaths = tests`（以及其下 `test*` 命名的子目录），
`tests/perf/` 不在其中——子目录 conftest 的 addoption 会晚于参数解析，
使 `pytest -m perf --perf-record` 直接报 `unrecognized arguments: --perf-record`。
本文件是 `tests/` 这一初始锚点的 conftest，是唯一能"提前注册"的位置（仓库根目录
不放 conftest，pytest.ini 不允许改）。

因此：**注册在这里，语义/存档/比对/阈值全部在 `tests/perf/conftest.py`**，
本函数只做选项声明，不含任何逻辑。
"""
import sys
from pathlib import Path

# 2027-01-02 目录重构：业务模块已移入 src/，导入根随之从仓库根改为 src/。
# pytest.ini 的 `pythonpath = src` 已覆盖同目录用例；此处保留显式插入，
# 是为了让「直接 python -c / pytest 其它路径」的场景也无需额外设置环境变量。
SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


def pytest_addoption(parser):
    """注册性能基线记录开关（不带该开关时，tests/perf 的用例与既有基线比对）。"""
    parser.addoption(
        "--perf-record",
        action="store_true",
        default=False,
        help="重写 tests/perf/baseline.json（只记录，不与旧基线比对）",
    )
