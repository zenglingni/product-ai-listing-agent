"""L3 集成层共享测试替身：假 HTTP 响应、假 SSE 流、按 URL 编排的 requests 替身。

设计约束（对应 docs/test-plan.md §2.3「L3 集成」DoD 与任务书约束 1/2）：
1. 只替换**最外层 HTTP**（`requests.post` / `requests.get`）与 `time.sleep`；
   被测模块内部的编排函数（降级链、轮询、SSE 解析、下载）全部走真实实现。
2. 未编排的 URL 直接 `AssertionError` —— 任一用例通过即证明"零真实网络"。
3. SSE（`stream=True` + `iter_lines()`）假响应集中在本文件，各测试文件复用，
   不各写一份（避免三份 SSE 解析实现再配上三份假响应）。

线程安全：`image_gen` 的 worker 在线程里调用 HTTP，路由表与调用记录都加锁。
"""
import json
import threading
from collections import defaultdict

import pytest
import requests


# ══════════════════════════════════════════════
# 假响应
# ══════════════════════════════════════════════

class FakeResp:
    """最小 requests.Response 替身，覆盖被测代码用到成员。

    - `json()`            : JSON 响应体（`payload=None` 时抛 ValueError，模拟非 JSON 响应）
    - `raise_for_status()`: 4xx/5xx 抛 HTTPError
    - `iter_lines()`      : SSE 流（`lines` 为 bytes 行序列）
    - `iter_content()`    : 下载流的字节块（`chunks` 优先，否则整体吐 `content`）
    """

    def __init__(self, payload=None, status_code: int = 200, text: str | None = None,
                 content: bytes = b"", chunks: list[bytes] | None = None,
                 lines: list[bytes] | None = None):
        """记录假响应的 JSON 体、状态码、文本、字节体、下载分块与 SSE 行。"""
        self._payload = payload
        self.status_code = status_code
        self.text = text if text is not None else json.dumps(payload, ensure_ascii=False)
        self.content = content
        self._chunks = chunks
        self._lines = lines

    def json(self):
        """响应 body 解析成 dict；`payload=None` 时抛 ValueError（模拟非 JSON 响应体）。"""
        if self._payload is None:
            raise ValueError("响应无 JSON 体")
        return self._payload

    def raise_for_status(self):
        """模拟 requests 的 4xx/5xx 抛 HTTPError 行为，供校验失败分支。"""
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)

    def iter_lines(self, chunk_size: int = 512):
        """模拟 `stream=True` 下 SSE 的逐行迭代（被测代码的响解析器消费它）。"""
        yield from (self._lines or [])

    def iter_content(self, chunk_size: int = 8192):
        """模拟下载流的字节块迭代：`chunks` 优先，否则整体吐出 `content`。"""
        if self._chunks is not None:
            yield from self._chunks
        else:
            yield self.content


def sse_lines(events: list[tuple[str | None, str | None]]) -> list[bytes]:
    """把 `[(event, data), ...]` 转成 SSE 行序列（含每条事件末尾的分隔空行）。

    事件项允许 `None`：
    - `(None, data)`   → 只产出 `data:` 行（模拟缺 event 的漂移流）
    - `(event, None)`  → 只产出 `event:` 行（模拟缺 data 的断流）
    - `(None, None)`   → 只有一个空行（模拟流里的连续空行）
    """
    out: list[bytes] = []
    for event, data in events:
        if event is not None:
            out.append(f"event:{event}".encode("utf-8"))
        if data is not None:
            out.append(f"data:{data}".encode("utf-8"))
        out.append(b"")
    return out


def sse_resp(events: list[tuple[str | None, str | None]], status_code: int = 200):
    """构造一条完整的 SSE 流式响应。"""
    return FakeResp(status_code=status_code, lines=sse_lines(events))


# ══════════════════════════════════════════════
# 按 URL 编排的 HTTP 替身
# ══════════════════════════════════════════════

class FakeHTTP:
    """`requests.post` / `requests.get` 的替身，按 URL 预置响应序列。

    序列元素可以是：
    - `FakeResp`            → 直接返回
    - `BaseException` 实例  → 抛出（模拟网络错误）
    - `callable(kwargs)`    → 用本次请求参数动态生成响应（线程并发时避免抢队列）

    序列长度 > 1 时按调用顺序逐次弹出，最后一项重复使用。
    """

    def __init__(self):
        """准备 POST/GET 调用记录、按 URL 的响应队列与线程锁（worker 会并发调用）。"""
        self.posts: list[dict] = []
        self.gets: list[dict] = []
        self._post_routes: dict[str, list] = defaultdict(list)
        self._get_routes: dict[str, list] = defaultdict(list)
        self._lock = threading.Lock()

    # ── 编排 ──────────────────────────────────

    def route_post(self, url: str, *responses):
        """为某个 URL 预置 POST 响应序列；返回 self 便于链式编排多条路由。"""
        self._post_routes[url] = list(responses)
        return self

    def route_get(self, url: str, *responses):
        """为某个 URL 预置 GET 响应序列；返回 self 便于链式编排多条路由。"""
        self._get_routes[url] = list(responses)
        return self

    # ── 调用 ──────────────────────────────────

    def post(self, url, **kwargs):
        """替身 `requests.post`：记录本次调用后按 URL 分发，未编排的 URL 直接断言失败。

        被测模块都是 `import requests` 后按 `requests.post` 调用（调用时读属性），
        所以替换最外层库属性即可生效；若某处写成 `from requests import post`，
        本替身会静默失效 —— 这正是必须先跑通本层用例的原因。
        """
        with self._lock:
            self.posts.append({"url": url, "kwargs": kwargs})
            return self._resolve(self._post_routes, "POST", url, kwargs)

    def get(self, url, **kwargs):
        """替身 `requests.get`：记录本次调用后按 URL 分发，未编排的 URL 直接断言失败（同 post 的打桩前提）。"""
        with self._lock:
            self.gets.append({"url": url, "kwargs": kwargs})
            return self._resolve(self._get_routes, "GET", url, kwargs)

    @staticmethod
    def _resolve(routes: dict[str, list], method: str, url: str, kwargs: dict):
        """从该 URL 的队列取当前项：异常实例则抛出、callable 用本次请求参数生成、否则原样返回。"""
        queue = routes.get(url)
        if not queue:
            raise AssertionError(f"未编排的 {method}（说明真的发网络了）：{url}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(kwargs)
        return item

    # ── 断言辅助 ──────────────────────────────

    def posts_to(self, url: str) -> list[dict]:
        """筛出发往该 URL 的全部 POST 记录，供断言请求头/请求体。"""
        return [c for c in self.posts if c["url"] == url]

    def gets_to(self, url: str) -> list[dict]:
        """筛出发往该 URL 的全部 GET 记录，供断言 query 参数。"""
        return [c for c in self.gets if c["url"] == url]


@pytest.fixture
def fake_http(monkeypatch) -> FakeHTTP:
    """替换全局 `requests.post` / `requests.get`（各模块共用同一个 requests 模块对象）。"""
    fake = FakeHTTP()
    monkeypatch.setattr(requests, "post", fake.post)
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


@pytest.fixture
def sleep_calls(monkeypatch) -> list[float]:
    """把 `time.sleep` 换成记录器，避免轮询/退避用例真等。"""
    calls: list[float] = []
    monkeypatch.setattr("time.sleep", calls.append)
    return calls
