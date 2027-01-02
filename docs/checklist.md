# 测试基线体系验收清单（P0–P10）

> 文档类型：验收清单（Checklist）/ 测试基线单一事实来源
> 依据：[test-plan.md](test-plan.md)（计划 + 各阶段实测记录）、[AGENTS.md](AGENTS.md)（硬规则 §0、指标 §7.1、技术债看板 §9.2）
> 执行日期：2027-01-02 · 环境：macOS 26.6.2 arm64 / Python 3.12.12 / 10 核 / `.venv`
> 结论口径：**通过 / 失败 / 未验证**。未验证项必须写明原因；**禁止用估算值替代实测值**。
> **路径快照说明（2027-01-02 目录重构）**：本文正文中的 `app.py`、`ui/`、`platform_maps/` 等
> 均为重构前路径，现状见 [AGENTS.md §0.1 目录结构](AGENTS.md#01-目录结构2027-01-02-目录重构后先看这张映射表)；
> 搬迁后的实测数据（578 passed / 分母 A 99% / 分母 B 91%）以 CI 与本地复跑为准。

---

## 0. 一句话结论

**当前基线（2027-01-02「注释工程 + 文档对齐」轮次复测，本文档唯一事实来源）**：八层测试基线（L1 单元 / L2 组件 / L3 集成 / L4 契约 / L5 E2E / L6 数据一致性 / L7 性能 / L8 安全）已全部建成并落入仓库；全量 **592** 条用例（`.venv` 默认路径 **578 passed / 1 skipped / 11 deselected**，**12.78s**；带覆盖率采集 24.84s），分母 A **99%**（981 stmts / 4 miss / 302 branch / 4 partial）、分母 B **91%**（`app.py` + `ui/` 1343 stmts / 98 miss / 458 branch / 64 partial；其中 `app.py` 单独 89%）；`pytest -m perf` **11 passed / 0.84s**；`python3 -m pytest tests/e2e -m e2e -q` **3 passed / 9.81s**；死代理离线仍 **578 passed / 12.99s**；`ruff` / `mypy` / `compileall` 全绿；覆盖率门禁已进 CI。
**未达标 1 项**：C-7 分层配比（单元 294 : 集成 190 : 组件/E2E 73 = **4.0 : 2.6 : 1**，仍低于 6 : 3 : 1），未下调阈值，待人工决策（见 §5-1）。
P7 发现的 3 项安全高危（`platform` 参数路径穿越等）已在 P10 之后修复并完成红→绿验证（见 §8）。
**数值口径（2027-01-02 收敛）**：§1 阶段结论、§9 可维护性轮次、§10 并发/轮询/缓存轮次均为**带日期的历史快照**，其阶段性增量（158 → 221 → … → 592）保留原值用于追溯，**不再随代码演进改写**；**任何"当前值"一律以本节与 §2 指标表为准**。
**2027-01-02 变更**：Coze 工作流（功能已移除）整体下线（删 3 个模块 + 44 条用例），详见 §8-3；随后本轮补齐全仓中文注释（src 22 个生产文件 + legacy 4 个 + tests 31 个文件），逻辑零改动（AST 逐文件比对等价）。

---

## 1. 阶段结论（P0 → P10）

> 数值为**历史快照**（各阶段当时的实测），保留原值用于追溯；当前值见 §0 与 §2。

| Phase | 内容 | 结论 | 证据（命令 → 关键输出） |
| --- | --- | --- | --- |
| P0 基线采集 | 装 `pytest-cov`/`coverage`，补 `pytest.ini`，采集分母 A/B 真实基线 | **通过** | `pytest -q --cov=… --cov-branch` → 分母 A 1110 stmts / 564 miss / 50%；`app.py` 25%；`pytest -q` 仍 158 passed |
| P1 目录分层 | 11 个历史文件 `git mv` 到 `unit/ integration/ component/` | **通过** | 迁移前后均 **158 passed**；`compileall`/`ruff`/`mypy` 全绿 |
| P2 L1 单元 | 补 `listing`/`prompt_pdd`/`ziduan`/`prompt`/`capture` 边界与异常分支 | **通过** | 分母 A 55% → **63%**；158 → **221 passed** |
| P3 L4 契约 | 4 个契约文件 + 18 份脱敏样例（5 实测 / 13 代码假设，已标注） | **通过** | 221 → **322 passed**；`llm` 93%、`video_gen` 96%、`image_gen` 63%；变异验证（改样例 → 用例即刻红） |
| P4 L3 集成 | 5 个集成文件（仅 mock 最外层 `requests`/`time`） | **通过** | 分母 A 72% → **98%**；322 → **429 passed**；连跑两次无 flaky |
| P5 L2 组件 | 7 个 AppTest 文件（预置 `session_state` 命中各阶段分支） | **通过** | `app.py` 26% → **92%**；429 → **499 passed**；30.2s（≤120s） |
| P6 L6 数据一致性 | 往返逐字段 diff、SKU 矩阵不变量、旧 schema 迁移矩阵 | **通过**（发现 8 项缺陷） | 499 → **550 passed**；8 项真实数据缺陷已用 `test_已知缺陷_*` 固化 |
| P7 L8 安全合规 | 硬编码密钥/`.env` 泄露/异常泄密/路径穿越/上传边界/静默吞异常 | **通过**（发现 3 项高危） | 22 条用例、零新依赖、1.93s；platform 路径穿越已由 ARCH 独立复现 |
| P8 L7 性能基准 | 8 项基准 + `baseline.json` + 3.0/1.2 阈值门禁 | **通过** | `pytest -m perf` 0.76s；变异（插 `sleep(0.05)` → 1 failed）；默认 `pytest -q` 不受影响 |
| P9 L5 E2E | 真实浏览器 + 真实 Streamlit 进程 3 个场景 | **通过** | `python3 -m pytest tests/e2e -m e2e` → **3 passed in 10.7s**，连跑 4 次稳定，零付费调用、零仓库污染 |
| P10 收口 | 覆盖率门禁进 CI；AGENTS §7.1 改实测值；产出本清单 | **通过** | 本地按 YAML 原文整段复跑 **exit 0**（阈值抬高后 exit 1/2）；**CI 首跑 success**：[run 53246140601](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53246140601)（8 步全 success，≈98s） |

> P9 遗留 1 项未确认事项（真实浏览器下「阶段一快捷加载」是否覆盖带 `on_change` 字段）：AppTest 两条路径均未复现，**不登记为缺陷**，标注"待复核"（见 §5）。

---

## 2. 指标结论（C-1 ~ C-13）

| ID | 指标 | 目标 | 实测 | 结论 |
| --- | --- | --- | --- | --- |
| C-1 | 逻辑层行覆盖（分母 A） | ≥ 80% | **99%**（981 stmts / 4 miss；2027-01-02 注释工程轮次复测） | **通过** |
| C-2 | 逻辑层分支覆盖（分母 A） | ≥ 70% | **99%**（coverage 行+分支合并口径；302 分支中仅 4 个 partial） | **通过** |
| C-3 | 核心模块行覆盖（`ziduan`/`listing`/`video_gen`/`config` 逐一） | ≥ 90% | `ziduan` 99% / `listing` 98% / `video_gen` 100% / `config` 100% | **通过** |
| C-4 | UI 编排层行覆盖（`app.py`，AppTest 驱动） | ≥ 60% | **`app.py` 89%**（7 stmts / 0 miss）；门禁实际口径为分母 B（`app.py` + `ui/`）**91%**（1343 stmts / 98 miss） | **通过** |
| C-5 | 关键路径分支必测 | 100% 分支 | `ziduan`/`config`/`video_gen`/`image_gen` 的 partial branch 均为 **0** | **通过** |
| C-6 | 用例总数 | ≥ 240 | **592**（unit 193 + component 70 + integration 135 + contract 101 + e2e 3 + data_consistency 55 + perf 11 + security 24；默认路径 578 passed / 1 skipped / 11 deselected） | **通过** |
| C-7 | 分层配比（单元 : 集成 : 组件/E2E） | ≥ 6 : 3 : 1 | **294 : 190 : 73 = 4.0 : 2.6 : 1**（口径按 P10 决策：单元 = `unit` 193 + `contract` 101；集成 = `integration` 135 + `data_consistency` 55；组件/E2E = `component` 70 + `e2e` 3） | **失败**（口径已统一，仍差 6:3:1，见 §5-1） |
| C-8 | 全量执行时长（不含 E2E/perf） | ≤ 120s | **12.78s**（`pytest -q` 自报；带覆盖率采集 24.84s、死代理离线复跑 12.99s） | **通过** |
| C-9 | Flaky 率（连续全量） | 0 失败 | **0 失败**（本轮 4 次执行：常规 / 带覆盖率采集 / 死代理离线 / perf 单独，均 `578 passed, 1 skipped, 11 deselected`） | **通过** |
| C-10 | 离线可执行性 | 无凭证/无网络时 100% 通过 | 把 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 指向关闭端口 `127.0.0.1:9` 后仍 **578 passed**（12.99s） | **通过** |
| C-11 | 安全扫描高危项 | 0 High | **0 High**：原 3 项（`platform` 参数路径穿越写穿 `MAPS_DIR`/`LISTINGS_DIR`、反斜杠未中性化、超长类目名抛裸 `OSError`）已修复并有红→绿证据（见 §8）；硬编码密钥 0 命中、`.env` 未入库、异常不泄密 | **通过** |
| C-12 | 性能回归（p95/内存） | ≤ +20% 告警 | 8 项基准有 `baseline.json`（含 `recorded_at`/平台/Python/核数），阈值 `fail 3.0 / warn 1.2`；变异验证有效 | **通过** |
| C-13 | 覆盖率门禁 | 进 CI 且本地可复现 | CI **单个 step** 内串行：`pytest --cov=… --cov=app --cov-branch --cov-report=` → `coverage report --include=<分母 A> --fail-under=80` → `--include=app.py --fail-under=60`；按 YAML 原文覆写路径复跑 **exit 0**，把阈值抬到 101 / 99 后分别 **exit 1 / exit 2**（见 §6） | **通过** |

> 门禁环境兼容性：把 4 个 AI 密钥（`YUNWU_API_KEY`/`ARK_API_KEY`/`ZHIPU_API_KEY`/`PT_IMAGE_RELAY_URL`）全部置空以模拟 CI 无 `.env` 的环境，全量仍 **578 passed**（2027-01-02 复测），故门禁可直接在无凭证 CI 上执行。（原 7 个键中的 3 个 `COZE_*`（功能已移除）已随功能删除）

**覆盖率原始输出（分母 A，2027-01-02 注释工程轮次复测）**
```
Name                       Stmts   Miss Branch BrPart  Cover
config.py                     32      0     10      0   100%
image_gen.py                 234      1     78      1    99%
listing.py                   104      1     14      1    98%
llm.py                       141      1     40      1    99%
platform_maps/capture.py      40      0     10      0   100%
prompt.py                     37      0     22      0   100%
prompt_pdd.py                119      0     30      0   100%
prompt_video.py               14      0      2      0   100%
video_gen.py                  93      0     24      0   100%
ziduan.py                    167      1     72      1    99%
TOTAL                        981      4    302      4    99%
```

> 口径说明：分母 A 与 [test-plan.md](test-plan.md) §1.4/§1.7 保持一致，**由 12 个模块收敛为 10 个**（`coze_workflow` / `cozedaihuo`（功能已移除）随功能删除，2027-01-02）；
> `platform_maps/mapper.py`（零引用死代码）已移入 `src/legacy/`，仍不计分。
> 未覆盖的 4 行分别为 `image_gen` / `listing` / `llm` / `ziduan` 各 1 行的不可达兜底或防御分支（均为既有实现）。
> 分母 B 原始输出：`app.py + ui/*.py` 合计 **1343 stmts / 98 miss / 458 branch / 64 partial = 91%**（`ui/pipeline` 87%、`ui/stage1` 86% 相对偏低）。

---

## 3. 分层资产（八层落点）

| 层 | 目录 | 测试文件 | conftest | 用例数 | 执行方式 |
| --- | --- | --- | --- | --- | --- |
| L1 单元 | `tests/unit/` | 6 | — | 193 | 默认 |
| L2 组件 | `tests/component/` | 7 | 1 | 70 | 默认 |
| L3 集成 | `tests/integration/` | 9 | 1 | 135 | 默认 |
| L4 契约 | `tests/contract/` | 4 | — | 101 | 默认（样例 `tests/fixtures/` 18 份） |
| L5 E2E | `tests/e2e/` | 1 | 1 | 3 | `-m e2e`（系统 `python3` + playwright） |
| L6 数据一致性 | `tests/data_consistency/` | 3 | 1 | 55 | 默认 |
| L7 性能 | `tests/perf/` | 1 | 1 | 11 | `-m perf`（默认排除） |
| L8 安全 | `tests/security/` | 2 | — | 24 | 默认 |
| **合计** | — | **33** | **6** | **592** | — |

- 每层目录只放本层用例，**无混层**（对齐"每类测试独立对应专用测试文件"约束）。
- 打桩纪律（grep 核验）：集成层 monkeypatch 目标只有 `requests`/`time`；组件层只替换 provider 边界与落盘目录（`llm`/`video_gen`/`image_gen`/`listing`/`capture`/`config`），**无任何 `setattr(app, …)`**。
- **打桩必须"调用时读模块属性"**（2027-01-02 CI 失败教训）：`ui/*` 若写 `from config import missing_config`，函数对象在导入时即被绑定，`monkeypatch.setattr(config, "missing_config", …)` 静默失效。本机因存在 `.env` 而"碰巧绿"，CI 无 `.env` 才暴露。规则：被测试替换的函数/常量一律改成 `import config as _config` 后按 `_config.xxx` 调用；同时每条"某配置项无影响"的用例都应补一条反向断言（打桩成有影响时必须出现），否则只是环境侥幸。
- 零污染（`find output images platform_maps -newermt`）：P5/P6/P9 各阶段实测无新增文件。

---

## 4. 本基线期间发现的问题

| 编号 | 问题 | 处置 |
| --- | --- | --- |
| P1-12 | `export_product` 遇已上传 SKU 单图抛 `TypeError` | **已修复**（T1-1 发现 → 修复 → 103 passed 锁定） |
| P6 × 8 | `load_product_base` 对显式 `null` 不宽容、`_sku_image_count` 未清理、空 SKU key 写入存档、双轴 `sku_code` 重复、库存类型漂移、`price` 不归一化、重复保存不幂等 | **① ② ③ 已修复**（读取器容错 + 记录字段清理，见 §8-2）；其余 5 项仍固化待排期 |
| P7 × 3 | `platform` 参数路径穿越（写穿目录）、反斜杠未中性化、超长类目名抛裸 `OSError` | **已修复**（2027-01-02，见 §8；用例已由"锁定缺陷"改为"断言已修复"） |
| P9 × 1 | 「阶段一快捷加载覆盖 `on_change` 字段」 | AppTest 两条路径未复现，**不登记为缺陷**，待真实浏览器复核 |

---

## 5. 未达标 / 待人工决策

1. **C-7 分层配比未达标（单元 294 : 集成 190 : 组件/E2E 73 = 4.0 : 2.6 : 1，目标 6 : 3 : 1）**
   已按 2027-01-02 决策统一口径：**单元 = `unit` + `contract`**（契约层锁的是纯数据结构解析/序列化，不做跨模块串联、不落真实 I/O，性质同单元），**集成 = `integration` + `data_consistency`**，**组件/E2E = `component` + `e2e`**。
   随本轮补充的用例，配比由 3.5 : 2.5 : 1 抬到 **4.0 : 2.6 : 1**，**仍低于 6 : 3 : 1**。按组件/E2E 73 条等比折算（目标 438 : 219 : 73），达标还需单元层 **+144** 条、集成层 **+29** 条。
   **未下调阈值**。剩余处置二选一，需再决策：(a) 按上述差额补单元层用例；(b) 走评审改写 C-7 目标并记录偏离理由（本仓库覆盖率已达 99%，配比属"投资结构"指标）。
2. ~~**C-11 高危项未清零（3 项）**~~ → **已关闭（2027-01-02）**：3 项高危全部修复（`ziduan.safe_filename_segment` 统一中性化用户可控路径片段），对应用例由"锁定现状"翻转为"断言已修复"，详见 §8。
3. **P9 未确认事项**：真实浏览器下快捷加载是否覆盖 `on_change` 字段，需人工在浏览器复看一眼（无阻塞）。
4. **CI 首跑已确认**：run [53246140601](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53246140601)（commit `085fd78`）8 个步骤全 success，覆盖率门禁步骤 `Pytest + coverage gate` 通过，job 耗时 ≈98s → 计划中"CI 绿"这一退出条件已满足。
   备注：C-7 口径变更的文档回填提交在本清单定稿之后，会再触发一次 CI；本次已验证的是"门禁步骤本身可跑通且不误伤"。

---

## 6. 变更文件清单（P10）

| 文件 | 变更 |
| --- | --- |
| `checklist.md` | 新增（本文件） |
| `AGENTS.md` | §1.1 补覆盖率/性能/E2E 命令；§7.1 M-06/M-07 改实测值并新增 M-17 分层用例数；§9.2 补登 P8/P9/P10 |
| `.github/workflows/ci.yml` | 原 `Pytest` 步骤合并为 `Pytest + coverage gate`（一次采集、两条 `coverage report` 卡阈值：逻辑层 ≥80%、`app.py` ≥60%） |
| `docs/test-plan.md` | 新增 §1.13 P10 收口记录（实测值与结论） |

**本地等价复现（与 CI 的 step 完全同款，已在本地整段跑通）**

```bash
python -m pytest -q \
  --cov=ziduan --cov=listing --cov=config --cov=llm \
  --cov=image_gen --cov=video_gen \
  --cov=prompt --cov=prompt_pdd --cov=prompt_video \
  --cov=platform_maps.capture \
  --cov=app --cov-branch --cov-report=
python -m coverage report \
  --include="ziduan.py,listing.py,config.py,llm.py,image_gen.py,video_gen.py,prompt.py,prompt_pdd.py,prompt_video.py,platform_maps/capture.py" \
  --fail-under=80
python -m coverage report --include="app.py" --fail-under=60
```

> 说明：一次 `pytest` 同时采集逻辑层与 `app.py` 的覆盖率数据，再用两条 `coverage report` 分别卡阈值，
> 避免同一套用例在 CI 里跑三遍（原 `Pytest` 步骤已合并进该 step）。本地复跑时把 `python` 换成 `.venv/bin/python`。

**回滚**：本阶段只新增清单文件与 CI/文档配置，不触碰业务代码；回滚 = `git revert` 对应提交，测试用例与基线文件无需回退（它们只增加防线）。

---

## 7. 剩余风险

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 覆盖率门禁只覆盖逻辑层与 `app.py`，未覆盖 `platform_maps/mapper.py`（死代码） | 误以为全仓达标 | 已在 §2 口径中声明；T2-3 归档后自然消失 |
| 组件层用 AppTest 驱动，与真实浏览器行为存在差异 | 真实交互缺陷漏检 | 由 L5 E2E 补位；P9 已抓出"快捷加载"疑点待复核 |
| 契约层 18 份样例中 13 份为"代码假设"（无真实凭证） | provider 真实返回与假设不一致时仍可能漏 | 每份样例带 `_source` 标注；拿到真实响应后逐份替换 |
| 性能基准随机器变化 | CI 上可能误报 | 阈值 3.0 倍才失败、1.2 倍只告警；`baseline.json` 含机器信息，换机器需 `--perf-record` 重录 |
| E2E 依赖本机 playwright，未进 CI | 长期可能腐化 | D3 决策明确"本地/上线前跑"；CI 只跑 `-m "not e2e and not perf"` |

---

## 8. P10 之后的修复记录（安全高危，2027-01-02）

**修复对象（测试过程中发现的最严重缺陷）**：用户可控字符串未中性化就拼进落盘路径，可写穿目标目录；同源还有"超长名直接崩溃"。

| 子缺陷 | 触发输入 | 修复前 | 修复后 |
| --- | --- | --- | --- |
| capture 平台目录穿越 | `platform="../escaped"` | 落到 `MAPS_DIR` 同级的 `escaped/` | 落到 `MAPS_DIR/_escaped/`，`rglob` 断言仍在 `MAPS_DIR` 内 |
| save_listing 平台穿越 | 同上 | 落到 `LISTINGS_DIR` 之外 | 仍在 `LISTINGS_DIR` 内；JSON 的 `platform` 字段保留用户原值 |
| 类目反斜杠未中性化 | `..\..\evil` | Windows 下穿越 | 反斜杠→`_`，`PureWindowsPath.parts` 中无 `..` |
| 超长类目名 | 300 字符 | `write_text` 抛裸 `OSError` | 按 UTF-8 字节截断到 150，保存成功 |
| 商品名反斜杠（同源，本次新发现） | `..\..\evil` | 原先只替换了 `/` | 走同一条中性化链路，仍落在 `PRODUCTS_DIR` 内 |

**实现**：新增 `ziduan.safe_filename_segment(value, fallback, max_bytes)` 纯函数（5 条规则：`/`与`\`→`_`、删控制字符、去前导点、空值兜底、UTF-8 字节截断），三处落盘点统一改走它 —— `listing.save_product`（80 字节）、`listing.save_listing`（platform 40 / category 150）、`platform_maps.capture`（platform 40 / category 150，读写同源）。

**兼容性（红线：不破坏用户已录入数据）**：保留历史替换链，`_category_to_filename("箱包皮具/女包/男包 > 女包 > 手提包")` 仍等于既有文件名 `箱包皮具_女包_男包__女包__手提包`；仓库内既有 `platform_maps/pdd/*.json` 实测仍可读。

**验证证据（全部现场执行）**
- **CI**：[run 53247245361](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53247245361)（commit `181e514`）success，job ≈81s（含覆盖率门禁）
- `pytest -q` → **574 passed, 1 skipped, 11 deselected**（572 → 574：4 条"锁定缺陷"用例翻转为"断言已修复"，另新增 2 条）
- `pytest tests/security -q` → **24 passed**
- 变异验证：删掉 `replace("\\", "_")` 后安全层立即 **2 failed**（报错点名 `product_\..\evil_...json` 仍含反斜杠）；还原后 24 passed
- `ruff check .` → All checks passed；`mypy` → Success（2 files）
- 覆盖率门禁：分母 A **98%**（1150 stmts / 24 miss / 370 branch）、`ziduan`/`listing`/`capture` 三个改动文件均 **100%**、`app.py` 90%（分支口径）—— 两条阈值（80% / 60%）均通过
- 手工复核：`platform="../escaped"` + `pdd_category="../../evil"` → 落盘 `_escaped__.._evil_<ts>.json`，`resolve()` 在 `LISTINGS_DIR` 内

**未纳入本次修复（同文件域但不属"写穿目录"，仍按基线冻结）**：`image_gen._upload_image` 空地址静默返回 `None`（P1-6）、上传体积无上限（P3-2）、实拍图无条件外传（P3-1）—— 需产品决策，归 T5-2 / T5-3。

---

### 8-2. 第二个修复：存档读取器容错（"点一下就用不了"）

**现象（修复前实测）**：存档里放一份结构残缺但**能被列出**的 JSON（`stage2: null`、`sku_rows: null`，stage1 只有 `name_zh`），在阶段一点「📂 加载」后，下一次渲染直接抛
`KeyError: 'category'`（`app.py` 按 `s1["category"]` 下标取值）→ **整页堆栈、五阶段全部不可用**。
这条路径**没有 try/except**，所以坏档会让软件"加载一次就废"。

同源还有两处崩溃（函数级复现）：
- `listing.load_product_base({"stage1": null})` → `AttributeError: 'NoneType' object has no attribute 'get'`
- `ziduan.load_product('{"stage1": null}')` → `TypeError: 'NoneType' object is not subscriptable`（app 只捕获 `ValueError`，故同样打成堆栈）

**修复**
- [listing.load_product_base](file:///Users/zengzini/AIshop/product-ai-listing-agent/src/listing.py#L182-L234)：用 `ziduan.empty_product()` 的默认结构打底再覆盖存档值（缺键补默认）；`stage1`/`stage2` 为 `null`→空 dict、`sku_rows` 非列表→空列表、行非 dict→丢弃；同时补 pop `_sku_image_count`（与 `ziduan.load_product` 对称）；顶层非对象→可读 `ValueError`
- [ziduan.load_product](file:///Users/zengzini/AIshop/product-ai-listing-agent/src/ziduan.py#L554-L634)：`null` 视为"未填写"（保留默认结构），顶层非对象→可读 `ValueError`

**验证**
- `pytest -q` → **576 passed**（3 条"锁定缺陷"用例翻转为"断言已修复"，另新增 1 条 AppTest 级回归：残缺档加载后无 exception 且 `category` 回落 `""`）
- 变异验证：删掉 `EMPTY_PRODUCT` 默认值打底 → 该 AppTest 用例立刻失败，报错正是用户看到的 `KeyError: 'category'`；还原后全绿
- 手工 UI 复验（AppTest）：加载残缺档后 `exceptions: []`、`category: ''`
- `ruff` / `mypy` 绿

**仍保留的 5 项 P6 数据缺陷**（不阻断使用，属数据正确性）：空 SKU key 写入存档、双轴 `sku_code` 重复、库存类型漂移、`price` 不归一化、重复保存不幂等。

---

### 8-3. 第三个变更：Coze 工作流整体下线（功能已移除，2027-01-02）

**需求**：删除 Coze workflows 功能与代码（功能已移除），不影响其他功能，且整条软件流程仍要跑通。

**删除范围（决策已由用户确认）**
| 对象 | 处置 |
| --- | --- |
| `coze_workflow.py` / `cozedaihuo.py` / `coze_zhutu.py` | `git rm`（合计 -758 行；后者本就是被取代的死代码） |
| 阶段五「✨ 精品带货（15秒）」tab、`_render_premium_video()`、`premium_script` 状态机 | 删除；阶段五只剩普通带货单容器 |
| 一键流程的精品视频线程 | 删除，流程 **6 步 → 5 步**；普通视频改同线程内顺序调用 |
| `prompt_video` 的精品提示词与构建函数 | 删除（连同 `tests/unit/test_prompt_builders.py` 1 条） |
| `config.FEATURES`「带货视频（精品/Coze）」（功能已移除）组 | 删除（4 个必需键） |
| `.env.example` / `ruff.toml` / `ci.yml` 的 `--cov`、`--include` | 同步清理 |
| `ziduan.EMPTY_PRODUCT["stage5"]` 的 `premium_*` 3 个字段 | **保留但不读写**（旧存档兼容；`tests/contract` 契约断言不变） |

**用例变化**：576 → **532 passed**（-44：`test_coze_workflow_sse.py` 31 条整文件删除、精品组件用例 4 条、精品提示词 1 条、`_extract_urls` 7 条、`cozedaihuo` 中转保护 1 条），0 failed / 14 deselected。

**验证证据（全部现场执行）**
- `python -m pytest -q` → **532 passed, 14 deselected in 79.59s**（另 2 次连跑同样 0 失败，其中 1 次死代理离线）
- `ruff check .` → All checks passed；`mypy` → Success (2 files)；`compileall` 通过
- 覆盖率门禁：分母 A **99%**（890 stmts / 2 miss / 266 branch / 2 partial）、`app.py` **89%**（1210 stmts / 110 miss）—— 两条阈值（80% / 60%）均通过
- 流程可跑通：`tests/component/test_main_page.py::test_一键生成全流程跑通`（一键流程 5 步全链路）、`tests/component/test_stage5_render.py` 7 条（阶段五渲染 + 状态机）、`tests/component/test_main_page.py` 其余阶段渲染用例均绿
- 新增回归护栏：阶段五首条用例断言页面**不再出现任何精品/精致按钮**，防功能回潮

**已知边界**：本次环境未配置 Coze 密钥（功能已移除），精品带货链路在删除前本就不可用（P9 记录"精品带货未验证"），故无功能倒退；`premium_*` 字段为兼容保留，后续若要彻底移除需配 `SCHEMA_VERSION` 迁移（归 T2-4）。

---

## 9. 可维护性优化轮次验收（2027-01-02 · SDD 全流程）

> 规格：[spec.md](spec.md) · 设计：[design.md](design.md) · 任务：[tasks.md](tasks.md)
> 优化类型：可维护性 / 技术债治理（用户确认的唯一主攻类型）；量化口径沿用 AGENTS §7.1，阈值未下调。
> 本节数值为**历史快照**（该轮次当时的实测），当前值见 §0 与 §2。

### 9.1 前后对比（全部实测，命令可复现）

| 指标 | 优化前 | 优化后 | 结论 |
| --- | --- | --- | --- |
| `app.py` 行数（M-01） | 1,802 | **29** | ✅ 达标（≤200） |
| 最长函数（M-02） | 363（`render_stage1`） | **120**（`ui/pdd_form.py:_render_form_sections`）；**52/52 个函数 ≤120** | ✅ 达标 |
| 最大单文件（M-03） | 1,802（`app.py`） | **383**（`ui/pipeline.py`；全仓无 >400 文件） | ✅ 达标（≤400） |
| `print` 数（M-05） | 36 | **6**（仅 `llm.py` 的 `__main__` CLI 输出） | ✅ 业务路径归零 |
| 纯 `pass` except（M-05） | 5 | **0** | ✅ 达标 |
| 未使用 import（M-05） | 9 | **0**（`ruff` 全绿） | ✅ 达标 |
| 分母 A 覆盖率 | 99%（890 stmts / 2 miss） | **99%**（930 stmts / 4 miss） | ✅ 未下降 |
| 分母 B 覆盖率 | 89%（`app.py` 1,210 stmts） | **90%**（`app.py`+`ui/` 1,343 stmts / 103 miss） | ✅ 未下降（分母扩大后仍是 90%） |
| 用例总数 | 532 passed | **553 passed**（+21） | ✅ 只增不减 |
| 全量测试耗时 | 30.20s（同机同命令） | **12.07s / 12.16s / 12.16s**（3 次） | ✅ 实测缩短 ≈60% |
| `pytest -m perf` | 11 passed / 0.76s | **11 passed / 0.86s** | ✅ 阈值内（fail 3.0× / warn 1.2×） |
| P6 数据一致性缺陷 | 5 项 | **5 项全部收口**：价格归一化、库存类型、空键脏值、双轴货号唯一（A-4）、保存幂等（A-5 采纳同秒覆盖，跨秒重复定性为已知限制） | ✅ 达标 |

### 9.2 门禁复跑（与 CI step 完全同款）

```
pytest -q --cov=… --cov=app --cov=ui --cov-branch --cov-report=   → 551 passed, 1 skipped, 11 deselected in 23.41s
coverage report --include=<分母A 10 模块> --fail-under=80            → TOTAL 99%（922 stmts / 3 miss）exit 0
coverage report --include="app.py,ui/*.py" --fail-under=60          → TOTAL 90%（1280 stmts / 104 miss）exit 0
ruff check .                                                        → All checks passed
mypy                                                                → Success: no issues found in 2 source files
python -m compileall -q . -x '(...)'                                → 通过
```

> **分母 B 口径变更说明（必须显式记录）**：拆分把 1,273 行界面代码移入 `ui/`，若仍只统计 `app.py`（29 行），门禁就从"卡 1,210 行"变成"卡 29 行"，等于用搬文件的方式刷指标。因此把分母 B 扩为 `app.py + ui/*.py`，**阈值 60% 未动**，实测 90%——这是收紧而非放宽。

### 9.3 用例与断言强度的变更清单（无一条删除/跳过/放宽）

| 变更 | 说明 |
| --- | --- |
| `test_已知缺陷_价格为数字…` → `test_已修复_…` | A-1 修复后翻转断言，并新增旧档读回归一化用例 |
| `test_已知缺陷_存档读回的整数库存…` → `test_已修复_…` | A-2 修复后翻转，并**新增**"存档仍是 int"的断言（不改存档格式） |
| `test_已知缺陷_BUG5_…` → `test_已修复_BUG5_…` | A-3 修复后翻转，断言内存态与落盘均无空键 |
| `test_单轴_非法价格时拼单价回落为原值` | `None` 的期望值由 `None` 改为 `""`（契约要求字符串），参数组合与断言强度不变 |
| `test_生图失败日志不打印密钥` | `capsys` → `caplog`，避免改日志后变成空断言 |
| `PURE_PASS_BASELINE` | `{app.py:4, listing.py:2}` → `{}`（**加强**） |
| 安全层两条上传用例 | 扫描范围 `app.py` → `app.py + ui/*.py`（**扩大覆盖面**） |
| 新增 19 条用例 | 归一化边界 18 条（参数化）+ 旧档价格读回 1 条 |

### 9.4 未完成项与剩余风险（不粉饰）

| 项 | 现状 | 影响 | 后续 |
| --- | --- | --- | --- |
| ~~M-02 单函数 ≤120~~ | **已关闭（B-11）**：52 个函数全部 ≤120，最长 120 行 | — | 无需后续动作 |
| ~~M-03 单文件 ≤400~~ | **已关闭（B-10/B-11）**：最大 383 行，全仓无 >400 文件 | — | 无需后续动作 |
| A-4 双轴货号唯一 | **未实施**（业务规则变更，需人工确认） | 双轴商品上架时货号重复，平台可能拒收 | 待决策后红→绿实施 |
| A-5 保存幂等 | **未实施**（落盘语义变更，需人工确认） | 反复保存产生同内容多份存档 | 待决策 |
| T3-1 生图并发上限 | 未实施（本轮主攻类型为可维护性） | 12 张图仍会并发出 12 条线程 | 排入下一轮 |
| T3-2/T3-4 | 未实施 | 视频轮询仍最长 ≈600s、列表仍全量扫盘 | 排入下一轮 |
| CI 验证 | **未验证**：本机到 GitHub 无网络（`api.github.com` / `ssh.github.com:443` 均超时） | 无法确认远端绿灯 | 网络恢复后 push 并核对 run 结果 |
| `ui/` 覆盖率 85%~97% | `pipeline` 85%、`stage1` 86% 相对偏低 | 极端分支缺覆盖 | 随 M-02 拆分同步补用例 |

---

## 10. 并发 / 轮询 / 缓存优化验收（C-1 / C-2 / C-3，2027-01-02）

> 设计依据：[design.md §4](design.md) · 任务：tasks.md C-1~C-3 · 用户决策：主攻可维护性完成后继续这三项
> 本节数值为**历史快照**（该轮次当时的实测），当前值见 §0 与 §2。

### 10.1 改动与前后对比

| 项 | 改造前 | 改造后 | 判定 |
| --- | --- | --- | --- |
| 生图并发（M-09） | 每个 prompt 一条线程，**12 张 = 12 并发**，无上限 | `ThreadPoolExecutor(max_workers=IMAGE_CONCURRENCY)`，默认 **3**，可用环境变量覆盖 | ✅ 达标 |
| 结果顺序（C-1 副作用风险） | 线程 + 队列下标回填 | 保持不变：仍按 `results[item["index"]]` 回填，**乱序完成也按输入顺序输出** | ✅ 有专测锁定 |
| 单张失败语义 | 失败 → `None` 占位 | 不变（有专测：只影响失败那一张） | ✅ 未改变 |
| 视频轮询（M-10） | 硬编码 `5s × 120 次 ≈ 600s` | `config.VIDEO_POLL_INTERVAL / VIDEO_POLL_TIMEOUT`，**默认值不变**；`video_gen.POLL_INTERVAL` 仍是可打桩的模块级变量 | ⚠️ 部分改善（可配置，仍未后台化） |
| 存档列表 I/O（M-11） | 每次 rerun 全量 `json.loads` | 按 `(路径, st_mtime_ns, size)` 记忆化，写回自动失效、删档自动清条目 | ✅ 达标 |

### 10.2 性能对比（实测，40 份存档）

```text
旧实现（每次全量解析）      : 1.57 ms
新实现 · 真冷启动（清缓存）  : 1.75 ms   ← 首次必然要解析，且多了 stat/写缓存，略慢，如实记录
新实现 · 命中缓存（rerun）   : 0.41 ms
热路径加速比                : 3.9x（每次省 1.16 ms）
```

结论口径（避免夸大）：
- 这是**单次列表解析耗时**的实测，不是端到端时延；40 份存档时收益 ≈1.2ms/次，随存档数线性增长。
- **生图端到端耗时与 429 下降幅度无法验证**：本机没有真实 provider 流量与生产压测数据，只能证明"并发请求数被压到 ≤3"这一结构性事实。

### 10.3 用例强度（新增 19 条，无一条放宽既有断言）

| 层 | 文件 | 用例 |
| --- | --- | --- |
| 集成 | `tests/integration/test_image_concurrency.py` | 峰值并发=1 严格串行、上限=2 不超限且确实并行、乱序完成仍按输入顺序、单张失败不影响其余、默认值来自 config |
| 单元 | `tests/unit/test_config.py` | 三个常量默认值、`_env_int` 对 "abc"/空白/"0"/负数/合法值/未设置的处理、`video_gen` 打桩点仍有效 |
| 单元 | `tests/unit/test_product_io.py` | 命中缓存不重复解析、覆盖写回后自动失效、删档清缓存、`clear_index_cache` 强制重读、商品/上架两列表共用缓存互不干扰 |
| 单元 | `tests/unit/test_sku_matrix.py` | 补 A-4 `_compose_axis2_sku_code` 六个边界（ziduan 覆盖率回到 99%） |

### 10.4 门禁复跑

```
pytest -q 全量（含覆盖率采集）                                     → 572 passed, 1 skipped, 11 deselected
coverage report --include=<分母A 10 模块> --fail-under=80          → 99%（971 stmts / 4 miss）
coverage report --include="app.py,ui/*.py" --fail-under=60        → 90%（1343 stmts / 103 miss）
ruff check . / mypy / compileall                                  → 全绿
pytest -m perf                                                     → 11 passed
```

### 10.5 剩余风险

| 风险 | 说明 | 建议 |
| --- | --- | --- |
| 并发上限默认 3 是经验值 | 不同 provider 的限流阈值未知（未验证），3 也可能仍偏激进或过于保守 | 上线后按 429 比例调 `IMAGE_CONCURRENCY`，不在此臆造数值 |
| 真冷启动略慢 0.18ms | 首帧多了一次 `stat()` 与缓存写入 | 可接受（只发生一次），不为它加特例 |
| ~~`_JSON_CACHE` 无容量上限~~ | **已修复（C-5，2027-01-02）**：改为 LRU，上限 `config.INDEX_CACHE_MAX`（默认 512，环境变量可覆盖）。实测 600 份存档：旧实现缓存 600 条，新实现封顶 512。淘汰只丢副本，下次访问重新解析，结果不变 | 无需后续动作 |
| `_prune_cache` 曾用字符串前缀判断目录归属 | **已修复（C-5）**：改为 `Path(key).parent == directory` 精确比较。变异验证：旧实现对 `products` 与 `products_bak` 会误删后者条目，新实现正确保留 | 无需后续动作 |
| 视频仍阻塞会话 | M-10 只做了参数外置，未后台化（T3-3 不在本轮） | 下一轮评估后台任务化 |
| CI 未验证 | 本机到 GitHub 仍不通，提交只在本地 | 网络恢复后 push 并核对 run |
