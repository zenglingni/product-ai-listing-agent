#!/usr/bin/env bash
# tests/shell/test_lifecycle.sh — 生命周期脚本的测试套件（纯 bash，无 bats 等第三方依赖）
#
# 职责：验证 scripts/ 下 start/stop/appctl 的行为契约
#   1. 参数解析：合法值透传、非法值（非数字端口/越界端口/未知参数/非法级别）必须拒绝；
#   2. 完整链路：真实拉起 Streamlit → 健康检查 → 状态查询 → 优雅停止；
#   3. 异常场景：重复启动、重复停止、依赖缺失、端口占用、陈旧 PID、陈旧锁、PID 复用；
#   4. 可观测性：工具日志必须含「时间戳 + 级别」。
#
# 隔离原则（与 e2e 层一致）：所有用例都传 --run-dir <mktemp> 并在随机空闲端口上跑，
# 仓库内的 .run/、output/、images/ 零写入；用例结束无论成败都清理临时目录与进程。
#
# 运行：bash tests/shell/test_lifecycle.sh
# 退出码：0 全部通过；1 存在失败用例（便于接入任何 CI/本地门禁）

set -euo pipefail

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${TESTS_DIR}/../.." && pwd)"
SCRIPTS_DIR="${PROJECT_ROOT}/scripts"
APPCTL="${SCRIPTS_DIR}/appctl.sh"
START_SH="${SCRIPTS_DIR}/start.sh"
STOP_SH="${SCRIPTS_DIR}/stop.sh"

# 测试用解释器：优先项目 venv（有 streamlit），否则系统 python3（只做端口分配）
if [ -x "${PROJECT_ROOT}/.venv/bin/python" ]; then
    PY="${PROJECT_ROOT}/.venv/bin/python"
else
    PY="python3"
fi

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/appctl-test.XXXXXX")"
RUN_DIR="${TMP_ROOT}/run"
mkdir -p "$RUN_DIR"

# 随机空闲端口：绑定 0 让内核分配，杜绝与开发实例抢 8501
PORT="$("$PY" -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"

PASS=0
FAIL=0
FAILED_DETAIL=""

# ── 断言与报告 ───────────────────────────────────────────────────

pass_case() {
    PASS=$((PASS + 1))
    printf '  [PASS] %s\n' "$1"
}

fail_case() {
    FAIL=$((FAIL + 1))
    FAILED_DETAIL="${FAILED_DETAIL}
  - $1：$2"
    printf '  [FAIL] %s -> %s\n' "$1" "$2"
}

expect_rc() { # <用例名> <期望退出码> <实际退出码>
    if [ "$2" -eq "$3" ]; then
        pass_case "$1"
    else
        fail_case "$1" "期望退出码 $2，实际 $3（输出：$(printf '%s' "$OUT" | head -3 | tr '\n' ' ')）"
    fi
}

expect_contains() { # <用例名> <期望包含的子串> <实际文本>
    case "$3" in
        *"$2"*) pass_case "$1" ;;
        *)      fail_case "$1" "输出中未找到 '${2}'；实际：$(printf '%s' "$3" | head -3 | tr '\n' ' ')" ;;
    esac
}

expect_file_exists() { # <用例名> <路径>
    if [ -f "$2" ]; then pass_case "$1"; else fail_case "$1" "文件不存在：$2"; fi
}

expect_file_absent() { # <用例名> <路径>
    if [ ! -e "$2" ]; then pass_case "$1"; else fail_case "$1" "文件仍存在：$2"; fi
}

expect_alive() { # <用例名> <pid>
    if kill -0 "$2" 2>/dev/null; then pass_case "$1"; else fail_case "$1" "进程 $2 应存活但已退出"; fi
}

expect_dead() { # <用例名> <pid>
    if kill -0 "$2" 2>/dev/null; then fail_case "$1" "进程 $2 应已退出但仍存活"; else pass_case "$1"; fi
}

# 执行命令并捕获输出/退出码：set -e 下必须临时关闭，否则被测脚本返回非 0 会直接中断套件
run_cmd() {
    set +e
    OUT="$("$@" 2>&1)"
    RC=$?
    set -e
}

# ── 清理：无论成败都不留进程与临时文件 ──────────────────────────
cleanup() {
    local rc=$?
    set +e
    bash "$STOP_SH" --run-dir "$RUN_DIR" --no-clean --stop-timeout 5 >/dev/null 2>&1
    [ -n "${SLEEP_PID:-}" ] && kill -KILL "$SLEEP_PID" 2>/dev/null
    rm -rf "$TMP_ROOT"
    printf '\n临时目录与进程已清理（退出码 %s）\n' "$rc"
}
trap cleanup EXIT

printf '=== 生命周期脚本测试（项目根：%s，端口：%s）===\n' "$PROJECT_ROOT" "$PORT"

# ── 一、参数解析与用法 ──────────────────────────────────────────
printf '\n[1] 参数解析与用法\n'

run_cmd bash "$APPCTL" help
expect_rc "T01 appctl help 退出码为 0" 0 "$RC"
expect_contains "T02 help 输出包含可用命令 start" "start" "$OUT"

run_cmd bash "$APPCTL" bogus
expect_rc "T03 未知命令返回 2" 2 "$RC"
expect_contains "T04 未知命令给出明确提示" "未知命令" "$OUT"

run_cmd bash "$START_SH" --port abc --run-dir "$RUN_DIR"
expect_rc "T05 非数字端口被拒绝（2）" 2 "$RC"
expect_contains "T06 端口错误提示指明非法值" "端口非法" "$OUT"

run_cmd bash "$START_SH" --port 70000 --run-dir "$RUN_DIR"
expect_rc "T07 越界端口被拒绝（2）" 2 "$RC"

run_cmd bash "$START_SH" --log-level verbose --run-dir "$RUN_DIR"
expect_rc "T08 非法日志级别被拒绝（2）" 2 "$RC"

run_cmd bash "$START_SH" --ready-timeout 0 --run-dir "$RUN_DIR"
expect_rc "T09 非正超时被拒绝（2）" 2 "$RC"

run_cmd bash "$START_SH" --unknown-flag
expect_rc "T10 未知参数被拒绝（2）" 2 "$RC"
expect_contains "T11 未知参数提示包含参数名" "--unknown-flag" "$OUT"

# 依赖缺失：指向不存在的解释器，必须在真正拉起进程前就失败
run_cmd bash "$START_SH" --python "${TMP_ROOT}/no-such-python" --run-dir "$RUN_DIR" --port "$PORT"
expect_rc "T12 解释器缺失返回 4" 4 "$RC"
expect_contains "T13 依赖缺失给出可执行修复提示" "venv" "$OUT"

# ── 二、未运行状态下的幂等行为 ──────────────────────────────────
printf '\n[2] 未运行状态\n'

run_cmd bash "$APPCTL" status --run-dir "$RUN_DIR"
expect_rc "T14 未运行时 status 返回 3" 3 "$RC"
expect_contains "T15 未运行时 status 明确告知" "未在运行" "$OUT"

run_cmd bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 5
expect_rc "T16 未运行时 stop 返回 3（幂等）" 3 "$RC"

# ── 三、启动链路 ────────────────────────────────────────────────
printf '\n[3] 启动链路\n'

run_cmd bash "$START_SH" --run-dir "$RUN_DIR" --port "$PORT" --ready-timeout 60
expect_rc "T17 start 成功返回 0" 0 "$RC"
expect_contains "T18 启动成功有清晰状态提示" "启动成功" "$OUT"
expect_file_exists "T19 生成 PID 文件" "${RUN_DIR}/app.pid"

APP_PID="$(tr -d '[:space:]' < "${RUN_DIR}/app.pid")"
expect_alive "T20 PID 文件指向真实存活进程" "$APP_PID"

# 日志规范：时间戳 + 级别（形如 2027-01-02 15:04:05 [INFO] ...）
if grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} \[(DEBUG|INFO|WARNING|ERROR)\]' "${RUN_DIR}/app.log"; then
    pass_case "T21 工具日志含时间戳与级别"
else
    fail_case "T21 工具日志含时间戳与级别" "app.log 中没有符合规范的日志行"
fi

# 健康端点真实可用（不是"进程起来了但服务没通"）
if "$PY" -c "
import sys, urllib.request
try:
    with urllib.request.urlopen('http://127.0.0.1:${PORT}/_stcore/health', timeout=3) as r:
        sys.exit(0 if r.read().decode().strip() == 'ok' else 1)
except Exception:
    sys.exit(1)
"; then
    pass_case "T22 健康端点返回 ok"
else
    fail_case "T22 健康端点返回 ok" "健康检查未通过"
fi

run_cmd bash "$APPCTL" status --run-dir "$RUN_DIR"
expect_rc "T23 运行中 status 返回 0" 0 "$RC"
expect_contains "T24 status 报告运行中" "运行中" "$OUT"
expect_contains "T25 status 展示端口" "http://127.0.0.1:${PORT}" "$OUT"

# 重复启动：必须被拦下，且不能产生第二个进程
run_cmd bash "$START_SH" --run-dir "$RUN_DIR" --port "$PORT"
expect_rc "T26 重复 start 返回 3" 3 "$RC"
expect_contains "T27 重复 start 说明已在运行" "已在运行" "$OUT"
if [ "$(tr -d '[:space:]' < "${RUN_DIR}/app.pid")" = "$APP_PID" ]; then
    pass_case "T28 重复 start 未改变 PID（仍为单实例）"
else
    fail_case "T28 重复 start 未改变 PID（仍为单实例）" "PID 文件被改写"
fi

# ── 四、停止链路 ────────────────────────────────────────────────
printf '\n[4] 停止链路\n'

run_cmd bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 15
expect_rc "T29 stop 成功返回 0" 0 "$RC"
expect_contains "T30 stop 报告优雅退出方式" "已停止" "$OUT"
expect_file_absent "T31 stop 清理 PID 文件" "${RUN_DIR}/app.pid"
expect_dead "T32 目标进程已退出" "$APP_PID"
expect_file_absent "T33 stop 清理运行锁" "${RUN_DIR}/app.lock"

run_cmd bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 5
expect_rc "T34 重复 stop 返回 3（幂等）" 3 "$RC"

# ── 五、异常场景 ────────────────────────────────────────────────
printf '\n[5] 异常场景\n'

# 端口占用：先占住端口，start 应快速失败并给出 6，而不是等健康检查超时
"$PY" -c "
import socket, time
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(('127.0.0.1', ${PORT}))
s.listen(1)
time.sleep(20)
" >/dev/null 2>&1 &
HOLDER_PID=$!
sleep 1
run_cmd bash "$START_SH" --run-dir "$RUN_DIR" --port "$PORT" --ready-timeout 10
expect_rc "T35 端口被占用返回 6" 6 "$RC"
expect_contains "T36 端口占用提示指明端口" "已被占用" "$OUT"
kill -KILL "$HOLDER_PID" 2>/dev/null || true
wait "$HOLDER_PID" 2>/dev/null || true

# 陈旧 PID 文件：指向不存在的进程，stop 应自愈（返回 3 并清理文件）
printf '999999\n' > "${RUN_DIR}/app.pid"
: > "${RUN_DIR}/app.log"
run_cmd bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 5
expect_rc "T37 陈旧 PID 文件时 stop 返回 3" 3 "$RC"
expect_file_absent "T38 陈旧 PID 文件被清理" "${RUN_DIR}/app.pid"

# 陈旧锁：上次 kill -9 留下的锁目录，start 必须能自愈
mkdir -p "${RUN_DIR}/app.lock"
printf '999999\n' > "${RUN_DIR}/app.lock/owner.pid"
run_cmd bash "$START_SH" --run-dir "$RUN_DIR" --port "$PORT" --ready-timeout 60
expect_rc "T39 陈旧锁可自愈并启动成功" 0 "$RC"
expect_contains "T40 自愈过程有明确告警" "自动回收" "$OUT"

# PID 复用保护：pid 文件指向一个存活但非本应用的进程，stop 必须拒绝执行
SLEEP_PID_SAVED="$(tr -d '[:space:]' < "${RUN_DIR}/app.pid")"
bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 5 >/dev/null 2>&1 || true
sleep 60 &
SLEEP_PID=$!
printf '%s\n' "$SLEEP_PID" > "${RUN_DIR}/app.pid"
run_cmd bash "$STOP_SH" --run-dir "$RUN_DIR" --stop-timeout 5
expect_rc "T41 PID 指向非本应用进程时拒绝停止（1）" 1 "$RC"
expect_contains "T42 拒绝原因写明 PID 复用风险" "不是本应用的进程" "$OUT"
expect_alive "T43 未误杀无关进程" "$SLEEP_PID"
kill -KILL "$SLEEP_PID" 2>/dev/null || true
wait "$SLEEP_PID" 2>/dev/null || true
SLEEP_PID=""
rm -f "${RUN_DIR}/app.pid"

# restart 链路：PID 必须变化（证明真的重启了，而不是什么都没做）
run_cmd bash "$APPCTL" start --run-dir "$RUN_DIR" --port "$PORT" --ready-timeout 60
expect_rc "T44 restart 前置启动成功" 0 "$RC"
BEFORE_PID="$(tr -d '[:space:]' < "${RUN_DIR}/app.pid")"

run_cmd bash "$APPCTL" restart --run-dir "$RUN_DIR" --port "$PORT" --ready-timeout 60 --stop-timeout 15
expect_rc "T45 restart 返回 0" 0 "$RC"
AFTER_PID="$(tr -d '[:space:]' < "${RUN_DIR}/app.pid")"
if [ -n "$AFTER_PID" ] && [ "$AFTER_PID" != "$BEFORE_PID" ]; then
    pass_case "T46 restart 后 PID 已变化"
else
    fail_case "T46 restart 后 PID 已变化" "重启前后 PID 相同：${BEFORE_PID}"
fi
expect_dead "T47 旧进程已退出" "$BEFORE_PID"

# ── 报告 ────────────────────────────────────────────────────────
TOTAL=$((PASS + FAIL))
printf '\n================ 测试报告 ================\n'
printf '总计 %s 条：通过 %s，失败 %s\n' "$TOTAL" "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then
    printf '失败明细：%s\n' "$FAILED_DETAIL"
    printf '结论：FAILED\n'
    exit 1
fi
printf '结论：PASSED\n'
exit 0
