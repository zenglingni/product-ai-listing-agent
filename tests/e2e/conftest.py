"""L5 端到端（E2E）层公共设施：起停真实 Streamlit 进程 + Playwright 页面。

运行方式（两套 Python 环境，见 docs/test-plan.md §7-D3）
------------------------------------------------------------------
* 被驱动的应用必须用 `.venv/bin/python`（只有它装了 streamlit / requests / dotenv / Pillow）；
* 驱动者（pytest + playwright + chromium）必须用系统 `python3`（`.venv` 内没有 playwright）。
因此本层只能这样跑：

    python3 -m pytest tests/e2e -m e2e -q -s

`pytest.ini` 的 `addopts = -m "not e2e and not perf"` 保证默认回归不会碰本目录；
D3 决策为「E2E 不进 CI」，所以缺 playwright 时整层 skip（唯一允许的跳过点）。

隔离原则
--------
`listing.PRODUCTS_DIR` / `LISTINGS_DIR` 都是**相对 CWD** 的路径，故以 `cwd=tmp_path`
启动 streamlit，存档只会落进临时目录，仓库 `output/`、`images/` 零写入。
"""
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, IO

import pytest

# 环境缺依赖时整层跳过（D3：E2E 不进 CI，只允许这一处 skip）
playwright_sync = pytest.importorskip(
    "playwright.sync_api",
    reason="L5 E2E 需要 playwright + chromium（.venv 未安装）："
    "请用系统 python3 执行 `python3 -m pytest tests/e2e -m e2e -q -s`",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_PY = REPO_ROOT / "src" / "app.py"  # 2027-01-02 目录重构：入口脚本移入 src/
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"

# config.FEATURES 里声明为「必需」的全部键：清空它们即可让「检测到 N 项未配置」横幅出现。
# 直接置空（而不是 pop）是关键：.env 的 load_dotenv 默认 override=False，
# 已存在于 os.environ 的键不会被 .env 覆盖，置空才能稳定模拟「未配置」。
CONFIG_KEYS = (
    "YUNWU_API_KEY",
    "ARK_API_KEY",
    "ZHIPU_API_KEY",
    "PT_IMAGE_RELAY_URL",
)

HEALTH_TIMEOUT = 60.0     # 冷启动到 /_stcore/health 返回 ok 的上限（秒）
SHUTDOWN_TIMEOUT = 10.0   # terminate 后等待退出的上限（秒）
PORT_FREE_TIMEOUT = 10.0  # 进程退出后等待端口释放的上限（秒）


@dataclass
class StreamlitServer:
    """一个已就绪的 streamlit 实例（进程 + 端口 + 工作目录 + 日志文件）。"""

    url: str
    port: int
    cwd: Path
    proc: subprocess.Popen
    log_fh: IO[str]
    log_path: Path

    @property
    def products_dir(self) -> Path:
        """被测应用的商品存档目录（相对 CWD），即 tmp_path/output/products；断言零仓库污染时用它取实际落盘位置。"""
        return self.cwd / "output" / "products"

    def logs(self) -> str:
        """读取子进程日志（失败时用于把 stdout/stderr 附进错误信息）。"""
        try:
            self.log_fh.flush()
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "<日志不可读>"


# ── 进程/端口工具 ────────────────────────────────────────────────

def _free_port() -> int:
    """绑定 0 让内核分配一个空闲端口（禁止硬编码 8501/8599）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_in_use(port: int) -> bool:
    """探测本机端口是否还能连上，用于断言进程退出后端口确已释放、无残留实例。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _wait_port_released(port: int, timeout: float = PORT_FREE_TIMEOUT) -> bool:
    """轮询等待端口真正释放（最多 10s），避免上一个用例的 streamlit 残留影响下个用例的动态端口分配。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_in_use(port):
            return True
        time.sleep(0.1)
    return not _port_in_use(port)


def _kill_process_group(proc: subprocess.Popen) -> None:
    """兜底：连同 start_new_session 建立的进程组一起清掉，避免残留。

    `terminate → wait → kill` 已覆盖主子进程；这里只处理 streamlit 可能派生的
    子进程（例如文件监视/子线程拉起的进程）留下来的情况。
    """
    if os.name != "posix":
        return
    try:
        os.killpg(os.getpgid(proc.pid), 9)
    except (ProcessLookupError, PermissionError, OSError):
        # 进程组已不存在（已被 terminate/kill 收走）＝ 目标已达成，正常返回
        return


def _stop(server: StreamlitServer) -> None:
    """teardown 的唯一出口：无论进程处于什么状态都必须被杀掉，并断言端口已释放。"""
    proc = server.proc
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=SHUTDOWN_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=SHUTDOWN_TIMEOUT)
    finally:
        _kill_process_group(proc)
        if proc.poll() is None:                      # pragma: no cover - 极端兜底
            proc.kill()
            proc.wait(timeout=SHUTDOWN_TIMEOUT)
        server.log_fh.close()

    assert _wait_port_released(server.port), (
        f"streamlit 已退出但端口 {server.port} 仍被占用，进程有残留。\n"
        f"--- 子进程日志（{server.log_path}）---\n{server.logs()}"
    )


def _child_env(clear_config: bool) -> dict[str, str]:
    """复制当前 env 作为子进程环境；`clear_config=True` 时把 AI 服务键置空，稳定模拟「未配置」而不动 .env。"""
    env = dict(os.environ)
    if clear_config:
        for key in CONFIG_KEYS:
            env[key] = ""   # 置空而非删除：见 CONFIG_KEYS 处注释
    return env


def _wait_health(server: StreamlitServer, timeout: float = HEALTH_TIMEOUT) -> None:
    """轮询 `/_stcore/health` 直到返回 ok；超时/提前退出时把子进程日志附进错误。"""
    health_url = f"{server.url}/_stcore/health"
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        if server.proc.poll() is not None:
            raise RuntimeError(
                f"streamlit 启动即退出（returncode={server.proc.returncode}）\n"
                f"--- 子进程日志（{server.log_path}）---\n{server.logs()}"
            )
        try:
            with urllib.request.urlopen(health_url, timeout=2) as resp:
                if resp.status == 200 and resp.read().decode("utf-8", "replace").strip() == "ok":
                    return
        except (urllib.error.URLError, OSError) as err:
            # 服务还没起来时的连接失败是预期的，记录最后一次原因供超时报错使用
            last_error = err
        time.sleep(0.25)

    raise RuntimeError(
        f"{timeout}s 内未等到 {health_url} 返回 ok（最后一次错误：{last_error!r}）\n"
        f"--- 子进程日志（{server.log_path}）---\n{server.logs()}"
    )


# ── fixtures ─────────────────────────────────────────────────────

@pytest.fixture
def streamlit_server(tmp_path: Path) -> Callable[..., StreamlitServer]:
    """按需启动一个真实 streamlit 进程（cwd=tmp_path，端口动态）。

    返回值是可调用对象：`streamlit_server()` 用真实 env 启动，
    `streamlit_server(clear_config=True)` 则把全部 AI 服务键置空后再启动。
    所有启动过的实例都会在用例结束时被 terminate → wait(10) → kill，
    并断言端口已释放（启动失败路径同样清理，不留残留）。
    """
    assert VENV_PYTHON.exists(), (
        f"缺少 {VENV_PYTHON}：被测应用必须用 .venv 的 python 启动（streamlit 只装在那里）"
    )
    started: list[StreamlitServer] = []

    def _start(clear_config: bool = False) -> StreamlitServer:
        """用 .venv 的 python 在 tmp_path 下真起一个 streamlit（动态端口 + 无文件监视），等健康检查通过后返回。"""
        port = _free_port()
        log_path = tmp_path / f"streamlit_{port}.log"
        log_fh = log_path.open("w", encoding="utf-8", errors="replace")
        cmd = [
            str(VENV_PYTHON), "-m", "streamlit", "run", str(APP_PY),
            "--server.headless", "true",
            "--server.port", str(port),
            "--server.address", "127.0.0.1",
            "--server.fileWatcherType", "none",
            "--browser.gatherUsageStats", "false",
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(tmp_path),
            env=_child_env(clear_config),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        server = StreamlitServer(
            url=f"http://127.0.0.1:{port}",
            port=port,
            cwd=tmp_path,
            proc=proc,
            log_fh=log_fh,
            log_path=log_path,
        )
        started.append(server)   # 先登记，保证启动失败时也会被 teardown 清理
        try:
            _wait_health(server)
        except BaseException:
            started.remove(server)
            _stop(server)
            raise
        return server

    try:
        yield _start
    finally:
        for server in reversed(started):
            _stop(server)


@pytest.fixture(scope="session")
def _playwright():
    """进程内只起一份 playwright 驱动（session 级），零付费调用、只驱动本地刚启动的 streamlit。"""
    with playwright_sync.sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def _browser(_playwright):
    """session 级共享一个 headless chromium，用完显式 close，避免残留浏览器进程拖慢收尾。"""
    browser = _playwright.chromium.launch(headless=True, args=["--no-sandbox"])
    try:
        yield browser
    finally:
        browser.close()


@pytest.fixture
def page(_browser):
    """每个用例一个干净上下文（互不污染 session_state / localStorage）。"""
    context = _browser.new_context(viewport={"width": 1600, "height": 1200}, locale="zh-CN")
    page = context.new_page()
    page.set_default_timeout(30_000)
    try:
        yield page
    finally:
        context.close()
