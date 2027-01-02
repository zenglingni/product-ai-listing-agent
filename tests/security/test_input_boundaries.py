"""L8 安全合规 —— 输入边界：上传体积、第三方外传、静默吞异常、异常信息泄密。

职责边界（与 test_secrets_and_paths.py 不重叠）：
- 密钥硬编码 / .env 提交 / 文件名与路径穿越 → 见 test_secrets_and_paths.py。
- 本文件只回答：**上传有没有上限**、**图片会不会被悄悄外传**、**异常是否被静默吞掉**、
  **抛给用户的错误文本里有没有 api key 明文**。

全部用例离线：`requests.post` 与 LLM 调用一律打桩，不发真实网络请求。
"""
import ast
import inspect
from pathlib import Path

import pytest
import requests
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[2]
# 2027-01-02 目录重构：全部业务源码移入 src/，本层按"仓库相对路径"扫描，故仍以
# REPO_ROOT 为基准；只有"精确取某个源文件"的地方才需要拼上 src 前缀。
SRC_ROOT = REPO_ROOT / "src"

EXCLUDED_DIR_NAMES = frozenset({
    ".venv", "venv", "node_modules", "output", "images", "re",
    "__pycache__", ".git", ".mypy_cache", ".ruff_cache", ".pytest_cache",
    "ima", "banana_output",
})

# 运行时拼出的假密钥：避免本文件自身被 test_secrets_and_paths 的扫描器误报为硬编码。
FAKE_API_KEY = "sk-" + "Q7w8E9r0T1y2U3i4O5p6"


# ══════════════════════════════════════════════════════════════
# 公共小工具
# ══════════════════════════════════════════════════════════════

def _iter_repo_sources() -> list[tuple[str, str]]:
    """返回 [(仓库相对 POSIX 路径, 源码)]，按路径排序（确定性）。"""
    results: list[tuple[str, str]] = []
    for path in REPO_ROOT.rglob("*.py"):
        if set(path.relative_to(REPO_ROOT).parts) & EXCLUDED_DIR_NAMES:
            continue
        results.append((path.relative_to(REPO_ROOT).as_posix(), path.read_text(encoding="utf-8-sig", errors="replace")))
    return sorted(results, key=lambda item: item[0])


def _find_calls(tree: ast.AST, attr_name: str) -> list[ast.Call]:
    """找出所有 `xxx.<attr_name>(...)` 形式的调用。"""
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attr_name
    ]


def _ui_sources() -> dict[str, str]:
    """返回表现层源码 {仓库相对路径: 文本} = app.py + ui/*.py。

    B-7（2027-01-02）：app.py 拆分后，上传控件与上传赋值可能落在 ui/ 下任一阶段模块，
    若仍只扫 app.py，用例会"因为代码搬了家"而漏检。因此把扫描范围扩大为整个表现层：
    这是**扩大覆盖面**，原有断言条件（数量下限、禁用参数、原样 bytes 证据）一条未放宽。
    """
    sources = {"app.py": (SRC_ROOT / "app.py").read_text(encoding="utf-8-sig")}
    for path in sorted((SRC_ROOT / "ui").glob("*.py")):
        sources[f"ui/{path.name}"] = path.read_text(encoding="utf-8-sig")
    return sources


def find_pure_pass_lines(tree: ast.AST) -> list[int]:
    """
    返回"纯 pass"异常处理器的行号（`except` 那一行）：handler 体去掉文档字符串后只剩一个 `pass`。

    与 AGENTS M-05 的定义一致（`except` 里什么都不做 = 故障被静默吞掉）。
    """
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        body = [
            stmt for stmt in node.body
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str))
        ]
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            lines.append(node.lineno)
    return sorted(lines)


class _FakeResponse:
    """最小 requests.Response 替身：控制 status_code / json() / raise_for_status()。"""

    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = ""):
        """按需设定状态码与响应体，模拟各类 provider/中转返回（含 401 这种异常路径）。"""
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self) -> dict:
        """回放预设响应体，替代真实的 requests.Response.json()，全程零网络。"""
        return self._payload

    def raise_for_status(self) -> None:
        """模拟 requests 的状态码检查：<400 直接返回，否则抛带 URL 的 HTTPError，用于验证错误信息不泄密。"""
        if self.status_code < 400:
            return
        raise requests.exceptions.HTTPError(
            "401 Client Error: Unauthorized for url: https://api.example.com/v1/chat/completions"
        )


# ══════════════════════════════════════════════════════════════
# 一、上传体积边界
# ══════════════════════════════════════════════════════════════

# 纯 pass 异常处理器基线（AGENTS M-05：目标 0 ⇒ 只许减不许增）。
# B-4（2027-01-02）：app.py 3 处（类目字段文件解析、拼单价预览）与 listing.py 2 处
# （商品/上架存档解析失败）已全部改为"记录告警 + 保留跳过语义"，全局归零。
# 因此基线收紧为空字典 —— 这是**加强**约束（任何新增纯 pass 立刻失败），不是放宽。
PURE_PASS_BASELINE: dict[str, int] = {}


def test_上传控件均未设置应用层体积上限():
    """
    测试场景：解析表现层（app.py + ui/*.py），找出所有 `st.file_uploader(...)` 调用并检查关键字参数。
    验证点：框架签名确实支持 `max_upload_size`，但应用内 5 处以上调用一个都没传 ——
             即上传体积完全依赖 Streamlit 全局默认，业务层没有"单图上限"。
    预期结果：调用数 ≥ 5 且无任何调用携带 max_upload_size / max_bytes 之类参数；
             一旦有人加了上限，本用例失败并提示更新该断言（属于改进，需人工确认）。

    B-7（2027-01-02）：扫描范围由 app.py 单文件扩大为整个表现层（拆分后控件可能在 ui/stageN.py），
    数量下限与"禁用体积参数"的断言保持不变。
    """
    calls = []
    for rel, source in _ui_sources().items():
        for call in _find_calls(ast.parse(source), "file_uploader"):
            calls.append((rel, call))

    assert len(calls) >= 5, f"表现层 file_uploader 调用数异常：{len(calls)}"

    size_kwargs = {"max_upload_size", "max_size", "max_bytes", "limit"}
    offenders = [
        (rel, call.lineno, sorted(kw.arg for kw in call.keywords if kw.arg in size_kwargs))
        for rel, call in calls
        if any(kw.arg in size_kwargs for kw in call.keywords)
    ]
    assert offenders == [], f"上传控件已出现体积参数（请更新用例说明）：{offenders}"

    params = inspect.signature(st.file_uploader).parameters
    assert "max_upload_size" in params, "Streamlit 版本已变更，请复核该断言的依据"
    assert params["max_upload_size"].default is None, "框架默认值已变化，请复核"


def test_上传字节未经压缩直接驻留session_state():
    """
    测试场景：AGENTS P3-2 指出的"上传图 bytes 全量驻留 session_state，无压缩、无上限"。
    验证点：表现层的上传赋值是 `.read()` 原样 bytes，且表现层内**没有任何**压缩调用；
             压缩实现只在 llm.py，且只在"发往外部服务前"才触发。
    预期结果：表现层 `_compress_image` 引用数 = 0、llm.py 中 ≥ 2；
             原样写入的两处赋值在源码中可见（给出准确代码作为证据）。

    B-7（2027-01-02）：同上，扫描范围改为整个表现层；断言条件不变。
    """
    ui_sources = _ui_sources()
    ui_combined = "\n".join(ui_sources.values())
    ui_names = set()
    for source in ui_sources.values():
        tree = ast.parse(source)
        ui_names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        ui_names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "_compress_image" not in ui_names, "表现层已开始压缩上传图，请更新该用例（缺口正在收口）"

    assert 'row["sku_image"] = sku_up.read()' in ui_combined, "SKU 单图仍是原样 bytes 写入，请复核"
    assert 'row["images"] = [f.read() for f in refs_up]' in ui_combined, "参考图集仍是原样 bytes 写入，请复核"

    llm_source = (SRC_ROOT / "llm.py").read_text(encoding="utf-8-sig")
    llm_tree = ast.parse(llm_source)
    llm_uses = sum(
        1 for node in ast.walk(llm_tree)
        if (isinstance(node, ast.Name) and node.id == "_compress_image")
        or (isinstance(node, ast.Attribute) and node.attr == "_compress_image")
    )
    assert llm_uses >= 2, f"llm.py 中压缩点数量异常：{llm_uses}"

    other_users = sorted(
        rel for rel, text in _iter_repo_sources()
        if rel not in {"src/llm.py"} and not rel.startswith("tests/") and "_compress_image" in text
    )
    assert other_users == [], f"压缩点被复制到了其它模块（重复实现）：{other_users}"


# ══════════════════════════════════════════════════════════════
# 二、第三方外传（图片中转）
# ══════════════════════════════════════════════════════════════

def test_中转未配置时_llm立即抛可读错误且不发请求(monkeypatch):
    """
    测试场景：`PT_IMAGE_RELAY_URL` 未配置（AGENTS P0-4 的 fail-fast 要求）。
    验证点：`llm._upload_to_relay` 抛 RuntimeError，消息里点明缺哪个 env，且**没有**发起任何请求。
    预期结果：RuntimeError 含 "PT_IMAGE_RELAY_URL"；requests.post 打桩未被触发。
    """
    import llm

    def _bomb(*args, **kwargs):
        """模拟 requests.post 的地雷替身：一旦被调用就失败，用来证明失败路径没有发出网络请求。"""
        raise AssertionError("未配置中转地址时不应发起任何网络请求")

    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    monkeypatch.setattr(llm.requests, "post", _bomb)

    with pytest.raises(RuntimeError) as excinfo:
        llm._upload_to_relay(b"fake-bytes", "a.png")

    assert "PT_IMAGE_RELAY_URL" in str(excinfo.value), f"错误信息不可读：{excinfo.value}"


def test_已知缺口_image_gen_未配置中转时静默返回None(monkeypatch, tmp_path):
    """
    测试场景：`image_gen._upload_image(path, server_url="")`（与 llm 同类的上传实现，AGENTS P1-2 重复实现）。
    验证点：server_url 为空时拼出 `/upload/image` 这种无协议地址，异常被 `except Exception` 吞掉，
             只打印一行日志并返回 None —— 与 llm 的 fail-fast 行为**完全不一致**。
    预期结果：返回 None 且不抛异常（静默失败），`_upload_refs` 退化为空列表；
             锁定现状，引用 AGENTS P1-6（9 处纯 pass / 静默吞异常）与 P1-2（上传实现 4 份）。
    """
    import image_gen

    img = tmp_path / "ref.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)

    assert image_gen._upload_image(str(img), "") is None
    assert image_gen._upload_refs([str(img)], "") == []


def test_已知缺口_实拍图无条件外传且无开关(monkeypatch):
    """
    测试场景：AGENTS P3-1 —— 只要配了 `PT_IMAGE_RELAY_URL`，实拍图就会被上传到第三方换公网 URL。
    验证点：① 配了地址后 bytes 一定会走中转（`files=` 上传 + 模型侧拿到的是中转 URL），
             无任何"是否允许外传"的开关；② 全仓库不存在中转开关配置键。
    预期结果：中转被调用 1 次、模型 payload 里是中转 URL 而非 data URL；
             源码中不存在 `RELAY_ENABLED` / `PT_IMAGE_RELAY_DISABLED` 之类开关 ⇒ 缺口成立，
             唯一"禁用"手段是清空 URL（清空后识图回落到 data URL 内联）。
    """
    import llm

    relay_url = "https://relay.example.com/upload"
    calls: list[tuple[str, dict]] = []

    def fake_post(url, **kwargs):
        """模拟 requests.post：按 URL 分流回放「中转上传 / chat 补全」两种响应，并记录外传内容以验证上传边界。"""
        calls.append((url, kwargs))
        if url == relay_url:
            return _FakeResponse(200, {"url": "https://cdn.example.com/fake.png"})
        return _FakeResponse(200, {"choices": [{"message": {"content": "识图结果"}}]})

    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", relay_url)
    monkeypatch.setattr(llm.requests, "post", fake_post)

    result = llm.call_llm_vision("描述这张图", [b"fake-photo-bytes"], filenames=["photo.jpg"])

    assert result == "识图结果"
    assert calls[0][0] == relay_url and "files" in calls[0][1], "外传未发生？用例前提已失效，请复核"
    chat_payload = calls[1][1]["json"]
    image_content = [c for c in chat_payload["messages"][1]["content"] if c.get("type") == "image_url"]
    assert image_content[0]["image_url"]["url"] == "https://cdn.example.com/fake.png"

    switch_tokens = ["RELAY_" + "ENABLED", "PT_IMAGE_" + "RELAY_DISABLED", "RELAY_" + "DISABLE"]
    # 只查生产代码：测试目录里出现这些字符串属于本用例自身的描述文字，不构成开关。
    found_switch = [
        rel for rel, text in _iter_repo_sources()
        if not rel.startswith("tests/")
        for tok in switch_tokens if tok in text
    ]
    assert found_switch == [], f"已存在外传开关，请把本用例改为正向断言：{found_switch}"


# ══════════════════════════════════════════════════════════════
# 三、异常信息不含密钥明文
# ══════════════════════════════════════════════════════════════

def test_LLM_HTTP失败信息不泄露api_key(monkeypatch):
    """
    测试场景：provider 返回 401（`raise_for_status` 抛 HTTPError），密钥由 `Authorization` 头携带。
    验证点：密钥确实被发出（证明走的是带凭据的路径），但抛给上层的错误文本里**没有**密钥明文。
    预期结果：`str(exc)` 与完整 traceback 文本都不包含 FAKE_API_KEY。
    """
    import traceback

    import llm

    sent_headers: list[dict] = []

    def fake_post(url, **kwargs):
        """模拟返回 401 的 requests.post：记录请求头以证明凭据确实发出，再抛 HTTPError 供验证异常不泄密。"""
        sent_headers.append(kwargs.get("headers", {}))
        return _FakeResponse(401, {}, text="Unauthorized")

    monkeypatch.setattr(llm, "API_KEY", FAKE_API_KEY)
    monkeypatch.setattr(llm.requests, "post", fake_post)

    with pytest.raises(requests.exceptions.HTTPError) as excinfo:
        llm.call_llm("你好")

    assert sent_headers[0]["Authorization"] == f"Bearer {FAKE_API_KEY}", "前提失效：请求未携带密钥"
    traceback_text = "".join(traceback.format_exception(type(excinfo.value), excinfo.value, excinfo.value.__traceback__))
    assert FAKE_API_KEY not in str(excinfo.value), "错误信息泄露了 api key"
    assert FAKE_API_KEY not in traceback_text, "traceback 泄露了 api key"


def test_中转失败信息不含密钥且被截断到200字符(monkeypatch):
    """
    测试场景：中转服务返回 HTTP 500，响应体塞了 400 字符的噪声（模拟服务器回显长报文）。
    验证点：`_upload_to_relay` 的错误消息只带 HTTP 状态码 + 前 200 字符，且不含任何密钥。
    预期结果：消息含 "HTTP 500"，长度受控，FAKE_API_KEY 不出现。
    """
    import llm

    body = "Internal Server Error " + "x" * 400

    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "https://relay.example.com/upload")
    monkeypatch.setattr(llm, "API_KEY", FAKE_API_KEY)
    monkeypatch.setattr(llm.requests, "post", lambda url, **kwargs: _FakeResponse(500, {}, text=body))

    with pytest.raises(Exception) as excinfo:
        llm._upload_to_relay(b"fake-bytes", "a.png")

    message = str(excinfo.value)
    assert "HTTP 500" in message
    assert len(message) < 260, f"错误信息未做截断：{len(message)} 字符"
    assert FAKE_API_KEY not in message


def test_生图失败日志不打印密钥(monkeypatch, caplog):
    """
    测试场景：Ark 生图返回 HTTP 500（B-3 起日志走 logging，不再用 print）。
    验证点：`_call_ark` 返回 None 表示失败，写入的日志内容不含 Authorization 里的密钥。
    预期结果：返回 None；日志文本中能定位到 "Ark HTTP 500"，且不出现 FAKE_API_KEY。

    说明（B-3，2027-01-02）：原用例读取 stdout（capsys），换成 logging 后 stdout 为空，
    断言会变成"空字符串里没有密钥"这种空断言 —— 因此改为 caplog 读取真实日志记录，
    断言强度保持不变（仍然要求既能定位到错误、又不得泄露密钥）。
    """
    import logging

    import image_gen

    monkeypatch.setattr(image_gen, "ARK_API_KEY", FAKE_API_KEY)
    monkeypatch.setattr(image_gen.requests, "post", lambda url, **kwargs: _FakeResponse(500, {}, text="boom"))

    with caplog.at_level(logging.WARNING, logger="image_gen"):
        assert image_gen._call_ark("红色皮质手提包") is None

    logged = caplog.text
    assert "Ark HTTP 500" in logged, f"未采集到生图失败日志，实际日志：{logged!r}"
    assert FAKE_API_KEY not in logged, "日志打印了 api key"


# ══════════════════════════════════════════════════════════════
# 四、静默吞异常（except: pass）
# ══════════════════════════════════════════════════════════════

def test_纯pass异常处理器只减不增():
    """
    测试场景：用 AST 统计全仓库"纯 pass"异常处理器（AGENTS M-05：基线 9 处、目标 0）。
    验证点：按文件冻结的基线不允许被突破——任何文件新增 `except ...: pass`，或出现基线外的新文件，都失败。
    预期结果：每个文件的实际数量 ≤ 基线数量，且基线外文件数量为 0；总数 ≤ 9。
    """
    actual: dict[str, int] = {}
    for rel, text in _iter_repo_sources():
        count = len(find_pure_pass_lines(ast.parse(text)))
        if count:
            actual[rel] = count

    regressions = {
        rel: shown for rel, shown in actual.items()
        if shown > PURE_PASS_BASELINE.get(rel, 0)
    }
    assert regressions == {}, (
        f"新增了静默吞异常的处理器（基线 {PURE_PASS_BASELINE}，实际 {actual}）："
        f"{regressions}。异常必须记录并给出可读提示，禁止 pass 兜底（AGENTS §6.3 红线）。"
    )
    assert sum(actual.values()) <= sum(PURE_PASS_BASELINE.values()), (
        f"纯 pass 处理器总数上升：{actual}（基线合计 {sum(PURE_PASS_BASELINE.values())}）"
    )


def test_纯pass扫描器反例_必须能识别静默处理器():
    """
    测试场景：把人工构造的假源码喂给 find_pure_pass_lines。
    验证点：`except: pass`、带文档字符串的 `except: pass` 都算静默；有实际语句的不算——
             证明扫描器不是恒返回空。
    预期结果：两条静默处理器被识别（行号= `except` 行，精确匹配），`print(e)` 与 `raise` 不计数。
    """
    fake_src = "\n".join([
        "try:",
        "    do()",
        "except Exception:",             # 第 3 行：静默处理器
        "    pass",
        "try:",
        "    do()",
        "except ValueError:",            # 第 7 行：只写文档字符串也算静默
        '    """无操作"""',
        "    pass",
        "try:",
        "    do()",
        "except KeyError as e:",
        "    print(e)",
        "try:",
        "    do()",
        "except OSError:",
        "    raise",
    ])

    assert find_pure_pass_lines(ast.parse(fake_src)) == [3, 7]
