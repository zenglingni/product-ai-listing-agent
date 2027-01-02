# product-ai-listing-studio

[![CI](https://github.com/zenglingni/product-ai-listing-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zenglingni/product-ai-listing-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-ff4b4b.svg)](https://streamlit.io/)

An AI content pipeline that turns product photos plus a few basic facts into marketplace-ready listings: selling copy, platform-specific fields, AI-generated product images, and short selling videos.

Built for cross-border ecommerce operators who need a repeatable, stage-by-stage workflow instead of a pile of one-off prompts.

![Product listing workflow](docs/assets/product-listing-workflow.jpg)

## Workflow

Five stages, each with its own screen and persisted state:

1. **Basic facts** — upload real product photos, enter category, material, size, shipping origin, price, and SKU rows.
2. **AI detail fields** — vision analysis of the photos plus LLM-generated selling points, title, description, specs, keywords, SEO tags.
3. **Platform adaptation** — map universal product data onto marketplace structures (PDD field forms, etc.) using per-category field definitions.
4. **Image generation** — main images (per color) and detail images, with prompt generation and a multi-provider fallback chain.
5. **Selling video** — two-segment video scripts, provider submission/polling, and local concatenation.

Every stage writes to disk, so a half-finished product can be saved and reloaded later.

## Repository layout

```text
src/                    All Python source code (import root)
  app.py                Streamlit entry point
  config.py             Env-var checks and runtime tuning knobs
  ziduan.py             Product schema, SKU matrix, serialization
  listing.py            Local product / listing persistence
  llm.py                LLM and vision calls, image compression, retry
  image_gen.py          Image generation (multi-provider fallback)
  video_gen.py          Video task submit / poll / download
  prompt*.py            Prompt templates (product / PDD / video)
  ui/                   UI layer: pipeline + stage1..5 + shared helpers
  platform_maps/        Platform field mapping code and PDD field data
  legacy/               Archived unused modules (excluded from quality gates)
tests/                  Layered test suite (see "Testing")
scripts/                Lifecycle scripts: start / stop / restart / status
docs/                   Spec, design, tasks, test plan, checklist, testing guide
re/my-video/            Remotion template for video composition
output/  images/        Runtime artifacts (gitignored)
```

`src/` is the import root, so modules are imported flat (`import config`, `from ziduan import ...`).

## Quick start

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cp .env.example .env
```

Fill in only the keys you actually plan to use (see [Configuration](#configuration)).

Start the app:

```bash
./scripts/appctl.sh start -p 8501
```

Or run Streamlit directly (working directory must stay at the repository root, because `output/` paths are resolved relative to it):

```bash
streamlit run src/app.py
```

Open <http://127.0.0.1:8501>. Without API keys the app still starts; the UI shows which features are unconfigured instead of failing.

## Lifecycle commands

`scripts/appctl.sh` is the single entry point. It has no third-party dependencies and works on Linux and macOS (bash 3.2+).

```bash
./scripts/appctl.sh start -p 8600 -l debug
./scripts/appctl.sh status
./scripts/appctl.sh restart --stop-timeout 10
./scripts/appctl.sh stop
```

| Command | Options | What it does |
| --- | --- | --- |
| `start` | `-p/--port`, `-a/--address`, `-e/--env-file`, `-l/--log-level`, `--python`, `--run-dir`, `--ready-timeout`, `--` (passthrough) | Checks interpreter and dependencies, rejects a busy port, takes a single-instance lock, launches in the background, waits for `/_stcore/health` to return `ok`, prints the status block |
| `stop` | `--stop-timeout`, `--no-clean`, `--run-dir` | Sends `SIGTERM`, escalates to `SIGKILL` after the timeout, cleans leftover processes and regenerable caches |
| `restart` | options of both | Stop, then start; a "not running" stop is not treated as a failure |
| `status` | `--run-dir` | Read-only: pid, address, uptime, health, log paths |

Exit codes: `0` ok · `2` bad arguments · `3` state conflict (already running / not running) · `4` missing dependency · `5` timeout · `6` port in use.

Runtime state lives in `.run/` (pid, lock, tool log, Streamlit log) and is gitignored. Tool logs carry a timestamp and level, e.g. `2027-01-02 15:17:48 [INFO] 启动成功（pid 3943，端口 8601）`.

## Testing

```bash
python -m compileall -q . -x '(\.venv|node_modules|output|images)'
.venv/bin/ruff check .
.venv/bin/mypy
.venv/bin/python -m pytest -q
```

All tests are offline: every AI provider is stubbed, so no API keys are needed and no paid calls are made.

| Layer | Directory | Tests | Notes |
| --- | --- | --- | --- |
| Unit | `tests/unit` | 193 | Pure functions, schema, SKU matrix |
| Component | `tests/component` | 70 | Streamlit `AppTest` rendering of all five stages |
| Integration | `tests/integration` | 135 | Module wiring, provider boundaries stubbed only |
| Contract | `tests/contract` | 101 | JSON structure contracts and fixtures |
| Data consistency | `tests/data_consistency` | 55 | Save/load round-trips, schema migration |
| Security | `tests/security` | 24 | Path traversal, hardcoded secrets, swallowed exceptions |
| Performance | `tests/perf` | 11 | Baselines in `tests/perf/baseline.json` (`-m perf`, not in CI) |
| End-to-end | `tests/e2e` | 3 | Real browser + real Streamlit (`python3 -m pytest tests/e2e -m e2e`) |
| Shell | `tests/shell` | 47 assertions | `bash tests/shell/test_lifecycle.sh` |

Coverage gates (enforced in CI): logic layer **≥ 80%** (currently 99%), presentation layer **≥ 60%** (currently 91%). The exact commands, per-layer instructions, manual smoke checklist, and known pitfalls are in [docs/testing-guide.md](docs/testing-guide.md).

## Configuration

All credentials come from the environment (`.env` is gitignored). `src/config.py` reports missing keys in the UI without blocking startup.

| Variable | Required for | Purpose |
| --- | --- | --- |
| `YUNWU_API_KEY` | Text, vision, product copy | Chat/vision endpoint |
| `ARK_API_KEY` | Image generation | Volcengine Ark image API |
| `ZHIPU_API_KEY` | Selling video | Zhipu CogVideoX |
| `GRSAI_API_KEY` | Optional | Fallback image provider |
| `PT_IMAGE_RELAY_URL` / `PT_IMAGE_RELAY_BASE_URL` | Optional | Public image relay, only when a provider requires a URL instead of inline base64 |
| `YUNWU_*` / `ARK_*` / `ZHIPU_*` | Optional | Base URL and model overrides (defaults live in `src/image_gen.py`, `src/video_gen.py`, `src/llm.py`) |

Optional runtime tuning: `IMAGE_CONCURRENCY`, `VIDEO_POLL_INTERVAL`, `VIDEO_POLL_TIMEOUT`, `INDEX_CACHE_MAX`.

Image and video providers accept inline base64, so the relay service is only a fallback. Video concatenation uses the system `ffmpeg` binary; without it the two segments are still generated but not merged.

## Documentation

| Document | Content |
| --- | --- |
| [docs/testing-guide.md](docs/testing-guide.md) | How to run every test layer, manual smoke checklist, pitfalls |
| [docs/test-plan.md](docs/test-plan.md) | Test baseline plan and per-phase records |
| [docs/checklist.md](docs/checklist.md) | Acceptance checklist with measured results |
| [docs/spec.md](docs/spec.md) / [docs/design.md](docs/design.md) / [docs/tasks.md](docs/tasks.md) | Spec, design, and atomic task list |
| [docs/AGENTS.md](docs/AGENTS.md) | Architecture handbook, hard rules, metrics, tech-debt board |

## Security notice

This repository ships without credentials. Provider keys, relay URLs, and workflow IDs are read from environment variables only. Any key that ever existed in local source files before publication should be treated as compromised and rotated at the provider.

Generated media and local drafts stay on disk (`output/`, `images/`) and are gitignored.

## License

MIT — see [LICENSE](LICENSE).

## Topics and keywords

`ai-ecommerce`, `product-listing`, `cross-border-ecommerce`, `marketplace-automation`, `product-copywriting`, `image-generation`, `video-generation`, `streamlit`, `remotion`, `tiktok-shop`, `shopify`, `amazon-listing`, `pdd`, `sku-generator`, `seo-keywords`

中文关键词：AI 电商、商品上架、跨境电商、商品文案、AI 生成主图、AI 生成详情图、带货视频、上架字段映射、SKU 矩阵、Amazon Listing、Shopify 商品描述、TikTok Shop、拼多多上架、SEO 关键词、商品内容自动化。
