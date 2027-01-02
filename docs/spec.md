# 优化规格说明书（spec.md）

> 文档类型：SDD / 优化任务规格（Spec）
> 版本：v1.0 · 日期：2027-01-02
> 上游依据：[AGENTS.md](AGENTS.md) §0 硬规则、§3 问题清单、§5 阶段 2/3、§7.1 指标、§9.2 技术债看板
> 下游：[design.md](design.md)、[tasks.md](tasks.md)、[test-plan.md](test-plan.md)
> 生成方式：只读静态盘点 + 本机实测命令；**所有数字均为实测，未使用估算值**
> **数值时效**：本规格是 2027-01-02「可维护性优化轮次」的正式规格，正文数字为该轮次开始时的基线与目标；
> **当前基线见 [checklist.md](checklist.md) §0/§2**（用例 592、分母 A 99%、分母 B 91%），两者不冲突。

---

## 0. 六维度定调（2027-01-02 用户确认）

| 维度 | 决策 |
| --- | --- |
| 优化类型 | **可维护性 / 技术债治理**（主攻，唯一选定类型） |
| 优化对象 | `app.py` 分层解耦、死代码归档、日志与异常处理、SKU 数据链路契约一致性、生图/轮询并发参数 |
| 量化目标 | **沿用 AGENTS §7.1 M-01~M-17 现有口径**；覆盖率门禁 80 / 60 阈值不下调；不新增未经评审的指标 |
| 不可破坏行为 | 存档 JSON 键结构（`stage1..stage5`，含保留的 `premium_*` 兼容字段）、`ziduan.EMPTY_PRODUCT` 契约、provider 请求/响应字段约定、平台字段映射结果、用户已有存档可读 |
| 约束 | `.env` / `output/` / `images/` / `platform_maps/*.json` 禁改；不新增依赖；`requirements.txt` 未锁版本不在本次范围；无生产环境与停机窗口；当前环境到 GitHub 无网络，CI 只能标注「未验证」 |
| 风险边界 | **可自动执行**：新增测试、拆函数/拆文件、内部函数改名、日志替换、死代码移入 `legacy/`。**必须人工确认**：存档 JSON 结构、模块对外函数签名、依赖、CI 阈值变更、平台表单内容语义 |

---

## 1. 实测基线（2027-01-02，本轮复跑）

```text
.venv/bin/python -m pytest -q --cov=... --cov=app --cov-branch --cov-report=
→ 532 passed, 1 skipped, 11 deselected in 63.44s
```

| 指标 | 实测值 | 命令 |
| --- | --- | --- |
| 用例总数 | **546**（默认执行 532，perf 11 / e2e 3 默认排除） | `pytest --collect-only` |
| 分层用例 | unit 155 / contract 101 / integration 130 / component 70 / data_consistency 52 / security 24 / perf 11 / e2e 3 | 逐层 `--collect-only` |
| 逻辑层覆盖率（分母 A，10 模块） | **99%**（890 stmts / 2 miss / 266 branch / 2 partial） | `coverage report --include=<分母A>` |
| `app.py` 覆盖率 | **89%**（1210 stmts / 110 miss / 442 branch / 60 partial） | `coverage report --include=app.py` |
| `app.py` 规模 | **1802 行 / 26 函数** | `wc -l` + AST |
| 最长函数 | `render_stage1` **363 行**；`main` 282、`render_stage4` 211、`_render_pdd` 198、`render_stage2` 193 | AST 扫描 |
| 全仓 Python 规模 | 13 文件 / 4690 行 | `wc -l` |
| `print` 当日志 | **36 处**（`llm` 10 / `image_gen` 24 / `video_gen` 1 / `mapper` 1）；不含 `tests/perf` 2 处 | Grep `^\s*print\(` |
| 纯 `pass` 吞异常 | **5 处**（`app.py` L138/L360/L665、`listing.py` L49/L131） | 多行正则 `except…: pass` |

### 1.1 与早前记录的差异（必须显式说明，不静默修改）

| 项 | 早前记录 | 本轮实测 | 说明 |
| --- | --- | --- | --- |
| 用例执行结果 | `532 passed, 14 deselected` | `532 passed, 1 skipped, 11 deselected` | **已定位（A-0）**：差异源于解释器不同，不是用例增减，见下方 §1.2 |
| 纯 `pass` | 6 处 | 5 处 | 随 Coze 模块删除减少 1 处 |
| `print` | 36 处 | 36 处 | 一致（含死代码 `mapper.py` 1 处） |

### 1.2 用例数 543 / 546 / 544 三个数字的出处（A-0 结案）

| 数字 | 来源 | 含义 |
| --- | --- | --- |
| **543** | `.venv/bin/python -m pytest --collect-only -m ""` | 仓库真实用例总数 = 532（默认层）+ 11（perf）；**e2e 3 条在 `.venv` 下不进入收集** |
| **546** | `python3 -m pytest --collect-only`（系统解释器） | 系统 `python3` 装了 playwright + chromium，e2e 3 条被正常收集 → 543 + 3 |
| **544** | `532 passed + 1 skipped + 11 deselected` | 其中 `1 skipped` 不是用例，而是 `tests/e2e/conftest.py:32` 的**模块级 skip**记录（`.venv` 缺 playwright 时整体跳过 e2e 包）；532 + 11 = 543 才是用例数 |

结论：**用例总数 543（默认 532 / perf 11；e2e 3 条需系统 `python3` 才能收集）**，早前记录的 546 是系统解释器口径，两者不矛盾，也不存在用例丢失。
后续所有任务统一以 `.venv/bin/python` 口径（532 passed / 1 skipped(conftest) / 11 deselected）作为回归基线。

---

## 2. 目标（对齐 AGENTS §7.1，不新增指标）

| ID | 指标 | 基线 | 目标 | 达成判据 |
| --- | --- | --- | --- | --- |
| M-01 | `app.py` 行数 | 1802 | ≤ 600（阶段 B 分步推进的第一里程碑；AGENTS 终值 ≤200 需再经一轮迭代） | `wc -l app.py` |
| M-02 | 最长函数行数 | 363 | ≤ 120 | AST 扫描 |
| M-03 | 单文件行数 | 1802 | ≤ 600 | `wc -l` |
| M-05 | `print` 数 / 纯 `pass` 数 | 36 / 5 | 0 / 0 | Grep |
| M-06 | 逻辑层覆盖率 | 99% | ≥ 99%（不许下降） | `coverage report` 门禁 80 |
| M-07 | `app.py` 覆盖率 | 89% | ≥ 89%（不许下降） | `coverage report` 门禁 60 |
| M-17 | 分层用例数 | 546 | ≥ 546（只增不减） | `--collect-only` |
| 新增 | 数据一致性缺陷（P6 遗留） | 5 项 | 0 项 | 对应 `test_已知缺陷_*` 翻转为「断言已修复」 |
| C-7 | 分层配比 | 3.5 : 2.5 : 1 | 维持现状，**不下调目标**，本次不主动补单元用例（用户已选「可维护性」为唯一主攻类型） | — |

> **不做**：不追求 M-01 一步到 ≤200（属重写级变更，违反「小步可回滚」硬要求）；C-7 不在本次范围。

---

## 3. 范围边界

### 3.1 做（In Scope）

1. **阶段 A · 数据一致性**：P6 遗留 5 项缺陷（价格归一化、库存类型、空键、货号重复、保存幂等）。
2. **阶段 B · 可维护性**：死代码归档（`platform_maps/mapper.py`、`xj.py`、`grok.py`、`yunwugpt2.py`）、删除重复定义、清理未用 import、`print` → `logging`、纯 `pass` 收敛、`app.py` 按阶段拆分到 `ui/` 包。
3. **阶段 C · 并发参数治理**（从技术债角度，非压测型性能优化）：生图并发上限可配置、视频轮询参数可配置且返回结构化结果、存档列表加目录索引缓存。

### 3.2 不做（Out of Scope）

- 不修改 `.env`、`output/`、`images/`、`platform_maps/*.json`（AGENTS §0-5 红线）。
- 不新增/升级依赖；不改 `requirements.txt` 版本约束。
- 不改 store 的 JSON 键结构；不改 provider 请求/响应字段；不改平台表单字段名。
- 不引入异步框架、不改 Streamlit 运行模型（不做后台任务进程化，T3-3 不在本次）。
- 不删除任何既有测试用例、不跳过、不降低门禁阈值。
- 不做 C-7 分层配比补用例；不做 T2-4 的 `stage3.platforms` 键泛化（属存档结构变更，需单独评审）。
- 不触碰 `re/my-video/`。

---

## 4. 可观察验收条件（AC）

| ID | 验收条件（可命令验证） |
| --- | --- |
| AC-1 | `pytest -q` 全绿，且 passed 数 ≥ 532；不得出现 skipped 增加换来的绿 |
| AC-2 | 逻辑层覆盖率 ≥ 99%、`app.py` ≥ 89%，两条门禁命令 exit 0 |
| AC-3 | `ruff check .`、`mypy`、`python -m compileall -q .` 三者 exit 0 |
| AC-4 | 每个数据一致性缺陷修复前后各有一条红→绿证据（先写失败断言，再修，再绿） |
| AC-5 | `app.py` 行数、最长函数行数逐任务递减，记录在 [tasks.md](tasks.md) 进度表 |
| AC-6 | `print` 计数归零、纯 `pass` 归零（Grep 可验） |
| AC-7 | 公开函数签名清单（[design.md](design.md) §4）逐项对比无变化；存档 JSON 键集合无变化 |
| AC-8 | 非确定性行为（生图并发、轮询）改造后，`pytest -m perf` 仍全绿且耗时增幅 ≤ 20% |

---

## 5. 非功能约束

1. **每步可回滚**：一个原子任务一个提交，提交信息 `type(scope): subject`。
2. **行为不变优先**：阶段 B 的拆分必须是「剪切+粘贴+改导入」，不夹带逻辑修改；任何逻辑修改单独成任务。
3. **测试先行**：阶段 A 每项先补/改特征测试使其变红，再改代码使其变绿。
4. **诚实标注**：CI 因无网络无法验证的结论一律写「未验证」，不得写「通过」。
5. **中文注释**：新增/修改代码与测试必须写中文注释，说明场景、验证点、预期结果。
