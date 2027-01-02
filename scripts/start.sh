#!/usr/bin/env bash
# scripts/start.sh — 启动应用（带依赖检查、单实例、健康确认与日志落盘）
#
# 用法：
#   ./scripts/start.sh [选项]
#   ./scripts/appctl.sh start [选项]        # 等价（推荐用统一入口）
#
# 选项：
#   -p, --port N           监听端口，默认 8501
#   -a, --address ADDR     监听地址，默认 127.0.0.1
#   -e, --env-file FILE    环境变量文件，默认 <仓库根>/.env（不存在则告警但继续）
#   -l, --log-level LEVEL  debug|info|warning|error，默认 info
#       --python PATH      指定解释器（默认 <仓库根>/.venv/bin/python）
#       --run-dir DIR      运行期目录（默认 <仓库根>/.run，测试用临时目录隔离）
#       --ready-timeout N  就绪等待上限秒数，默认 60
#       --                 其后所有参数原样透传给 streamlit
#   -h, --help             显示帮助
#
# 退出码：0 成功 / 2 参数错误 / 3 已在运行 / 4 依赖缺失 / 5 启动超时 / 6 端口占用
#
# 说明（为什么这样实现）：
# * 用 nohup + `&` 让进程脱离当前终端，PID 直接取 `$!`——这是 POSIX 可移植的做法，
#   不依赖 macOS 上不存在的 setsid。
# * "启动成功"的判据是 /_stcore/health 返回 ok（项目 E2E 层也用它），
#   而不是 sleep 固定秒数：慢机器不会误报成功，快机器不会白等。
# * 进程工作目录强制为仓库根：listing.py 用相对 CWD 的 ./output 定位存档目录。

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

PORT="$DEFAULT_PORT"
ADDR="$DEFAULT_ADDR"
ENV_FILE="${PROJECT_ROOT}/.env"
LOG_LEVEL="$DEFAULT_LEVEL"
READY_TIMEOUT="$DEFAULT_READY_TIMEOUT"
PY_OVERRIDE=""
PASSTHROUGH=()

usage() {
    cat <<'EOF'
scripts/start.sh — 启动应用（依赖检查 + 单实例 + 健康确认 + 日志落盘）

用法：./scripts/start.sh [选项]    （等价：./scripts/appctl.sh start [选项]）

选项：
  -p, --port N           监听端口，默认 8501
  -a, --address ADDR     监听地址，默认 127.0.0.1
  -e, --env-file FILE    环境变量文件，默认 <仓库根>/.env（不存在则告警但继续）
  -l, --log-level LEVEL  debug|info|warning|error，默认 info
      --python PATH      指定解释器（默认 <仓库根>/.venv/bin/python）
      --run-dir DIR      运行期目录（默认 <仓库根>/.run，测试用临时目录隔离）
      --ready-timeout N  就绪等待上限秒数，默认 60
      --                 其后所有参数原样透传给 streamlit
  -h, --help             显示本帮助

退出码：0 成功 / 2 参数错误 / 3 已在运行 / 4 依赖缺失 / 5 启动超时 / 6 端口占用
EOF
}

# ── 参数解析：手工循环（getopts 不支持长选项，也避免 GNU getopt 依赖）──
parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            -h|--help)          usage; exit "$EX_OK" ;;
            -p|--port)          PORT="${2:-}"; shift 2 ;;
            --port=*)           PORT="${1#*=}"; shift ;;
            -a|--address)       ADDR="${2:-}"; shift 2 ;;
            --address=*)        ADDR="${1#*=}"; shift ;;
            -e|--env-file)      ENV_FILE="${2:-}"; shift 2 ;;
            --env-file=*)       ENV_FILE="${1#*=}"; shift ;;
            -l|--log-level)     LOG_LEVEL="${2:-}"; shift 2 ;;
            --log-level=*)      LOG_LEVEL="${1#*=}"; shift ;;
            --python)           PY_OVERRIDE="${2:-}"; shift 2 ;;
            --python=*)         PY_OVERRIDE="${1#*=}"; shift ;;
            --run-dir)          RUN_DIR="${2:-}"; shift 2 ;;
            --run-dir=*)        RUN_DIR="${1#*=}"; shift ;;
            --ready-timeout)    READY_TIMEOUT="${2:-}"; shift 2 ;;
            --ready-timeout=*)  READY_TIMEOUT="${1#*=}"; shift ;;
            --)                 shift; PASSTHROUGH=("$@"); break ;;
            *)
                print_fail "未知参数：$1"
                printf '用 -h 查看用法\n' >&2
                exit "$EX_USAGE"
                ;;
        esac
    done

    # 运行期目录改了，派生路径必须同步重算，否则会读写两个不同目录
    PID_FILE="${RUN_DIR}/app.pid"
    META_FILE="${RUN_DIR}/app.meta"
    LOCK_DIR="${RUN_DIR}/app.lock"
    LOG_FILE="${RUN_DIR}/app.log"
    STREAMLIT_LOG="${RUN_DIR}/streamlit.log"

    # 输入校验：端口/级别/超时都是外部输入，必须先过白名单再落到命令行
    if ! validate_port "$PORT"; then
        print_fail "端口非法：'${PORT}'（要求 1-65535 的整数）"
        exit "$EX_USAGE"
    fi
    if ! validate_level "$LOG_LEVEL"; then
        print_fail "日志级别非法：'${LOG_LEVEL}'（可选 debug|info|warning|error）"
        exit "$EX_USAGE"
    fi
    if ! validate_timeout "$READY_TIMEOUT"; then
        print_fail "就绪超时非法：'${READY_TIMEOUT}'（要求 >=1 的整数秒）"
        exit "$EX_USAGE"
    fi
    if [ -e "$ENV_FILE" ] && [ ! -r "$ENV_FILE" ]; then
        print_fail "环境文件不可读：${ENV_FILE}"
        exit "$EX_USAGE"
    fi
}

# 启动失败时统一收尾：不留下"pid 文件指向已死进程"这种脏状态
fail_and_cleanup() {
    local code="$1" msg="$2" pid="${3:-}"
    print_fail "$msg"
    if [ -n "$pid" ] && pid_alive "$pid"; then
        kill -TERM "$pid" 2>/dev/null || true
        sleep 1
        pid_alive "$pid" && kill -KILL "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
    release_lock
    exit "$code"
}

main() {
    parse_args "$@"
    set_log_level "$LOG_LEVEL"

    log_info "===== 启动 ${APP_NAME}（端口 ${PORT}，级别 ${LOG_LEVEL}）====="

    # 1) 依赖检查：缺什么提示什么，不做"先跑起来再说"的妥协
    if ! check_dependencies; then
        fail_and_cleanup "$EX_DEP" "依赖检查未通过，已中止启动"
    fi

    # 2) 已在运行？以 PID 文件为准，并二次确认那个 PID 真的还是本应用
    local running_pid=""
    if running_pid="$(read_pid)"; then
        if pid_is_ours "$running_pid"; then
            print_fail "已在运行（pid ${running_pid}），如需重启请用 ./scripts/appctl.sh restart"
            exit "$EX_STATE"
        fi
        log_warn "PID 文件里的进程 ${running_pid} 已不存在或不是本应用，按残留处理"
        rm -f "$PID_FILE"
    fi

    # 3) 端口占用检查（先于加锁，报错信息更贴近用户真正关心的问题）
    if port_in_use "$ADDR" "$PORT"; then
        fail_and_cleanup "$EX_PORT" "端口 ${PORT} 已被占用（${ADDR}），请换端口或先停止占用进程"
    fi

    # 4) 抢单实例锁：防止两个 start 并发把同一端口起两遍
    local lock_rc=0
    acquire_lock || lock_rc=$?
    if [ "$lock_rc" -ne 0 ]; then
        if [ "$lock_rc" -eq "$EX_STATE" ]; then
            print_fail "另一个启动流程正在进行或实例已在运行，已中止"
            exit "$EX_STATE"
        fi
        fail_and_cleanup "$EX_UNKNOWN" "获取运行锁失败"
    fi

    if [ ! -f "$ENV_FILE" ]; then
        log_warn "环境文件不存在：${ENV_FILE}（应用仍可启动，AI 功能会在界面上提示缺少配置）"
    fi

    ensure_run_dir || fail_and_cleanup "$EX_UNKNOWN" "无法创建运行期目录 ${RUN_DIR}"

    # 5) 后台启动。cd 到仓库根是刻意的：存档目录 ./output 依赖 CWD。
    local py
    py="$(resolve_python)"
    log_info "启动命令：${py} -m streamlit run src/app.py --server.port ${PORT}"
    cd "$PROJECT_ROOT"
    nohup "$py" -m streamlit run "$APP_ENTRY" \
        --server.port "$PORT" \
        --server.address "$ADDR" \
        --server.headless true \
        --server.fileWatcherType none \
        --browser.gatherUsageStats false \
        --logger.level "$LOG_LEVEL" \
        ${PASSTHROUGH[@]+"${PASSTHROUGH[@]}"} \
        >> "$STREAMLIT_LOG" 2>&1 &
    local app_pid=$!
    write_pid "$app_pid"
    log_info "进程已拉起（pid ${app_pid}），等待健康检查通过…"

    # 6) 健康确认：失败时打印应用日志尾部，便于直接定位
    if ! wait_for_health "$app_pid" "$ADDR" "$PORT" "$READY_TIMEOUT"; then
        tail_log "$STREAMLIT_LOG" 20
        fail_and_cleanup "$EX_TIMEOUT" "启动失败：${READY_TIMEOUT}s 内未就绪，已回滚" "$app_pid"
    fi

    write_meta "$PORT" "$ADDR" "$ENV_FILE" "$LOG_LEVEL"
    release_lock

    log_info "启动成功（pid ${app_pid}，端口 ${PORT}）"
    print_ok "启动成功"
    print_status_block "$app_pid" "$PORT"
    exit "$EX_OK"
}

main "$@"
