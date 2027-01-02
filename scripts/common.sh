#!/usr/bin/env bash
# scripts/common.sh — 项目生命周期脚本的公共库（被 start.sh / stop.sh / appctl.sh source）
#
# 设计约束（对应 AGENTS 硬规则：零新增依赖、Linux/macOS 双平台、不碰受保护目录）
# 1. **兼容 bash 3.2**（macOS 自带 /bin/bash 就是 3.2.57）：不使用关联数组、nameref、
#    mapfile、`${var,,}`、`[[ -v ]]` 等 bash 4+ 特性。
# 2. **零第三方依赖**：只用 POSIX 工具 + 项目自带解释器（urllib/socket 都是标准库）。
# 3. **规避平台差异**（实测本机：flock/setsid/ss 均不存在）：
#    - 单实例锁 → `mkdir` 的原子性（POSIX 保证），不用 flock；
#    - 端口/健康探测 → python 标准库，不用 lsof/ss/nc；
#    - 时间戳 → `date +"%Y-%m-%d %H:%M:%S"`（BSD/GNU 通用），不用 `date -d`；
#    - 进程信息 → `ps -p PID -o command=` / `ps -axo pid=,command=`（BSD/GNU 通用）。
# 4. 本库**不设置** `set -euo pipefail`：严格模式由各入口脚本在 source 前自行开启，
#    这样测试脚本可以单独 source 本库做纯函数级验证。
#
# 目录约定：运行期产物统一落在 <仓库根>/.run/（pid / 锁 / 工具日志 / Streamlit 日志），
# 该目录已加入 .gitignore；删除它等同于"忘记历史状态"，不影响业务数据。

# ────────────────────────────────────────────────────────────────
# 一、路径与常量
# ────────────────────────────────────────────────────────────────

# common.sh 所在目录与仓库根（用 cd + pwd 解析，不用 readlink -f，macOS 不支持）
COMMON_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${COMMON_SH_DIR}/.." && pwd)"

APP_NAME="product-ai-listing-studio"
APP_ENTRY="${PROJECT_ROOT}/src/app.py"

# 运行期目录：默认 .run/，可用 --run-dir 或 APPCTL_RUN_DIR 覆盖（测试用临时目录隔离）
RUN_DIR="${APPCTL_RUN_DIR:-${PROJECT_ROOT}/.run}"
PID_FILE="${RUN_DIR}/app.pid"
META_FILE="${RUN_DIR}/app.meta"
LOCK_DIR="${RUN_DIR}/app.lock"
LOG_FILE="${RUN_DIR}/app.log"              # 本工具自身的操作日志（带时间戳+级别）
STREAMLIT_LOG="${RUN_DIR}/streamlit.log"   # 应用的 stdout/stderr 原样输出

# 默认参数
DEFAULT_PORT=8501
DEFAULT_ADDR="127.0.0.1"
DEFAULT_LEVEL="info"
DEFAULT_READY_TIMEOUT=60                   # 启动就绪等待上限（秒）
DEFAULT_STOP_TIMEOUT=30                    # SIGTERM 后等待优雅退出的上限（秒）

# 退出码约定（可测性的前提，测试脚本按此断言）
EX_OK=0        # 成功
EX_UNKNOWN=1   # 未知错误
EX_USAGE=2     # 参数错误 / 用法错误
EX_STATE=3     # 状态冲突（已在运行 / 未在运行），幂等场景统一用它
EX_DEP=4       # 依赖缺失（解释器 / 依赖包 / 入口文件）
EX_TIMEOUT=5   # 启动超时 / 进程无法停止
EX_PORT=6      # 端口被占用

# 日志级别数值（越大越严重），用于阈值过滤
LOG_LEVEL_NUM=1
LOG_LEVEL_NAMES="debug info warning error"

# ────────────────────────────────────────────────────────────────
# 二、输出与日志
# ────────────────────────────────────────────────────────────────

# 终端着色：仅当 stdout 是 tty 且 TERM 不是 dumb 时启用，避免污染重定向/CI 日志
if [ -t 1 ] && [ "${TERM:-dumb}" != "dumb" ]; then
    C_RESET=$'\033[0m'; C_INFO=$'\033[36m'; C_OK=$'\033[32m'
    C_WARN=$'\033[33m'; C_ERR=$'\033[31m'
else
    C_RESET=""; C_INFO=""; C_OK=""; C_WARN=""; C_ERR=""
fi

# 时间戳：BSD date 与 GNU date 的公共子集
ts_now() {
    date +"%Y-%m-%d %H:%M:%S"
}

# 级别名 → 数值；未知级别按 info 处理（校验在 validate_level 里单独做）
level_num() {
    case "${1:-info}" in
        debug)   printf '0' ;;
        info)    printf '1' ;;
        warning) printf '2' ;;
        error)   printf '3' ;;
        *)       printf '1' ;;
    esac
}

# 设置日志阈值：低于该级别的日志只丢弃，不写文件也不上屏
set_log_level() {
    LOG_LEVEL_NUM="$(level_num "$1")"
    DEFAULT_LEVEL="${1:-info}"
}

# 核心日志函数：同时写「控制台」与「工具日志文件」，两条都带时间戳与级别。
# 用法：log_write <level> <message...>
log_write() {
    local level="$1"; shift
    local msg="$*"
    local line color
    # 级别过滤：低于当前阈值直接返回（返回值必须为 0，否则 set -e 会中断调用方）
    if [ "$(level_num "$level")" -lt "${LOG_LEVEL_NUM}" ]; then
        return 0
    fi
    line="$(ts_now) [$(printf '%s' "$level" | tr '[:lower:]' '[:upper:]')] ${msg}"
    case "$level" in
        debug)   color="$C_INFO" ;;
        info)    color="$C_INFO" ;;
        warning) color="$C_WARN" ;;
        error)   color="$C_ERR" ;;
        *)       color="" ;;
    esac
    if [ -n "$color" ]; then
        printf '%s%s%s\n' "$color" "$line" "$C_RESET"
    else
        printf '%s\n' "$line"
    fi
    # 日志文件写失败不能拖垮主流程（例如目录只读），只提示一次到 stderr
    if ! ensure_run_dir 2>/dev/null; then
        printf '%s\n' "${line}  [警告] 无法创建运行期目录 ${RUN_DIR}，本条仅输出到控制台" >&2
        return 0
    fi
    printf '%s\n' "$line" >> "$LOG_FILE" 2>/dev/null || true
}

log_debug() { log_write debug "$@"; }
log_info()  { log_write info "$@"; }
log_warn()  { log_write warning "$@"; }
log_error() { log_write error "$@"; }

# 结果状态行（成功/失败提示），满足"启动成功/失败时输出清晰的状态提示"
print_ok()   { printf '%s✔ %s%s\n' "$C_OK" "$*" "$C_RESET"; }
print_fail() { printf '%s✘ %s%s\n' "$C_ERR" "$*" "$C_RESET" >&2; }

# ────────────────────────────────────────────────────────────────
# 三、环境校验
# ────────────────────────────────────────────────────────────────

ensure_run_dir() {
    [ -d "$RUN_DIR" ] && return 0
    mkdir -p "$RUN_DIR"
}

# 解析解释器：显式 --python 优先，其次项目 .venv，最后回落到 PATH 上的 python3。
# 注意：回落的 python3 很可能没装 streamlit，依赖检查会给出提示而不是崩溃。
resolve_python() {
    if [ -n "${PY_OVERRIDE:-}" ]; then
        printf '%s' "$PY_OVERRIDE"
    elif [ -x "${PROJECT_ROOT}/.venv/bin/python" ]; then
        printf '%s' "${PROJECT_ROOT}/.venv/bin/python"
    else
        printf '%s' "python3"
    fi
}

# 纯探测用解释器（端口/健康检查只需标准库）：venv 不在时用系统 python3 也能工作
probe_python() {
    local py
    py="$(resolve_python)"
    if [ -x "$py" ] || command -v "$py" >/dev/null 2>&1; then
        printf '%s' "$py"
    else
        printf '%s' "python3"
    fi
}

# 参数校验：端口必须是 1..65535 的十进制整数
validate_port() {
    case "${1:-}" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

# 参数校验：日志级别白名单（对应 streamlit 的 --logger.level）
validate_level() {
    case "${1:-}" in
        debug|info|warning|error) return 0 ;;
        *) return 1 ;;
    esac
}

# 参数校验：超时必须是 >=1 的十进制整数
validate_timeout() {
    case "${1:-}" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 1 ]
}

# 依赖检查：解释器、入口文件、第三方包。缺什么就说什么，并给出可直接复制的修复命令。
check_dependencies() {
    local py missing=""
    py="$(resolve_python)"

    if [ ! -x "$py" ] && ! command -v "$py" >/dev/null 2>&1; then
        log_error "找不到 Python 解释器：${py}"
        log_error "修复：python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt"
        return "$EX_DEP"
    fi

    if [ ! -f "$APP_ENTRY" ]; then
        log_error "找不到应用入口文件：${APP_ENTRY}"
        log_error "修复：确认仓库完整（入口应为 src/app.py），或检查是否在错误的分支上"
        return "$EX_DEP"
    fi

    # 用真实 import 判断依赖，比 pip show 可靠（能识别装了但损坏的情况）
    if ! "$py" -c "import streamlit" >/dev/null 2>&1; then
        missing="${missing} streamlit"
    fi
    if ! "$py" -c "import requests" >/dev/null 2>&1; then
        missing="${missing} requests"
    fi
    if ! "$py" -c "import dotenv" >/dev/null 2>&1; then
        missing="${missing} python-dotenv"
    fi
    if ! "$py" -c "import PIL" >/dev/null 2>&1; then
        missing="${missing} Pillow"
    fi

    if [ -n "$missing" ]; then
        log_error "依赖缺失：${missing# }"
        log_error "修复：${py} -m pip install -r ${PROJECT_ROOT}/requirements.txt"
        return "$EX_DEP"
    fi

    log_debug "依赖检查通过（解释器：${py}）"
    return 0
}

# ────────────────────────────────────────────────────────────────
# 四、端口与健康探测（全部走 python 标准库，规避 lsof/ss/nc 的平台差异）
# ────────────────────────────────────────────────────────────────

# 端口是否已被监听：0=占用，1=空闲
port_in_use() {
    local host="$1" port="$2" py
    py="$(probe_python)"
    "$py" - "$host" "$port" <<'PYCODE' >/dev/null 2>&1
import socket
import sys

host, port = sys.argv[1], int(sys.argv[2])
sock = socket.socket()
sock.settimeout(0.5)
try:
    sys.exit(0 if sock.connect_ex((host, port)) == 0 else 1)
finally:
    sock.close()
PYCODE
}

# Streamlit 健康端点：0=健康（HTTP 200 且 body 为 ok），1=未就绪/不可用
health_ok() {
    local host="$1" port="$2" py
    py="$(probe_python)"
    "$py" - "$host" "$port" <<'PYCODE' >/dev/null 2>&1
import sys
import urllib.request

host, port = sys.argv[1], int(sys.argv[2])
url = f"http://{host}:{port}/_stcore/health"
try:
    with urllib.request.urlopen(url, timeout=2) as resp:
        sys.exit(0 if resp.status == 200 and resp.read().decode("utf-8", "replace").strip() == "ok" else 1)
except Exception:
    sys.exit(1)
PYCODE
}

# 轮询等待健康检查通过；期间若进程已退出则立刻返回 1（不空等到超时）
# 计时用 0.5s 的 tick 计数（乘 2），避免 bash 3.2 没有浮点运算的问题
wait_for_health() {
    local pid="$1" host="$2" port="$3" timeout="$4"
    local max_ticks=$((timeout * 2)) tick=0
    while [ "$tick" -lt "$max_ticks" ]; do
        if ! pid_alive "$pid"; then
            log_error "进程 ${pid} 在就绪前已退出"
            return 1
        fi
        if health_ok "$host" "$port"; then
            log_debug "健康检查通过（用时约 $((tick / 2))s）"
            return 0
        fi
        sleep 0.5
        tick=$((tick + 1))
    done
    log_error "${timeout}s 内未等到 http://${host}:${port}/_stcore/health 返回 ok"
    return 1
}

# ────────────────────────────────────────────────────────────────
# 五、PID 与单实例锁
# ────────────────────────────────────────────────────────────────

# PID 是否存活：先做纯数字校验，避免 kill -0 "" 之类误判
pid_alive() {
    case "${1:-}" in
        ''|*[!0-9]*) return 1 ;;
    esac
    kill -0 "$1" 2>/dev/null
}

# PID 是否**属于本应用**：防止 PID 复用导致误杀无关进程（停止脚本的安全闸门）
# 判定依据：ps 输出的命令行里同时出现 streamlit 与 src/app.py
pid_is_ours() {
    local pid="$1" cmd
    pid_alive "$pid" || return 1
    cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    case "$cmd" in
        *streamlit*app.py*) return 0 ;;
        *) return 1 ;;
    esac
}

read_pid() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
    case "$pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    printf '%s' "$pid"
}

write_pid() {
    printf '%s\n' "$1" > "$PID_FILE"
}

# 运行态元数据：端口、地址、环境文件、日志级别（供 status 展示、stop 清理后追溯）
write_meta() {
    ensure_run_dir || return 1
    {
        printf 'port=%s\n' "$1"
        printf 'address=%s\n' "$2"
        printf 'env_file=%s\n' "$3"
        printf 'log_level=%s\n' "$4"
        printf 'started_at=%s\n' "$(ts_now)"
    } > "$META_FILE"
}

read_meta() {
    # 用法：read_meta <key>；缺失时返回空串（不报错）
    [ -f "$META_FILE" ] || return 0
    sed -n "s/^$1=//p" "$META_FILE" 2>/dev/null | head -1
}

# 抢单实例锁：mkdir 原子性 + 陈旧锁回收。
# 返回 0=拿到锁；3=锁被存活进程持有（说明已在运行）；1=其它错误
acquire_lock() {
    ensure_run_dir || { log_error "无法创建运行期目录 ${RUN_DIR}"; return 1; }

    if mkdir "$LOCK_DIR" 2>/dev/null; then
        printf '%s\n' "$$" > "${LOCK_DIR}/owner.pid"
        log_debug "已获得运行锁：${LOCK_DIR}"
        return 0
    fi

    local owner=""
    [ -f "${LOCK_DIR}/owner.pid" ] && owner="$(tr -d '[:space:]' < "${LOCK_DIR}/owner.pid" 2>/dev/null || true)"

    if [ -n "$owner" ] && pid_alive "$owner" && [ "$owner" != "$$" ]; then
        log_warn "运行锁被存活进程 ${owner} 持有，判定为已在运行"
        return "$EX_STATE"
    fi

    # 陈旧锁（上次异常退出留下的）：回收后重试一次，保证 kill -9 之后仍能启动
    log_warn "检测到陈旧锁（持有者 pid=${owner:-未知} 已不存在），自动回收"
    rm -rf "$LOCK_DIR"
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        printf '%s\n' "$$" > "${LOCK_DIR}/owner.pid"
        log_debug "回收陈旧锁后成功加锁"
        return 0
    fi
    log_error "回收陈旧锁后仍无法加锁：${LOCK_DIR}"
    return 1
}

release_lock() {
    [ -d "$LOCK_DIR" ] || return 0
    rm -rf "$LOCK_DIR"
    log_debug "已释放运行锁"
}

# ────────────────────────────────────────────────────────────────
# 六、清理
# ────────────────────────────────────────────────────────────────

# 找出命令行里含本应用入口、但不在 PID 文件里的残留进程（例如手工 streamlit run 启动的）
find_orphan_pids() {
    ps -axo pid=,command= 2>/dev/null \
        | awk -v entry="$APP_ENTRY" 'index($0, entry) > 0 && index($0, "streamlit") > 0 { print $1 }' \
        | while read -r p; do
              case "${p:-}" in
                  ''|*[!0-9]*) continue ;;
              esac
              [ "$p" = "$$" ] && continue
              printf '%s\n' "$p"
          done
}

# 清理运行期产物与 python 缓存。
# 硬红线（AGENTS §0.5）：绝不触碰 .env / output/ / images/ / platform_maps/*.json，
# 因此这里的删除路径全部是**显式白名单**，没有任何通配到业务数据的写法。
# 明确**保留**：app.log / streamlit.log（崩溃后要能复盘），故清理≠清空日志目录。
cleanup_artifacts() {
    local removed=0

    if [ -f "$PID_FILE" ]; then rm -f "$PID_FILE"; removed=$((removed + 1)); fi
    if [ -f "$META_FILE" ]; then rm -f "$META_FILE"; removed=$((removed + 1)); fi
    if [ -d "$LOCK_DIR" ]; then rm -rf "$LOCK_DIR"; removed=$((removed + 1)); fi
    # 本工具可能产生的临时文件（写 meta/pid 时的中间态）
    if [ -d "$RUN_DIR" ]; then
        find "$RUN_DIR" -maxdepth 1 -name 'tmp.*' -type f -exec rm -f {} + 2>/dev/null || true
    fi

    # python 字节码缓存：只在 src/ 与 tests/ 下递归，且只删名为 __pycache__ 的目录
    if [ -d "${PROJECT_ROOT}/src" ]; then
        find "${PROJECT_ROOT}/src" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
    fi
    if [ -d "${PROJECT_ROOT}/tests" ]; then
        find "${PROJECT_ROOT}/tests" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
    fi
    # pytest 缓存目录（可再生成，丢失无副作用）
    if [ -d "${PROJECT_ROOT}/.pytest_cache" ]; then
        rm -rf "${PROJECT_ROOT}/.pytest_cache"; removed=$((removed + 1))
    fi

    log_info "清理完成（运行期产物与可再生成的缓存）"
    return 0
}

# 打印日志文件尾部（启动失败时给用户可行动的信息）
tail_log() {
    local file="$1" lines="${2:-20}"
    [ -f "$file" ] || return 0
    printf '%s--- %s（末 %s 行）---%s\n' "$C_WARN" "$file" "$lines" "$C_RESET" >&2
    tail -n "$lines" "$file" >&2 || true
}

# 打印状态块：供 start 成功、status 子命令复用，保证两处输出口径一致
print_status_block() {
    local pid="$1" port="$2" health="未探测"
    if health_ok "$DEFAULT_ADDR" "$port"; then health="ok"; else health="未通过"; fi
    printf '  应用      : %s\n' "$APP_NAME"
    printf '  状态      : 运行中（pid %s）\n' "$pid"
    printf '  地址      : http://%s:%s\n' "$DEFAULT_ADDR" "$port"
    printf '  健康检查  : %s\n' "$health"
    printf '  工具日志  : %s\n' "$LOG_FILE"
    printf '  应用日志  : %s\n' "$STREAMLIT_LOG"
}
