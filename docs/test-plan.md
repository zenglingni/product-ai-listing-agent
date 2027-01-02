# 测试基线体系建设计划（v1.0 · 待确认）

> 文档类型：测试计划 / 基线建设 SSOT
> 适用仓库：`product-ai-listing-agent`
> 上游依据：[AGENTS.md](AGENTS.md)（阶段门禁、硬规则、技术债看板）
> 状态：**草案，待人工确认「§7 依赖与结构决策」后进入 Phase 0**
> 生成方式：只读静态盘点 + 本机实测命令（§1 每条均给出可复现命令），未执行任何新的业务代码
> **路径快照说明（2027-01-02 目录重构）**：正文中的 `app.py`、`ui/`、`platform_maps/` 等为重构前路径，
> 现状见 [AGENTS.md §0.1 目录结构](AGENTS.md#01-目录结构2027-01-02-目录重构后先看这张映射表)。
> **当前基线（2027-01-02「注释工程 + 文档对齐」轮次复测，本节优先于正文各阶段记录）**：
> 用例 **592** 条（unit 193 / component 70 / integration 135 / contract 101 / e2e 3 / data_consistency 55 / perf 11 / security 24）；
> `.venv` 默认路径 `578 passed, 1 skipped, 11 deselected`，**12.78s**；带覆盖率采集 24.84s；死代理离线 12.99s；
> `pytest -m perf` 11 passed / 0.84s；`python3 -m pytest tests/e2e -m e2e -q` 3 passed / 9.81s；
> 分母 A **99%**（981 stmts / 4 miss / 302 branch / 4 partial）、分母 B **91%**（1343 stmts / 98 miss / 458 branch / 64 partial）。
> 正文 §1~§8 为**带日期的历史阶段记录**（158 → 592 的增量），保留原值用于追溯，不再随代码演进改写。
> 当前值以本节与 [checklist.md](checklist.md) §0/§2 为准。

---

## 0. 本计划要解决的问题

当前仓库已有 158 条用例，但它们**混在同一层**（`tests/test_*.py` 平铺），且缺少四类关键能力：

1. 没有**覆盖率度量**（无法回答"基线是多少"）；
2. 没有**分层**（单元/集成/组件混放，同一文件里既有纯函数断言也有 HTTP 打桩）；
3. 没有**契约层**（provider 响应结构与代码假设之间无任何锁定）；
4. 没有**性能基准**与**安全合规**扫描（AGENTS §7.1 的 M-12/M-13 至今为"待采集"）。

后续任何优化（含 AGENTS §5 阶段 2~5 的重构）都需要一张"改坏了能立刻知道"的网。本计划先建网，再谈优化。

---

## 1. 现状盘点（基线，全部可复现）

### 1.1 规模与分布

| 项 | 现状 | 复现命令 |
| --- | --- | --- |
| 用例总数 | **158 passed** | `.venv/bin/python -m pytest -q` |
| 测试文件数 | 11 + 1 conftest | `ls tests/*.py` |
| 测试目录层级 | **单层平铺**，无分层目录 | — |
| pytest 配置 | **不存在**（无 `pytest.ini`/`pyproject.toml`/`setup.cfg`），无 marker、无 coverage 配置 | `ls pytest.ini pyproject.toml setup.cfg` |
| 覆盖率工具 | **未安装**（`pytest_cov MISSING`） | `.venv/bin/python -c "import pytest_cov"` |
| 浏览器自动化 | `.venv` 内**未安装** `playwright`（本机系统 Python 有 1.66.1 + chromium） | 同上 |
| JSON Schema | `jsonschema 4.26.0` 已安装，但为 streamlit **传递依赖**，`requirements-dev.txt` 未声明 | `.venv/bin/python -m pip list \| grep jsonschema` |
| CI | `compileall → ruff → mypy → pytest`，**无覆盖率门禁** | `.github/workflows/ci.yml` |

### 1.2 被测代码规模（覆盖率分母）

| 模块 | 行数 | 性质 | 现有测试落点 |
| --- | --- | --- | --- |
| `app.py` | 1802 | Streamlit UI + 流程编排 | `test_app_smoke.py`（3 条 AppTest） |
| `image_gen.py` | 397 | 生图 provider 降级链 | `test_image_gen_ark.py` |
| `ziduan.py` | 386 | 数据模型 / SKU 矩阵 / 序列化 | `test_sku_matrix.py`、`test_export_sku_rows.py` |
| `prompt_pdd.py` | 349 | PDD 提示词与表单 | `test_prompt_builders.py`（部分） |
| `llm.py` | 279 | 文本/识图 + 中转上传 | `test_llm_fake.py`、`test_relay_guard.py` |
| `grok.py` / `xj.py` / `yunwugpt2.py` | 217/182/49 | **孤立试验脚本（死代码，待 T2-3 归档）** | 无（不纳入分母） |
| `video_gen.py` | 167 | 视频提交/轮询/下载 | `test_video_gen.py` |
| `prompt.py` / `prompt_video.py` | 136/75 | 提示词构建 | `test_prompt_builders.py` |
| `listing.py` | 106 | 存档读写 | `test_product_io.py` |
| `config.py` | 74 | 配置声明 | `test_config.py` |

> 2027-01-02 变更：`coze_workflow.py` / `cozedaihuo.py` / `coze_zhutu.py` 已随功能下线删除（决策见 [checklist.md](checklist.md) §8-3），本表与分母 A 同步由 12 个模块收敛为 10 个。

### 1.3 现状 → 八层目标的缺口（Gap 表）

| 层 | 现状 | 缺口 |
| --- | --- | --- |
| L1 单元 | 部分（混在 `test_product_io`/`test_prompt_builders` 中） | 未分层；缺 `ziduan` 边界/异常矩阵、缺 `prompt_*` 全分支 |
| L2 组件 | 1 个文件 3 条（AppTest） | 未覆盖 stage1~stage5 各阶段"可渲染 + 关键控件存在" |
| L3 集成 | 部分（provider 单点 fake） | 缺"跨模块串联"（如 stage2 提示词 → LLM → stage3 表单） |
| L4 契约 | **0** | provider 响应结构、存档 JSON schema、平台字段 JSON 全部无锁定 |
| L5 E2E | 0（本次靠临时 Playwright 脚本） | 无仓内可复用 E2E 用例 |
| L6 数据一致性 | 部分（导出/恢复往返） | 缺"stage 键迁移、SKU 矩阵×行数、幂等保存、脏数据"矩阵 |
| L7 性能基准 | **0** | 无任何耗时/内存基线；AGENTS M-12/M-13 仍"待采集" |
| L8 安全合规 | **0** | 无密钥硬编码扫描、路径穿越、上传体积、依赖清单检查 |

---

### 1.4 P0 基线数据（2027-01-02 实测，覆盖 C-1~C-4）

命令：`.venv/bin/python -m pytest -q --cov=<模块…> --cov-branch --cov-report=term`（pytest-cov 7.1.0 / coverage 7.18.1）

| 模块 | Stmts | Miss | Branch | BrPart | 行+分支覆盖 |
| --- | --- | --- | --- | --- | --- |
| `config.py` | 19 | 0 | 8 | 0 | **100%** |
| `prompt_video.py` | 20 | 0 | 2 | 0 | **100%** |
| `prompt.py` | 37 | 0 | 22 | 1 | **98%** |
| `ziduan.py` | 114 | 5 | 42 | 3 | **95%** |
| `video_gen.py` | 90 | 21 | 24 | 7 | **74%** |
| `llm.py` | 139 | 36 | 40 | 4 | **73%** |
| `prompt_pdd.py` | 119 | 31 | 30 | 3 | **69%** |
| `listing.py` | 53 | 23 | 6 | 1 | **56%** |
| `image_gen.py` | 227 | 134 | 72 | 9 | **39%** |
| `coze_workflow.py` | 164 | 117 | 68 | 2 | **26%** |
| `platform_maps/capture.py` | 38 | 28 | 10 | 0 | **21%** |
| `cozedaihuo.py` | 90 | 73 | 36 | 2 | **15%** |
| `platform_maps/mapper.py` | 110 | 96 | 60 | 0 | **8%** |
| **逻辑层合计（分母 A）** | **1220** | **564** | **420** | **32** | **50%** |
| `app.py`（分母 B，AppTest 驱动） | 1293 | 951 | 472 | 53 | **25%** |

### 结论与差距

1. **C-1 目标 80% 当前 50%**，缺口 30 个百分点，主要来自四处：`coze_workflow`（117 未覆盖）、`image_gen`（134）、`platform_maps/mapper`（96）、`cozedaihuo`（73）——这四者合计 420 行未覆盖，占全部未覆盖的 74%。
2. 粗算：把 `coze_workflow`/`cozedaihuo`/`image_gen` 提到 80%、`listing` 90%、`prompt_pdd`/`llm` 85%、其余维持，逻辑层可达 **≈84%**，说明 80% 目标**可行但必须覆盖 Coze 两个模块**（当前 26%/15%），这正是 L3/L4 的活。
3. **已决策（2027-01-02，用户确认）**：`platform_maps/mapper.py` 为全仓库零引用的死代码（AGENTS §2.2 P2-1 / §9.2 已决定归档），**不计入覆盖率分母 A**。
   剔除后实测重算（`coverage report --omit="platform_maps/mapper.py"`）：分母 **1110 stmts / 468 miss / 360 branch / 32 partial → 基线 55%**。
   > 更正：本表初稿曾口算为 57.8%，实测为 **55%**，以实测为准（不采信估算值）。

---

### 1.5 P2 结果（L1 单元层，2027-01-02）

命令：`pytest -q --cov=<模块> --cov-branch --cov-report=term-missing` + `coverage report --omit="platform_maps/mapper.py"`

| 模块 | P0 基线 | P2 后 | 说明 |
| --- | --- | --- | --- |
| `listing.py` | 56% | **100%** | 补 `list_products`/`list_listings`/`load_product_base`/`save_listing` 全分支 |
| `prompt_pdd.py` | 69% | **100%** | 补表单分支、`build_xiangxitu_prompts` 补齐/重量/兜底 |
| `ziduan.py` | 95% | **100%** | 补 `make_sku_row`、双轴异常价、库存 `"0"`、图片列表不共享 |
| `prompt.py` | 98% | **100%** | 补空识图分支 |
| `platform_maps/capture.py` | 21% | **100%** | `MAPS_DIR` + `llm.call_llm_vision_json` 双打桩，**仓库 `platform_maps/` 零写入** |
| `config.py` / `prompt_video.py` | 100% | 100% | 维持 |
| **分母 A 合计** | **55%** | **63%** | 1110 stmts / 381 miss / 360 branch / 24 partial |

- 用例数：**158 → 221（+63）**；`ruff` / `mypy` 全绿。
- 只增不改：新增 859 行、删除 5 行，删除项全部为 import 行重写与 P0 阶段的 `_extract_video_url → extract_video_url` 重命名，**无任何既有断言被放宽或删除**。
- **踩坑记录（供 P10 复用）**：coverage 的 `--cov=` **不支持文件路径**（`--cov=platform_maps/capture.py` 会报 `module-not-imported` 且该模块静默消失），必须写成 `--cov=platform_maps.capture` 或 `--cov=platform_maps`。
- 剩余缺口（381 行）全部属于 P3/P4 范围：`image_gen` 134、`coze_workflow` 117、`cozedaihuo` 73、`llm` 36、`video_gen` 21。

---

### 1.6 P3 结果（L4 契约层，2027-01-02）

| 文件 | 用例数 | 锁定的契约 |
| --- | --- | --- |
| `tests/contract/test_contract_llm_responses.py` | 21 | OpenAI 兼容 `choices[0].message.content`、``` 围栏清洗、缺字段/`content=null`/顶层数组的降级行为、请求侧形态（纯字符串 / data URL 内联 / 超限压缩） |
| `tests/contract/test_contract_image_providers.py` | 30 | Ark `data[0].url`/`b64_json`、grsai `code==0`+`data.id`+轮询 `status`/`results[0].url`/`failure_reason`、云雾 generations 与 edits 双分支 |
| `tests/contract/test_contract_video_providers.py` | 30 | 智谱 `id`/`task_status`/`video_result[0].url`、云雾 `id`/`status`/`video_url`、`SUCCESS_STATUSES`/`FINAL_STATUSES`/`extract_video_url`、mp4 落盘 |
| `tests/contract/test_contract_product_json.py` | 20 | `EMPTY_PRODUCT` 五层键位（硬编码）、导出态/内存态/存档态三种 SKU 行形态、`save_product`/`save_listing` 落盘 schema |

- 脱敏样例 18 份（`tests/fixtures/`），全部带 `_source`：**5 份「实测脱敏」**（DeepSeek chat、Ark generations、智谱 generations + async-result）、**13 份「代码假设」**（grsai/云雾/FAIL 结构，docstring 已标"未验证（无真实凭证）"）。已核验样例中无真实域名与密钥。
- 覆盖：`llm` 73%→**93%**、`video_gen` 74%→**96%**、`image_gen` 39%→**63%**、`listing`/`ziduan` 维持 100%。
- 用例 221 → **322（+101）**；`ruff`/`mypy` 全绿；无 skip/xfail。
- 变异验证：篡改 `llm_chat_completions.json` 的 content、删除智谱 SUCCESS 的 `video_result` 后对应用例即刻失败。
- `image_gen` 剩余 82 行（`_upload_image`/`_upload_refs`/`_download`/`generate_images` 编排）属 L3 集成层职责，未在契约层硬凑。
- **契约差异记录**（易误解点）：`export_product` **不做**库存整数化（保留 UI 字符串），归一化只发生在 `export_sku_rows` 存档链路，两者已用不同 schema 分别锁定。

---

### 1.7 P4 结果（L3 集成层，2027-01-02）

新增 6 个文件（`tests/integration/`）：共享 `conftest.py`（假 HTTP 传输层：`FakeResp` 支持 `iter_lines`/`iter_content`、线程安全 `FakeHTTP` 按 URL 编排、未编排即 fail）+ 5 个测试文件。

| 文件 | 用例 | 覆盖的集成语义 |
| --- | --- | --- |
| `test_image_gen_fallback_chain.py` | 29 | Ark→云雾→grsai 降级顺序、空 key 跳过、banana 分支、参考图内联 vs 公网 URL、多提示词独立落盘 |
| `test_coze_workflow_sse.py` | 31 | SSE 多事件流、`done`/`error`、断流、`debug_url` 提取、图片/视频工作流差异 |
| `test_llm_relay_and_vision.py` | 20 | 中转上传（空地址可读报错、失败、无 URL）、`_to_data_url` 内联、vision 双分支、压缩 |
| `test_video_gen_two_providers.py` | 16 | 两 provider 提交/查询/下载串联、轮询超时、FAIL 分支 |
| `test_flow_stage2_to_stage3.py` | 11 | `build_stage2_prompt` → fake LLM → 字段解析；`build_pdd_form_prompt` → stage3 表单，仅 mock 最外层 HTTP |

| 模块 | P3 后 | P4 后 |
| --- | --- | --- |
| `image_gen.py` | 63% | **100%** |
| `coze_workflow.py` | 26% | **90%** |
| `cozedaihuo.py` | 15% | **94%** |
| `llm.py` | 93% | **99%** |
| `video_gen.py` | 96% | **100%** |
| **分母 A 合计** | 72% | **98%**（1110 stmts / 23 miss / 360 branch / 3 partial） |

- 用例 **322 → 429（+107）**；`ruff`/`mypy` 全绿；连跑两次均 429 passed，无 flaky。
- **纪律验证（grep 实测）**：`tests/integration/` 内的 monkeypatch 目标只有 `requests` 与 `time`，**没有任何内部函数被打桩**；配置通过 `monkeypatch.setattr(<module>, "<CONST>", ...)` 注入（符合 import 期读 env 的现状）。
- 剩余 23 行未覆盖的原因已逐条核实：`coze_workflow:340-372`、`cozedaihuo:150-160` 为 `python xxx.py` 脚本模式尾部（入口硬编码 Windows 路径，AGENTS P2-5）；`llm:161` 为循环后不可达的 `raise last_error`；另有 2 条 `collect()` 空列表分支弧。

---

### 1.8 P5 结果（L2 组件层，2027-01-02）

新增 7 个文件（`tests/component/`）：共享 `conftest.py` + `test_main_page.py` + `test_stage1~5_render.py`。

| 项 | P4 后 | P5 后 |
| --- | --- | --- |
| `app.py` 覆盖率（分母 B） | 26% | **92%**（1293 stmts / 107 miss） |
| 用例总数 | 429 | **499**（+70） |
| 全量执行时长 | 2.7s | **30.2s**（C-8 门限 120s，达标） |

- 技术路线：`AppTest.from_file("app.py")` + **预置 `session_state["product"]`** 命中各阶段渲染分支，再点击按钮驱动状态机（idle/running/done/failed）。
- **打桩边界已核验**（grep 全部 `monkeypatch.setattr`）：只替换 provider 边界与落盘目录 —— `llm` 20 处、`video_gen` 18、`image_gen` 7、`listing` 3（`PRODUCTS_DIR`/`LISTINGS_DIR`）、`cozedaihuo` 3、`capture` 3（`MAPS_DIR`）、`config` 1（`missing_config`）；**无任何 `setattr(app, ...)`**，`ziduan`/`prompt*` 逻辑真实执行。
- **零脏数据已核验**：`find output images platform_maps -newermt '-40 minutes'` 无新增文件；`git status` 只有 `tests/component/` 下 7 个新文件。
- 断言为具体值（如 `"请先在阶段一生成合成图" in warnings`、`s5["script_status"] == "done"`、`selected[0]["label"] == "棕色 参考图1"`）。
- 进程说明：本阶段执行中途发生网络中断，子代理回报丢失，上述数字由我**独立重跑**验证（`pytest -q` 499 passed / `--cov=app` 92% / `ruff` / `mypy` 全绿）。

---


### 1.9 P6 结果（L6 数据一致性层，2027-01-02）

新增 4 个文件（`tests/data_consistency/`）：共享 `conftest.py`（目录重定向、递归字段 diff、可控时钟、阶段三 AppTest）+ 3 个测试文件，共 **51 条用例**。

| 文件 | 用例 | 覆盖的不变量 |
| --- | --- | --- |
| `test_archive_roundtrip.py` | 11 | 保存→加载→再保存逐字段 diff 为空；`_image_count`/`_sku_image_count` 对称；连续保存幂等 |
| `test_sku_matrix_consistency.py` | 14 | 多轴笛卡尔积行数与单元格取值；导出态/内存态/存档态三形态字段映射 |
| `test_schema_migration.py` | 26 | 旧存档缺键/多键/显式 null/类型漂移下的读取行为 |

- 用例 499 → **550（+51）**；全量 31.3s（≤120s）；`ruff`/`mypy` 绿；`find output images platform_maps -newermt` 无新增文件。
- 断言灵敏度自检：删一字段 → `[('stage1/brand','','<missing>')]`；类型漂移 → `[('stage1/sku_rows[0]/stock',12,'12')]`。
- **发现 8 项真实数据缺陷**（已用 `test_已知缺陷_*` 锁定，详见 AGENTS §9.2 同日记录）。其中 3 项由我独立复现确认：

| 缺陷 | 独立复现结果 |
| --- | --- |
| `load_product_base` 对 `{"stage1": null}` / `sku_rows: null` 不宽容 | `AttributeError: 'NoneType' object has no attribute 'get'` / `TypeError: 'NoneType' object is not iterable` |
| `export_product` 不做类型归一化 | 输入 `price=89`(int) → 导出仍为 `int`，与存档 schema 要求字符串冲突 |
| 重复保存不幂等 | 同一商品跨秒保存 2 次 → 产生 2 份存档（`..._110933.json`、`..._110934.json`） |

- **能力缺口（非缺陷）**：仓库无 `SCHEMA_VERSION` 与迁移机制（AGENTS T2-4 未获批），本层只锁定当前"宽松读取"行为，未伪造迁移函数；T2-4 落地后对应用例应如期失败并改写。
- **2027-01-02 更新（已修复 3 项）**：① `load_product_base` 对显式 `null` 崩溃、② `_sku_image_count` 未清理、③ `load_product` 遇 `null` 崩溃，均已修复并用 AppTest 级回归锁定（残缺档加载后不再抛 `KeyError: 'category'`）；其余 5 项（空 SKU key、`sku_code` 重复、库存类型漂移、`price` 不归一化、重复保存不幂等）仍为已知缺陷。详见 [checklist.md](checklist.md) §8-2。

---

### 1.10 P7 结果（L8 安全合规层，2027-01-02）

新增 2 个文件、**22 条用例**（`tests/security/`），**零新依赖**（仅标准库 `ast`/`re`/`pathlib`/`subprocess`），单独执行 **1.93s**。

| 类别 | 结论 | 证据 |
| --- | --- | --- |
| 硬编码密钥 | **合规** | 5 条规则扫 51 个 `.py`，命中 0；`SECRET_BASELINE` 为空（无存量可冻结），机制支持按"文件+行号"精确冻结，同文件其它行仍会被拦 |
| `.env` 泄露 | **合规** | `.gitignore` 含 `.env` 与 `!.env.example`；`git ls-files` 中 `.env*` 仅 `.env.example` 且无凭据 |
| 异常泄密 | **合规** | 401 HTTPError、中转 500、Ark 失败日志三处均不含 api key 明文 |
| 类目名路径穿越 | **合规** | `../../evil`、`/etc/passwd` 被中性化为单段文件名 |
| **platform 参数路径穿越** | **已锁定缺陷** | `platform="../escaped"` 使 `capture_fields_from_image` 与 `save_listing` 实写穿出 `MAPS_DIR`/`LISTINGS_DIR`（ARCH 已独立复现，见下） |
| 反斜杠未中性化 | **已锁定缺陷** | `_category_to_filename("..\\..\\evil")` 原样返回，Windows 下 `parts` 含 `..` |
| 超长类目名 | **已锁定缺口** | 300 字符类目不截断，`save_listing` 抛裸 `OSError`（P1-9 失败原因丢失） |
| 上传体积 | **已知缺口** | `app.py` 6 处 `st.file_uploader` 均未传 `max_upload_size`；bytes 原样入 `session_state`（P3-2） |
| 第三方外传 | **已知缺口** | 配了中转地址后实拍图无条件 `files=` 外传，仓库无开关（P3-1）；对照 `llm._upload_to_relay` 空地址抛可读 `RuntimeError`，而 `image_gen._upload_image` 静默返回 `None`（P1-6） |
| 静默吞异常 | **按基线冻结** | 纯 `pass` 处理器实测 6 处（app 4、listing 2；原 9 处含 Coze 3 处，已随模块删除），只减不增（M-05 目标 0） |

- **扫描器反例验证**：注入含 `sk-XXXX…` 的假源码 → 命中 2 条规则；纯 `pass` 扫描器对假源码精确识别 `[3, 7]` 且不误报 `print(e)`/`raise`。证明扫描不是空转。
- **ARCH 独立复现（platform 穿越）**：
  ```
  capture_fields_from_image(b"...", platform="../escaped", ...) → 落盘 .../p7-/escaped/女包.json（越出 MAPS_DIR）
  save_listing(..., platform="../escaped") → 落盘 .../p7-/escaped_未知类目_111709.json（越出 LISTINGS_DIR）
  ```
  说明：验证脚本第一版判据写错（未 `resolve()` 且 LLM 打桩点错、误发一次真实请求），修正后结论如上。

---


### 1.11 P8 结果（L7 性能基准层，2027-01-02）

新增 `tests/perf/`（`conftest.py` + `test_benchmark_core.py` 11 条 + `baseline.json`），`pytest -m perf` 单独 **0.76s**；默认 `pytest -q` 显示 `572 passed, 11 deselected`，**不进 CI 默认路径**。

| 基准 | p50 (ms) | p95 (ms) |
| --- | --- | --- |
| `build_sku_matrix`（10×5=50 行） | 0.0199 | 0.0226 |
| `export_sku_rows`（50 行） | 0.0248 | 0.0284 |
| `export_product`+`load_product` 往返 | 0.896 | 0.995 |
| `build_stage2_prompt` | 0.0068 | 0.0069 |
| `build_pdd_form_prompt` | 0.0112 | 0.0128 |
| `build_xiangxitu_prompts`（12 张） | 0.0058 | 0.0062 |
| `load_product`（200 行） | 0.464 | 0.508 |
| `build_sku_matrix` 内存峰值 | — | **14.4 KB** |

- 阈值：`p95_ratio_fail=3.0` / `warn=1.2`（peak 同规则），对齐 C-12 的"≤+20% 告警"。
- 基线 `baseline.json` 由 `--perf-record` 实跑生成，`meta` 含 `recorded_at` / 平台 / Python 3.12.12 / 10 核，并写明"禁止手写数值"。
- 微秒级函数用 `inner=100~300` 批量化，避免 p95 被调度噪声主导。
- **变异验证**：测量里插入 `time.sleep(0.05)` → `1 failed`（`p95 55.12 是基线的 2397 倍，超过 3.0 阈值`），已还原，`grep sleep tests/perf/` 仅剩注释。
- **偏离说明（需知会）**：`pytest_addoption` 无法在 `tests/perf/conftest.py` 生效（该目录不在 `testpaths` 初始锚点，会报 `unrecognized arguments`），故在 `tests/conftest.py` 增加 **24 行**（docstring 说明 + 仅声明选项，无逻辑），逻辑仍全部在 `tests/perf/conftest.py`。

---


### 1.12 P9 结果（L5 E2E 层，2027-01-02）

新增 `tests/e2e/`（`conftest.py` + `test_e2e_full_flow.py` 3 条），**默认不跑**（`pytest.ini` 排除 `e2e` 标记，D3 决策）。

| 场景 | 耗时 | 验证点 |
| --- | --- | --- |
| 冷启动与五阶段导航 | 1.9s | 页面可达、五阶段可进入、无 `st.exception` 渲染块 |
| 阶段一录入后保存并重新加载 | 4.3~4.7s | 真实浏览器写入 → `<tmp>/output/products/product_*.json` 出现 → 加载回显 |
| 配置缺失时给出可见提示 | 1.3s | "检测到 N 项 AI 服务未配置" 横幅可见且不阻断渲染 |

- 合计 **3 passed in 10.7s**（连跑 4 次稳定）；全程零付费 provider 调用。
- **运行方式（两套环境）**：测试进程用系统 `python3 -m pytest tests/e2e -m e2e`（有 playwright+chromium）；被驱动
  的应用用 `.venv/bin/python -m streamlit run src/app.py`（有 streamlit 依赖；2027-01-02 目录重构后入口在 src/）。
- **零脏数据**：以 `cwd=tmp_path` 启动（`listing.PRODUCTS_DIR` 是相对 CWD），`find output images -newermt` 无新增；`ps` 确认无残留 streamlit（匹配到的 2 个进程属于另一项目 `src/streamlit_app.py`，已运行 18h+）。
- 端口动态 `bind(0)` 获取，teardown `terminate → wait(10) → kill` 并断言端口释放。
- `.venv` 下默认路径表现为 `572 passed, 1 skipped, 11 deselected`（1 skipped 来自 conftest 的 `importorskip`，因为 `.venv` 无 playwright）。

**未确认事项（重要）**：子代理报告「阶段一快捷『📂 加载』后带 `on_change` 的字段被旧控件值覆盖，加载后 `name_zh` 变空」。**ARCH 用 AppTest 两次独立复现均未成立**：
```
场景 A（未编辑直接加载）：内存 name_zh = 'E2E测试女包'，控件 s1_name_zh = 'E2E测试女包'，判定字段丢失 = False
场景 B（先手输旧名称再加载）：内存 name_zh = 'E2E测试女包'，控件同步更新，判定被旧值覆盖 = False
```
故该问题**暂不登记为缺陷**，标注为"真实浏览器下待复核"；E2E 用例已改为经顶部「✅ 加载商品」路径断言回显，SKU 行回显留在快捷加载路径断言。

---

### 1.13 P10 结果（收口，2027-01-02）

| 项 | 实测 | 结论 |
| --- | --- | --- |
| 分母 A 行+分支覆盖 | **98%**（1129 stmts / 23 miss / 364 branch / 3 partial） | C-1 ≥80%、C-2 ≥70% 达标 |
| `app.py` 覆盖 | **92%** 行（1293/106）；带分支同源数据 **90%**（门禁用此口径） | C-4 ≥60% 达标 |
| 核心模块（C-3） | `ziduan`/`listing`/`video_gen`/`config` 均 **100%** | 达标 |
| 用例总数（C-6） | **590**（默认 576 passed + perf 11 + e2e 3）；默认路径 `576 passed, 1 skipped, 11 deselected` | 达标（≥240） |
| 全量时长（C-8） | **33.02s**（`time -p` real 33.56s） | 达标（≤120s） |
| Flaky 率（C-9） | 连续 **10 次**全量，10/10 `572 passed`，**0 失败** | 达标 |
| 离线（C-10） | `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY=127.0.0.1:9`（关闭端口）下仍 572 passed（35.54s） | 达标 |
| 分层用例数 | 单元 163 / 组件 74 / 集成 162 / 契约 101 / E2E 3 / 数据一致性 52 / 性能 11 / 安全 24 | 见 C-7 偏离 |
| 覆盖率门禁（C-13） | CI 由一条 step 完成：`pytest --cov=… --cov=app --cov-branch --cov-report=` → `coverage report --include=<分母A> --fail-under=80` → `coverage report --include=app.py --fail-under=60` | 达标 |

**门禁双向验证**（本地实测）：正常阈值下 `pytest exit 0` / gateA `exit 0` / gateB `exit 0`；把阈值抬到 `--fail-under=101`（分母 A）与 `--fail-under=99`（app.py）后分别 `exit 1` / `exit 2`，证明门禁不是空转。阈值取**计划目标值 80/60**（而非实测 98/90），避免门禁随基线漂移而变脆。

**未达标 1 项（未下调阈值，待人工决策）**
1. **C-7 分层配比**：按 P10 决策统一口径（单元 = `unit` + `contract`；集成 = `integration` + `data_consistency`；组件/E2E = `component` + `e2e`，用例未动）后为 单元 264 : 集成 213 : 组件/E2E 76 = **3.5 : 2.8 : 1**，目标 6 : 3 : 1，**仍未达标**。等比折算补齐需单元 +192、集成 +15；补用例或改写目标需再决策。

**P10 之后的修复**：P7 的 3 项安全高危（`platform` 参数路径穿越 / 反斜杠未中性化 / 超长类目名抛裸 `OSError`）已修复 —— 新增 `ziduan.safe_filename_segment()` 并在三处落盘点统一使用，`tests/security/` 对应用例由"锁定缺陷"翻转为"断言已修复"，572 → **574 passed**。**C-11 由失败转为通过**（0 High）。详见 [checklist.md](checklist.md) §8。

**交付**：仓库根目录 `checklist.md`（P0–P10 逐条 通过/失败/未验证 + C-1~C-13 实测值 + 剩余风险）。

**P10 之后（2027-01-02）基线回填：Coze 功能下线**（评估详见 [checklist.md](checklist.md) §8-3）

| 项 | 变更后实测 | 说明 |
| --- | --- | --- |
| 分母 A | **99%**（890 stmts / 2 miss / 266 branch / 2 partial） | 模块数 12 → 10（删 `coze_workflow`/`cozedaihuo`） |
| `app.py` | **89%**（1210 stmts / 110 miss） | 删除精品视频渲染与一键流程精品线程 |
| 用例总数 | **546**（默认 532 passed + perf 11 + e2e 3） | -44 条：`test_coze_workflow_sse.py` 31 + 精品用例 4 + 精品提示词 1 + `_extract_urls` 7 + 中转保护 1 |
| 默认路径 | `532 passed, 14 deselected` / **79.59s** | 3 次连跑 0 失败（含 1 次死代理离线） |
| 分层用例数 | 单元 155 / 组件 70 / 集成 130 / 契约 101 / E2E 3 / 数据一致性 52 / 性能 11 / 安全 24 | C-7 口径 256 : 182 : 73 = **3.5 : 2.5 : 1**（仍未达标，未下调阈值） |

> 门禁阈值（分母 A ≥80% / `app.py` ≥60%）未改动；§1.4 的 P0 基线表按历史记录保留，其中 Coze 两模块行已失效。

---


## 2. 目标与验收标准（对齐行业通用口径）

### 2.1 覆盖率口径定义（必须先定义分母，否则 80% 不可达）

行业通用做法是把"难以单测的 UI 编排层"交给组件/E2E 覆盖，单测覆盖率只对逻辑层计分。本计划采用：

- **分母 A（逻辑层，计入覆盖率门禁）**：`ziduan.py`、`listing.py`、`config.py`、`llm.py`、`image_gen.py`、`video_gen.py`、`prompt*.py`、`platform_maps/capture.py`
  　**不含** `platform_maps/mapper.py`（全仓库零引用死代码，决策见 §1.4-3）
- **分母 B（UI 编排层，单独计分）**：`app.py` —— 只做组件层（AppTest）覆盖统计，阈值另设
- **排除**：`grok.py`、`xj.py`、`yunwugpt2.py`（AGENTS §3.3 P2-1 已判定死代码，T2-3 归档）、`re/my-video/**`；`coze_zhutu.py` 已于 2027-01-02 删除

### 2.2 阈值表（本项目验收标准）

> 说明：以下为业界常用区间在本项目的取值。**未逐条核对某公司公开文档**，如你方有内部门禁数值，按其覆盖本节即可。

| ID | 指标 | 定义 | 目标 | 当前 |
| --- | --- | --- | --- | --- |
| C-1 | 逻辑层行覆盖 | 分母 A 的 line coverage | **≥ 80%** | 未测（Phase 0 采集） |
| C-2 | 逻辑层分支覆盖 | 分母 A 的 branch coverage | **≥ 70%** | 未测 |
| C-3 | 核心模块行覆盖 | `ziduan`/`listing`/`video_gen`/`config` 逐一 | **≥ 90%** | 未测 |
| C-4 | UI 编排层行覆盖 | `app.py`（AppTest 驱动） | **≥ 60%** | 未测 |
| C-5 | 关键路径必测 | 存档保存/恢复、SKU 矩阵、生图降级链、视频轮询分支、配置 fail-fast | **100% 分支** | 部分 |
| C-6 | 用例总数 | `pytest --collect-only` | **≥ 240** | 158 |
| C-7 | 分层配比 | 单元 : 集成 : 组件/E2E | **≥ 6 : 3 : 1** | 未分层 |
| C-8 | 全量执行时长 | `pytest -q`（不含 E2E） | **≤ 120s** | 1.5s（无重测试） |
| C-9 | Flaky 率 | 连续 10 次全量执行失败次数 | **0** | 待测 |
| C-10 | 离线可执行性 | 无凭证、无网络时全量通过（E2E/perf 标记跳过） | **100%** | 已满足 |
| C-11 | 安全扫描 | 高危项（硬编码密钥/路径穿越/无界上传） | **0 High** | 未扫描 |
| C-12 | 性能回归 | 关键纯函数 p95 相对基线劣化 | **≤ +20% 告警** | 无基线 |

### 2.3 每层的验收标准（DoD）

| 层 | DoD |
| --- | --- |
| L1 单元 | 每个公共函数 ≥ 1 正常 + 1 边界 + 1 异常；分支覆盖达标；零网络零文件副作用（tmp_path/monkeypatch） |
| L2 组件 | 每个 stage 至少 1 条"可渲染 + 关键控件存在 + 无 exception"；含空数据/满数据两态 |
| L3 集成 | 每条用例串联 ≥ 2 个真实模块（仅 mock 最外层 HTTP）；断言最终产物而非中间调用 |
| L4 契约 | provider 真实响应样例（脱敏后入库）驱动解析；字段缺失/类型漂移必须显式失败 |
| L5 E2E | 真实浏览器 + 真实 Streamlit；1 个最小商品走完 stage1→5；产物落盘可验证 |
| L6 数据一致性 | 存档往返前后逐字段相等；旧 schema 可读；重复保存幂等 |
| L7 性能 | 每项基准有 baseline 文件，超阈值即失败；结果可追溯（机器/版本） |
| L8 安全 | 每条规则有正例与反例；高危规则命中即失败 |

---

## 3. 八层测试架构设计

### 3.1 目录与命名（决策点，见 §7-D1）

```
tests/
├── conftest.py                  # 共享 fixture（临时存档目录、样例 product、脱敏 provider 响应）
├── unit/                        # L1 单元：纯函数/数据模型，无 I/O
│   ├── test_ziduan_matrix.py
│   ├── test_ziduan_serialize.py
│   ├── test_listing_io.py
│   ├── test_config_declare.py
│   ├── test_prompt_stage2.py
│   ├── test_prompt_pdd_form.py
│   └── test_prompt_video_parse.py
├── component/                   # L2 组件：Streamlit AppTest 渲染层
│   ├── test_stage1_render.py
│   ├── test_stage2_render.py
│   ├── test_stage3_render.py
│   ├── test_stage4_render.py
│   └── test_stage5_render.py
├── integration/                 # L3 集成：跨模块串联，仅 mock 最外层
│   ├── test_flow_stage2_to_stage3.py
│   ├── test_image_gen_fallback_chain.py
│   ├── test_video_gen_two_providers.py
│   └── test_llm_relay_and_vision.py
├── contract/                    # L4 契约：响应结构 / JSON schema
│   ├── test_contract_llm_responses.py
│   ├── test_contract_image_providers.py
│   ├── test_contract_video_providers.py
│   └── test_contract_product_json.py
├── e2e/                         # L5 端到端（标记 e2e，默认跳过）
│   ├── conftest.py              # 起停 streamlit + Playwright
│   └── test_e2e_full_flow.py
├── data_consistency/            # L6 数据一致性
│   ├── test_archive_roundtrip.py
│   ├── test_sku_matrix_consistency.py
│   └── test_schema_migration.py
├── perf/                        # L7 性能基准（标记 perf，默认跳过）
│   ├── conftest.py
│   └── test_benchmark_core.py
└── security/                    # L8 安全合规
    ├── test_secrets_and_paths.py
    └── test_input_boundaries.py
```

### 3.2 各层清单与预估用例数

| 层 | 文件数 | 预估用例 | 关键验证点 | 依赖 |
| --- | --- | --- | --- | --- |
| L1 单元 | 7 | ~95（含迁移现有 ~80） | SKU 矩阵组合、库存归一化、序列化丢字段、提示词分支拼接 | 无 |
| L2 组件 | 5 | ~15 | 5 个 stage 空态/满态渲染、关键控件存在、无 exception | streamlit（已有） |
| L3 集成 | 4 | ~28 | 生图三级降级、视频两 provider、识图内联/中转、stage2→3 串联 | 无（fake HTTP） |
| L4 契约 | 4 | ~24 | LLM/生图/视频响应结构、存档 JSON schema、平台字段 JSON | jsonschema（见 §7-D2） |
| L5 E2E | 1 | 3 | 最小商品全链路、保存上架不崩溃、视频产物落盘 | playwright（见 §7-D3） |
| L6 数据一致性 | 3 | ~20 | 往返逐字段相等、旧存档可读、重复保存幂等 | 无 |
| L7 性能 | 1 | ~8 | 构建器/SKU 矩阵/序列化 p95、内存增长 | 无（stdlib `time`/`tracemalloc`） |
| L8 安全 | 2 | ~12 | 密钥硬编码、路径穿越、上传体积、`except: pass` 增量 | 无（stdlib `ast`/`re`） |
| **合计** | **27** | **≈ 205 新增** | — | — |

> 与 C-6（总数 ≥240）的关系：158 现有 + 205 新增 − 迁移时去重/合并的重复项 ≈ 300+，达标。

---

## 4. 执行阶段与顺序（严格串行，每阶段停下汇报）

| Phase | 内容 | 退出条件（全部满足才进下一阶段） |
| --- | --- | --- |
| **P0 基线采集** | 装覆盖率工具 → 跑一次 `--cov` 记录 4 个模块的真实基线；补 `pytest.ini`（markers/testpaths/addopts） | 基线数据落盘；`pytest -q` 仍 158 passed；给出 C-1~C-4 的当前值 |
| **P1 目录分层** | 按 §3.1 迁移现有 11 个文件到 `unit/`、`integration/`；**只移动不改断言** | 迁移前后用例数与通过数一致（158 → 158）；`git mv` 可追溯 |
| **P2 L1 单元** | 新增 7 个单元文件 | 单元层行覆盖 ≥80%、分支 ≥70%；C-3 核心模块 ≥90% |
| **P3 L4 契约** | 新增 4 个契约文件 + 脱敏响应样例入库 | 4 个 provider/存档 schema 均有正反例；schema 漂移必失败 |
| **P4 L3 集成** | 新增 4 个集成文件（吸收现有 provider fake 用例） | 每条用例串联 ≥2 模块；降级链/轮询分支 100% 覆盖 |
| **P5 L2 组件** | 新增 5 个 AppTest 文件 | `app.py` 行覆盖 ≥60%；5 个 stage 空/满态均通过 |
| **P6 L6 数据一致性** | 新增 3 个文件 | 往返相等、旧 schema 可读、幂等三项全绿 |
| **P7 L8 安全合规** | 新增 2 个文件 | 0 High；每条规则正反例齐备 |
| **P8 L7 性能基准** | 新增 1 个文件 + baseline 文件 | 8 项基准可复跑；阈值断言生效（变异验证） |
| **P9 L5 E2E** | 新增 e2e 目录（默认 `-m "not e2e"` 跳过） | 本地跑通 3 个场景；CI 不因缺浏览器失败 |
| **P10 收口** | 覆盖率门禁进 CI；更新 AGENTS §7.1 指标为实测值 | CI 绿；C-1~C-12 全部有实测值；产出 checklist.md |

> **P10 已完成（2027-01-02）**：门禁与实测值见 §1.13，逐条结论见 [checklist.md](checklist.md)。

**执行纪律**
1. 每 Phase 结束：贴命令 + 输出，给出「通过 / 失败 / 未验证」三项结论，然后停下等你确认；
2. 任一层出现**无法自证的断言**（如"该阈值是否合理"）→ 立即暂停提问，不自行降低阈值；
3. 任何 Phase 都不得修改业务代码。若某处确实不可测（如 `app.py` 内联长任务），只记录为"需重构项"，不顺手改。

---

## 5. 与现有资产的衔接（不做重复劳动）

| 现有文件 | 迁移去向 | 处理方式 |
| --- | --- | --- |
| `test_sku_matrix.py`、`test_export_sku_rows.py` | `unit/` | 原样移动 |
| `test_product_io.py`、`test_platform_maps.py` | `unit/` | 原样移动（含往返断言的部分，P6 会加强） |
| `test_prompt_builders.py` | `unit/` | 拆分到 3 个 prompt 文件（P2） |
| `test_llm_fake.py`、`test_relay_guard.py` | `integration/` | 原样移动 |
| `test_image_gen_ark.py`、`test_video_gen.py` | `integration/` | 原样移动 |
| `test_config.py` | `unit/` | 原样移动 |
| `test_app_smoke.py` | `component/` | 原样移动并扩展为 5 个 stage |

> **P1 已完成（2027-01-02）**：上表 11 个文件已按 §3.1 迁移到 `tests/unit|integration|component/`，用 `git mv` 保留历史；唯一代码改动是 `test_app_smoke.py` 的 `parents[1] → parents[2]`（层级变化导致的路径修正）。迁移前后均为 **158 passed**，`compileall`/`ruff`/`mypy` 全绿。

---

## 6. 风险与回滚

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 迁移目录后 `ruff`/`mypy`/CI 路径失效 | CI 红 | P1 后立即跑 CI 等价命令；`ruff.toml` 的 per-file-ignores 需同步路径 |
| 覆盖率门禁上线即红（app.py 拉低整体） | 阻塞后续开发 | 采用 §2.1 分母分层，`app.py` 单独计分 |
| E2E 依赖浏览器，CI 装包慢/失败 | CI 不稳定 | E2E 默认 `-m "not e2e"`；CI 只跑标记外的用例（见 §7-D3） |
| 性能阈值定得过紧 | 误报 | 首次只记录 baseline 不设卡；第二轮起设 +20% 告警 |
| 契约样例含真实 token/URL | 泄密 | 样例一律脱敏（URL 换 `https://cdn.example/...`，key 换 `sk-***`） |
| 新增依赖未获批 | 违反仓库硬规则 | 见 §7，未获批不安装 |

**回滚**：全流程按 Phase 打 tag（`test-baseline-P{n}`）；目录迁移用 `git mv` 保留历史；`pytest.ini` 与 CI 改动可单独 revert。

---

## 7. 依赖与结构决策（**需要你确认，未确认不执行 P0**）

### D1 分层方式

- **主方案（推荐）**：按层建目录（§3.1）。优点：一屏看清层级、marker 与目录一致、便于 CI 分层跑；缺点：一次 `git mv` 改动 11 个路径。
- 备选：保持平铺，用文件名前缀 `test_unit_*` / `test_integration_*`。优点：零路径变更；缺点：层与层仍混在同一目录，`ruff` per-file-ignores 与 CI 分层都更别扭。
- 取舍：你要求"每类独立、不混合"，目录方案更能长期守住这条约束。

### D2 依赖（每条都需批准，仓库硬规则 §0-3）

| 依赖 | 用途 | 必要性 | 备选 |
| --- | --- | --- | --- |
| `pytest-cov==7.0.0`（+ `coverage`） | 覆盖率度量与门禁 | **强必要**，否则 C-1~C-5 无法落地 | 手写 `trace`，精度与分支覆盖均不可靠 |
| `jsonschema==4.26.0`（显式声明） | L4 契约校验 | 必要（已随 streamlit 装在环境里，仅补声明） | 手写字段校验，代码量翻倍 |
| `playwright==1.66.1`（+ chromium） | L5 E2E | 可选（本机已可用，只是未进 `.venv`） | AppTest + 手工脚本，覆盖不了真实浏览器与线程行为 |
| `bandit` / `pip-audit` | L8 安全扫描 | 可选 | stdlib `ast` 手写规则（够覆盖本项目高危项） |

**建议**：批准前两项（pytest-cov、jsonschema 声明），后两项走"零新依赖"路线（E2E 用本机 playwright 单独跑并标记跳过；安全用 stdlib 手写）。这样 CI 零新增安装成本，同时达标 C-1~C-11。

### D3 E2E 在 CI 中的定位

- **主方案（推荐）**：E2E 标记 `@pytest.mark.e2e`，CI 只跑 `-m "not e2e"`；E2E 在本地/上线前手动跑，结果记录到 AGENTS §9.2。
- 备选：CI 里加 `playwright install --with-deps chromium`（约 100MB，单次约 +60~90s）。好处是全自动，代价是 CI 变重且更易 flaky。

### D4 是否允许为可测性做最小重构

当前 `app.py` 阶段五的轮询逻辑内联在 UI 函数里，只能靠 AppTest 间接覆盖。是否允许把它抽成纯函数（如 `poll_video_tasks()`）以便单测？

- **主方案（推荐）**：本基线阶段**不重构**，只用 AppTest 覆盖，重构需求记录为待办（归入 AGENTS T2-2）。
- 备选：允许最小抽取，换取 C-4 更高覆盖与更稳的单测。

---

## 8. 交付物清单

1. `pytest.ini`（markers、testpaths、`-m "not e2e and not perf"` 默认策略）
2. `tests/` 八层目录 + 27 个专用测试文件（§3.2）
3. `tests/fixtures/` 脱敏 provider 响应样例（JSON）
4. `tests/perf/baseline.json` 性能基线
5. `checklist.md`（P0~P10 逐条 通过/失败/未验证）
6. `AGENTS.md` §7.1 指标表更新（把"待采集"替换为实测值）
7. CI 增加覆盖率门禁步骤

---

## 9. 立即需要你决定的 4 件事（**已确认 2027-01-02：D1 目录分层 / D2 仅批准 pytest-cov+jsonschema / D3 E2E 不进 CI / D4 本阶段不重构**）

| 编号 | 决策 | 我的建议 |
| --- | --- | --- |
| D1 | 目录分层 vs 文件名前缀 | 目录分层 |
| D2 | 是否批准 `pytest-cov` + `jsonschema` 显式声明 | 批准这两项，其余零新依赖 |
| D3 | E2E 是否进 CI | 不进 CI，标记跳过，本地/上线前跑 |
| D4 | 是否为可测性重构 `app.py` | 本阶段不重构 |

确认后我按 P0 → P10 逐阶段执行，每阶段结束停下汇报，绝不跳步。
