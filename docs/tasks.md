# 优化任务清单（tasks.md）

> 文档类型：SDD / 原子任务拆解
> 版本：v1.0 · 日期：2027-01-02
> 上游：[spec.md](spec.md)、[design.md](design.md)
> 状态图例：`[ ]` 未开始 · `[~]` 进行中 · `[x]` 完成（含验证证据）· `[!]` 阻塞（等待人工确认）

## 0. 执行纪律

1. 一个原子任务 = 一个可独立验证的最小变更 = 一个提交。
2. 每个任务完成后必须跑：`pytest -q`（全绿）+ `ruff check .` + `mypy` + `compileall`。
3. 涉及覆盖率分母变化时，额外跑两条覆盖率门禁命令。
4. **跳过 / 删除 / 放宽既有用例 = 任务失败**，不接受"改测试让它过"。
5. 遇 `[!]` 阻塞项立刻停下汇报，不自行决定业务规则。

## 1. 进度总表

| ID | 任务 | 依赖 | 状态 |
| --- | --- | --- | --- |
| A-0 | 核对用例收集数差异（546 vs 544、1 skipped 来源） | — | `[x]` |
| A-1 | `price` 归一化为字符串（`export_sku_rows` + `load_product_base`） | A-0 | `[x]` |
| A-2 | `stock` 读回还原为字符串（`load_product_base`） | A-0 | `[x]` |
| A-3 | BUG-5：无第二轴时不写空字符串键 | A-1/A-2 | `[x]` |
| A-4 | 双轴货号唯一（追加第二轴后缀） | A-3 | `[!]` 待确认 |
| A-5 | 保存幂等（同秒覆盖 vs 内容指纹去重） | A-3 | `[!]` 待确认 |
| B-1 | 死代码移入 `legacy/`（mapper/xj/grok/yunwugpt2） | A-3 | `[x]` |
| B-2 | 删除 `_render_capture_new` 重复定义 | B-1 | `[x]` |
| B-3 | `print` → `logging`（29 处）；安全用例改 `caplog` | B-2 | `[x]` |
| B-4 | 纯 `pass` 5 处收敛为"记录 + 说明" | B-3 | `[x]` |
| B-5 | `ui/` 包 + `ui/common.py` 骨架（行为不变） | B-4 | `[x]` |
| B-6 | 搬 `render_stage1` → `ui/stage1.py` 并拆 4 子函数 | B-5 | `[x]` |
| B-7 | 搬 stage2/3/4/5 + pipeline + archive → `ui/` | B-6 | `[x]` |
| B-8 | `app.py` 收敛为入口；回填 M-01/M-02/M-03 | B-7 | `[x]` |
| C-1 | 生图并发上限 `IMAGE_CONCURRENCY`（默认 3） | B-8 | `[x]` |
| C-2 | 视频轮询参数从 `config` 读（返回类型不变） | C-1 | `[x]` |
| C-3 | `list_products` / `list_listings` 目录索引缓存 | C-2 | `[x]` |
| D-1 | 收口：全量测试 + 覆盖率门禁 + 性能对比报告 + 文档回填 | C-3 | `[x]` |

---

## A-0 核对用例收集数差异

- **动作**：用逐层 `--collect-only` 定位"546 vs 544、1 skipped"的来源，确认是 marker 过滤差异还是条件跳过。
- **验收**：能给出每条数字的出处，并把结论写进 [spec.md](spec.md) §1.1；不得留"未知"。
- **回滚**：无代码变更。

## A-1 `price` 归一化为字符串

- **红**：把 `test_已知缺陷_价格为数字时存档落盘仍为数字` 改为断言 `price` 恒为 `str`，先跑成红。
- **绿**：新增 `_normalize_price_str`，在 `export_sku_rows` 与 `load_product_base` 两端调用。
- **验收**：该用例转绿；契约层 `test_contract_product_json.py` 全绿；`pytest -q` 无新增失败；`"89.00"` 这类用户输入保持原样不被 `89.0` 污染。
- **回滚**：`git revert` 单个提交。

## A-2 `stock` 读回还原为字符串

- **红**：`test_已知缺陷_存档读回的整数库存使矩阵库存类型漂移` 改为断言读回后 `stock` 是 `"12"`。
- **绿**：`load_product_base` 读入边界统一 `str`。
- **验收**：该用例转绿；`LISTING_SCHEMA` 相关契约用例全绿；存档落盘仍是整数（契约要求，不许改）。

## A-3 BUG-5 空键

- **红**：`test_已知缺陷_BUG5…` 改为断言规格行**不含** `""` 键。
- **绿**：`_render_pdd_sku` 按 `has_ax2` 决定是否写 `axis2` 键。
- **验收**：该用例转绿；含第二轴的用例（4 行矩阵）仍写 `尺寸` 键；上架存档无 `"": ""`。
- **说明**：历史存档里的脏键不回填（见 design §2 A-3）。

## A-4 双轴货号唯一 `[!]`

- **待确认**：是否接受"`BAG-BLK-S` 式后缀"改变平台 `规格编码`。
- **若批准**：红→绿，同步 `ui/stage1` 货号默认值提示文案。

## A-5 保存幂等 `[!]`

- **待确认**：走 (a) 同秒覆盖 还是 (b) 内容指纹去重（design §2 A-5）。
- **若批准**：红→绿，并补"重复保存不新增文件"用例。

## B-1 死代码归档

- **动作**：`git mv` 4 个文件到 `legacy/`；`ruff.toml` 加 `exclude = ["legacy"]`；全仓确认零引用。
- **验收**：`grep -rn "import mapper\|import xj\|import grok\|import yunwugpt2"` 零命中；`pytest -q` 全绿；`ruff`/`mypy` exit 0。

## B-2 删除重复定义

- **动作**：对比 `app.py` L732 与 L1014 两份 `_render_capture_new`，若函数体一致则删后者，不一致则停下汇报。
- **验收**：`pytest -q` 全绿；`grep -c "def _render_capture_new" app.py` == 1。

## B-3 `print` → `logging`

- **动作**：`image_gen` 24 处、`llm` 4 处业务 print、`video_gen` 1 处改 `logger.info/warning/error`；保留 `llm.__main__` 6 处 CLI print。
- **同步**：`test_生图失败日志不打印密钥` 由 `capsys` 改 `caplog`，断言强度不降。
- **验收**：`grep -rn "^\s*print(" *.py` 仅剩 `llm.py __main__` 6 处；`pytest -q` 全绿。

## B-4 纯 `pass` 收敛

- **动作**：5 处改为 `logger.warning(...)` + 中文注释说明"为何可继续"。
- **验收**：多行正则 `except…: pass` 零命中；全绿。

## B-5 ~ B-8 `ui/` 拆分

- **B-5**：建 `ui/` + `ui/common.py`，搬共享工具，`app.py` 显式导入；`pytest tests/component tests/data_consistency` 全绿。
- **B-6**：搬 `render_stage1`，内部拆 4 子函数（各自 ≤120 行），**逐字不改进**逻辑；`app.py` 行数下降 ≥300。
- **B-7**：搬 stage2/3/4/5 + pipeline + archive；每搬一个阶段跑一次 `pytest tests/component`。
- **B-8**：`app.py` 仅留入口；记录 `wc -l` 与最长函数行数。
- **验收**：AC-5（行数递减）、AC-7（签名不变）、`pytest -q` 全绿、覆盖率不下降。

## C-1 生图并发上限

- **动作**：`config.py` 新增 `IMAGE_CONCURRENCY = int(os.getenv("IMAGE_CONCURRENCY", "3"))`；`image_gen` 3 处建线程改为 `ThreadPoolExecutor(max_workers=...)`，结果顺序 = 输入顺序。
- **验收**：新增用例断言"同时运行线程数 ≤ N"（用计数器打桩）；`pytest -m perf` 耗时增幅 ≤20%。

## C-2 轮询参数外置

- **动作**：`POLL_INTERVAL`/`POLL_TIMEOUT` 从 `config` 取默认；**保持模块属性可打桩**；`_poll` 返回类型不动。
- **验收**：`tests/component` 里 `monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)` 仍生效；全绿。

## C-3 目录索引缓存

- **动作**：`listing.list_products`/`list_listings` 加 `(path, mtime, size)` 键的内存缓存；`save_product`/`save_listing` 后失效；新增 `clear_index_cache()`。
- **验收**：新增用例断言"第二次调用不再 `json.loads`"（打桩计数）；存档变更后能读到新数据；`pytest -q` 全绿。

## D-1 收口

- **动作**：全量测试 + 两条覆盖率门禁 + `ruff`/`mypy`/`compileall`；`pytest -m perf` 前后对比表；回填 [checklist.md](../checklist.md)、[AGENTS.md](../AGENTS.md) §7.1/§9.2；提交。
- **验收**：AC-1 ~ AC-8 逐项给出 通过/失败/未验证。
- **如实标注**：`git push` 与 CI 若因无网络无法执行，写「未验证」并给出原因。
