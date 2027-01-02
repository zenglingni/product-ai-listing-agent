#!/usr/bin/env bash
# scripts/stop.sh — 停止应用（优雅终止 + 强制兜底 + 残留清理）
#
# 用法：
#   ./scripts/stop.sh [选项]
#   ./scripts/appctl.sh stop [选项]        # 等价（推荐用统一入口）
#
# 选项：
#       --stop-timeout N  发送 SIGTERM 后等待优雅退出的秒数，默认 30
#       --no-clean        只停进程，不清理运行期产物与 python 缓存
#       --run-dir DIR     运行期目录（默认 <仓库根>/.run）
#   -h, --help            显示帮助
#
# 退出码：0 已停止 / 2 参数错误 / 3 未在运行（幂等场景）/ 5 进程无法停止
#
# 说明（为什么这样实现）：
# * 先 SIGTERM 让 Streamlit 自己收尾（关端口、刷日志），轮询到超时仍存活才 SIGKILL；
#   直接把 SIGKILL 当默认手段会导致端口释放延迟与日志截断。
# * 杀之前必须过 `pid_is_ours`：PID 会被系统复用，凭 PID 文件就 kill 可能误杀无关进程。
# * 重复 stop 不是错误而是幂等场景，统一返回 3 并说清"本来就未运行"。

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

STOP_TIMEOUT="$DEFAULT_STOP_TIMEOUT"
DO_CLEAN=1

usage() {
    cat <<'EOF'
scripts/stop.sh — 停止应用（SIGTERM → 超时升级 SIGKILL → 清理残留）

用法：./scripts/stop.sh [选项]    （等价：./scripts/appctl.sh stop [选项]）

选项：
      --stop-timeout N  发送 SIGTERM 后等待优雅退出的秒数，默认 30
      --no-clean        只停进程，不清理运行期产物与 python 缓存
      --run-dir DIR     运行期目录（默认 <仓库根>/.run）
  -h, --help            显示本帮助

退出码：0 已停止 / 2 参数错误 / 3 未在运行（幂等场景）/ 5 进程无法停止
EOF
}

parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            -h|--help)          usage; exit "$EX_OK" ;;
            --stop-timeout)     STOP_TIMEOUT="${2:-}"; shift 2 ;;
            --stop-timeout=*)   STOP_TIMEOUT="${1#*=}"; shift ;;
            --no-clean)         DO_CLEAN=0; shift ;;
            --run-dir)          RUN_DIR="${2:-}"; shift 2 ;;
            --run-dir=*)        RUN_DIR="${1#*=}"; shift ;;
            *)
                print_fail "未知参数：$1"
                printf '用 -h 查看用法\n' >&2
                exit "$EX_USAGE"
                ;;
        esac
    done

    PID_FILE="${RUN_DIR}/app.pid"
    META_FILE="${RUN_DIR}/app.meta"
    LOCK_DIR="${RUN_DIR}/app.lock"
    LOG_FILE="${RUN_DIR}/app.log"
    STREAMLIT_LOG="${RUN_DIR}/streamlit.log"

    if ! validate_timeout "$STOP_TIMEOUT"; then
        print_fail "停止超时非法：'${STOP_TIMEOUT}'（要求 >=1 的整数秒）"
        exit "$EX_USAGE"
    fi
}

# 等到进程消失或超时；返回 0=已退出，1=仍存活
wait_gone() {
    local pid="$1"
    local max_ticks=$(( ${2:-1} * 2 )) tick=0
    while [ "$tick" -lt "$max_ticks" ]; do
        pid_alive "$pid" || return 0
        sleep 0.5
        tick=$((tick + 1))
    done
    if pid_alive "$pid"; then
        return 1
    fi
    return 0
}

main() {
    parse_args "$@"
    log_info "===== 停止 ${APP_NAME} ====="

    local pid=""
    if ! pid="$(read_pid)"; then
        log_warn "未找到 PID 文件（${PID_FILE}），判定为未在运行"
        print_fail "未在运行（重复停止属幂等操作，无需处理）"
        [ "$DO_CLEAN" -eq 1 ] && cleanup_artifacts
        exit "$EX_STATE"
    fi

    if ! pid_alive "$pid"; then
        log_warn "PID 文件中的进程 ${pid} 已不存在（残留 PID 文件）"
        print_fail "未在运行（残留状态已清理）"
        [ "$DO_CLEAN" -eq 1 ] && cleanup_artifacts
        exit "$EX_STATE"
    fi

    # 安全闸门：PID 可能被系统复用给了别的进程，命令行不匹配就拒绝 kill
    if ! pid_is_ours "$pid"; then
        log_error "pid ${pid} 存在，但命令行不含 streamlit/src/app.py，拒绝发送信号（疑似 PID 复用）"
        print_fail "拒绝停止 pid ${pid}：不是本应用的进程"
        exit "$EX_UNKNOWN"
    fi

    local start_ticks
    start_ticks="$(date +%s)"
    log_info "向 pid ${pid} 发送 SIGTERM，最多等待 ${STOP_TIMEOUT}s 优雅退出"
    kill -TERM "$pid" 2>/dev/null || true

    local killed_by="SIGTERM"
    if ! wait_gone "$pid" "$STOP_TIMEOUT"; then
        log_warn "${STOP_TIMEOUT}s 内未退出，升级为 SIGKILL"
        kill -KILL "$pid" 2>/dev/null || true
        killed_by="SIGKILL"
        if ! wait_gone "$pid" 5; then
            log_error "SIGKILL 后进程 ${pid} 仍然存活，停止失败"
            tail_log "$STREAMLIT_LOG" 20
            print_fail "停止失败：进程 ${pid} 无法终止"
            exit "$EX_TIMEOUT"
        fi
    fi
    local elapsed=$(( $(date +%s) - start_ticks ))
    log_info "主进程已退出（方式 ${killed_by}，耗时约 ${elapsed}s）"

    # 残留进程：命令行含本入口但不在 PID 文件里的实例（例如手工 streamlit run 起的）
    local orphans
    orphans="$(find_orphan_pids || true)"
    if [ -n "$orphans" ]; then
        log_warn "发现残留进程：$(printf '%s' "$orphans" | tr '\n' ' ')"
        for p in $orphans; do
            if pid_is_ours "$p"; then
                log_info "向残留进程 ${p} 发送 SIGTERM"
                kill -TERM "$p" 2>/dev/null || true
            fi
        done
        sleep 1
        for p in $orphans; do
            if pid_is_ours "$p"; then
                log_warn "残留进程 ${p} 未退出，发送 SIGKILL"
                kill -KILL "$p" 2>/dev/null || true
            fi
        done
    else
        log_debug "无残留进程"
    fi

    if [ "$DO_CLEAN" -eq 1 ]; then
        cleanup_artifacts
    else
        rm -f "$PID_FILE"
        release_lock
        log_info "已跳过缓存清理（--no-clean）"
    fi

    log_info "停止完成（方式 ${killed_by}，耗时 ${elapsed}s）"
    print_ok "已停止（${killed_by}，耗时 ${elapsed}s）"
    exit "$EX_OK"
}

main "$@"
