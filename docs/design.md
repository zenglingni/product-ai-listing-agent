# 优化设计说明书（design.md）

> 文档类型：SDD / 技术设计（Design）
> 版本：v1.0 · 日期：2027-01-02
> 上游：[spec.md](spec.md)、[AGENTS.md](AGENTS.md) §2 架构、§5 阶段 2/3
> 原则：**先行为不变地拆，再单点改逻辑**；任何逻辑变更单独成任务、单独有红→绿证据

---

## 1. 模块职责与目标结构

### 1.1 现状（实测）

```text
app.py (1802 行 / 26 函数) ── 直接调用 ──> ziduan / listing / llm / image_gen / video_gen / prompt* / platform_maps
```

问题：UI 渲染、流程编排、状态管理、第三方调用粘合全部堆在一个模块，最长函数 363 行。

### 1.2 目标结构（阶段 B 完成态 · 2027-01-02 目录重构后实测）

```text
src/app.py             # 仅入口：加载 .env + logging + 调用 ui.pipeline.main()
src/ui/
  __init__.py
  common.py            # 跨阶段共享：SRC_ROOT / MAPS_ROOT 常量 + 会话状态读写小工具
  pdd_form.py          # PDD 表单渲染（_render_pdd）
  pipeline.py          # page_config、导航、存档区、一键全流程编排
  sku_editor.py        # SKU 行编辑
  stage1.py .. stage5.py
src/legacy/            # 归档死代码，不删除，不参与覆盖率与质量门禁
  mapper.py  xj.py  grok.py  yunwugpt2.py
src/{config, ziduan, listing, llm, image_gen, video_gen, prompt*, }.py
src/platform_maps/     # capture.py + pdd/*.json（字段定义数据随代码一起放在 src 下）
```

**方向依赖（禁止反向）**：`src/app.py → ui/* → {ziduan, listing, llm, image_gen, video_gen, prompt*, platform_maps, config}`。
`ui/*` 之间只允许经 `ui.common` 共享，禁止 `ui.stage2` 导入 `ui.stage1`。

**路径口径**：`src` 是导入根（`pytest.ini: pythonpath = src`），模块名与重构前完全一致；
运行期产物目录（`output/`、`images/`）仍在仓库根，由 `listing.py` 以**相对 CWD** 定位，
故启动/测试时的工作目录必须是仓库根（`streamlit run src/app.py`）。

---

## 2. 阶段 A：数据一致性（前置，风险最低）

5 项缺陷的真值来源是契约层 [test_contract_product_json.py](../tests/contract/test_contract_product_json.py)：

- `ARCHIVE_ROW_KEYS = {color, sku_code, price, stock, composite}`
- `_row_schema(keys, stock_type)`：**`price` 在所有形态都是 `string`**；**`stock` 在内存/导出态为 `string`，存档态为 `integer`**
- `LISTING_SCHEMA.sku_matrix` 要求 `规格编码`/`单买价`/`拼单价`/`库存` 全为 `string`

### A-1 价格归一化（`price` 恒为字符串）

| 项 | 内容 |
| --- | --- |
| 证据 | `export_sku_rows` 只归一化 `stock`（[ziduan.py L311-L320](../src/ziduan.py#L311-L320)），`price` 原样透传 → 数字 89 落盘成 int，违反契约 |
| 修法 | 新增 `_normalize_price_str(value) -> str`：`None`→`""`；`str`→`strip()`（**不改变用户输入精度与格式**，如 `"89.00"` 保持）；`int/float`→`format(v, "g")` 去尾零；不可解析→`str(value)`。`export_sku_rows` 与 `load_product_base` 两处使用 |
| 影响 | 存档里 `price` 由 `89` 变 `"89"`；旧存档（int）读回时被归一化为 `"89"` |
| 契约 | 不变（契约本来就要求 string），属"代码向契约对齐" |
| 回滚 | 单文件回滚 `ziduan.py` + `listing.py` |

### A-2 库存类型还原（读回后恒为字符串）

| 项 | 内容 |
| --- | --- |
| 证据 | 存档 `stock` 是 int（契约允许），但 `load_product_base` 读回不还原 → 矩阵态 `stock` 变 int（[test_sku_matrix_consistency.py L257](../tests/data_consistency/test_sku_matrix_consistency.py#L257)），下游写进平台表单 `库存` 违反 `LISTING_SCHEMA` |
| 修法 | `load_product_base` 读回 `sku_rows` 后统一 `stock = "" if None else str(stock)`。**不改存档格式**，因此在读入边界收敛 |
| 契约 | 不变；旧存档（int）与手工编辑存档同路径修复 |
| 回滚 | 单文件回滚 `listing.py` |

### A-3 无第二轴时不再写空字符串键（BUG-5）

| 项 | 内容 |
| --- | --- |
| 证据 | [app.py L976-L985](../src/app.py#L976-L985) `axis2 = s1.get("sku_axis2_name","")`，无论 `has_ax2` 都把它当字典键 |
| 修法 | 仅在 `has_ax2` 为真时写 `axis2` 键；`has_ax2` 为假时规格行只含 `颜色/规格编码/单买价/拼单价/库存` |
| 影响 | 上架存档 `sku_matrix` 少一个 `"": ""` 脏键；`LISTING_SCHEMA` 的 `additionalProperties: true` 不受影响 |
| 风险 | 已有上架存档里的历史脏键**不回填、不迁移**（只停止新增），读回时仍会显示；若需清理须另开数据迁移任务 |
| 确认 | 属平台表单内容语义变更 → 实施前需人工确认（见 tasks B-0 检查点） |

### A-4 双轴货号唯一（追加第二轴后缀）

| 项 | 内容 |
| --- | --- |
| 证据 | `build_sku_matrix` 双轴分支复制源行 `sku_code`，4 行只有 2 个货号 |
| 修法 | 双轴分支生成 `f"{code}-{axis2}"`；`code` 为空则保持空串（不凭空造码） |
| 风险 | **业务规则变更**：改变上架表单 `规格编码` 内容，用户已有习惯/既有平台上架记录会与新规则不一致；测试注释亦写明"需另开任务并同步 UI 默认值" |
| 确认 | **必须人工确认**（风险边界：业务规则） |

### A-5 保存幂等

| 项 | 内容 |
| --- | --- |
| 证据 | 文件名只带秒级时间戳、无内容去重 → 反复保存产生多份内容相同存档 |
| 修法候选（二选一，需决策） | (a) **同秒覆盖**：文件名不变，同秒重复保存覆盖同一文件（改动最小，但跨秒仍重复）；(b) **内容指纹去重**：文件名追加 `product` 内容 sha256 前 8 位，内容相同则复用已有路径并 `saved_at` 更新（真正幂等，但改了文件命名规则） |
| 风险 | 改文件命名/数量语义，影响 `list_products` 列表与用户对"保存了几份"的预期 |
| 确认 | **必须人工确认**（存档落盘行为） |

---

## 3. 阶段 B：可维护性（行为不变）

### B-1 死代码归档（T2-3）

`platform_maps/mapper.py`（251 行，零引用）、`xj.py`（217）、`grok.py`（182）、`yunwugpt2.py`（49）移入 `legacy/`，**不删除**（AGENTS §9.1 决策）。

- 移动后必须验证：全仓无 `import mapper|xj|grok|yunwugpt2`；`ruff` 不把 `legacy/` 报错（在 `ruff.toml` 加 `exclude`）；`mypy`/覆盖率分母本就不含它们。
- `app.py` 中 `_render_capture_new` 重复定义（L732 / L1014）删除后一份 —— 需先确认两份**函数体是否完全一致**，不一致则保留差异并单独说明。

### B-2 日志与异常（T2-5）

- 新增 `logging`：各模块 `logger = logging.getLogger(__name__)`；`app.py` 入口 `logging.basicConfig(level=INFO, format=...)`。
- 替换范围（实测）：`image_gen.py` 24 处、`llm.py` 4 处业务 print、`video_gen.py` 1 处，共 **29 处**。
- **保留**：`llm.py` `__main__` 块 6 处（CLI 输出，`test_脚本入口读图识图并打印结果` 依赖它）。
- 纯 `pass` 5 处（`app.py` L138/L360/L665、`listing.py` L49/L131）改为"记录 warning + 明确注释为何可继续"。
- **测试同步**：`test_生图失败日志不打印密钥` 现用 `capsys`，改日志后 stdout 为空会让该用例变成空断言（等于降低验收标准）→ 必须改为 `caplog` 并在断言中保留"密钥不得出现在日志文本中"。

### B-3 app.py 拆分（T2-2，分 4 个原子步）

1. **B-3a** 新建 `ui/` 包与 `ui/common.py`，把跨阶段共享工具搬入；`app.py` 改为 `from ui.common import *` 等价的显式导入，其余不动 → 绿。
2. **B-3b** 搬 `render_stage1`（363 行）到 `ui/stage1.py`，并在其内部拆成 4 个子函数（每个 ≤120 行），**行为逐字不变**。
3. **B-3c** 搬 `stage2/stage3/stage4/stage5` + `pipeline` + `archive`。
4. **B-3d** `app.py` 只留入口；核对行数并回填 M-01/M-02/M-03。

**关键约束（来自测试事实）**：

- 组件层通过 `AppTest.from_file("app.py")` 驱动，不 `import app`、不对 `app.*` 打桩 → **搬函数安全**。
- 但 `tests/component/conftest.py` 用 `monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)` 关闭真实 sleep；因此 `ui/*` 里**必须**写成 `video_gen.POLL_INTERVAL`（模块属性访问），**禁止** `from video_gen import POLL_INTERVAL`（值拷贝会让补丁失效、单测变 5s×N）。
- `ui/*` 内部若需要 `st.session_state["product"]`，保持与现状完全一致的读写顺序（Streamlit 重跑语义对顺序敏感）。

---

## 4. 阶段 C：并发与轮询参数治理（技术债视角）

| ID | 现状证据 | 修法 | 契约 |
| --- | --- | --- | --- |
| C-1（T3-1） | 生图每 prompt 一条无上限线程（[image_gen.py L72-L77](../src/image_gen.py#L72-L77)、L332、L385） | 引入 `IMAGE_CONCURRENCY`（`config.py` 集中声明，默认 3），并发入口统一改用 `ThreadPoolExecutor(max_workers=N)`；保持**结果顺序 = 输入顺序**（现有 `urls[i]` 索引语义） | 公开签名不变 |
| C-2（T3-2） | 轮询硬编码 5s×120 次（[video_gen.py L22-L23](../src/video_gen.py#L22-L23)） | `POLL_INTERVAL`/`POLL_TIMEOUT` 从 `config` 读默认值，模块属性保留可打桩；`_poll` 返回 `{ok, reason, raw}` 并保留旧返回值适配层 | **改变 `_poll` 返回类型 → 需确认**；本阶段先只做参数外置（返回值不动） |
| C-3（T3-4） | `list_products` 每次 rerun 全量解析（[listing.py L41](../src/listing.py#L41)） | 目录索引缓存（`(path, mtime, size)` 为键），命中则不重新 `json.loads`；新增 `clear_index_cache()` 供测试与保存后失效 | 公开签名不变 |

> 本阶段不改 Streamlit 运行模型（T3-3 不做），不做结果指纹缓存（T3-7）、不改 `st.data_editor`（T3-5）、不做图片压缩策略（T3-6）。

---

## 5. 不可破坏的接口契约清单（AC-7 逐项核对用）

| 模块 | 函数 | 签名（不得变更） |
| --- | --- | --- |
| ziduan | `build_sku_matrix` | `(s1: dict) -> list[dict]` |
| ziduan | `export_sku_rows` / `load_sku_rows` / `make_sku_row` / `empty_product` / `export_product` / `load_product` / `safe_filename_segment` | 见源码 |
| listing | `save_product` / `list_products` / `load_product_base` / `save_listing` / `list_listings` | 见源码 |
| llm | `call_llm_json` / `call_llm_vision` / `_call` | 见源码 |
| image_gen | `generate_images` / `generate_shot_images` | 见源码 |
| video_gen | `create_video` / `poll_until_done` / `query_task` / `download_video` | 见源码 |
| app（对外） | 仅作为 Streamlit 入口文件路径 `app.py` 存在 | 文件路径不得变 |

存档 JSON 键集合（不得变）：`saved_at`、`stage1..stage5`、`stage1.sku_rows[].{color, sku_code, price, stock, composite}`、`stage5.premium_*`（保留兼容字段，不读不写）。

---

## 6. 风险与缓解

| 风险 | 概率 | 影响 | 缓解 |
| --- | --- | --- | --- |
| 拆分 `ui/` 过程中改变 Streamlit 执行顺序 → 组件层 70 条用例红 | 中 | 高 | 每步只做剪切粘贴，单步跑 `tests/component` + `tests/data_consistency`；红了立即回退该步 |
| `from video_gen import POLL_INTERVAL` 导致打桩失效、测试变慢到超时 | 中 | 高 | 设计层面禁止值导入；Code Review 用 Grep 检查 |
| 日志替换使 `capsys` 类安全用例变成空断言 | 高 | 中 | 同步改 `caplog`，并在提交信息中说明"断言强度不降" |
| 价格/库存归一化改变落盘值，导致契约层现有断言红 | 中 | 中 | 先跑契约层确认"本来就要求 string"，红即为缺陷暴露；逐条说明 |
| 货号后缀改变平台表单内容 | 高 | 中 | 标记为必须人工确认项，未确认不实施 |
| 无 GitHub 网络 → CI 无法验证 | 已发生 | 低 | 全程如实标注「未验证」，本地等价命令全量跑 |

---

## 7. 数据流（保持不变的唯一真相）

```text
UI 录入 → st.session_state["product"]
   ├─ 保存商品：listing.save_product ── ziduan.export_sku_rows（归一化边界）
   └─ 读回商品：listing.load_product_base ── 归一化边界（stock→str, price→str）
平台表单：build_sku_matrix(s1) → _render_pdd_sku → filled_form["sku_matrix"] → listing.save_listing
```

**归一化只允许发生在两个边界**：`export_sku_rows`（出内存）与 `load_product_base`（入内存）。中间层不得再做隐式类型转换，避免"三处各转一遍"的旧病。
