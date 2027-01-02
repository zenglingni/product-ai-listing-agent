# 测试执行指南（testing-guide.md）

> 文档类型：操作手册（How-to）/ 测试执行单一入口
> 版本：v1.0 · 日期：2027-01-02 · 适用提交：`a524880` 之后（目录重构 + 生命周期脚本落地）
> 上游：[test-plan.md](test-plan.md)（分层计划与 DoD）、[checklist.md](checklist.md)（逐项验收）、[AGENTS.md](AGENTS.md)（指标与退出判定）
> 口径：本文所有命令与数字均为**本机实测**（macOS 26.6.2 arm64 / Python 3.12.12 / bash 3.2.57）。
> 换机器后数字可能漂移，但命令与判定口径不变；性能阈值漂移需按 §5 重建基线。

---

## 0. 一次性准备

```bash
cd <仓库根>

python3 -m venv .venv                                    # 已有 .venv 可跳过
.venv/bin/python -m pip install -r requirements-dev.txt  # 运行时依赖 + pytest/ruff/mypy/coverage/jsonschema
cp .env.example .env                                     # 仅手工冒烟（§7）需要填 key
```

两点前提，搞错了会出一堆假故障：

1. **所有命令都在仓库根执行**：`listing.py` 用相对 CWD 的 `./output`、`./output/listings` 定位存档目录。
2. **测试全部离线**：LLM / 生图 / 视频 provider 在测试里被打桩，**不需要真实 API key，也不产生费用**。
   需要真实调用的只有手工冒烟里的 AI 按钮。

---

## 1. 最快验证（等价 CI 的四条命令）

```bash
python -m compileall -q . -x '(\.venv|node_modules|output|images)'   # 语法体检
.venv/bin/ruff check .                                              # 静态检查（最小规则集 + 历史冻结）
.venv/bin/mypy                                                      # 类型检查（仅 src/ziduan.py、src/listing.py）
.venv/bin/python -m pytest -q                                       # 默认测试层
```

实测基线（2027-01-02）：`578 passed, 1 skipped, 11 deselected`，约 14s。
那个 `1 skipped` 是 `tests/e2e/conftest.py` 的 playwright `importorskip`（见 §5），属预期。

---

## 2. 分层测试矩阵

八个 Python 层 + 一个 shell 层。**每层一个目录、互不混放**（AGENTS 硬规则）。

| 层 | 目录 | 用例数 | 命令 | 外部依赖 | 进 CI |
| --- | --- | --- | --- | --- | --- |
| L1 单元 | `tests/unit` | 193 | `.venv/bin/python -m pytest tests/unit -q` | 无 | 是 |
| L2 组件 | `tests/component` | 70 | `.venv/bin/python -m pytest tests/component -q` | 无（Streamlit AppTest 进程内） | 是 |
| L3 集成 | `tests/integration` | 135 | `.venv/bin/python -m pytest tests/integration -q` | 无（仅 mock provider 边界） | 是 |
| L4 契约 | `tests/contract` | 101 | `.venv/bin/python -m pytest tests/contract -q` | 无（JSON Schema + fixtures） | 是 |
| L5 端到端 | `tests/e2e` | 3 | `python3 -m pytest tests/e2e -m e2e -q` | playwright + chromium + 真实 Streamlit | 否 |
| L6 数据一致性 | `tests/data_consistency` | 55 | `.venv/bin/python -m pytest tests/data_consistency -q` | 无 | 是 |
| L7 性能基准 | `tests/perf` | 11 | `.venv/bin/python -m pytest -m perf -q` | 无（但结果与机器相关） | 否 |
| L8 安全合规 | `tests/security` | 24 | `.venv/bin/python -m pytest tests/security -q` | 无 | 是 |
| L9 脚本自测 | `tests/shell` | 47 断言 | `bash tests/shell/test_lifecycle.sh` | 无（会真实起停一次服务） | 仅 `bash -n` |

常用技巧：

```bash
# 只跑匹配的用例
.venv/bin/python -m pytest tests/unit -q -k sku_matrix
.venv/bin/python -m pytest tests/security -q -k 路径穿越

# 第一条失败就停 + 打印局部变量（排查用）
.venv/bin/python -m pytest tests/component -q -x -vv --tb=long -l

# 看用例清单而不执行
.venv/bin/python -m pytest tests/contract --collect-only -q
```

---

## 3. 覆盖率门禁（两条口径，必须分别跑）

```bash
.venv/bin/python -m pytest -q \
  --cov=ziduan --cov=listing --cov=config --cov=llm \
  --cov=image_gen --cov=video_gen \
  --cov=prompt --cov=prompt_pdd --cov=prompt_video \
  --cov=platform_maps.capture \
  --cov=app --cov=ui --cov-branch --cov-report=

# 分母 A：逻辑层 10 个模块，行+分支合并 >= 80%
.venv/bin/python -m coverage report \
  --include="src/ziduan.py,src/listing.py,src/config.py,src/llm.py,src/image_gen.py,src/video_gen.py,src/prompt.py,src/prompt_pdd.py,src/prompt_video.py,src/platform_maps/capture.py" \
  --fail-under=80

# 分母 B：表现层（app.py + ui 包），行+分支合并 >= 60%
.venv/bin/python -m coverage report --include="src/app.py,src/ui/*.py" --fail-under=60
```

实测（2027-01-02）：分母 A **99%**（981 statements / 302 branch）、分母 B **91%**（1,343 statements / 458 branch）。

**必须记住的坑**：`coverage report --include` 的模式**要带 `src/` 前缀**。
写成 `ui/*.py`、`platform_maps/capture.py` 这类带斜杠的旧模式时，搬迁后会匹配不到任何文件——
命令仍然"通过"，但分母里悄悄少掉 1,336 行 UI 代码与 40 行 capture.py，属于假绿。
自检办法：看 `TOTAL` 的 statements 数量级是否与上表一致。

---

## 4. 性能基准层（L7，默认不跑）

```bash
.venv/bin/python -m pytest -m perf -q               # 与 tests/perf/baseline.json 比对
.venv/bin/python -m pytest -m perf --perf-record -q # 重写基线（仅性能相关改动后才做）
```

- 判据：超基线 **1.2 倍告警**、**3 倍失败**；
- `tests/perf/baseline.json` **禁止手写**，只能由 `--perf-record` 实跑生成；
- 换机器 / 换 Python 版本后必须重建基线，否则数字无意义。

---

## 5. 端到端层（L5，真实浏览器，两套解释器）

```bash
python3 -m pytest tests/e2e -m e2e -q      # 实测 3 passed，约 10s
```

为什么必须用系统 `python3`：驱动方（pytest + playwright + chromium）装在系统 Python 里，
而被驱动的应用必须用 `.venv/bin/python -m streamlit run src/app.py`（streamlit 只装在 venv）。

默认 `pytest -q` 会跳过本层（`pytest.ini`: `addopts = -m "not e2e and not perf"`）。
三个场景：冷启动五阶段导航、阶段一保存后重新加载、配置缺失横幅。

隔离方式：每个用例在 `tmp_path` 里以 `cwd=tmp_path` 启动服务，用内核分配的空闲端口，
仓库 `output/`、`images/` 零写入。

---

## 6. 生命周期脚本自测（L9）

```bash
bash tests/shell/test_lifecycle.sh
```

47 条断言分五组：

1. 参数解析：非数字端口 / 越界端口 / 非法级别 / 非正超时 / 未知参数 / 未知命令，全部必须被拒绝（退出码 2）；
2. 依赖缺失：`--python <不存在>` 必须返回 4 且给出可复制的修复命令；
3. 启动链路：真实拉起 → 健康端点 ok → 日志含「时间戳 + 级别」→ 重复启动返回 3 且 PID 不变；
4. 停止链路：SIGTERM 优雅退出 → PID/锁被清理 → 重复停止返回 3；
5. 异常场景：端口占用（6）、陈旧 PID 文件自愈、陈旧锁自愈、PID 复用保护（拒绝误杀）、restart 后 PID 必须变化。

全程用 `mktemp` 目录 + 随机端口，不污染仓库 `.run/`。

---

## 7. 手工冒烟（唯一需要人眼确认的部分）

```bash
./scripts/appctl.sh start -p 8601     # 若 8501 被其它项目占用则换端口
./scripts/appctl.sh status            # 应显示「运行中 + 健康检查 ok」
# 浏览器打开 http://127.0.0.1:8601
./scripts/appctl.sh stop
```

界面走查清单（每步只验"渲染正确 + 无异常块"，不验文案质量）：

| 步骤 | 操作 | 通过判据 |
| --- | --- | --- |
| 1 阶段一 | 填类目/名称/材质，加 1 行 SKU（颜色+价格+库存），上传 1 张实拍图，点 💾 保存 | 无 `st.exception`；`output/products/` 出现 `product_*.json` |
| 2 阶段二 | 点生成详细字段（需 `YUNWU_API_KEY`） | 卖点/标题/描述/SEO 被填充，无红色报错 |
| 3 阶段三 | 选 PDD 类目 → 生成平台字段（需 key） | 表单字段按类目 1:1 填充 |
| 4 阶段四 | 选主图/详情图设置（真生图需 `ARK_API_KEY`，**会产生费用**） | 提示词生成成功；图落在 `output/images/` |
| 5 阶段五 | 选参考图 → 生成口播文案（真视频需 `ZHIPU_API_KEY`） | 两段脚本生成成功 |
| 6 存档闭环 | 顶部「📂 商品存档」→ 加载刚保存的商品 | 名称/类目/SKU 行回显正确 |

**不想花钱**：只做 1、3、6 步。未配置 key 时界面会显示"缺少配置"提示，这是预期行为，不是 bug。

---

## 8. 异常路径的手工验证（脚本层）

```bash
./scripts/appctl.sh start -p 8601 && ./scripts/appctl.sh start -p 8601  # 第二次 → 退出码 3「已在运行」
./scripts/appctl.sh stop && ./scripts/appctl.sh stop                    # 第二次 → 退出码 3「未在运行」（幂等）
./scripts/start.sh --port abc                                          # → 2，提示端口非法
./scripts/start.sh --log-level verbose                                 # → 2，提示级别非法
./scripts/start.sh --python /nonexistent/python                        # → 4，提示 venv 修复
./scripts/stop.sh --stop-timeout 0                                     # → 2，提示超时非法
```

退出码契约：`0` 成功 / `2` 参数错误 / `3` 状态冲突（幂等）/ `4` 依赖缺失 / `5` 超时 / `6` 端口占用。

---

## 9. CI 门禁

`.github/workflows/ci.yml` 在 **push main + 任何 PR** 触发，串行执行：

```
Compile check → Ruff → Shell script syntax check（bash -n）→ Mypy → Pytest + coverage gate
```

- 覆盖率门禁与 pytest 合并成同一个 step（同一套用例只跑一遍）；
- 本地等价复现 = §1 四条命令 + §3 两条 coverage 命令；
- e2e 与 perf **不进 CI**（慢 / 机器相关），需要时按 §4、§5 本地跑；
- 本机 `gh` 未登录时，可用公开 API 查结论：
  `curl -s https://api.github.com/repos/<owner>/<repo>/actions/runs?per_page=3`

---

## 10. 测试边界（明确"不测什么"）

- **真实第三方 AI 服务不测**：全部打桩，避免费用与不稳定；
- **生成图/视频不做画质断言**：只校验产物存在、可被 PIL/格式校验、落盘路径在允许目录内；
- **性能阈值不是正确性断言**：受机器影响，只用于发现回归量级变化；
- **平台侧真实上架不测**：本仓库只产出字段与素材，发布动作不在范围内。

---

## 11. 常见坑速查

| 现象 | 根因 | 处理 |
| --- | --- | --- |
| `ModuleNotFoundError: ziduan` | 没走 pytest 的 `pythonpath = src` | 用 `.venv/bin/python -m pytest`，别直接 `python tests/xxx.py` |
| e2e 全部 skip | `.venv` 内没有 playwright | 用系统 `python3 -m pytest tests/e2e -m e2e` |
| `start` 返回 6 | 目标端口已被占用 | 换端口（`-p 8601`），或先查占用者 `lsof -i :8501` |
| 存档落到奇怪位置 | `listing.py` 依赖相对 CWD | 所有命令都在仓库根执行 |
| 覆盖率异常高 / TOTAL 小得离谱 | `--include` 模式未匹配到文件 | 加 `src/` 前缀，核对 statements 量级 |
| perf 层报"基线缺失" | 没跑过 `--perf-record` 或换了机器 | 按 §4 重建 `tests/perf/baseline.json` |
| shell 套件偶发失败 | 端口被并发进程抢占 | 重跑一次；持续失败则记录 `--run-dir` 下的日志定位 |

---

## 12. 本指南的维护触发条件

出现以下任一变更时，必须同步更新本文，否则会变成误导来源：

1. 新增/删除测试层或测试目录；
2. 改动 `pytest.ini`（`testpaths`、`pythonpath`、`addopts` 标记策略）；
3. 改动覆盖率口径（分母组成、阈值、`--include` 模式）；
4. 入口脚本路径变化（`src/app.py`）或启动方式变化；
5. 生命周期脚本的命令、选项、退出码契约变化。
