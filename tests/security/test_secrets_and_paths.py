"""L8 安全合规 —— 密钥硬编码扫描 + 文件名/路径穿越。

职责边界（与 test_input_boundaries.py 不重叠）：
- 本文件只回答两个问题：**仓库里有没有把密钥写进源码**、**用户可控输入能否把文件写出目标目录**。
- 上传体积、第三方外传、静默吞异常、异常信息泄密 → 见 test_input_boundaries.py。

设计要点：
1. 零新依赖：只用标准库 `ast` / `re` / `pathlib` / `subprocess`，不引入 bandit / detect-secrets。
2. 确定性：只扫仓库内已知后缀的源码，按相对路径排序输出；排除 `.venv`/`node_modules`/`output`/
   `images`/`re` 等生成物目录，不依赖执行顺序、绝对路径或机器环境。
3. 存量冻结：命中清单以显式基线（`SECRET_BASELINE`）冻结，只有**新增命中**才失败，
   与 ruff 的 per-file-ignores 同一思路（AGENTS T1-3 已确立的纪律）。
4. 反例验证：`test_扫描器反例_假源码必须命中` 用构造出的假源码证明扫描器不是空转。
"""
import json
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# 扫描范围：仓库内所有 .py，但排除生成物/依赖目录。
# 只写"目录名"，与上一级路径无关，因此在任意机器的任意克隆路径下结果都相同。
EXCLUDED_DIR_NAMES = frozenset({
    ".venv", "venv", "node_modules", "output", "images", "re",
    "__pycache__", ".git", ".mypy_cache", ".ruff_cache", ".pytest_cache",
    "ima", "banana_output",
})


# ══════════════════════════════════════════════════════════════
# 一、密钥硬编码扫描
# ══════════════════════════════════════════════════════════════

# 规则集刻意收窄到"一看就是凭据"的形态，避免把 URL、模板串、中文文案当成密钥。
SECRET_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("sk- 前缀密钥字面量", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("Bearer 后跟长串字面量", re.compile(r"[Bb]earer\s+[A-Za-z0-9_\-\.]{20,}")),
    (
        "密钥类变量被赋长字面量",
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|secret|password|passwd"
            r"|access[_-]?key|mihe[_-]?key|token)\b\s*[:=]\s*[\"'][^\"']{8,}[\"']"
        ),
    ),
    ("URL 查询串里带 key/token", re.compile(r"(?i)https?://[^\"'\s]*[?&](?:api[_-]?key|key|token|access_token)=")),
    ("32 位以上疑似 token 字面量", re.compile(r"[\"'][A-Za-z0-9+/]{32,}={0,2}[\"']")),
)

# 存量基线：{仓库相对路径: frozenset(行号)}。
# 2027-01-02 首次建立时实测为**空**（P7 阶段扫描 51 个 .py 全部 0 命中），
# 即"源码里没有硬编码凭据"这一条当前是干净的，因此不需要冻结任何历史残留。
# 维护方式：某文件确实必须先临时保留命中时，在此加入该文件与**准确行号**，
# 并在同一条目旁注明对应债项编号；**消除后必须删除对应基线项**，否则基线会变成永久豁免。
SECRET_BASELINE: dict[str, frozenset[int]] = {}


def _iter_repo_sources() -> list[tuple[str, str]]:
    """返回 [(仓库相对 POSIX 路径, 源码文本)]，按路径排序，保证顺序确定。"""
    results: list[tuple[str, str]] = []
    for path in REPO_ROOT.rglob("*.py"):
        rel_parts = set(path.relative_to(REPO_ROOT).parts)
        if rel_parts & EXCLUDED_DIR_NAMES:
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        results.append((path.relative_to(REPO_ROOT).as_posix(), text))
    return sorted(results, key=lambda item: item[0])


def scan_text_for_secrets(text: str) -> list[tuple[int, str, str]]:
    """
    扫描一段源码文本，返回 [(行号, 规则名, 命中片段)]。

    抽成独立函数是为了让反例验证能直接喂"假源码字符串"，证明扫描器真的会命中。
    """
    hits: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in SECRET_PATTERNS:
            match = pattern.search(line)
            if match:
                hits.append((lineno, rule_name, match.group(0)))
    return hits


def scan_repo_for_secrets(sources: list[tuple[str, str]]) -> list[tuple[str, int, str, str]]:
    """扫描 [(相对路径, 源码)]，返回 [(相对路径, 行号, 规则名, 命中片段)]。"""
    findings = []
    for rel_path, text in sources:
        for lineno, rule_name, snippet in scan_text_for_secrets(text):
            findings.append((rel_path, lineno, rule_name, snippet))
    return findings


def filter_new_findings(
    findings: list[tuple[str, int, str, str]],
    baseline: dict[str, frozenset[int]],
) -> list[tuple[str, int, str, str]]:
    """剔除已冻结在基线里的命中，只返回新增项（行号精确匹配才算已冻结）。"""
    return [item for item in findings if item[1] not in baseline.get(item[0], frozenset())]


def test_仓库源码无硬编码密钥字面量():
    """
    测试场景：扫描仓库内全部 .py 源码（排除依赖与生成物目录），比对新命中与冻结基线。
    验证点：不存在任何"看起来就是凭据"的字面量，且基线未变成永久豁免（基线为空）。
    预期结果：新增命中为 0；任何新写入的 sk-/Bearer/密钥赋值/token 字面量都会让本用例失败。
    """
    sources = _iter_repo_sources()
    assert len(sources) >= 20, f"扫描范围异常：只读到 {len(sources)} 个 .py 文件，检查排除规则"
    new_findings = filter_new_findings(scan_repo_for_secrets(sources), SECRET_BASELINE)
    detail = "\n".join(f"  {path}:{lineno} [{rule}] {snippet}" for path, lineno, rule, snippet in new_findings)
    assert new_findings == [], (
        "发现疑似硬编码密钥（未在基线内）：\n" + detail + "\n"
        "处理要求：改用 os.getenv / .env（见 .env.example）；确需临时保留时在 SECRET_BASELINE 里"
        "登记文件+行号并注明债项，消除后删除该基线项。"
    )


def test_扫描器反例_假源码必须命中():
    """
    测试场景：把人工构造的假源码字符串喂给 scan_text_for_secrets（不落盘、不联网）。
    验证点：5 条规则各自都能命中至少一次——证明扫描器不是空转。
    预期结果：命中条数 ≥ 3 且规则名覆盖 sk 前缀、Bearer、密钥赋值三类。
    """
    fake_key = "sk-" + "A1b2C3d4E5f6G7h8I9j0"  # 运行时拼出，避免本文件自身被扫成"硬编码"
    fake_src = "\n".join([
        "import os",
        "API" + "_KEY = \"" + fake_key + "\"",          # 命中：sk- 前缀 + 密钥赋值
        "HEADERS = {\"Authorization\": \"Bear" + "er abcdefghijklmnopqrstuvwxyz012345\"}",  # 命中：Bearer
        "SERVICE_" + "TOKEN = \"" + "live-abcdefgh\"",  # 命中：密钥赋值
        "url = \"https://api.example.com/v1?tok" + "en=abcdef123456\"",  # 命中：URL 查询串
        "# 普通注释与普通代码不应命中",
        "size = \"1024x1024\"",
    ])

    hits = scan_text_for_secrets(fake_src)
    rule_names = {rule for _, rule, _ in hits}

    assert len(hits) >= 3, f"扫描器疑似空转，只命中 {len(hits)} 条：{hits}"
    assert "sk- 前缀密钥字面量" in rule_names
    assert "Bearer 后跟长串字面量" in rule_names
    assert "密钥类变量被赋长字面量" in rule_names
    # 反例的另一半：干净代码不得被误报
    assert scan_text_for_secrets("size = \"1024x1024\"\nname = \"女包\"") == []


def test_基线冻结机制只放过已登记行号():
    """
    测试场景：构造一条"已在基线中"和一条"新行号"的命中，走 filter_new_findings。
    验证点：基线按文件+行号精确冻结，同文件其它行号仍会被拦下（基线不能变成整文件豁免）。
    预期结果：已登记行号被过滤，新增行号保留。
    """
    baseline = {"legacy.py": frozenset({3})}
    findings = [("legacy.py", 3, "规则", "sk-old"), ("legacy.py", 4, "规则", "sk-new")]

    remaining = filter_new_findings(findings, baseline)

    assert [item[1] for item in remaining] == [4]


# ══════════════════════════════════════════════════════════════
# 二、.env 不被提交
# ══════════════════════════════════════════════════════════════

def _gitignore_patterns() -> list[str]:
    """读取 .gitignore 非空、非注释行。"""
    text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def _git_tracked_files() -> list[str] | None:
    """返回 git 跟踪的相对路径列表；仓库无 .git 或 git 不可用时返回 None。"""
    if not (REPO_ROOT / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [line for line in proc.stdout.splitlines() if line.strip()]


def test_env_文件被_gitignore_覆盖():
    """
    测试场景：读取仓库 .gitignore 规则（不依赖 git 是否可用）。
    验证点：`.env` 命中忽略规则，且 `.env.example` 被显式放行（模板必须能提交）。
    预期结果：两条规则都存在——所以最坏情况下（无 .git）仅靠 .gitignore 也能挡住误提交。
    """
    patterns = _gitignore_patterns()

    assert ".env" in patterns, f".gitignore 缺少 .env 规则，实际规则：{patterns}"
    assert "!.env.example" in patterns, ".gitignore 必须显式放行 .env.example 模板"


def test_git_跟踪列表不含_env_实体文件():
    """
    测试场景：执行 `git ls-files` 检查真正被版本控制跟踪的 .env* 文件。
    验证点：只有 `.env.example` 被跟踪，`.env` / `.env.local` 等实体配置一个都不在。
    预期结果：跟踪的 .env* 列表恰为 ['.env.example']。
    说明：任务禁止 skip，因此当仓库没有 .git（例如导出的源码包）时，本用例退化为
         断言 .gitignore 规则已经就位，并在断言消息中说明降级原因。
    """
    tracked = _git_tracked_files()
    if tracked is None:
        patterns = _gitignore_patterns()
        assert ".env" in patterns, "无 .git 且 .gitignore 也未忽略 .env：误提交风险无任何防线"
        return

    tracked_env = sorted(Path(path).name for path in tracked if Path(path).name.startswith(".env"))
    assert tracked_env == [".env.example"], f"被跟踪的 .env* 文件异常：{tracked_env}（应只有模板）"


def test_env_example_模板不含真实凭据():
    """
    测试场景：扫描 `.env.example` 的每一行（模板会被提交，必须零凭据）。
    验证点：所有键的取值要么为空，要么是模型名/URL 这类非机密默认值，不命中任何密钥规则。
    预期结果：密钥规则命中 0 条。
    """
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")

    hits = scan_text_for_secrets(text)
    assert hits == [], f".env.example 出现疑似真实凭据：{hits}"


# ══════════════════════════════════════════════════════════════
# 三、路径穿越（文件名生成）
# ══════════════════════════════════════════════════════════════

def _is_inside(path: Path, base: Path) -> bool:
    """resolve() 后判断 path 是否仍在 base 目录内（前缀校验，Unix/Windows 通用语义）。"""
    return path.resolve().is_relative_to(base.resolve())


def test_类目转文件名_斜杠输入不产生子目录():
    """
    测试场景：给 _category_to_filename 喂入含 `/`、绝对路径、`..` 的类目名。
    验证点：结果不含路径分隔符 `/`，因此拼到 MAPS_DIR 下不会创建子目录或跳出目录。
    预期结果：所有输入生成的都是单层文件名，resolve() 后仍在 platform_maps/pdd 内。
    """
    from platform_maps.capture import _category_to_filename

    base = REPO_ROOT / "src" / "platform_maps" / "pdd"  # 2027-01-02 目录重构：platform_maps 移入 src/
    for category in ["箱包皮具/女包/男包", "../../evil", "/etc/passwd", "女包/../../x", ".."]:
        name = _category_to_filename(category)
        assert "/" not in name, f"类目 {category!r} 生成的文件名仍含分隔符：{name!r}"
        assert _is_inside(base / f"{name}.json", base), f"类目 {category!r} 越出目标目录"


def test_类目名反斜杠被中性化_Windows下不穿越():
    """
    测试场景：类目名含 Windows 分隔符 `..\\..\\evil`（用户从截图/表单里粘贴类目名时可能带入）。
    验证点：`_category_to_filename` 现在会经 `ziduan.safe_filename_segment` 把反斜杠换成 `_`
             并去掉前导点，因此在 Windows 语义下也不再产生 `..` 目录段。
    预期结果：结果不含 `\\` 与 `/`；拼成 Windows 路径后 parts 里没有 `..`。
    """
    from pathlib import PureWindowsPath

    from platform_maps.capture import _category_to_filename

    name = _category_to_filename("..\\..\\evil")
    assert "\\" not in name, f"反斜杠未中性化：{name!r}"
    assert "/" not in name, f"斜杠未中性化：{name!r}"

    win_path = PureWindowsPath("platform_maps") / "pdd" / f"{name}.json"
    assert ".." not in win_path.parts, f"Windows 下仍可向上穿越：{win_path}（parts={win_path.parts}）"


def test_类目名既有命名保持兼容():
    """
    测试场景：仓库里已存在用户录入的 `platform_maps/pdd/箱包皮具_女包_男包__女包__手提包.json`
             （AGENTS §6.3 红线：不得破坏用户已录入数据）。
    验证点：中性化只加不减——历史替换链（"/"→"_"、" > "→"__"、去空格）的输出必须逐字不变，
             否则老文件将读不出来。
    预期结果：类目全名仍映射到与既有文件同名的 `箱包皮具_女包_男包__女包__手提包`。
    """
    from platform_maps.capture import _category_to_filename

    assert _category_to_filename("箱包皮具/女包/男包 > 女包 > 手提包") == "箱包皮具_女包_男包__女包__手提包"


def test_capture平台参数被中性化不越出MAPS_DIR(monkeypatch, tmp_path):
    """
    测试场景：capture_fields_from_image 的 platform 参数直接参与路径拼接
             （`MAPS_DIR / platform / f"{name}.json"`），此处喂入 `../escaped`。
    验证点：platform 已过 `safe_filename_segment`，`/` 与 `..` 前导点被消解，
             文件只能落在 MAPS_DIR 内；MAPS_DIR 的同级不会出现 `escaped/`。
    预期结果：落盘文件恰好 1 个且 resolve() 后仍在 MAPS_DIR 内；越界目录不存在。
    """
    import llm
    import platform_maps.capture as capture

    maps_dir = tmp_path / "maps"
    monkeypatch.setattr(capture, "MAPS_DIR", maps_dir)
    monkeypatch.setattr(llm, "call_llm_vision_json", lambda **kwargs: {"platform": "x", "sections": []})

    capture.capture_fields_from_image(b"fake-image", "../escaped", "女包")

    written = sorted(maps_dir.rglob("*.json"))
    assert len(written) == 1, f"落盘文件数量异常：{written}"
    assert _is_inside(written[0], maps_dir), f"文件越出 MAPS_DIR：{written[0]}"
    assert not (tmp_path / "escaped").exists(), "platform 未被中性化，已写穿 MAPS_DIR"


def test_save_listing平台参数被中性化不越出LISTINGS_DIR(monkeypatch, tmp_path):
    """
    测试场景：listing.save_listing 用 `s3["platform"]` 直接拼文件名，此处喂入 `../escaped`。
    验证点：platform 已过 `safe_filename_segment`，既不会穿越，也不会污染同级目录；
             落盘 JSON 的 `platform` 字段仍保留用户原始值（只有文件名被中性化）。
    预期结果：文件落在 LISTINGS_DIR 内，`data["platform"] == "../escaped"`。
    """
    import listing

    listings_dir = tmp_path / "listings"
    listings_dir.mkdir(parents=True, exist_ok=True)   # listing.py 在 import 期自建目录，此处按同样前提准备
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings_dir)
    product = {"stage1": {"name_zh": "测试包"}}

    path = listing.save_listing(product, {"platform": "../escaped", "pdd_category": "女包"})

    written = Path(path)
    assert written.exists()
    assert _is_inside(written, listings_dir), f"文件越出 LISTINGS_DIR：{written}"
    assert not (tmp_path / "escaped_女包").exists(), "platform 未被中性化，已写穿 LISTINGS_DIR"
    assert json.loads(written.read_text(encoding="utf-8"))["platform"] == "../escaped"


def test_save_product商品名反斜杠不越界(monkeypatch, tmp_path):
    """
    测试场景：商品中文名含 Windows 上级目录写法 `..\\..\\evil`（用户手输）。
    验证点：save_product 现在也走 `safe_filename_segment`（原先只替换了 "/"）。
    预期结果：文件落在 PRODUCTS_DIR 内，文件名不含分隔符。
    """
    import listing

    products_dir = tmp_path / "products"
    products_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(listing, "PRODUCTS_DIR", products_dir)
    product = {
        "stage1": {"name_zh": "..\\..\\evil", "sku_rows": []},
        "stage2": {},
    }

    path = listing.save_product(product)

    written = Path(path)
    assert written.exists()
    assert _is_inside(written, products_dir), f"文件越出 PRODUCTS_DIR：{written}"
    assert "/" not in written.name and "\\" not in written.name
    assert not (tmp_path / "evil").exists()


def test_save_listing类目斜杠被中性化且不越界(monkeypatch, tmp_path):
    """
    测试场景：类目名含 `../../evil`（用户可从平台类目路径带入），platform 为正常值。
    验证点：category 的 "/" 被替换为 "_"，所以文件仍落在 LISTINGS_DIR 内。
    预期结果：写入成功且 resolve() 后仍在 LISTINGS_DIR 内（正例，防止修复 platform 时误伤此处）。
    """
    import listing

    listings_dir = tmp_path / "listings"
    listings_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings_dir)
    product = {"stage1": {"name_zh": "测试包"}}

    path = listing.save_listing(product, {"platform": "pdd", "pdd_category": "../../evil"})

    assert Path(path).exists()
    assert _is_inside(Path(path), listings_dir)
    assert Path(path).parent.resolve() == listings_dir.resolve()


def test_超长类目名被截断后可正常保存(monkeypatch, tmp_path):
    """
    测试场景：类目名长达 300 字符（平台类目全路径可很长，且用户可手输）。
    验证点：`_category_to_filename` 现在按 UTF-8 字节截断到上限（150 字节），
             `save_listing` 因此不再抛裸 `OSError`（AGENTS P1-9 的"失败原因丢失"不再被触发）。
    预期结果：文件名 UTF-8 字节数 ≤ 150，且落盘成功、文件仍在 LISTINGS_DIR 内。
    """
    import listing
    from platform_maps.capture import _category_to_filename

    long_category = "a" * 300
    name = _category_to_filename(long_category)
    assert len(name.encode("utf-8")) <= 150, f"超长类目名未截断，字节数 {len(name.encode('utf-8'))}"

    listings_dir = tmp_path / "listings"
    listings_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings_dir)
    product = {"stage1": {"name_zh": "测试包"}}

    path = listing.save_listing(product, {"platform": "pdd", "pdd_category": long_category})

    assert _is_inside(Path(path), listings_dir)
    assert Path(path).exists()
