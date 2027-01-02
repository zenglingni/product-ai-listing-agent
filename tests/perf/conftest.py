"""L7 性能基准层共享设施（docs/test-plan.md §2.3 L7 DoD / §3.2 / C-12）。

本层的职责边界
--------------
只回答一个问题：「关键纯函数明显变慢了吗？」
- 不做正确性验收：用例里的 `assert` 只用来证明「量到的是真实工作」（防止空转也能"通过"），
  行为正确性属于 `tests/unit/`、`tests/contract/`、`tests/data_consistency/`；
- 全离线、无随机、无真实大目录读取、不 sleep；输入规模在用例里写死，
  因此结果差异只可能来自「代码变慢」或「机器变忙」。

测量方法
--------
每项基准先预热 `warmup` 轮（吃掉 import/点号缓存等一次性成本），
再迭代 `repeat` 轮，用 `statistics` 取 **p50 / p95**。

- 迭代期间 `gc.disable()`：否则某一轮恰好撞上分代回收，会把该轮抬成离群值，
  p95 直接失真；测量结束按原状态恢复（不是无条件 `enable`，避免覆盖外部设置）。
- 对微秒级函数用 `inner` 批量调用：单轮耗时抬到毫秒量级，
  否则 p95 由操作系统调度噪声主导，基线完全没有可比性。
- 内存用 `tracemalloc` 取峰值（`reset` 由 `start` 完成），预热一次避免首次分配计入。

阈值取舍（为什么不设 2.0，见 §2.2 C-12）
----------------------------------------
`p95_ratio_fail = 3.0`（失败）、`p95_ratio_warn = 1.2`（只告警）：

- 本层跑在不同机器 / 不同负载上：CI 共享 vCPU、笔记本降频、容器 CPU 配额抖动，
  同一份代码的 p95 实测波动就能到 2 倍量级；
- fail 若设 2.0（更别说 1.2），结果是频繁误报 → 大家把红线当噪声 → 最后加 skip，
  比"没有基线"更糟。性能门禁的第一要务是「红了一定是真问题」；
- 3.0 倍能抓到的劣化通常是量级性的：循环里多一次 JSON 解析、缓存被摘掉、
  线性扫描退化成 O(n²)——这类问题是本层真正要防的；
- 1.2 倍只打印 WARNING 不失败，对齐 C-12「≤ +20% 告警」，用来在日志里留趋势线索。

比对与记录
----------
- `--perf-record`：只记录，session 结束时重写 `tests/perf/baseline.json`（含 meta + 阈值）；
- 不带该开关：与基线逐项比对，缺失基线 → **失败**并提示生成命令（不用 skip：
  skip 会让"忘了生成基线"永远静默通过）；
- 基线里没有的新基准同样失败，提示重录——避免新基准悄悄"无门禁"。
"""
import gc
import json
import os
import platform
import statistics
import sys
import time
import tracemalloc
from datetime import datetime
from pathlib import Path

import pytest

BASELINE_PATH = Path(__file__).with_name("baseline.json")

# 默认阈值（同时写入 baseline.json，便于追溯门禁是按什么标准跑的）
DEFAULT_THRESHOLD = {
    "p95_ratio_fail": 3.0,
    "p95_ratio_warn": 1.2,
    "peak_ratio_fail": 3.0,
    "peak_ratio_warn": 1.2,
}

RECORD_HINT = (
    "请先跑 `.venv/bin/python -m pytest -m perf --perf-record -q` 生成 tests/perf/baseline.json"
)


# ══════════════════════════════════════════════
# 命令行开关（注册在 tests/conftest.py，读取在这里）
# ══════════════════════════════════════════════
# `--perf-record` 的 `pytest_addoption` 声明放在 `tests/conftest.py`：
# pytest 只有在「命令行解析之前已加载」的 conftest 里注册的选项才有效，
# 而初始锚点是 pytest.ini 的 `testpaths = tests`，`tests/perf/` 不在其中，
# 在本文件注册会得到 `unrecognized arguments: --perf-record`。
# 语义（记录 vs 比对）、基线落盘与阈值判定全部由本模块实现。


# ══════════════════════════════════════════════
# 测量工具
# ══════════════════════════════════════════════

def _percentiles(samples):
    """返回 (p50, p95)。p95 用 `statistics.quantiles(n=20)` 的第 19 个割点。"""
    p50 = statistics.median(samples)
    if len(samples) < 2:
        return p50, max(samples)
    p95 = statistics.quantiles(samples, n=20, method="inclusive")[18]
    # 小样本时 inclusive 插值可能低于中位数，这里夹一下，保证 p95 >= p50
    return p50, max(p95, p50)


def measure(fn, *, inner=1, repeat=7, warmup=2):
    """测量 `fn` 单次调用的耗时，返回 `{p50_ms, p95_ms, inner, repeat}`。

    inner: 单轮内的批量调用次数（结果按单次折算），用于把微秒级函数抬到毫秒级；
    repeat: 迭代轮数；warmup: 预热轮数（不计入统计）。
    """
    def _once():
        """跑一轮计时批次：内层循环调用 `inner` 次，把微秒级纯函数抬到可测量的毫秒级。"""
        for _ in range(inner):
            fn()

    for _ in range(warmup):
        _once()

    samples = []
    gc_was_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        for _ in range(repeat):
            started = time.perf_counter()
            _once()
            samples.append((time.perf_counter() - started) * 1000 / inner)
    finally:
        if gc_was_enabled:
            gc.enable()

    p50, p95 = _percentiles(samples)
    return {
        "p50_ms": round(p50, 6),
        "p95_ms": round(p95, 6),
        "inner": inner,
        "repeat": repeat,
    }


def measure_peak_kb(fn, *, repeat=3):
    """用 `tracemalloc` 测量 `fn` 执行期间的分配峰值（KB），取多轮最大值。"""
    fn()  # 预热：让解释器缓存、常量池等一次性分配不进入峰值
    peaks = []
    for _ in range(repeat):
        gc.collect()
        tracemalloc.start()
        try:
            fn()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        peaks.append(peak / 1024)
    return {"peak_kb": round(max(peaks), 3), "repeat": repeat}


# ══════════════════════════════════════════════
# 基线与阈值判定
# ══════════════════════════════════════════════

def evaluate(name, current, baseline, threshold=None):
    """判定一次测量结果，返回 (verdict, message)，verdict ∈ {"ok","warn","fail"}。

    纯函数：不打印、不抛异常，便于单测"阈值规则真的生效"。
    """
    rules = dict(DEFAULT_THRESHOLD)
    rules.update({k: v for k, v in (threshold or {}).items() if k in rules})

    if not isinstance(baseline, dict):
        return "fail", f"{name}: 基线缺失（tests/perf/baseline.json 不存在或不可解析）。{RECORD_HINT}"

    base = (baseline.get("metrics") or {}).get(name)
    if not isinstance(base, dict):
        return "fail", f"{name}: 基线里没有这一项（新增基准）。{RECORD_HINT}"

    verdict = "ok"
    notes = []
    for metric_key, fail_key, warn_key in (
        ("p95_ms", "p95_ratio_fail", "p95_ratio_warn"),
        ("peak_kb", "peak_ratio_fail", "peak_ratio_warn"),
    ):
        if metric_key not in current:
            continue
        base_value = base.get(metric_key)
        if not base_value:
            return "fail", f"{name}.{metric_key}: 基线里缺少该指标。{RECORD_HINT}"
        current_value = current[metric_key]
        ratio = current_value / base_value
        change_pct = (ratio - 1) * 100
        if ratio > rules[fail_key]:
            return "fail", (
                f"{name}.{metric_key}: 当前 {current_value} 是基线 {base_value} 的 {ratio:.2f} 倍"
                f"（{change_pct:+.1f}%），已超过失败阈值 {rules[fail_key]} 倍，视为显著劣化"
            )
        if ratio > rules[warn_key]:
            verdict = "warn"
            notes.append(
                f"{name}.{metric_key}: 当前 {current_value} 是基线 {base_value} 的 {ratio:.2f} 倍"
                f"（{change_pct:+.1f}%），超过告警线 {rules[warn_key]} 倍但未达失败阈值 {rules[fail_key]} 倍"
            )

    if verdict == "warn":
        return verdict, "; ".join(notes)
    return "ok", f"{name}: 与基线持平（p95 {current.get('p95_ms')}ms）"


def _load_baseline(path):
    """读取基线文件；不存在或结构不合法一律返回 None（视为"缺失"）。"""
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("metrics"), dict):
        return None
    return data


class BaselineStore:
    """基线读取/比对/记录。`record=True` 时只收集，session 结束时统一落盘。"""

    def __init__(self, path, record, threshold=None):
        """装载基线文件与阈值（默认 fail 3.0× / warn 1.2×）：`record=True` 只收集不比对，基线永不由手写产生。"""
        self.path = Path(path)
        self.record = record
        self.metrics = {}
        self.data = None if record else _load_baseline(self.path)
        self.threshold = dict(DEFAULT_THRESHOLD)
        if isinstance(self.data, dict):
            self.threshold.update(
                {k: v for k, v in (self.data.get("threshold") or {}).items() if k in self.threshold}
            )
        if threshold:
            self.threshold.update(threshold)

    def record_or_compare(self, name, result):
        """记录模式：暂存结果。比对模式：超 3 倍失败、超 1.2 倍打印 WARNING。"""
        if self.record:
            self.metrics[name] = dict(result)
            return
        verdict, message = evaluate(name, result, self.data, self.threshold)
        if verdict == "fail":
            pytest.fail(message, pytrace=False)
        if verdict == "warn":
            print(f"WARNING {message}")

    def save(self):
        """把本轮收集到的全部基准写成 baseline.json（含 meta 与阈值，便于追溯）。"""
        payload = {
            "meta": {
                "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "cpu_count": os.cpu_count(),
                "note": "由 `.venv/bin/python -m pytest -m perf --perf-record` 生成；禁止手写数值",
            },
            "threshold": dict(self.threshold),
            "metrics": {key: self.metrics[key] for key in sorted(self.metrics)},
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ══════════════════════════════════════════════
# 夹具
# ══════════════════════════════════════════════

@pytest.fixture(scope="session")
def perf_baseline(request):
    """整份基线：比对模式读取现有文件，记录模式在 session 结束时重写。"""
    store = BaselineStore(BASELINE_PATH, record=bool(request.config.getoption("--perf-record")))
    yield store
    if store.record:
        store.save()
        print(f"\n已重写基线 {store.path}（{len(store.metrics)} 项基准）")


@pytest.fixture
def baseline_factory():
    """构造指向任意路径的 BaselineStore（基础设施用例用 tmp_path，不污染真基线）。"""
    return lambda path, record: BaselineStore(path, record=record)


@pytest.fixture
def perf_evaluate():
    """返回纯函数 `evaluate`，用于直接验证阈值判定规则。"""
    return evaluate


@pytest.fixture
def perf_measure():
    """返回耗时测量工具（见 `measure`）。"""
    return measure


@pytest.fixture
def perf_measure_peak_kb():
    """返回内存峰值测量工具（见 `measure_peak_kb`）。"""
    return measure_peak_kb
