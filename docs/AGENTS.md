# AGENTS.md — product-ai-listing-studio 架构与优化执行手册

> 文档类型：SDD 主索引 / 优化工作单一事实来源（SSOT）
> 版本：v1.0 · 生成方式：全仓库只读静态分析 + 依赖与 API 签名核验（未做端到端运行，原因见 §8.2）
> 适用范围：本仓库全部 Python 模块（2027-01-02 起位于 `src/`）、`src/platform_maps/`、`re/my-video/`
> 阅读者：人类工程师与 AI 编码代理。**任何 AI 代理在本仓库动手前必须先读完本文档。**

---

## 0. 给 AI 代理的强制约定（先读这节）

1. **先读后写**：改任何文件前先读该文件与本文档对应章节；禁止凭猜测修改接口签名。
2. **不扩大范围**：只做当前阶段 `tasks` 中列出的原子任务；禁止"顺手"重构、重命名、格式化无关代码。
3. **不改依赖**：升级/新增依赖必须先在本文档 §8 提"决策请求"并由人确认；`requirements.txt` 当前**未锁定版本**，在 P1 完成前禁止随意改动。
4. **测试即完成定义**：任何逻辑变更必须附带可运行验证。最低门槛见 §7.3。
5. **禁止触碰**：`.env`、`output/`、`images/`、`platform_maps/*.json`（已录入的平台字段定义视为用户数据）、`re/my-video/node_modules/`。
6. **禁止编造**：不确定的 API、模型名、限额一律标注 `未验证`，不得写入代码。
7. **不声称未执行的验证**：未运行过的测试/构建不得报告为通过。
8. **提交粒度**：一个原子任务一个提交；提交信息用 `type(scope): subject`（`feat|fix|refactor|test|docs|chore`）。
9. **提 PR 前自查**：§7.4 的 Checklist 全绿，否则不算完成。
10. **注释即交付物**：生产代码必须有中文模块 docstring（职责 + 设计约束/边界），公共函数写 `Args / Returns / Raises`；测试用例各写一行「场景 → 验证点 → 预期」，fixture 与 HTTP 替身各写一行「模拟谁 / 产出什么」。行内注释只写在不显然处（魔数、降级分支、兼容旧存档、打桩点、线程与超时），禁止复述代码。

---

## 0.1 目录结构（2027-01-02 目录重构后，先看这张映射表）

全部 Python 源码已收进 `src/`，`src` 即**导入根**（`pytest.ini` 设了 `pythonpath = src`），
因此 `import config` / `from ziduan import ...` / `from ui.pipeline import main` 这类
**模块名全部未变**，只有"按文件路径访问"的地方改了。

```text
src/app.py                 Streamlit 入口（启动：streamlit run src/app.py）
src/config.py              配置校验与并发/轮询参数
src/ziduan.py              数据模型 EMPTY_PRODUCT / SKU 矩阵 / 序列化
src/listing.py             商品存档与上架存档读写
src/llm.py                 LLM 与识图封装
src/image_gen.py  src/video_gen.py
src/prompt.py  src/prompt_pdd.py  src/prompt_video.py
src/ui/                    表现层（pipeline + stage1..5 + common + pdd_form + sku_editor）
src/legacy/                2027-01-02 B-1 归档死代码（不参与门禁，保留不删除）
src/platform_maps/         平台字段定义代码 capture.py + pdd/*.json 数据
tests/                     分层测试（unit/contract/integration/component/data_consistency/security/perf/e2e）
docs/                      spec.md / design.md / tasks.md / test-plan.md / checklist.md / AGENTS.md / assets
re/my-video/               Remotion 模板（JS，不进 src）
images/  output/           运行期产物（gitignored）
```

**旧路径 → 新路径**：`app.py`→`src/app.py`，其余根级 `*.py` 同理加 `src/` 前缀；
`ui/`→`src/ui/`、`legacy/`→`src/legacy/`、`platform_maps/`→`src/platform_maps/`；
`AGENTS.md`/`checklist.md`→`docs/`。`tests/`、`re/`、`images/`、`output/`、根级配置文件位置不变。

> 说明：本文档 §2 起的正文（含行数、代码行号、历史验收记录）是**重构前的静态分析快照**，
> 其中的裸路径（如"app.py L1517"）请按上表映射后阅读；markdown 链接已全部改为新路径。

---

## 1. 项目概览

| 项 | 内容 |
| --- | --- |
| 定位 | 跨境电商"图片+基础事实 → 可上架 Listing / 主图 / 详情图 / 带货视频"的内容生产流水线 |
| 形态 | 单进程 Streamlit 应用（5 阶段向导式 UI）+ 一组直连第三方 AI 服务的同步 HTTP 封装 |
| 语言/运行时 | Python 3.12.12（实际环境实测）；README 声明 3.10+ |
| UI 框架 | Streamlit（实测环境 **1.62.0**，源码 docstring 写 1.37.1，**已漂移**） |
| 外部依赖 | `requests`、`python-dotenv`、`Pillow`（**代码在用但 `requirements.txt` 未声明**）、`ffmpeg` CLI（`app.py` 内 `subprocess` 调用） |
| 外部服务 | yunwu.ai（文本/视觉/图像编辑/视频）、grsaiapi.com（生图任务）、智谱 BigModel（视频）、火山方舟 Ark（生图）、可选中转（`PT_IMAGE_RELAY_URL`） |
| 持久化 | 本地文件系统 JSON（`output/products`、`output/listings`）+ 本地媒体文件（`output/images`、`output/videos`、`images/`） |
| 规模 | Python 13 个文件 / 4,690 行（2027-01-02 删除 3 个 Coze 模块后）；`app.py` 单文件 1,802 行（占 38%）；8 个分层测试目录 |
| Git 状态 | 2 个提交，工作区干净；无 CI 配置 |

### 1.1 常用命令

```bash
# 环境准备（一次性）
python -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt

# 启动（需先 cp .env.example .env 并填 key）
# 2027-01-02 目录重构：入口脚本移入 src/，streamlit 会把入口脚本所在目录（src/）加入 sys.path
streamlit run src/app.py

# 语法体检（当前基线：通过）
python -m py_compile src/app.py

# 测试（T1-1/T1-2 建立；2027-01-02 目录重构后当前基线：578 passed, 1 skipped, 11 deselected）
.venv/bin/python -m pytest -q

# 覆盖率门禁（P10 建立，与 CI 的 step 完全一致；阈值见 §7.1 M-06 与 docs/checklist.md §2）
# 2027-01-02（B-8）：表现层按 ui/ 拆分后，分母 B 由"仅 app.py"扩为"app.py + ui/*.py"
# 2027-01-02 目录重构：--cov=<模块名> 不用改（pythonpath=src），但 coverage report 的
# --include 必须带 src/ 前缀，否则 capture.py 与 ui/*.py 会静默退出分母（实测假绿）
.venv/bin/python -m pytest -q --cov=ziduan --cov=listing --cov=config --cov=llm \
  --cov=image_gen --cov=video_gen --cov=prompt --cov=prompt_pdd --cov=prompt_video \
  --cov=platform_maps.capture \
  --cov=app --cov=ui --cov-branch --cov-report=
.venv/bin/python -m coverage report \
  --include="src/ziduan.py,src/listing.py,src/config.py,src/llm.py,src/image_gen.py,src/video_gen.py,src/prompt.py,src/prompt_pdd.py,src/prompt_video.py,src/platform_maps/capture.py" \
  --fail-under=80
.venv/bin/python -m coverage report --include="src/app.py,src/ui/*.py" --fail-under=60

# 性能基准（P8 建立，默认不出现在 pytest -q 中）
.venv/bin/python -m pytest -m perf -q
# 端到端（P9 建立，需系统 python3 的 playwright + chromium，默认跳过）
python3 -m pytest tests/e2e -m e2e -q

# 静态检查（T1-3 建立，当前基线：均通过）
.venv/bin/ruff check .     # 配置见 ruff.toml（最小规则集 + 历史问题冻结）
.venv/bin/mypy             # 配置见 mypy.ini（只查 src/ziduan.py / src/listing.py）

# CI（T1-4，P10 起含覆盖率门禁）：push main / 任何 PR 自动跑上面四项，配置见 .github/workflows/ci.yml
# 本地等价复现：python -m compileall -q . -x '(\.venv|node_modules|output|images)' && ruff check . && mypy && pytest -q
# （覆盖率门禁见上方"覆盖率门禁"命令；CI 里与 pytest 合并为同一个 step）

# Remotion 模板
cd re/my-video && npm install && npm run dev
```

---

## 2. 整体架构与核心模块划分

### 2.1 分层视图

```
┌──────────────────────────────────────────────────────────────┐
│ 表现层  app.py (1,884 行, 27 个函数)                          │
│   stage1 基础字段 ─ stage2 AI 文案 ─ stage3 平台适配          │
│   ─ stage4 图片生成 ─ stage5 带货视频 ─ 一键全流程            │
│   状态载体：st.session_state["product"] = {stage1..stage5}     │
└───────────────┬──────────────────────────────────────────────┘
                │ 直接函数调用（无服务层、无接口抽象）
┌───────────────▼──────────────────────────────────────────────┐
│ 领域层                                                       │
│   ziduan.py    数据模型 EMPTY_PRODUCT / SKU 矩阵 / 序列化     │
│   listing.py   商品存档与上架存档读写                         │
│   prompt*.py   提示词模板（纯字符串拼装）                     │
└───────────────┬──────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────┐
│ 集成层（每个文件 = 一个第三方服务的同步封装）                 │
│   llm.py          文本/识图 + 图片中转上传 + 重试              │
│   image_gen.py    生图（多 provider 三级降级 + 轮询 + 下载）   │
│   video_gen.py    视频任务（提交/查询/下载）                   │
│   platform_maps/  平台表单字段定义（capture 识图录入 + mapper）│
└──────────────────────────────────────────────────────────────┘
```

### 2.2 核心模块职责表

| 模块 | 行数 | 职责 | 关键入口 | 备注 |
| --- | --- | --- | --- | --- |
| [app.py](../src/app.py) | 1802 | 全部 UI、流程编排、状态管理 | `main()` L1517 | `render_stage1` 单函数 **363 行**；`_render_capture_new` **重复定义两次**（L732、L1014） |
| [ziduan.py](../src/ziduan.py) | 353 | `EMPTY_PRODUCT` schema、SKU 矩阵、导出/恢复 | `build_sku_matrix` L190、`export_sku_rows` L242、`load_product` L298 | 唯一的结构契约来源，但**无校验、无类型注解** |
| [llm.py](../src/llm.py) | 252 | 文本/识图调用、JSON 解析、图片压缩与中转上传 | `_call` L108、`call_llm_json` L150、`call_llm_vision` L168 | 配置在 import 时读取（L9–L12） |
| [image_gen.py](../src/image_gen.py) | 310 | 生图调度：云雾 → 云雾备用 → grsai 三级降级；banana 分支 | `generate_images` L237、`generate_shot_images` L263 | **每 prompt 一条线程，无并发上限** |
| [video_gen.py](../src/video_gen.py) | 118 | 视频提交/查询/下载 | `create_video` L36、`poll_until_done` L62 | 轮询参数硬编码 L14–L15 |
| [listing.py](../src/listing.py) | 107 | 存档读写 | `save_product` L20、`list_products` L37 | 每次调用全量扫盘解析 JSON；存档**信息有损** |
| [prompt.py](../src/prompt.py) | 137 | stage2 文案 / 识图提示词 | `build_stage2_prompt` L38 | 纯字符串，无版本号 |
| [prompt_pdd.py](../src/prompt_pdd.py) | 350 | PDD 文案 / 表单 1:1 填写 / 主图 & 详情图提示词 | `build_pdd_form_prompt` L258、`build_xiangxitu_prompts` L188 | `build_pdd_prompt`、`PDD_ATTR_OPTIONS` 已成死代码 |
| [prompt_video.py](../src/prompt_video.py) | 75 | 两段视频脚本提示词与解析 | `parse_two_scripts` L66 | 解析失败时"对半切"兜底 |
| [platform_maps/capture.py](../src/platform_maps/capture.py) | 136 | 表单截图 → 字段定义 JSON 落盘 | `capture_fields_from_image` L67 | 直接写仓库内文件 |
| [platform_maps/mapper.py](../src/legacy/mapper.py) | 252 | 字段映射为平台上架结构 | `build_platform_output` L92 | **全仓库无任何引用（死代码）**；`_resolve` 的 `sku_rows[]` 分支为残缺实现（L48–L53 提前 return） |
| xj.py / grok.py / yunwugpt2.py | 217/182/49 | 独立 Streamlit 试验脚本（生图/视频试验台） | 各自模块顶层直接渲染 | 与主应用无引用关系，**开发残留** |

### 2.3 主数据流（一次完整跑批）

```
stage1 人工录入(含 SKU 行 + 实拍图 bytes / 合成图路径)
  ├─ vision: 实拍图 → yunwu 识图 → stage2.image_impression
  ├─ stage2 LLM: build_stage2_prompt(s1, impression) → JSON → stage2 文案/SEO
  ├─ stage3 LLM: build_pdd_form_prompt(s1,s2,pdd,field_map) → filled_form（PDD 字段 1:1）
  ├─ stage4 LLM+生图: 主图 5 张/色（LLM 出提示词 → image_gen 三级降级）
  │                  详情图 12 张（提示词直接拼接，不走 LLM）
  └─ stage5 视频: 普通带货（智谱 CogVideoX / yunwu 视频 API，2 段 + ffmpeg 拼接）
产物落盘：output/products/*.json、output/listings/*.json、
          output/images/<workflow>/<ts>/、output/videos/、images/
```

### 2.4 状态模型（理解一切 bug 的前提）

- 单一巨型 dict `st.session_state["product"]`，含 `stage1..stage5`，嵌套 5 层，**无 schema 校验、无迁移版本号**。
- 3 种数据形态混用：`bytes`（上传图）、本地路径 `str`（合成图/生成图）、远端 `URL`。
- 保存/恢复链路**有损**：`save_product` 丢弃 `images` bytes 与 `image_impression`（[listing.py L28-L32](../src/listing.py#L28-L32)），`load_product_base` 把图片重置为空（[listing.py L56-L61](../src/listing.py#L56-L61)），要求用户重新上传。
- 平台维度被写死在 `stage3.pdd` 键名内（[ziduan.py L93-L113](../src/ziduan.py#L93-L113)），而 `PLATFORM_OPTIONS` 已预留多平台扩展。

---

## 3. 已识别问题清单（按严重度）

> 每条含**证据位置**与**影响**。`P0`=当前环境必崩或数据受损；`P1`=严重可用性/可维护性；`P2`=质量债；`P3`=优化项。
> **状态：本节 P0-1 ~ P0-4 已于阶段 0 全部关闭（2027-01-01），关闭证据见 §5 阶段 0 与 §9.2。**

### 3.1 P0（立即止血，已全部关闭 ✅）

| ID | 问题 | 证据 | 影响 |
| --- | --- | --- | --- |
| P0-1 | **Streamlit 已移除 `use_column_width` 参数**，但仍被调用 3 次；实测 `st.image` 签名仅含 `width` / `use_container_width` | [app.py L1184](../src/app.py#L1184)、[app.py L1258](../src/app.py#L1258)、[app.py L1429](../src/app.py#L1429)；`inspect.signature(st.image)` 于 1.62.0 实测无该参数 | 进入 stage4 详情图展示、stage5 选图时报 `TypeError`，页面不可用；`try/except` 会掩盖为"图 N"占位，用户看不到图 |
| P0-2 | **依赖未声明/未锁定**：`Pillow` 被 `_compress_image` 使用却不在 requirements；三项依赖无版本约束；源码声明 Streamlit 1.37.1 与实装 1.62.0 不一致 | [requirements.txt](../requirements.txt)、[llm.py L30-L50](../src/llm.py#L30-L50)、[app.py L4](../src/app.py#L4) | 任何新机器 `pip install -r requirements.txt` 后行为不可复现；P0-1 正是该漂移的直接后果 |
| P0-3 | **`export_sku_rows` 可能抛异常导致保存整体失败**：`int(row["stock"])` 对 `"9999.0"`/空格/非数字直接 `ValueError`；`row["color"]` 对旧存档缺键直接 `KeyError` | [ziduan.py L246-L252](../src/ziduan.py#L246-L252)、调用点 [listing.py L29](../src/listing.py#L29) | 用户点"保存"报错且无法定位；`save_product` 失败还会拖垮一键流程末端 |
| P0-4 | **缺失配置无 fail-fast**：`IMAGE_RELAY_URL` 为空时 `requests.post("")` 抛 `MissingSchema`，错误文本对用户无意义；工作流 `workflow_id` 为空时运行到深处才报 HTTP 错误 | [llm.py L56-L75](../src/llm.py#L56-L75)（原 `coze_workflow.py` / `cozedaihuo.py` 同类证据已于 2027-01-02 随模块删除） | 已关闭：`llm._upload_to_relay` 空地址改为可读 `RuntimeError`；工作流侧问题随 Coze 模块删除消失 |

### 3.2 P1（可用性 / 可维护性）

| ID | 问题 | 证据 | 影响 |
| --- | --- | --- | --- |
| P1-1 | `app.py` 单体化：1,884 行 / 27 函数，`render_stage1` 363 行、`render_stage4` 约 210 行、一键流程约 200 行 | [app.py L70-L433](../src/app.py#L70-L433)、[app.py L1086-L1297](../src/app.py#L1086-L1297)、[app.py L1653-L1853](../src/app.py#L1653-L1853) | 无法单测、无法并行开发、合并冲突高发 |
| P1-2 | **重复实现**：中转上传 3 份（原 4 份）；SSE 解析 / Coze 视频流程 **2 / 2 份已随模块删除归零** | [llm.py L56-L83](../src/llm.py#L56-L83)、[image_gen.py L28-L48](../src/image_gen.py#L28-L48)（原 coze 两份的 SSE/上传/下载复制证据已于 2027-01-02 随模块删除） | 剩余单份实现无需再收敛；跨实现超时不一致风险消除 |
| P1-3 | **配置在 import 时固化**（`os.getenv` 于模块顶层执行），测试无法注入、运行期不可切换 | [llm.py L9-L12](../src/llm.py#L9-L12)、[image_gen.py L10-L17](../src/image_gen.py#L10-L17)、[video_gen.py L9-L16](../src/video_gen.py#L9-L16) | 无依赖注入点，任何 provider 相关逻辑不可测（Coze 两份已随模块删除） |
| P1-4 | **长任务内联阻塞 Streamlit 脚本线程**：视频轮询最长 `120 × 5s = 600s` 独占会话；一键流程把 6 个步骤串在单次 rerun 内 | [app.py L1485-L1539](../src/app.py#L1485-L1539)、[video_gen.py L14-L15](../src/video_gen.py#L14-L15)、[app.py L1681-L1853](../src/app.py#L1681-L1853) | 会话不可交互、刷新即丢进度，无法取消/续跑 |
| P1-5 | ~~**从工作线程写 `st.session_state`**（普通视频/精品视频两线程直接改 `s5`）~~ **部分消除（2027-01-02）**：精品视频线程随 Coze 删除；一键流程的普通视频改为同线程内顺序调用，唯一剩余线程为识图 30s 超时探针（只写局部 dict） | [app.py L1648-L1656](../src/app.py#L1648-L1656) | 已关闭：不再有跨线程写 `session_state` |
| P1-6 | **异常处理形同虚设**：全仓库 72 个 `except` handler 中 53 个捕获 `Exception`，其中 **6 个是纯 `pass`**（静默吞掉，2027-01-02 复测；原 9 个）；用 `print` 当日志（36 处，复测） | AST 统计；纯 `pass` 站点：[app.py L126](../src/app.py#L126)、[L308](../src/app.py#L308)、[L348](../src/app.py#L348)、[L653](../src/app.py#L653)、[listing.py L48](../src/listing.py#L48)、[L100](../src/listing.py#L100) | 线上无 trace、故障无法定位；P0-1 正是被 `try/except` 吞成"图 N"占位 |
| P1-7 | **JSON 解析脆弱**：仅剥离以 ``` 开头的行，模型多输出一句解释即失败；无 schema 校验、无修复重试 | [llm.py L157-L165](../src/llm.py#L157-L165)、[llm.py L211-L229](../src/llm.py#L211-L229) | 文案/表单阶段随机失败，用户只看到"解析失败" |
| P1-8 | **识图调用无重试**（与文本调用策略不一致，且注释表明是有意为之但无降级） | [llm.py L193-L208](../src/llm.py#L193-L208) | 网络抖动即整步失败 |
| P1-9 | **失败原因丢失**：`_poll` 超时/失败统一返回 `None`，上层只剩"生成失败" | [image_gen.py L73-L89](../src/image_gen.py#L73-L89) | 无法区分限流、内容审核、服务故障 |
| P1-10 | **存档信息有损**：重载后实拍图/识图结果必然丢失，`composite` 指向 `/tmp` 临时文件（重启后失效） | [listing.py L20-L62](../src/listing.py#L20-L62)、[app.py L322-L325](../src/app.py#L322-L325) | 用户必须反复重传；跨会话不可续 |
| P1-11 | **无测试、无 lint/类型检查、无 CI**：0 个测试文件，无 `pytest`/`ruff`/`mypy` 配置（测试已于 T1-1/T1-2 起步：130 条，仍缺 lint/CI） | 仓库根目录 | 无回归防线，重构风险不可控 |
| P1-12 | ~~**`export_product` 遇到已上传的 SKU 单图会崩溃**~~ **已修复（2027-01-01）**：`sku_image`(bytes) 置 `None` 并记录 `_sku_image_count`，`load_product` 对称清理该记录字段 | [ziduan.py export_product](../src/ziduan.py#L293-L317)、写入点 [app.py L280](../src/app.py#L280)、导出入口 [app.py L1660-L1664](../src/app.py#L1660-L1664) | 已关闭：`tests/test_product_io.py::test_导出已上传SKU图不再崩溃` 锁定，103 passed |

### 3.3 P2（质量债）

| ID | 问题 | 证据 |
| --- | --- | --- |
| P2-1 | 死代码：`platform_maps/mapper.py` 全仓库无引用；`xj.py`、`grok.py`、`yunwugpt2.py` 为孤立脚本（`coze_zhutu.py` 已于 2027-01-02 删除）；`build_pdd_prompt`/`PDD_ATTR_OPTIONS`/`PDD_OUTPUT_FIELDS`/`GPTIMAGE2_MODELS`/`BANANA_MODELS` 被 import 但从未使用（5 个，原 8 个） | [app.py L14-L24](../src/app.py#L14-L24) |
| P2-2 | `_render_capture_new` 在 `app.py` 中定义两次（后者覆盖前者） | [app.py L732-L755](../src/app.py#L732-L755)、[app.py L1014-L1037](../src/app.py#L1014-L1037) |
| P2-3 | `image_gen._worker` 的 banana 循环 `for image_size in ["2K","2K"]`（重复值，降级意图丢失） | [image_gen.py L199-L208](../src/image_gen.py#L199-L208) |
| P2-4 | 引擎命名三套并存：`ENGINE_OPTIONS=["sora","banana"]`、`_init_stage4_sku` 默认 `"sora"`、一键流程默认 `"gptimage2"` | [app.py L1046](../src/app.py#L1046)、[app.py L1061](../src/app.py#L1061)、[app.py L1763](../src/app.py#L1763) |
| P2-5 | Windows 绝对路径硬编码（`D:\download\...`）残留在 1 个文件的测试入口（原 4 个，3 个 Coze 文件已删除） | [llm.py L237](../src/llm.py#L237) |
| P2-6 | import 期副作用：创建目录（`os.makedirs`/`mkdir`） | [image_gen.py L17](../src/image_gen.py#L17)、[listing.py L12-L15](../src/listing.py#L12-L15) |
| P2-7 | 文件编码不一致：6 个文件带 UTF-8 BOM，11 个不带（会导致 `ast.parse(字符串)` 失败、工具链噪声） | `llm.py`/`image_gen.py`/`video_gen.py`/`xj.py`/`grok.py`/`yunwugpt2.py` |
| P2-8 | 部分文件末尾重复粘贴了首行注释（文档头工具产物） | [ziduan.py L353](../src/ziduan.py#L353)、[mapper.py L252](../src/legacy/mapper.py#L252)、[capture.py L136](../src/platform_maps/capture.py#L136) 等 |
| P2-9 | `open(...).read()` 未用 `with`（5 处） | [app.py L449](../src/app.py#L449)、[app.py L1352](../src/app.py#L1352)、[app.py L1414](../src/app.py#L1414)、[app.py L1694](../src/app.py#L1694)、[app.py L1705](../src/app.py#L1705) |
| P2-10 | 提示词无版本号、无快照，改动不可溯源 | `prompt.py` / `prompt_pdd.py` / `prompt_video.py` |

### 3.4 P3（安全与合规，需产品决策）

| ID | 问题 | 证据 |
| --- | --- | --- |
| P3-1 | 商品实拍图**无条件**上传第三方中转服务（ngrok 风格）换取公网 URL，无开关、无大小上限校验、无用户告知 | [llm.py L56-L83](../src/llm.py#L56-L83)（仅在配置了 `PT_IMAGE_RELAY_URL` 时触发；未配置则走 data URL 内联） |
| P3-2 | 上传图 bytes 全量驻留 `session_state`，无压缩、无上限（`_compress_image` 只作用于"上传后"环节） | [app.py L266-L279](../src/app.py#L266-L279)、[llm.py L24-L53](../src/llm.py#L24-L53) |
| P3-3 | `platform_maps/capture.py` 直接向仓库目录写入 AI 生成的 JSON，无 schema 校验、无人工确认 | [capture.py L92-L97](../src/platform_maps/capture.py#L92-L97) |

---

## 4. 性能瓶颈分析

> 说明：以下"当前观测"为**静态可度量项**；运行期时延基线尚未采集（§8.2 说明原因），对应指标以"待采集"标注，禁止在未测量前对外宣称性能结论。

### 4.1 瓶颈清单

| ID | 瓶颈 | 当前观测（静态） | 机理 | 优化方向 |
| --- | --- | --- | --- | --- |
| B-1 | 生图并发无上限 | 详情图 1 次调用即创建 **12 条线程**并发请求；每色主图再 5 条 | 线程数 = prompt 数（[image_gen.py L247-L259](../src/image_gen.py#L247-L259)） | 引入信号量/线程池，默认上限可配置（建议 3–5），失败退避重试 |
| B-2 | 每张图独立完整降级链 | 单图最坏路径：云雾 2 次尝试 + grsai 提交 + `_poll` 每 3s 轮询至 300s | [image_gen.py L192-L232](../src/image_gen.py#L192-L232)、[image_gen.py L73-L89](../src/image_gen.py#L73-L89) | 分级超时、单任务总预算、失败快速熔断 |
| B-3 | 视频轮询串行阻塞 UI | `range(120)` × `sleep(5)`，且两任务串行 query | [app.py L1493-L1513](../src/app.py#L1493-L1513) | 后台任务 + 前端轮询/SSE，任务状态持久化 |
| B-4 | 每次 rerun 全量扫盘 | 顶部与 stage1 各调 `list_products()`；每读一次解析**全部**存档 JSON | [listing.py L37-L50](../src/listing.py#L37-L50)、[app.py L74](../src/app.py#L74)、[app.py L1602](../src/app.py#L1602) | 目录索引缓存 + `st.cache_data(ttl)`；存档数 O(n) 变 O(1) |
| B-5 | rerun 重复磁盘/内存拷贝 | 每次渲染 stage2/stage5 都 `open(composite).read()` 全量读图 | [app.py L447-L455](../src/app.py#L447-L455)、[app.py L1350-L1354](../src/app.py#L1350-L1354)、[app.py L1411-L1418](../src/app.py#L1411-L1418) | 缓存图片句柄/路径，按需惰性加载 |
| B-6 | 控件数随 SKU 线性膨胀 | 每 SKU 行约 **9 个控件**（1 文本 + 3 uploader + 2 按钮 + 3 文本）；10 色 ≈ 90+ 控件，任一次交互全量重绘 | [app.py L240-L364](../src/app.py#L240-L364) | 改用 `st.data_editor` 表格化 + 图片单独面板 |
| B-7 | 图片中转串行上传 | `_upload_refs` 每张一线程，但**无失败重试、无并发上限**；`_upload_image` 60s 超时 | [image_gen.py L51-L68](../src/image_gen.py#L51-L68) | 池化 + 重试 + 压缩前置（复用 `_compress_image`） |
| B-8 | 临时文件无回收 | `_save_ref_images` 每次生成写 `/tmp` 且从不删除；`images/` 只增不减 | [app.py L1068-L1083](../src/app.py#L1068-L1083)、[image_gen.py L92-L101](../src/image_gen.py#L92-L101) | 统一工作目录 + 生命周期清理策略 |
| B-9 | 图片无压缩直传 | `st.file_uploader` 原始 bytes 直存内存与 session | [app.py L262-L279](../src/app.py#L262-L279) | 入库前压缩到目标边长/体积 |
| B-10 | 无缓存层 | 识图结果、提示词、表单填写结果均不缓存；同参数重复调用重复计费 | [app.py L502-L533](../src/app.py#L502-L533) | 结果指纹缓存（hash(stage1+提示词版本)） |

### 4.2 度量采集方法（P1 阶段必须落地为脚本）

```bash
# 1) 静态基线（现在即可复现）
python - <<'PY'
import ast, pathlib, collections
for p in sorted(pathlib.Path('.').glob('*.py')):
    t = ast.parse(p.read_text(encoding='utf-8-sig'))
    fns = [n for n in ast.walk(t) if isinstance(n, ast.FunctionDef)]
    longest = max(((f.end_lineno - f.lineno + 1, f.name) for f in fns), default=(0, '-'))
    print(f"{str(p):26} lines={len(p.read_text(encoding='utf-8-sig').splitlines()):5} longest_fn={longest}")
PY

# 2) 运行期基线（需真实 .env，当前未采集）
#   - stage2 文案生成 P50/P95 耗时
#   - 详情图 12 张端到端耗时与失败率
#   - 视频轮询会话阻塞时长
#   - 单次 rerun 的脚本执行耗时（Streamlit "Rerun" 计时）
```

---

## 5. 分阶段优化执行路径

> 原则：**P0 止血 → 建立回归防线 → 分层解耦 → 性能与并发 → 可观测与扩展**。
> 每阶段有独立退出条件（Exit Criteria），未满足不得进入下一阶段；每阶段结束产出一份 `checklist.md` 结论。

### 阶段 0：止血与可复现环境（阻塞项，最高优先）

- **目标**：当前环境可正常跑完 5 个阶段；环境可一键复现。
- **原子任务**（状态：全部 `[x]`，2027-01-01 完成）
  1. `[x]` `T0-1` 3 处 `use_column_width=True` → `width="stretch"`。实测依据：Streamlit 1.62 的 `Width = int | Literal["stretch","content"]`；对照实验确认旧写法抛 `TypeError`；打桩验证 stage4 触发 2 次、stage5 触发 1 次 `st.image` 且 0 异常。**未做**原计划的 `except` 改造（归入 T2-5）。
  2. `[x]` `T0-2` 锁定 `streamlit==1.62.0` / `requests==2.32.5` / `python-dotenv==1.0.1` / `pillow==11.3.0`，新增 `requirements.lock`（39 个传递依赖）；`app.py` docstring 同步为 1.62.0。逐条核验 43 条 pin 与本机实装版本一致。
  3. `[x]` `T0-3` 新增 `ziduan._normalize_stock()`：可解析→取整数部分，空值/不可解析/nan/inf→`DEFAULT_STOCK`，且永不抛异常；`export_sku_rows` 改用 `.get()` 消除 `KeyError`。26 个用例红→绿；真实 `save_product` 三行脏库存落盘 `[9999,9999,9999]`。
  4. `[x]` `T0-4` 新增 `config.py`（按功能分组声明必需 env）+ 启动期非阻断提示（`app._render_config_status()`）；`llm._upload_to_relay`、`cozedaihuo._upload_image` 空地址改为抛可读 `RuntimeError`。37 用例通过，5 阶段冒烟 0 异常。
- **验收**：`python -m pytest -q` 全绿（37 passed）；stage1→stage5 AppTest 冒烟 0 异常；`py_compile` 通过。**已补做**：干净 `.venv`（Python 3.12.12）按 `requirements.lock` 安装后，37 用例通过、5 阶段渲染 0 异常、`streamlit run` 返回 HTTP 200 + `/_stcore/health` = ok（M-16 首次验证通过）。首次尝试时该验证抓出 `requirements.lock` **不可安装**（锁定 `starlette==0.41.3` 与 streamlit 1.62 要求的 `>=0.46.0` 冲突，根因是旧 lock 由本机 conda 环境 dist metadata 反推而来），已改为"pip 真实解析后 freeze"重新生成并复验。
- **退出条件**：✅ P0-1 ~ P0-4 全部关闭并回归验证。

### 阶段 1：回归防线与工程基线

- **目标**：让后续重构"有网可依"。
- **原子任务**
  1. `[x]` `T1-1` 特征测试：新增 `test_sku_matrix.py`、`test_product_io.py`、`test_prompt_builders.py`、`test_platform_maps.py`，覆盖 `build_sku_matrix`/`export_product`/`load_product`/各 `build_*_prompt`/`parse_two_scripts`/`_extract_urls`/`_category_to_filename`/`_map_ship_time`。**103 passed**（37→103，已超 ≥40 目标）。过程中发现新缺陷 P1-12 并锁定。pytest 仍为未声明开发依赖（见 §9.2）。
  2. `[x]` `T1-2` 为 `llm.call_llm_json` / `call_llm_vision`（含 `call_llm_vision_json`）增加 fake 响应测试，新增 `tests/test_llm_fake.py` **27 条**（103→130），**全程离线**：`requests.post` 与 `time.sleep` 均被打桩，未编排的 URL 直接断言失败。选择纯 `monkeypatch` 而非引入 `responses`（遵守 §0-3 不改依赖）。覆盖：JSON 清洗 5 种包裹形态、非法 JSON 的 `ValueError` + 原始输出回显、HTTP 请求体/头/超时断言、HTTPError 不重试、连接错误/超时按 `2/4/8/16` 指数退避、重试耗尽后抛原异常、vision 的 URL/bytes 两分支（中转上传 files+ngrok 头+MIME 推断+默认命名+无协议 URL 补 http）、非法图片类型 `TypeError` 零请求、中转未配置/上传失败/未返回 URL、识图超时常量。另锁定 **P1-7**（前置解释文本即解析失败）与 **P1-8**（识图不重试）现状，修复时改断言即可。
  3. `[x]` `T1-3` 引入静态检查（新增开发依赖 `ruff==0.17.8` / `mypy==2.5.0` / `pytest==9.2.0`，落在新建的 `requirements-dev.txt`，运行时依赖零改动）。
     - `ruff.toml`：**最小规则集** `E4,E7,E9,F`（导入/语句/语法/pyflakes）。实测默认规则集在 0.17.8 下会报 **148 条**（含 BLE001×52、I001×27 等纯风格与重构建议），一次性修改会污染全部历史文件，故显式收窄。
     - 历史问题冻结方式：**未采用逐行 `# noqa`**，改用 `[lint.per-file-ignores]` 按文件冻结（app.py 等 9 个既有文件，每条注明对应债项与消除任务的 T 号）。原因：最小规则集下仍有 **131 条**存量告警，逐行 `# noqa` 会给 app.py 等文件制造上百行噪声 diff，违反 §0-2/§6.2-2；配置级冻结同样满足"禁止新增"——新增文件/目录不在冻结名单内，仍全量执行。
     - `mypy.ini`：仅 `ziduan.py`/`listing.py`，`ignore_missing_imports = True`，`python_version = 3.12`；其余模块留待 T2-1 抽出 services/providers 后再纳入。
     - 为让 mypy 通过，`ziduan.load_product` 增加 **1 行显式标注** `product: dict`（原 `deepcopy(EMPTY_PRODUCT)` 被推断为 `dict[str, object]`，报 4 处 `index`/`attr-defined`）；同时删除 `tests/test_prompt_builders.py` 中未使用的 `import pytest`（保持 `tests/` 全量强校验）。二者均无行为变更，130 条测试仍全绿。
     - 顺带关闭 §9.2 遗留项：`pytest` 此前未声明，现已在 `requirements-dev.txt` 固定。
  4. `[x]` `T1-4` 新增 `.github/workflows/ci.yml`：`compileall → ruff → mypy → pytest`，**不引入部署**、不使用 secrets、不加 pip 缓存（按人确认）。触发条件：`push` 到 `main` + 任意 `pull_request`；`concurrency` 同 ref 取消旧跑；`permissions: contents: read`。action 版本经 GitHub API 实测存在（`actions/checkout@v7` / `actions/setup-python@v7`，node24；已核验 `python-version` 输入仍在）。**首跑已在 GitHub 上验证通过**：run 53151311402（push `a575642`），7 个步骤全 success、耗时约 28s。
- **验收**：单测 ≥ 40 个、覆盖 `ziduan`/`listing` ≥ 70% 行覆盖；CI 在干净环境绿。
- **退出条件**：任何人改 `ziduan`/`listing` 后，CI 能捕获行为变化。

### 阶段 2：分层解耦与去重（不改 UI 行为）

- **目标**：把 `app.py` 从 1,802 行降到可维护规模；消灭重复实现与死代码。
- **原子任务**
  1. `T2-1` 抽出 `services/` 层：`relay.py`（唯一上传实现，统一超时/重试/压缩）、`providers/`（yunwu / grsai / 智谱 / Ark 客户端，构造参数注入，不再 import 期读 env）。~~`coze.py`~~ 一项随 Coze 模块删除（2027-01-02）。
  2. `T2-2` 抽出 `ui/` 层：`stage1.py`…`stage5.py`，每个函数 ≤ 120 行；`render_stage1` 拆为 `render_category/render_basic/render_sku_axis/render_sku_rows`。
  3. `T2-3` 删除 `_render_capture_new` 重复定义；删除未使用 import；把 `mapper.py`、`xj.py`、`grok.py`、`yunwugpt2.py` 移入 `legacy/`（**不删除**，需人确认后另行处理）。`coze_zhutu.py` 已于 2027-01-02 随 Coze 功能直接删除。
  4. `T2-4` `ziduan.py` 增加 `SCHEMA_VERSION` 与迁移钩子；`stage3` 的 `pdd` 键泛化为 `stage3.platforms[platform_key]`（**必须带旧存档兼容迁移 + 测试**）。
  5. `T2-5` 统一日志：`logging` 替换 36 处 `print`；把 53 处 `except Exception` 与 6 处纯 `pass` 收敛为"记录 + 类型化异常 + 明确用户提示"，禁止静默吞异常。
- **验收**：`app.py` ≤ 200 行（仅入口与路由）；单文件 ≤ 400 行；单函数 ≤ 120 行；重复实现 0；未使用 import 0；纯 `pass` 的 except handler = 0；全部既有测试仍绿。
- **退出条件**：`app.py` 只剩 `main()` + 阶段路由；新旧存档双向可读（含迁移测试）。

### 阶段 3：性能与并发治理

- **目标**：消除 UI 阻塞、限流打爆与重复 I/O；把 §4 的 B-1 ~ B-10 全部关闭或量化收敛。
- **原子任务**
  1. `T3-1` 生图并发上限可配置（`IMAGE_CONCURRENCY`，默认 3），改为 `ThreadPoolExecutor(max_workers=N)`；失败分类重试（限流退避、内容审核不重试）。
  2. `T3-2` `_poll` 返回结构化结果 `{ok, reason, raw}`；单任务总预算 + 分级超时。
  3. `T3-3` 视频与一键流程改为后台任务：任务状态落 `output/jobs/*.json`，前端轮询读取；线程不再写 `st.session_state`。
  4. `T3-4` `list_products`/`list_listings` 加目录索引缓存（mtime 失效），rerun 不再全量解析。
  5. `T3-5` SKU 录入区改 `st.data_editor`（文本/价格/库存/货号），图片单独面板；控件数从 ~9N 降到常数级。
  6. `T3-6` 图片统一压缩入库（长边 ≤ 2048、体积 ≤ 2MB）；临时文件统一目录 + 生命周期清理。
  7. `T3-7` 结果指纹缓存（识图/文案/表单），同一 `stage1` 输入不重复计费。
- **验收**：见 §6 指标 `M-06 ~ M-11` 全部达标；用同一商品连续跑 3 次，失败率 0 且无重复计费调用。

### 阶段 4：可观测性与质量治理

- **目标**：故障 5 分钟内可定位；质量可度量。
- **原子任务**
  1. `T4-1` 结构化日志（`job_id`/`stage`/`provider`/`latency`/`outcome`），关键路径埋点。
  2. `T4-2` 提示词版本化：`prompts/` 目录 + `PROMPT_VERSION`，与产物一起落盘，便于回溯。
  3. `T4-3` LLM 输出 schema 校验（轻量 JSON Schema）+ 解析失败自动修复重试 1 次。
  4. `T4-4` 接通 `.deepeval`（目录已存在但空）：为 stage2 文案与 PDD 表单填写建立 ≥20 条离线评测集，纳入 CI（离线、不联网跑分）。
- **验收**：任一失败任务可凭 `job_id` 还原完整调用链；评测集跑分入库并有基线。

### 阶段 5：多平台扩展与安全收口

- **目标**：从"PDD 单平台"走向平台可插拔；隐私链路可控。
- **原子任务**
  1. `T5-1` 平台适配器接口（`PlatformAdapter`：`field_map` / `build_form_prompt` / `validate`），PDD 为首个实现；`platform_maps/mapper.py` 修复后纳入正式链路或明确废弃。
  2. `T5-2` 图片外传开关 + 大小上限 + 明示提示（默认关闭公网中转，走 provider 原生上传若可用；**具体能力未验证，需实测**）。
  3. `T5-3` 安全评审：路径拼接（`_category_to_filename`、`save_listing` 文件名）、密钥注入、第三方回调。
- **验收**：新增一个平台仅需新增适配器 + 字段 JSON，不改 `app`/`services` 核心；安全评审无 High。

---

## 6. 责任角色与协作规则

### 6.1 角色定义（RACI）

| 角色 | 代号 | 职责 | 关键决策权 |
| --- | --- | --- | --- |
| 架构 / SDD 负责人 | **ARCH** | 维护本文档与 `spec/design/tasks/checklist`；把关分层与接口契约；阶段准入评审 | 架构变更、阶段准入门禁（A） |
| 平台集成工程师 | **INT** | `services/providers/*`、yunwu / grsai / 智谱 / Ark 客户端、重试与降级策略 | provider 降级顺序（R） |
| Streamlit 交互工程师 | **UI** | `ui/stage*.py`、状态模型、控件性能 | 交互形态（R） |
| Prompt / 内容质量 | **PROMPT** | `prompts/`、提示词版本、评测集、产出质量 | 提示词版本发布（R） |
| 测试开发 | **QA** | 测试策略、特征测试、CI 门禁、缺陷闭环 | 质量门禁标准（A） |
| 性能 / 可观测 | **PERF** | 指标采集、压测、日志埋点、容量与限流参数 | 并发/超时参数基线（A） |
| 安全与合规 | **SEC** | 密钥、第三方外传、路径与输入校验评审 | 上线安全放行（A） |

> R = 负责执行，A = 最终批准，C = 需咨询。单人项目中可由同一人兼任多角色，但**角色视角必须分离评审**（例如：写代码的人不能同时批准自己的质量门禁）。

### 6.2 协作规则

1. **阶段门禁**：每阶段开始前由 ARCH 输出 `spec.md` + `tasks.md`（原子任务、验收、依赖、状态）；无任务清单不得开工。
2. **变更粒度**：单次 PR ≤ 400 行 diff、只服务一个原子任务；跨阶段改动必须拆分。
3. **测试先行**：修改已有逻辑前先补"锁定当前行为"的特征测试（见 T1-1）；否则不予合并。
4. **接口冻结**：`ziduan.EMPTY_PRODUCT`、`llm.*` 公共函数、`services.*` 接口签名变更需 ARCH + INT 双签，并在本文档 §9 记录。
5. **Prompt 变更**：任何提示词改动必须（a）升版本号（b）跑评测集（c）在 PR 描述附前后对比样例。PROMPT 负责，QA 复核。
6. **配置纪律**：新增配置一律进 `.env.example` 并在 `config` 模块集中声明；禁止在业务代码里 `os.getenv` 散落新增（存量在 T2-1 收敛）。
7. **失败处理**：遇到阻塞 30 分钟内无法自解，升级 ARCH；禁止用"吞异常"或"加 `try/except` 兜底"绕过问题。
8. **提交与分支**：`main` 受保护；分支 `feat/<阶段>-<任务ID>-<简述>`（例：`feat/p0-T0-1-streamlit-image-width`）；PR 模板含"影响面 / 验证证据 / 回滚方式"。
9. **每日同步**：`tasks.md` 状态 `[ ]`/`[x]` 当日更新；未完成原因必须写清（阻塞点/依赖人）。

### 6.3 红线（任何角色不得违反）

- 不得提交 `.env`、密钥、`output/` 生成物、用户商品图。
- 不得删除用户已录入的 `platform_maps/*.json`。
- 不得在未获批准时新增/升级依赖。
- 不得声称"已验证"而未给出现场证据（命令 + 输出）。
- 不得把长任务继续内联进 Streamlit 脚本线程（P1-4 修复后视为技术债复发，直接打回）。

---

## 7. 验收标准与度量指标

### 7.1 指标表（基线 → 目标）

| ID | 指标 | 定义 | 采集方式 | 当前基线 | 目标 | 责任 |
| --- | --- | --- | --- | --- | --- | --- |
| M-01 | 主文件规模 | `app.py` 行数 | `wc -l` | **29**（2027-01-02 B-8 收敛为入口） | ≤ 200 | UI | ✅ 达标 |
| M-02 | 单函数长度 | 最长函数行数 | AST 统计 | **120**（`ui/pdd_form.py:_render_form_sections`；拆分前 `render_stage1` 363 行）；**52 个函数全部 ≤120** | ≤ 120 | UI | ✅ 达标 |
| M-03 | 单文件规模 | 最大模块行数 | AST 统计 | **383**（`ui/pipeline.py`；拆分前 app.py 1,802 → 28 行；全仓无 >400 的文件） | ≤ 400 | ARCH | ✅ 达标 |
| M-04 | 重复实现 | 中转上传 / SSE 解析 / 视频工作流 份数 | 人工盘点 | **2 / 0 / 0**（Coze 两份已删，原 4 / 2 / 2） | 1 / 1 / 1 | INT |
| M-05 | 代码卫生 | 未使用 import 数 / 纯 `pass` except 数 / `print` 数 | `ruff` + AST 脚本 | **0 / 0 / 6**（2027-01-02 B-3/B-4：纯 `pass` 5→0、`print` 36→6，剩余 6 处为 `llm.py` 的 `__main__` CLI 输出，非日志） | 0 / 0 / 0（业务路径） | QA | ✅ 达标 |
| M-06 | 测试覆盖 | 分母 A（逻辑层，10 个模块）行+分支覆盖；分母 B（表现层 `app.py` + `ui/*.py`）单独计分 | `pytest --cov`（CI 门禁） | **分母 A 99%**（981 stmts / 4 miss + 302 branch / 4 partial）/ **分母 B 91%**（1343 stmts / 98 miss + 458 branch / 64 partial；其中 `app.py` 单独 89% = 7 stmts / 0 miss） | 分母 A ≥ 80%，分母 B ≥ 60% | QA | ✅ 达标 |
| M-07 | 测试数量 | `pytest --collect-only` 计数 | CI | **592**（默认路径 578 passed + 1 skipped + 11 deselected(perf)；e2e 层 3 条需系统 `python3`，`.venv` 口径采集为 589 + 1 条整层 skip） | ≥ 40 | QA | ✅ 达标 |
| M-08 | Streamlit 兼容 | 已移除/弃用 API 调用点 | `grep` + 冒烟 | **0**（阶段 0 已修 3 处） | 0 | UI |
| M-09 | 生图并发 | 单次生成最大并发线程 | 代码审计 + 运行时打点 | **≤ 3**（`config.IMAGE_CONCURRENCY` 默认 3，线程池限流；改造前 12 张 = 12 线程） | 可配置，默认 3–5 | PERF | ✅ 达标
| M-10 | UI 阻塞 | 单次交互脚本阻塞时长 | Streamlit rerun 计时 | 视频阶段最长 **≈600s（默认值不变）**，但轮询参数已外置为 `VIDEO_POLL_INTERVAL/VIDEO_POLL_TIMEOUT`，可按部署调小 | 长任务 0 阻塞，全部后台化 | PERF | ⚠️ 部分改善（可配置，未后台化）
| M-11 | rerun I/O | 单次 rerun 解析 JSON 文件数 | 打点计数 | **仅首次全量解析**，之后按 (mtime_ns,size) 命中缓存；40 份存档实测 1.57ms → 0.41ms（3.9x） | 缓存命中 ≥ 95% | PERF | ✅ 达标
| M-12 | 端到端时延 | stage1→stage5 单商品耗时 P50/P95 | 专项脚本 | **待采集** | 阶段 3 后下降 ≥ 30% | PERF |
| M-13 | 任务失败率 | 生图/视频任务失败率 | 日志聚合 | **待采集** | ≤ 5% | INT |
| M-14 | 可定位性 | 失败任务能否凭 `job_id` 还原调用链 | 抽检 | **否**（仅 print） | 是 | PERF |
| M-15 | 配置健壮性 | 缺 env 时的暴露时机 | 手工演练 | **启动即提示**（阶段 0 已实现非阻断提示 + 可读报错） | 启动即 fail-fast + 可读提示 | INT |
| M-16 | 更新可复现 | 干净环境安装后一次启动成功 | CI / 手工 | **已验证**（干净 `.venv` + lock 安装 → 测试/渲染/启动全通过） | 是 | QA |
| M-17 | 测试分层 | 八层目录各自用例数（C-7 统计口径：单元 = `unit`+`contract`，集成 = `integration`+`data_consistency`，组件/E2E = `component`+`e2e`） | `pytest --collect-only` 逐目录计数 | **单元 193 / 组件 70 / 集成 135 / 契约 101 / E2E 3 / 数据一致性 55 / 性能 11 / 安全 24**（合计 **592**）；按 C-7 口径 **294 : 190 : 73 = 4.0 : 2.6 : 1** | 每层独立目录、不混放；C-7 配比仍差 6 : 3 : 1 | QA | 部分达标（C-7 未达标，未下调阈值） |

> `待采集` 表示当前无真实凭证与网络条件完成运行期测量（见 §8.2），**不得用估算值填入基线**。

### 7.2 阶段退出判定（Definition of Done）

一个阶段算完成，必须同时满足：

1. 该阶段所有原子任务 `[x]`；
2. 对应指标项达到目标值（§7.1）；
3. `pytest` 全绿 + `ruff` 无新增告警 + `python -m py_compile` 通过；
4. 手工冒烟：`streamlit run src/app.py` 走通受影响阶段；
5. `checklist.md` 逐条给出 **通过 / 失败 / 未验证** 结论（未验证项必须写明原因）；
6. 变更文件清单 + 剩余风险已在 PR 描述中列出。

### 7.3 每个任务的最低验证要求

| 变更类型 | 最低验证 |
| --- | --- |
| 纯函数 / 数据模型 | 单元测试（含边界与异常输入），`pytest` 通过 |
| Provider 集成 | 不联网的 fake/mock 测试 + 手工一次真实调用（记录证据） |
| UI 渲染 | 手工冒烟到该阶段无异常 + 截图/控制台无 `TypeError`/警告 |
| 提示词 | 同一输入的前后输出对比样例（≥3 组） |
| 配置/依赖 | 干净虚拟环境安装 + 启动验证（`pip freeze` 前后对照） |

### 7.4 PR 自查清单

- [ ] 只改了本任务范围的文件
- [ ] 新增/修改逻辑有测试，且测试确实运行过（附命令与输出）
- [ ] 无新增 `print`、无新增裸 `except`、无新增未使用 import
- [ ] 注释齐备：模块 docstring + 公共函数 `Args/Returns/Raises` + 用例一行「场景 → 验证点 → 预期」
- [ ] 未新增依赖，或已在本文档记录并获批
- [ ] `ziduan.EMPTY_PRODUCT` / 公共接口未被破坏（或已按 §6.2-4 走审批 + 迁移）
- [ ] 已更新 `tasks.md` 状态与本文档相关章节
- [ ] 回滚方式已写明

---

## 8. 风险、假设与回滚

### 8.1 主要风险

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 阶段 2 大改 `stage3` 键结构 | 旧存档读不出，用户数据"丢失" | 强制 `SCHEMA_VERSION` + 迁移函数 + 双向往返测试；迁移前自动备份存档 |
| 依赖锁定与源码 docstring 不一致 | 环境行为差异 | T0-2 一次性对齐，CI 固定版本 |
| provider 限流/涨价/下线 | 生成失败率上升 | 降级链 + 失败分类重试 + 指标 M-13 监控 |
| 第三方中转服务不可控 | 图片外泄/不可用 | P3-1 开关化，默认最小化外传 |
| 单人兼任多角色 | 评审形同虚设 | 至少保留"测试先于实现"与 PR 自查清单两项硬门禁 |

### 8.2 本次分析的边界（未验证项，如实声明）

- **未做**端到端运行验证：仓库未配置真实 AI 服务凭证（`.env` 不含密钥），无法执行实际 LLM/生图/视频调用；因此所有时延、失败率、token 成本类指标标注为"待采集"。
- **已执行**的验证：`python -m py_compile app.py` 通过；`inspect.signature(st.image / st.dataframe / st.button)` 实测（确认 `use_column_width` 不存在、`use_container_width` 仅弃用未移除）；全仓库 AST 行数/函数长度/重复定义统计；PyPI 包版本实测（streamlit 1.62.0、pillow 11.3.0、Python 3.12.12）。
- **未验证**：各 provider 的限额与并发上限、Remotion 模板可用性、Streamlit 1.62 下是否还有其他已移除 API（需阶段 0 冒烟确认）。（原"Coze 工作流 `save_log`/`is_async` 参数语义"一项已随模块删除而失效）

### 8.3 回滚策略

1. 每阶段独立分支，合入前打 tag（`stage-N-done`）。
2. 数据结构变更必须"只加不删 + 兼容读"，出问题可回退代码而不动用户存档。
3. 迁移脚本先备份 `output/` 到 `output/.backup-<ts>/`。
4. 依赖变更保留 `requirements.lock.bak` 以便一键回退。

---

## 9. 附录

### 9.1 外部服务与配置键

| 服务 | 配置键（`.env`） | 用途 | 备注 |
| --- | --- | --- | --- |
| yunwu 文本/视觉 | `YUNWU_API_KEY` `YUNWU_CHAT_BASE_URL` `YUNWU_TEXT_MODEL` | 识图、文案、表单 | 默认模型 `gpt-5.1` |
| yunwu 图像 | `YUNWU_API_KEY` | `images/generations`、`images/edits`（**URL 硬编码在代码中**） | [image_gen.py L119-L132](../src/image_gen.py#L119-L132) |
| 智谱 BigModel 视频 | `ZHIPU_API_KEY` `ZHIPU_BASE_URL` `ZHIPU_VIDEO_MODEL` | **主**视频 provider（CogVideoX，`POST /videos/generations` + `GET /async-result/{id}`） | 2027-01-01 接入；`image_url` 实测接受 base64 data URL，无需图片中转 |
| yunwu 视频 | `YUNWU_API_KEY` `YUNWU_BASE_URL` `YUNWU_VIDEO_MODEL` | 视频任务（未配智谱 key 时使用） | 轮询 5s × 120 |
| 火山方舟 Ark 生图 | `ARK_API_KEY` `ARK_IMAGE_BASE_URL` `ARK_IMAGE_MODEL` `ARK_IMAGE_SIZE` | **主**生图 provider（OpenAI 兼容 `POST {base}/images/generations`） | 2027-01-01 接入，`image_gen._call_ark`；参考图走 `image` 字段（形态未验证） |
| grsai 生图 | `GRSAI_API_KEY` `GRSAI_BASE_URL` | 降级链兜底 | 任务制 + 轮询；key 为空时自动跳过 |
| 图片中转 | `PT_IMAGE_RELAY_URL` `PT_IMAGE_RELAY_BASE_URL` | 可选：换取公网 URL（未配置时识图/生图走 data URL 内联） | 见 P3-1 |
| ffmpeg | 系统 PATH | 两段视频拼接 | [app.py L1525-L1531](../src/app.py#L1525-L1531)，无探测与友好报错 |

### 9.2 技术债看板（滚动更新）

| 记录日期 | 内容 | 负责人 | 状态 |
| --- | --- | --- | --- |
| 2027-01-01 | v1.0 基线分析完成，问题 30 项（P0×4 / P1×11 / P2×10 / P3×3，含瓶颈 B-1~B-10） | ARCH | 已完成 |
| 2027-01-01 | 阶段 0：T0-1 `st.image` 参数（3 处）、T0-2 依赖锁定 + `requirements.lock`、T0-3 `_normalize_stock`（26 用例）、T0-4 `config.py` 启动提示 + 中转可读报错（37 用例） | ARCH/INT/QA | 已关闭 P0-1~P0-4 |
| 2027-01-01 | 遗留：`pytest` 仍为未声明开发依赖，建议 T1-1 建 `requirements-dev.txt`；项目已建 `.venv`（已加入 `.gitignore`），IDE 需手动指向 `.venv/bin/python` | QA | **已关闭（T1-3 建 `requirements-dev.txt`，pytest 已固定版本）；`.venv` 指向仍需人工设置** |
| 2027-01-01 | M-16 验证中发现并修复：旧 `requirements.lock` 不可安装（`starlette==0.41.3` 与 streamlit 1.62 的 `>=0.46.0` 冲突）——由本机 conda 环境反推 lock 所致。已改为干净 venv 真实解析后 `pip freeze` 生成，`pip check` 无冲突 + `--dry-run` 可解析 + 实装后测试/启动通过 | QA/ARCH | 已修复 |
| 2027-01-01 | 决策：`mapper.py` 与 4 个孤立脚本（`xj`/`grok`/`yunwugpt2`/`coze_zhutu`）**移入 `legacy/` 归档**，不删除（在 T2-3 执行） | ARCH | 已定，待执行 |
| 2027-01-01 | 决策：图片公网中转**保留 + 加开关与大小上限、默认开启**（阶段 5 T5-2 执行） | SEC | 已定，待执行 |
| 2027-01-01 | T1-1 完成：特征测试 37→**103** 条（新增 `test_sku_matrix`/`test_product_io`/`test_prompt_builders`/`test_platform_maps`），覆盖 SKU 矩阵、序列化恢复、提示词构建、平台映射与 URL 提取 | QA | 已完成 |
| 2027-01-01 | T1-1 发现缺陷 **P1-12**：`export_product` 未清理 `sku_image`(bytes)，上传过 SKU 图后"导出完整 JSON"抛 `TypeError`；已在 `tests/test_product_io.py` 锁定现状，待修复 | QA | 待修复 |
| 2027-01-01 | **P1-12 已修复**：`export_product` 将 `sku_image` 置 `None` 并写 `_sku_image_count`(0/1)（与既有 `_image_count` 对称），`load_product` 恢复时 `sku_image=None` 且 `pop("_sku_image_count")`；测试由 `pytest.raises(TypeError)` 改为断言正常导出 + 往返清理。`pytest -q` 103 passed；`py_compile ziduan/app/listing` 通过；真实导出→`json.loads`→`load_product` 往返验证通过，原 product 对象未被修改。存档链路（`listing.save_product`→`export_sku_rows`）本就无 `sku_image`，未改动 | QA/ARCH | 已修复 |
| 2027-01-01 | T1-2 完成：新增 `tests/test_llm_fake.py` **27 条**（103→**130 passed**），`llm` 文本/识图调用全程离线可测（`requests.post` + `sleep` 打桩，零新依赖）。变异验证：把 `RETRY_DELAY` 改 1 → 退避序列用例失败；把 `HTTPError` 加入重试白名单 → "HTTP 错误不重试"用例失败（`assert 5 == 1`），证明断言非空转；两处变异均已回滚（`git diff llm.py` 为空）。副产品：锁定 P1-7 / P1-8 现状 | QA | 已完成 |
| 2027-01-01 | T1-3 完成：新增 `requirements-dev.txt`（pytest 9.2.0 / ruff 0.17.8 / mypy 2.5.0，运行时依赖零改动）、`ruff.toml`（最小规则集 E4,E7,E9,F + 9 个既有文件 per-file-ignores 冻结 131 条存量）、`mypy.ini`（仅 ziduan/listing）。**决策**：冻结方式由 AGENTS 原写的逐行 `# noqa` 改为配置级 `per-file-ignores`，避免上百行噪声 diff，等价满足"禁止新增"。`ziduan.load_product` 加 1 行 `product: dict` 标注、删 `test_prompt_builders.py` 未用 `pytest` 导入。验证：`ruff check .` = All checks passed；`mypy` = Success (2 files)；`pytest -q` = 130 passed；反向验证：新文件（`tests/_probe.py` 探针）仍报 2 条、`app.py` 路径全豁免；删掉 `product: dict` 标注后 mypy 复现 4 条错误后已还原 | QA/ARCH | 已完成 |
| 2027-01-01 | T1-4 完成：新增 `.github/workflows/ci.yml`（push main + 任意 PR 触发；compileall → ruff → mypy → pytest；无部署、无 secrets、无 pip 缓存）。本地验证：四项步骤等价命令串行通过、YAML 用 Ruby psych 解析结构合法、action 引用经 GitHub API 核实存在并保留 `python-version` 输入。**GitHub 首跑已验证通过**：run [53151311402](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53151311402)（push `a575642`），Checkout/Setup Python/Install/Compile/Ruff/Mypy/Pytest 7 步全 success，耗时 ≈28s → §7.1 M-06~M-08 门禁自此可自动化 | QA | 已完成 |
| 2027-01-01 | **识图不再依赖公网中转**：`llm._to_data_url()` 把上传图 bytes 内联为 base64 data URL；`call_llm_vision` 的 bytes 分支改为"配了 `PT_IMAGE_RELAY_URL` 才上传，否则内联"。依据：实测 DeepSeek 接受 data URL，纯蓝图返回"蓝色"（0.64s，经应用代码路径 `llm.call_llm_vision(bytes)`）。`config.py` 把 `PT_IMAGE_RELAY_URL` 移出"AI 文案与识图"组（仅 Coze 需要）。`llm.MIME_MAP` 抽出共用。130→**131 passed**，ruff/mypy 绿 | INT/QA | 已完成 |
| 2027-01-01 | **stage4 生图接入火山方舟（Ark）**：`image_gen._call_ark()` 走 OpenAI 兼容 `POST {ARK_IMAGE_BASE_URL}/images/generations`（`response_format=url`，`watermark=false`），并置于降级链**首位**；`config.py` 的"图片生成"组必需键改为 `ARK_API_KEY`；新增 `tests/test_image_gen_ark.py`（10 条离线用例）。**真实出图已验证**（用户关闭"安全体验模式"后）：`generate_images(["红色皮质手提包"])` → Ark 直出，**16.0s**，落盘 `images/1798815831_0_e8fa6744.png`（2048×2048 RGB，5.0MB，四角近白 → 非坏图/非空图），未触发任何降级。**顺带修一个换 provider 引入的缺陷**：`YUNWU_API_KEY` 被 DeepSeek 复用后，Ark 失败仍会去打 yunwu 域名，实测每张图白等 `120s×2`（≈250s）；现加 `YUNWU_IMAGE_ENABLED`（仅当 `YUNWU_CHAT_BASE_URL` 含 yunwu.ai 才启用云雾降级）与 grsai 空 key 跳过，失败链路耗时 **250s → 0.3s**。**仍未验证**：参考图 `image` 字段形态（带参考图需先配 `PT_IMAGE_RELAY_BASE_URL`，本轮只验证了纯文生图） | INT/QA | 已完成（文生图） |
| 2027-01-01 | **决策（用户确认）**：LLM provider 收敛为 **DeepSeek 单 provider**——`.env` 的 `YUNWU_*` 三项改指 `api.deepseek.com/v1/chat/completions` + `deepseek-chat`，零代码改动（键名沿用）。真实冒烟已验证：文本 `0.37s → 'OK'`、识图（公网 URL）`2.00s → '白色'`、识图（bytes 内联）`0.64s → '蓝色'` → 推翻了先前"deepseek-chat 不支持图片"的推断。生图由火山方舟承担、视频由智谱承担（见相邻记录） | ARCH/SEC | 已定，冒烟通过 |
| 2027-01-01 | **stage5 视频接入智谱 BigModel（CogVideoX）**：`video_gen` 增加智谱分支（配置 `ZHIPU_API_KEY` 时优先，否则保持云雾），`create_video` 走 `POST {ZHIPU_BASE_URL}/videos/generations`（`image_url` 传 base64 内联图）、`query_task` 走 `GET /async-result/{id}`；新增 `_extract_video_url()` 兼容云雾 `video_url` 与智谱 `video_result[].url`；`FINAL_STATUSES` 与进度映射补充 `PROCESSING/SUCCESS/FAIL`。`config.py` 的"带货视频（普通）"必需键改为 `ZHIPU_API_KEY`。新增 `tests/test_video_gen.py`（智谱提交结构/base64 图、查询路径、轮询成功、FAIL 抛错、无智谱 key 时回退云雾、两种响应结构的地址提取）。**真实端到端已验证**：`generate_video()` → 提交 `202701012323089de2ebd5ee084647` → **36.7s** → 下载 `output/videos/video_20270101_232343.mp4`；`ffprobe` 确认 `h264 / 1024×1024 / 5.1s`，894KB（非空壳）。测试 145→**154 passed**，ruff/mypy 绿。未验证：app.py 阶段五的两段拼接（ffmpeg）与并发/限额；CogVideoX 水印参数未调 | INT/QA | 已完成 |
| 2027-01-01 | **带参考图生图也走内联，不再依赖图片公网中转**：`image_gen._image_to_data_url()` 把本地参考图转 data URL；`_call_ark()` 优先用本地路径内联、无路径才退回公网 URL；`generate_shot_images()` 在 `upload_server` 为空时不再降级成普通生图（仅当既无中转也无 Ark key 才降级）。依据：实测 Ark 接受 `image` 字段为 data URL（HTTP 200 / 8.1s）。**真实端到端已验证**：以首张生成图为参考图、`upload_server=""` 调 `generate_shot_images` → 日志确认走内联 → **14.0s** 出图 `images/1798816630_0_effb2cef.png`（2048×2048，4.8MB，md5 与参考图不同）。测试 142→**145 passed**（新增：本地图内联、路径不可读回退 URL、无中转不降级）。仍未验证：云雾/grsai 的参考图链路（当前配置下被跳过）；`ARK_IMAGE_SIZE` 取 2K 之外的值 | INT/QA | 已完成 |

| 2027-01-02 | **端到端 UI 实测（Playwright 真实浏览器 + 真实 provider，最小消耗口径：1 SKU / 主图1 / 详情图2 / 视频1 段）+ 3 个 P0 闭环**。实测路径与耗时：阶段一录入 ~26s → 阶段二识图 3.2~11.8s、文案 6.7~23.9s → 阶段三表单 3.2s → 阶段四主图 42.2s、详情图 84.5s（2 张并行）→ 阶段五文案 3.7s。**发现并修复**：① BUG-1 保存过上架数据后任意 rerun 整站白屏（[app.py](../src/app.py#L1650) 读 `l['product_name']`，而 `list_listings()` 返回键为 `name`）→ 改用 `l['name']`；② BUG-2 阶段五只认云雾 `completed`，智谱返回 `task_status=SUCCESS` 落进 `FINAL_STATUSES` 被直接标记 done 且不下载 → 新增 `video_gen.SUCCESS_STATUSES`、`extract_video_url` 转公开、状态取值改 `status or task_status`、成功/失败均给出可见提示；③ BUG-3 ffmpeg concat 清单用 `"".join(lines)` 粘成一行（`...seg1.mp4file ...`）→ 实测 `ffmpeg` 必报 `Impossible to open`（rc=254）→ 改 `"\n".join(lines)+"\n"`。**测试**：新增 [tests/test_app_smoke.py](../tests/component/test_app_smoke.py) 3 条（用 `AppTest` 真实执行 `app.py`，覆盖"有上架存档不崩溃""阶段五 SUCCESS 必下载 + concat 清单换行"），154→**158 passed**，ruff/mypy 绿；并做变异验证（把两处修复改回旧写法 → 对应用例立刻红，`assert ('')`），证明断言非空转。**真实链路复验**：智谱任务 `20270102042536ccc859114bd041a0` → `PROCESSING×6 → SUCCESS` → 判定成功 → `download_video` 703KB → concat → `h264 1080×1920 10.2s 1466KB`。**未修复（已记录待办）**：BUG-4 大图内联 Ark 必失败（5MB 图 body≈6.9MB 撞 `_call_ark` 的 10s 连接/写超时；`_save_ref_images` 还把任意字节写成 `.jpg` 且生图链路不压缩参考图，失败后 UI 静默无图——P1-9 在 UI 层坐实）；BUG-5 无第二轴时 `_render_pdd_sku` 用空字符串作 key，`sku_matrix` 里出现 `"": ""`。**未验证**：精品带货（Coze 未配 key）、一键全流程；阶段五 UI 复验最后一轮未见 `video_gen` 提交日志且无异常栈（provider 侧同一时刻单独调用正常），故 UI 层的"成功后下载"由 AppTest + provider 直连双证据支撑 | QA/ARCH | 已修复 P0×3，P1/P2 待办 |

| 2027-01-02 | **测试基线 P6（数据一致性层）发现 8 项真实数据缺陷，全部用 `tests/data_consistency/` 的 `test_已知缺陷_*` 锁定、尚未修复**：① `listing.load_product_base` 遇 `{"stage1": null}` / `sku_rows: null` 直接抛 `AttributeError`/`TypeError`，与 `load_product` 的"缺键补默认"行为不一致；② 它只 `pop("_image_count")`，漏 pop `_sku_image_count`，记录字段渗进内存态；③ `ziduan.load_product` 遇显式 `null` 子结构崩（缺键可恢复、`null` 不可恢复）；④ **BUG-5 影响面扩展**：无第二轴时空键 `"": ""` 会随 `save_listing` 一并写进上架存档 `sku_matrix`；⑤ 双轴展开后 4 行只有 2 个唯一 `sku_code`，破坏平台唯一编码要求；⑥ 库存类型漂移（存档 `int` → 上架存档 `库存` 非字符串）；⑦ `price=89`（int）经 `export_product` 仍为 `int`，与存档 schema 要求字符串冲突；⑧ 同一商品跨秒重复保存产生多份同名存档（仅同秒覆盖），不幂等。其中 ①⑦⑧ 已由 ARCH 独立复现确认（`AttributeError: 'NoneType' object has no attribute 'get'`、`price=89 int`、`product_..._110933.json` + `..._110934.json`） | QA/ARCH | 待修复 |

| 2027-01-02 | **测试基线 P7（安全合规层）确认高危项：`platform` 参数路径穿越**。`platform_maps/capture.capture_fields_from_image(platform="../escaped")` 与 `listing.save_listing(platform="../escaped")` 会**实写穿出** `MAPS_DIR` / `LISTINGS_DIR`（ARCH 独立复现：落盘 `.../escaped/女包.json` 与 `.../escaped_未知类目_111709.json`）。另确认：`_category_to_filename("..\\..\\evil")` 未中性化反斜杠（Windows 下可穿越）；300 字符类目名不截断导致 `save_listing` 抛裸 `OSError`。其余结论：硬编码密钥零命中、`.env` 未入库、异常信息不泄露 key、类目名 `/` 与绝对路径已中性化（**合规**）；上传体积无上限（P3-2）、第三方无条件外传（P3-1）、`image_gen._upload_image` 静默返回 `None`（P1-6）为**已知缺口**；纯 `pass` 处理器 9 处按基线冻结、只减不增。全部用 `tests/security/` 的 22 条用例锁定 | QA/SEC | **已修复（2027-01-02，见下条）** |

| 2027-01-02 | **P7 三项安全高危已修复（路径穿越收口）**：新增 `ziduan.safe_filename_segment()`（`/`与`\`→`_`、删控制字符、去前导点、空值兜底、UTF-8 字节截断），`listing.save_product`/`listing.save_listing`/`platform_maps.capture` 三处落盘点统一改走它。**兼容性**：保留历史替换链（`_category_to_filename` 对既有类目输出逐字不变，仓库内 `platform_maps/pdd/*.json` 实测仍可读）。**验证**：`pytest -q` 572→**574 passed**（4 条"锁定缺陷"用例翻转为"断言已修复" + 新增 2 条）、`tests/security` 24 passed、变异验证（删 `replace("\\","_")` → 安全层 2 failed，还原后全绿）、`ruff`/`mypy` 绿；手工复核 `platform="../escaped"` 落盘仍在 `LISTINGS_DIR` 内且 JSON 保留原值。**未纳入**：`image_gen._upload_image` 静默 None（P1-6）、上传体积无上限（P3-2）、第三方无条件外传（P3-1）——需产品决策，归 T5-2/T5-3。**CI**：run [53247245361](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53247245361)（`181e514`）success，≈81s | QA/SEC/ARCH | 已完成 |

| 2027-01-02 | **测试基线 P8（性能基准层）**：`tests/perf/` 8 项基准 + `baseline.json`（`--perf-record` 实跑生成，禁手写），阈值 `fail 3.0 / warn 1.2`；默认 `pytest -q` 排除 `-m perf`；变异验证（测量内插 `sleep(0.05)` → 1 failed） | QA/PERF | 已完成 |

| 2027-01-02 | **测试基线 P9（端到端层）**：`tests/e2e/` 3 个场景（冷启动五阶段导航 / 阶段一保存后重新加载 / 配置缺失横幅），真实 Playwright + 真实 Streamlit，**3 passed in 10.7s**，连跑 4 次稳定，零付费调用、零仓库污染；默认 `pytest.ini` 排除 `-m e2e`（D3 决策：不进 CI）。遗留 1 项**未确认**（快捷加载是否覆盖 `on_change` 字段，AppTest 未复现，不登记为缺陷） | QA/ARCH | 已完成 |

| 2027-01-02 | **测试基线 P10（收口）完成**：覆盖率门禁进 CI（单 step 完成 `pytest --cov=… --cov=app --cov-branch --cov-report=` → `coverage report --include=<分母A> --fail-under=80` → `--include=app.py --fail-under=60`，阈值取计划目标而非实测值）；实测 **分母 A 98%**（1110 stmts / 23 miss / 360 branch / 3 partial）、**`app.py` 92% 行**（带分支 90%）；用例 **586**（默认 572 passed / perf 11 / e2e 3）、默认路径 **33.02s**、**10 连跑 0 失败**、死代理下仍 572 passed（离线）；产出根目录 `checklist.md`，AGENTS §7.1 的 M-06/M-07 已改实测值并新增 M-17 分层用例数。**未达标 2 项未下调阈值**：C-7 分层配比（口径统一为 单元=unit+contract、集成=integration+data_consistency、组件/E2E=component+e2e 后为 264 : 213 : 76 = 3.5 : 2.8 : 1，目标 6 : 3 : 1）、C-11 安全高危项（3 项已复现并固化，待 T5-3 修复）。**CI 首跑已验证通过**：run [53246140601](https://github.com/zenglingni/product-ai-listing-agent/actions/runs/53246140601)（commit `085fd78`），8 个步骤全 success，job 耗时 ≈98s | QA/ARCH | 已完成 |

| 2027-01-02 | **存档读取器容错（"点一下就用不了"级缺陷）已修复**：实测存档放一份能被列出但结构残缺的 JSON（`stage2: null`、`sku_rows: null`），阶段一「📂 加载」（**无 try/except** 的 UI 路径）后下一次渲染抛 `KeyError: 'category'` → 整页堆栈、五阶段全不可用；同源还有 `load_product_base({"stage1": null})` → `AttributeError`、`load_product('{"stage1": null}')` → `TypeError`（app 只捕获 `ValueError`）。**修复**：`listing.load_product_base` 用 `ziduan.empty_product()` 默认结构打底再覆盖、null→空 dict、sku_rows 非列表→[]、行非 dict 丢弃、补 pop `_sku_image_count`、顶层非对象抛可读 `ValueError`；`ziduan.load_product` 的 `merge` 把 `null` 视为"未填写"并校验顶层类型。**验证**：`pytest -q` 574→**576 passed**（3 条锁定缺陷用例翻转 + 新增 1 条 AppTest 级回归），变异验证（去掉默认值打底 → 该用例立刻以 `KeyError: 'category'` 失败，还原后全绿），AppTest 手工复验 `exceptions: []`、`category: ''`，`ruff`/`mypy` 绿。**仍保留 5 项 P6 数据缺陷**（空 SKU key、`sku_code` 重复、库存类型漂移、`price` 不归一化、重复保存不幂等），均不阻断使用 | QA/ARCH | 已完成 |

| 2027-01-02 | **Coze 工作流功能整体下线（用户需求：删除该功能与代码、不影响其他功能、整条流程仍可跑通）**。删除 3 个模块：`coze_workflow.py`（通用工作流驱动 + SSE 解析）、`cozedaihuo.py`（精品带货视频）、`coze_zhutu.py`（旧版死代码脚本），合计 -758 行；`app.py` 移除对应 3 个 import、阶段五「✨ 精品带货（15秒）」tab、`_render_premium_video()`（含 `premium_script` 状态机）、一键流程中的精品视频线程，**一键流程由 6 步收敛为 5 步（①识图→②文案→③表单→④主图→⑤详情图→⑥普通视频）**，普通视频改为同线程内顺序调用（顺带关闭 P1-5 的跨线程写 `session_state`）；`prompt_video.py` 删除 `VIDEO_PREMIUM_SYSTEM_PROMPT` / `build_premium_script_prompt`；`config.py` 删除「带货视频（精品/Coze）」功能组；`llm.py` 错误文案去掉"Coze 工作流"字样；`.env.example`、`ruff.toml` per-file-ignores、`.github/workflows/ci.yml` 的 `--cov`/`--include` 同步清理。**兼容性**：`ziduan.EMPTY_PRODUCT["stage5"]` 的 `premium_*` 三个字段**保留但不读写**，旧存档仍可正常加载（`tests/contract` 契约断言不变）。**测试**：删 `tests/integration/test_coze_workflow_sse.py`（31 条）与 13 条精品/URL 提取用例，改造 `test_stage5_render`（新增"精品入口已下线"断言）、`test_main_page`（一键流程改 5 步）、`test_config`、`test_input_boundaries`（纯 pass 基线 9→6）、`test_relay_guard`、`e2e/conftest`。**验证**：`pytest -q` 576→**532 passed**（0 failed，14 deselected）、`ruff`/`mypy`/`compileall` 全绿、覆盖率门禁分母 A **99%**（890 stmts）+ `app.py` **89%** 均达标；CLI 环境无 Coze 密钥，精品链路本就不可用，故本次无功能倒退 | ARCH/QA | 已完成 |

| 2027-01-02 | **注释工程 + 文档对齐（用户需求：代码含测试代码详细中文注释、文档对齐）**。范围：`src/` 22 个生产文件（`ziduan`/`listing`/`config`/`platform_maps.capture`/`image_gen`/`video_gen`/`llm`/`prompt*`/`ui/*`/`app.py`）逐个补模块 docstring 与函数级 docstring（公共函数带 `Args/Returns/Raises`）；`src/legacy/` 4 个历史文件只补模块级"已弃用"说明（`yunwugpt2.py` 原首行注释误写成"云雾视频生成界面"、文末还残留一行重复注释，已更正/清理）；`tests/` 33 个测试文件按分层补模块三段式说明（场景/验证点/预期）+ 每个用例一行「场景 → 验证点 → 预期」+ 每个 fixture/私有 helper/HTTP 替身一行说明。**逻辑零改动的证据**：逐文件 AST 比对（剥离 docstring 后 `ast.dump` 与 `HEAD` 完全一致）全部 `[OK]`。**验证**：`pytest -q` **578 passed, 1 skipped, 11 deselected in 12.78s**；分母 A **99%**（981 stmts / 4 miss / 302 branch / 4 partial）、分母 B **91%**（1343 stmts / 98 miss / 458 branch / 64 partial）；`pytest -m perf` **11 passed / 0.84s**；`python3 -m pytest tests/e2e -m e2e -q` **3 passed / 9.81s**；死代理离线 **578 passed / 12.99s**；`ruff` / `mypy` / `compileall` 全绿。**文档对齐**：修 `docs/checklist.md` 3 处 `docs/docs/…` 死链；用例数口径统一为实测 **592**（unit 193 / component 70 / integration 135 / contract 101 / e2e 3 / data_consistency 55 / perf 11 / security 24）；C-7 配比回填 **294 : 190 : 73 = 4.0 : 2.6 : 1**（仍未达标，阈值未下调）；README / AGENTS §7.1 / checklist §0、§2、§3、§5 全部改实测值，历史阶段快照（checklist §1/§9/§10）标注"历史快照、当前值以 §0/§2 为准" | QA/ARCH | 已完成 |

### 9.3 接口契约变更记录
| 日期 | 接口 | 变更 | 批准人 |
| --- | --- | --- | --- |
| — | — | 暂无 | — |
