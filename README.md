# product-ai-listing-studio

[![CI](https://github.com/zenglingni/product-ai-listing-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zenglingni/product-ai-listing-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-ff4b4b.svg)](https://streamlit.io/)

一个把「商品实拍图 + 少量基础事实」加工成「可直接上架的商品内容」的 AI 流水线：
文案、平台字段、AI 主图/详情图、带货短视频，五个阶段逐步产出，每一步都落盘、可回溯、可重来。

面向跨境电商运营者：与其在十几个提示词窗口之间来回粘贴，不如走一条固定、可复现的流水线。

![商品内容流水线](docs/assets/product-listing-workflow.jpg)

---

## 一、这套工具解决什么问题

| 你的原始材料 | 加工后得到 |
| --- | --- |
| 5 张实拍图 + 材质/尺码/货源等基础事实 | 卖点、标题、详情描述、规格、关键词、SEO 标签 |
| 商品通用字段 | 平台专用结构（PDD 类目字段 1:1 填表、其他平台可扩展） |
| 提示词 | AI 主图（按颜色，每色 5 张）+ 详情图 12 张 |
| 两段口播脚本 | 10 秒 + 10 秒带货视频，本地自动拼接 |

不是"一键生成一个网页"，而是**每个阶段都能停下来人工改**，改完继续往下走。

---

## 二、五阶段工作流

| 阶段 | 做什么 | 需要什么 | 产出 |
| --- | --- | --- | --- |
| 1 基础字段 | 录入类目、名称、材质、尺码、货源、价格、SKU 行、实拍图 | 无（纯本地） | `st.session_state["product"]["stage1"]`，可存为存档 |
| 2 AI 详细字段 | 识图 + 文案生成 | `YUNWU_API_KEY` | 卖点/标题/描述/规格/关键词/SEO |
| 3 平台适配 | 按类目选平台字段定义 → LLM 1:1 填表 | `YUNWU_API_KEY` | 平台字段表（如 PDD 表单） |
| 4 图片生成 | LLM 出提示词 → 多 provider 生图 | `ARK_API_KEY`（主）| 主图 5 张/色、详情图 12 张 |
| 5 带货视频 | 口播文案 → 视频任务 → 下载 → 拼接 | `ZHIPU_API_KEY`（主）| 两段视频（`ffmpeg` 可用时合并） |

设计要点：

- **状态单一来源**：全过程只有一个 `st.session_state["product"]`，含 `stage1..stage5`，阶段之间不各自藏状态。
- **降级链**：生图与视频都有主 provider + 备选 provider，主 provider 未配置时不会白等超时。
- **按需配置**：没有 key 也能启动、能录入、能存盘、能导出，只是对应 AI 按钮会提示缺配置。

---

## 三、目录结构

```text
src/                     全部 Python 源码（导入根）
  app.py                 Streamlit 入口：加载 .env、配日志、调 ui.pipeline.main()
  config.py              环境变量校验 + 并发/轮询/缓存阈值
  ziduan.py              商品数据模型 EMPTY_PRODUCT、SKU 矩阵、导出/恢复
  listing.py             商品存档与上架存档读写（相对 CWD 的 ./output）
  llm.py                 文本/识图调用、JSON 清洗、图片压缩、重试
  image_gen.py           生图调度（多 provider 降级 + 并发限流）
  video_gen.py           视频任务提交/轮询/下载
  prompt.py              阶段二文案与识图提示词
  prompt_pdd.py          PDD 文案、表单填写、主图/详情图提示词
  prompt_video.py        两段视频脚本提示词与解析
  ui/                    表现层
    pipeline.py          页面配置、导航、存档区、一键全流程
    stage1.py .. stage5.py  各阶段渲染
    common.py            路径常量（SRC_ROOT/MAPS_ROOT）与会话状态读写
    pdd_form.py          PDD 表单渲染
    sku_editor.py        SKU 行编辑
  platform_maps/         平台字段定义代码（capture.py）+ 类目数据（pdd/*.json）
  legacy/                历史归档死代码（不参与质量门禁，保留不删）

tests/                   分层测试（九层，见「六、测试」）
scripts/                 生命周期脚本
  appctl.sh              统一入口：start / stop / restart / status
  start.sh  stop.sh      启动与停止
  common.sh              公共库：日志、原子锁、PID、探测、清理
docs/                    spec / design / tasks / test-plan / checklist / testing-guide / AGENTS
re/my-video/             Remotion 视频合成模板（Node 项目，独立于主程序）
output/                 运行期产物：products、listings、videos（gitignored）
images/                 运行期产物：生成的图片（gitignored）
.run/                   脚本运行期状态：pid、锁、日志（gitignored）
```

`src/` 是导入根，模块按扁平名导入（`import config`、`from ziduan import ...`、`from ui.pipeline import main`），因此**不需要设置 PYTHONPATH**。

---

## 四、环境要求

| 项 | 要求 | 说明 |
| --- | --- | --- |
| Python | 3.12（实测 3.12.12） | `pytest.ini`/`mypy.ini`/`ruff.toml` 均按 py312 配置 |
| 运行时依赖 | `requirements.txt` | Streamlit 1.62.0、requests、python-dotenv、Pillow（版本固定，勿随意升级） |
| 开发依赖 | `requirements-dev.txt` | pytest、pytest-cov、coverage、jsonschema、ruff、mypy |
| 系统 `ffmpeg` | 可选 | 仅用于把两段视频拼成一条；没有它两段视频照样生成，只是不合并 |
| Node.js | 可选 | 仅 `re/my-video`（Remotion 模板）需要，主程序不依赖 |
| 操作系统 | Linux / macOS | 生命周期脚本兼容 bash 3.2（macOS 自带版本） |

---

## 五、快速开始

### 1. 准备环境

```bash
cd <仓库根>

# 已有 .venv 可跳过
python3 -m venv .venv

# 运行时 + 开发依赖（跑测试必须装这份）
.venv/bin/python -m pip install -r requirements-dev.txt

# 只部署不带测试时，用这份即可
# .venv/bin/python -m pip install -r requirements.txt
```

### 2. 配置密钥

```bash
cp .env.example .env
```

按需填写，**一个都不填也能启动**（界面会提示缺哪项、影响什么）。至少要用的三个：

```env
YUNWU_API_KEY=     # 文案 + 识图
ARK_API_KEY=       # 生图（火山方舟）
ZHIPU_API_KEY=     # 带货视频（智谱 CogVideoX）
```

### 3. 启动

推荐用脚本入口（自动做依赖检查、端口检查、健康确认、日志落盘）：

```bash
./scripts/appctl.sh start -p 8501
```

也可以直接用 Streamlit（**工作目录必须是仓库根**，因为存档路径是相对的 `./output`）：

```bash
streamlit run src/app.py
```

浏览器打开 <http://127.0.0.1:8501> 即可。

---

## 六、生命周期脚本

`scripts/appctl.sh` 是唯一入口，零第三方依赖，Linux/macOS 通用。

```bash
# 启动：指定端口与日志级别
./scripts/appctl.sh start -p 8600 -l debug

# 查看状态：pid、地址、已运行时长、健康检查、日志位置
./scripts/appctl.sh status

# 重启：先优雅停止再启动
./scripts/appctl.sh restart --stop-timeout 10

# 停止：SIGTERM 优雅退出，超时升级 SIGKILL，并清理残留与缓存
./scripts/appctl.sh stop
```

### 命令与选项

| 子命令 | 选项 | 行为 |
| --- | --- | --- |
| `start` | `-p/--port`（默认 8501）、`-a/--address`（默认 127.0.0.1）、`-e/--env-file`（默认 `.env`）、`-l/--log-level`（debug/info/warning/error）、`--python`、`--run-dir`、`--ready-timeout`（默认 60s）、`--` 之后原样透传给 streamlit | 检查解释器与依赖 → 校验参数 → 检查端口 → 抢单实例锁 → 后台启动 → 轮询健康端点 → 打印状态块；任何一步失败都回滚，不留"pid 指向死进程"的脏状态 |
| `stop` | `--stop-timeout`（默认 30s）、`--no-clean`、`--run-dir` | SIGTERM 等待优雅退出 → 超时 SIGKILL → 清理命令行含本应用的残留进程 → 清理运行期产物与可再生成的缓存 |
| `restart` | 上述两组选项 | 先 stop 再 start；"本来就没在运行"不算失败 |
| `status` | `--run-dir` | 只读，不发信号、不改文件 |

### 退出码契约

| 码 | 含义 | 典型场景 |
| --- | --- | --- |
| `0` | 成功 | 启动成功 / 停止成功 |
| `2` | 参数错误 | 端口非数字、端口越界、级别非法、超时非正数、未知参数 |
| `3` | 状态冲突（幂等） | 已在运行时再次 start、未运行时 stop、status 未运行 |
| `4` | 依赖缺失 | 解释器不存在、streamlit/requests/dotenv/Pillow 缺包、入口文件缺失 |
| `5` | 超时 | 就绪等待超时、SIGKILL 后进程仍在 |
| `6` | 端口被占用 | 目标端口已有监听 |

### 运行期目录与日志

所有状态落在 `.run/`（已 gitignore）：

```text
.run/app.pid          主进程 PID
.run/app.meta         端口、地址、环境文件、级别、启动时间
.run/app.lock/        单实例锁（mkdir 原子锁，含 owner.pid）
.run/app.log          脚本自身日志（带时间戳与级别）
.run/streamlit.log    应用 stdout/stderr 原样输出
```

日志格式示例：

```text
2027-01-02 15:17:47 [INFO] 启动命令：.venv/bin/python -m streamlit run src/app.py --server.port 8601
2027-01-02 15:17:48 [INFO] 启动成功（pid 3943，端口 8601）
2027-01-02 15:17:49 [INFO] 主进程已退出（方式 SIGTERM，耗时约 1s）
```

三个安全设计（不是随便写的）：

1. **单实例锁用 `mkdir` 原子性**，不用 `flock`（macOS 没有）；`kill -9` 后留下的陈旧锁会自动回收。
2. **杀进程前过 `pid_is_ours`**：校验 `ps` 命令行同时含 `streamlit` 与 `src/app.py`，防止 PID 被系统复用后误杀无关进程。
3. **清理走显式白名单**：只删 pid/meta/锁/`src|tests` 下的 `__pycache__`/`.pytest_cache`，**保留日志**便于复盘，绝不触碰 `.env`、`output/`、`images/`、`platform_maps/*.json`。

---

## 七、测试

### 30 秒快速验证（与 CI 等价）

```bash
# 语法体检
python -m compileall -q . -x '(\.venv|node_modules|output|images)'

# 静态检查
.venv/bin/ruff check .

# 类型检查（仅 src/ziduan.py、src/listing.py）
.venv/bin/mypy

# 默认测试层（除 e2e / perf 外全部）
.venv/bin/python -m pytest -q
```

实测基线：`578 passed, 1 skipped, 11 deselected`，约 12.8 秒；全量 **592** 条用例（含 perf 11 + e2e 3）。测试**全部离线**，AI provider 全部打桩，不花钱、不需要 key。

### 九个测试层

| 层 | 目录 | 用例数 | 命令 | 是否需要外部依赖 |
| --- | --- | --- | --- | --- |
| L1 单元 | `tests/unit` | 193 | `.venv/bin/python -m pytest tests/unit -q` | 无 |
| L2 组件 | `tests/component` | 70 | `.venv/bin/python -m pytest tests/component -q` | 无（Streamlit AppTest 进程内） |
| L3 集成 | `tests/integration` | 135 | `.venv/bin/python -m pytest tests/integration -q` | 无（仅打桩 provider 边界） |
| L4 契约 | `tests/contract` | 101 | `.venv/bin/python -m pytest tests/contract -q` | 无 |
| L5 端到端 | `tests/e2e` | 3 | `python3 -m pytest tests/e2e -m e2e -q` | playwright + chromium（装在系统 Python） |
| L6 数据一致性 | `tests/data_consistency` | 55 | `.venv/bin/python -m pytest tests/data_consistency -q` | 无 |
| L7 性能基准 | `tests/perf` | 11 | `.venv/bin/python -m pytest -m perf -q` | 无（结果与机器相关） |
| L8 安全合规 | `tests/security` | 24 | `.venv/bin/python -m pytest tests/security -q` | 无 |
| L9 脚本自测 | `tests/shell` | 47 断言 | `bash tests/shell/test_lifecycle.sh` | 无（会真实起停服务数次，隔离在临时目录） |

说明：

- `pytest.ini` 默认 `-m "not e2e and not perf"`，所以 `pytest -q` 里的那个 `1 skipped` 是 e2e 层缺 playwright 的预期跳过；
- e2e 必须两套解释器：驱动方用系统 `python3`（playwright 装在这里），被测应用用 `.venv/bin/python`（streamlit 装在这里）；
- perf 层基线在 `tests/perf/baseline.json`，**禁止手写**，只能用 `--perf-record` 实跑生成；超基线 1.2 倍告警、3 倍失败。

### 覆盖率门禁

```bash
# 采集（与 CI 完全一致）
.venv/bin/python -m pytest -q \
  --cov=ziduan --cov=listing --cov=config --cov=llm \
  --cov=image_gen --cov=video_gen \
  --cov=prompt --cov=prompt_pdd --cov=prompt_video \
  --cov=platform_maps.capture \
  --cov=app --cov=ui --cov-branch --cov-report=

# 分母 A：逻辑层 10 个模块，门禁 >= 80%
.venv/bin/python -m coverage report \
  --include="src/ziduan.py,src/listing.py,src/config.py,src/llm.py,src/image_gen.py,src/video_gen.py,src/prompt.py,src/prompt_pdd.py,src/prompt_video.py,src/platform_maps/capture.py" \
  --fail-under=80

# 分母 B：表现层（app.py + ui 包），门禁 >= 60%
.venv/bin/python -m coverage report --include="src/app.py,src/ui/*.py" --fail-under=60
```

当前实测：分母 A **99%**（981 statements）、分母 B **91%**（1,343 statements）。

⚠️ `--include` 的路径模式**必须带 `src/` 前缀**。写成 `ui/*.py` 这类带斜杠的旧模式会匹配不到文件，命令照样"通过"，但分母里悄悄少了 1,336 行 UI 代码——这是假绿。

更细的执行步骤（含手工冒烟走查清单、常见坑速查）见 **[docs/testing-guide.md](docs/testing-guide.md)**。

---

## 八、配置项

所有密钥只从环境变量读取，`.env` 已 gitignore。`src/config.py` 只判断"是否已配置"，不校验有效性、不发网络请求、不阻止启动。

### 必需的 key

| 变量 | 用于 | 缺失影响 |
| --- | --- | --- |
| `YUNWU_API_KEY` | 文案生成、识图、部分视频 | 阶段二/三不可用 |
| `ARK_API_KEY` | 主图与详情图（火山方舟） | 阶段四不可用 |
| `ZHIPU_API_KEY` | 带货视频（智谱 CogVideoX） | 阶段五不可用 |

### 可选的 key 与调参

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `GRSAI_API_KEY` / `GRSAI_BASE_URL` | 空 / `https://grsaiapi.com` | 生图降级备选 provider |
| `PT_IMAGE_RELAY_URL` / `PT_IMAGE_RELAY_BASE_URL` | 空 | 可选图片公网中转；不配则走 base64 内联 |
| `YUNWU_TEXT_MODEL` | `gpt-5.1` | 文本模型 |
| `YUNWU_VIDEO_MODEL` | `grok-video-3-10s` | 备选视频模型 |
| `ARK_IMAGE_MODEL` / `ARK_IMAGE_SIZE` | `doubao-seedream-5-5-261028` / `2K` | 生图模型与尺寸 |
| `ZHIPU_VIDEO_MODEL` | `cogvideox-flash` | 视频模型 |
| `IMAGE_CONCURRENCY` | `3` | 生图并发上限（防止触发限流） |
| `VIDEO_POLL_INTERVAL` / `VIDEO_POLL_TIMEOUT` | `5` / `120` | 视频轮询间隔（秒）与最大次数 |
| `INDEX_CACHE_MAX` | `512` | 存档列表索引缓存条数上限 |

补充说明：

- 生图与视频都支持 **base64 内联传图**，因此中转服务只是兜底，可长期留空；
- 非法值（如 `IMAGE_CONCURRENCY=0`）会回落到默认值而不是崩溃——启动可用性优先；
- **带默认值的地址/模型变量（`*_BASE_URL`、`*_MODEL`）不要留空**：`os.getenv` 的默认值只在"变量未定义"时生效，写成 `YUNWU_BASE_URL=` 会把请求地址覆盖成空串。不需要时请删除整行。

---

## 九、产物与数据落盘

| 路径 | 内容 | 是否入库 |
| --- | --- | --- |
| `output/products/product_*.json` | 商品存档 | 否（gitignored） |
| `output/listings/<平台>_<类目>_*.json` | 上架存档 | 否 |
| `images/` | 生成的图片 | 否 |
| `output/videos/` | 生成的视频 | 否 |
| `src/platform_maps/pdd/*.json` | **用户录入的类目字段定义** | 是（属源码数据，视为用户数据，不可随意改） |
| `.env` | 密钥 | 否 |

存档是有损的：为控制体积，`save_product` 会丢弃图片 bytes 与识图印象，重新加载后需要重新上传实拍图。这是既定设计，不是 bug。

---

## 十、文档索引

| 文档 | 内容 |
| --- | --- |
| [docs/testing-guide.md](docs/testing-guide.md) | 测试执行手册：逐层命令、门禁口径、手工冒烟清单、常见坑 |
| [docs/test-plan.md](docs/test-plan.md) | 测试基线计划与各阶段实测记录 |
| [docs/checklist.md](docs/checklist.md) | 验收清单与逐项结论 |
| [docs/spec.md](docs/spec.md) | 需求规格（目标、边界、验收条件） |
| [docs/design.md](docs/design.md) | 技术设计与模块职责、依赖方向 |
| [docs/tasks.md](docs/tasks.md) | 原子任务清单与状态 |
| [docs/AGENTS.md](docs/AGENTS.md) | 架构手册：硬规则、分层视图、指标、技术债看板 |

---

## 十一、常见问题

**Q：没有 API key 能跑起来吗？**
能。界面会显示"缺少 X 项配置"的提示条，录入、存盘、导出、加载都正常，只有对应的 AI 按钮不可用。

**Q：启动报端口被占用（退出码 6）？**
换端口：`./scripts/appctl.sh start -p 8601`。查占用者：`lsof -i :8501`。

**Q：为什么必须在仓库根执行命令？**
`src/listing.py` 用相对的 `./output/products`、`./output/listings` 定位存档；在别处执行会把存档写到意外位置。

**Q：`pytest -q` 显示 1 skipped 是失败吗？**
不是。那是 e2e 层缺 playwright 的预期跳过；要跑请用系统 `python3 -m pytest tests/e2e -m e2e`。

**Q：改了代码后覆盖率突然"变高"了？**
检查 `coverage report --include` 是否带 `src/` 前缀，以及 `TOTAL` 的 statements 量级是否合理（分母 A 约 981、分母 B 约 1,343）。

**Q：`stop` 会不会删掉我的商品数据？**
不会。清理是显式白名单，只删 pid/锁/可再生成的缓存；`output/`、`images/`、`.env`、`platform_maps/*.json` 一律不动，日志也会保留。

---

## 十二、安全说明

本仓库不包含任何凭据：provider key、中转地址、workflow ID 全部通过环境变量注入。发布前曾出现在本地源码中的任何 key，都应视为已泄露并在 provider 侧轮换。

生成的媒体与本地草稿只留在磁盘（`output/`、`images/`），不入库。

---

## 十三、许可证

MIT — 见 [LICENSE](LICENSE)。

## 十四、关键词

`ai-ecommerce`、`product-listing`、`cross-border-ecommerce`、`marketplace-automation`、`product-copywriting`、`image-generation`、`video-generation`、`streamlit`、`remotion`、`tiktok-shop`、`shopify`、`amazon-listing`、`pdd`、`sku-generator`、`seo-keywords`

中文关键词：AI 电商、商品上架、跨境电商、商品文案、AI 生成主图、AI 生成详情图、带货视频、上架字段映射、SKU 矩阵、Amazon Listing、Shopify 商品描述、TikTok Shop、拼多多上架、SEO 关键词、商品内容自动化。
