#!/usr/bin/env bash
# scripts/appctl.sh — 项目生命周期统一入口
#
# 用法：
#   ./scripts/appctl.sh <命令> [选项]
#
# 命令：
#   start     启动应用（选项同 start.sh：-p/--port、-e/--env-file、-l/--log-level …）
#   stop      停止应用（选项同 stop.sh：--stop-timeout、--no-clean）
#   restart   先停后启（stop 返回"未在运行"不视为失败，仍会继续启动）
#   status    查看运行状态；运行中返回 0，未运行返回 3
#   help      显示本帮助
#
# 示例：
#   ./scripts/appctl.sh start -p 8600 -l debug
#   ./scripts/appctl.sh status
#   ./scripts/appctl.sh restart --stop-timeout 10
#   ./scripts/appctl.sh stop
#
# 退出码：与 start/stop 保持一致（0 成功 / 2 参数错误 / 3 状态冲突 /
#         4 依赖缺失 / 5 超时 / 6 端口占用）；status 未运行时返回 3。
#
# 设计说明：本文件只做"命令分发 + 状态展示"，业务逻辑全部在 start.sh / stop.sh，
# 避免同一段逻辑写两遍导致行为漂移。

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

SCRIPT_DIR="$COMMON_SH_DIR"

usage() {
    cat <<'EOF'
scripts/appctl.sh — 项目生命周期统一入口

用法：./scripts/appctl.sh <命令> [选项]

命令：
  start     启动应用（选项同 start.sh：-p/--port、-e/--env-file、-l/--log-level …）
  stop      停止应用（选项同 stop.sh：--stop-timeout、--no-clean）
  restart   先停后启（stop 返回"未在运行"不视为失败，仍会继续启动）
  status    查看运行状态；运行中返回 0，未运行返回 3
  help      显示本帮助

示例：
  ./scripts/appctl.sh start -p 8600 -l debug
  ./scripts/appctl.sh status
  ./scripts/appctl.sh restart --stop-timeout 10
  ./scripts/appctl.sh stop

退出码：与 start/stop 保持一致（0 成功 / 2 参数错误 / 3 状态冲突 /
        4 依赖缺失 / 5 超时 / 6 端口占用）；status 未运行时返回 3。
EOF
}

# status：只读，不发任何信号，不修改任何文件
cmd_status() {
    # status 只认识 --run-dir（其它参数对它没有意义，故显式拒绝）
    while [ $# -gt 0 ]; do
        case "$1" in
            -h|--help) usage; exit "$EX_OK" ;;
            --run-dir)   RUN_DIR="${2:-}"; shift 2 ;;
            --run-dir=*) RUN_DIR="${1#*=}"; shift ;;
            *)
                print_fail "status 不支持参数：$1"
                exit "$EX_USAGE"
                ;;
        esac
    done
    PID_FILE="${RUN_DIR}/app.pid"
    META_FILE="${RUN_DIR}/app.meta"
    LOG_FILE="${RUN_DIR}/app.log"
    STREAMLIT_LOG="${RUN_DIR}/streamlit.log"

    local pid=""
    if ! pid="$(read_pid)"; then
        printf '状态      : 未在运行（无 PID 文件 %s）\n' "$PID_FILE"
        exit "$EX_STATE"
    fi
    if ! pid_alive "$pid"; then
        printf '状态      : 未在运行（PID 文件残留，进程 %s 已不存在）\n' "$pid"
        exit "$EX_STATE"
    fi
    if ! pid_is_ours "$pid"; then
        printf '状态      : 未知（pid %s 存活但不是本应用，疑似 PID 复用）\n' "$pid"
        exit "$EX_STATE"
    fi

    local port addr uptime
    port="$(read_meta port)"
    addr="$(read_meta address)"
    [ -n "$port" ] || port="$DEFAULT_PORT"
    [ -n "$addr" ] || addr="$DEFAULT_ADDR"
    uptime="$(ps -p "$pid" -o etime= 2>/dev/null | tr -d ' ' || true)"

    printf '  应用      : %s\n' "$APP_NAME"
    printf '  状态      : 运行中（pid %s）\n' "$pid"
    printf '  地址      : http://%s:%s\n' "$addr" "$port"
    printf '  已运行    : %s\n' "${uptime:-未知}"
    printf '  健康检查  : %s\n' "$(health_ok "$addr" "$port" && printf 'ok' || printf '未通过')"
    printf '  工具日志  : %s\n' "$LOG_FILE"
    printf '  应用日志  : %s\n' "$STREAMLIT_LOG"
    exit "$EX_OK"
}

# restart：停止结果里"未在运行(3)"是合法前置状态，不应中断流程
cmd_restart() {
    local stop_args=() start_args=()
    while [ $# -gt 0 ]; do
        case "$1" in
            -h|--help)        usage; exit "$EX_OK" ;;
            --stop-timeout)   stop_args+=("$1" "${2:-}"); shift 2 ;;
            --stop-timeout=*|--no-clean)
                              stop_args+=("$1"); shift ;;
            --run-dir)        stop_args+=("$1" "${2:-}"); start_args+=("$1" "${2:-}"); shift 2 ;;
            --run-dir=*)      stop_args+=("$1"); start_args+=("$1"); shift ;;
            *)
                              start_args+=("$1"); shift ;;
        esac
    done

    log_info "===== restart：先停止 ======"
    local rc=0
    bash "${SCRIPT_DIR}/stop.sh" ${stop_args[@]+"${stop_args[@]}"} || rc=$?
    if [ "$rc" -ne 0 ] && [ "$rc" -ne "$EX_STATE" ]; then
        print_fail "restart 中止：停止阶段返回 ${rc}"
        exit "$rc"
    fi

    log_info "===== restart：再启动 ====="
    exec bash "${SCRIPT_DIR}/start.sh" ${start_args[@]+"${start_args[@]}"}
}

main() {
    local cmd="${1:-help}"
    if [ $# -gt 0 ]; then shift; fi

    case "$cmd" in
        start)   exec bash "${SCRIPT_DIR}/start.sh" "$@" ;;
        stop)    exec bash "${SCRIPT_DIR}/stop.sh" "$@" ;;
        restart) cmd_restart "$@" ;;
        status)  cmd_status "$@" ;;
        help|-h|--help) usage; exit "$EX_OK" ;;
        *)
            print_fail "未知命令：${cmd}"
            printf '可用命令：start | stop | restart | status | help\n' >&2
            exit "$EX_USAGE"
            ;;
    esac
}

main "$@"
