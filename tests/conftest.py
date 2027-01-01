"""测试运行环境准备：把仓库根目录加入 sys.path，使模块可被直接导入。"""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
