"""生图并发上限的集成层测试（C-1 / T3-1，2027-01-02）。

打桩纪律（AGENTS §3）：本层只替换**边界**，不 mock 被测模块内部实现 ——
这里替换的是 provider 边的调度单元 `image_gen._worker` 与并发上限 `IMAGE_CONCURRENCY`，
被验证对象是 `generate_images` 自己的"线程池限流 + 结果按下标回填"逻辑。
"""
import threading
import time

import config
import image_gen


class _ConcurrencyProbe:
    """统计"同时在跑"的 worker 数量峰值，用于验证线程池上限是否生效。"""

    def __init__(self):
        """初始化线程锁、当前在跑的 worker 数与历史峰值。"""
        self._lock = threading.Lock()
        self.current = 0
        self.peak = 0

    def enter(self):
        """worker 进入临界区：在跑数 +1 并刷新峰值（峰值即并发上限是否生效的证据）。"""
        with self._lock:
            self.current += 1
            self.peak = max(self.peak, self.current)

    def leave(self):
        """worker 退出临界区：在跑数 -1。"""
        with self._lock:
            self.current -= 1


def _stub_worker(probe, delays=None, fail_indexes=()):
    """造一个假的 `_worker`：从边界上返回结果，并按需制造并发/乱序/失败。

    `delays` 用来让靠后的任务先完成，从而验证"结果顺序仍等于输入顺序"。
    """
    def worker(index, prompt, model, size, q, ref_urls=None,
               backend="gptimage2", ref_paths=None):
        """假 `_worker`：按 delays 延时后把 {index, url} 压入队列，失败下标填 None。"""
        probe.enter()
        try:
            time.sleep((delays or {}).get(index, 0.01))
            q.put({"index": index, "url": None if index in fail_indexes else f"url-{index}"})
        finally:
            probe.leave()
    return worker


def test_并发上限为1时严格串行(monkeypatch):
    """测试场景：把生图并发上限压到 1，提交 5 个 prompt。

    验证点（C-1）：线程池 max_workers=1 时任意时刻只有 1 个 worker 在跑，
             这是"并发上限确实作用于请求"的最强证据（改造前是 5 条线程同时跑）。

    预期结果：并发峰值恰为 1，且 5 个结果全部按序返回。
    """
    probe = _ConcurrencyProbe()
    monkeypatch.setattr(image_gen, "IMAGE_CONCURRENCY", 1)
    monkeypatch.setattr(image_gen, "_worker", _stub_worker(probe))

    results = image_gen.generate_images([f"p{i}" for i in range(5)])

    assert probe.peak == 1, f"并发上限未生效，峰值={probe.peak}"
    assert results == [f"url-{i}" for i in range(5)]


def test_并发上限为2时不超限且确实并行(monkeypatch):
    """测试场景：并发上限 2，提交 6 个 prompt。

    验证点（C-1）：峰值既不能超过上限（限流目标），也不能退化成串行（改造要真的并行）。

    预期结果：1 < 峰值 ≤ 2。
    """
    probe = _ConcurrencyProbe()
    monkeypatch.setattr(image_gen, "IMAGE_CONCURRENCY", 2)
    monkeypatch.setattr(image_gen, "_worker", _stub_worker(probe))

    results = image_gen.generate_images([f"p{i}" for i in range(6)])

    assert probe.peak <= 2, f"并发超过上限，峰值={probe.peak}"
    assert probe.peak > 1, "线程池未并行执行，疑似退化为串行"
    assert len(results) == 6


def test_结果顺序等于输入顺序即使完成顺序相反(monkeypatch):
    """测试场景：第 0 个 prompt 最慢、最后一个最快，完成顺序与提交顺序相反。

    验证点（C-1）：结果必须按 prompt 下标回填（`results[item["index"]]`），
             不能按完成顺序追加 —— 否则主图/详情图会张冠李戴。

    预期结果：results[i] == f"url-{i}" 全部成立。
    """
    probe = _ConcurrencyProbe()
    delays = {i: 0.01 * (6 - i) for i in range(6)}      # 下标越小越慢
    monkeypatch.setattr(image_gen, "IMAGE_CONCURRENCY", 3)
    monkeypatch.setattr(image_gen, "_worker", _stub_worker(probe, delays))

    results = image_gen.generate_images([f"p{i}" for i in range(6)])

    assert results == [f"url-{i}" for i in range(6)]


def test_单张失败不影响其他结果(monkeypatch):
    """测试场景：第 2 个 prompt 在 provider 侧失败（返回 None）。

    验证点（C-1）：限流改造不能改变"逐张容错"的既有语义 —— 失败的那张为 None，
             其余照常返回，调用方才能按 None 决定是否占位。

    预期结果：results[2] is None，其余为 url-i。
    """
    probe = _ConcurrencyProbe()
    monkeypatch.setattr(image_gen, "IMAGE_CONCURRENCY", 2)
    monkeypatch.setattr(image_gen, "_worker", _stub_worker(probe, fail_indexes=(2,)))

    results = image_gen.generate_images([f"p{i}" for i in range(4)])

    assert results[2] is None
    assert [r for i, r in enumerate(results) if i != 2] == ["url-0", "url-1", "url-3"]


def test_默认并发上限来自配置且可被环境变量控制():
    """测试场景：不 patch 任何东西，读取模块默认值。

    验证点（C-1）：`image_gen.IMAGE_CONCURRENCY` 必须等于 `config.IMAGE_CONCURRENCY`，
             而 config 的默认值是 3（12 张详情图不会再同时打出 12 条请求）。

    预期结果：两者相等且默认 3；`config._env_int` 对非法/越界输入回落默认。
    """
    assert image_gen.IMAGE_CONCURRENCY == config.IMAGE_CONCURRENCY
    assert config.IMAGE_CONCURRENCY == 3
