"""L5 端到端（E2E）用例：真实浏览器（Playwright/chromium）+ 真实 Streamlit 进程。

运行命令（必须用系统 python3，理由见 `tests/e2e/conftest.py` 顶部说明）：

    python3 -m pytest tests/e2e -m e2e -q -s

三条约束（全部是为「零付费调用 + 零仓库污染」服务）：
1. 全程**不点任何** AI 生成 / 生图 / 生成视频按钮，因此不会产生任何付费 provider 调用；
2. 服务以 `cwd=tmp_path` 启动，`listing.PRODUCTS_DIR`（相对 CWD）落进临时目录，
   仓库 `output/`、`images/` 零写入；
3. 只断言真实渲染结果与真实磁盘文件，不 mock 任何东西——这一层要回答的正是
   「真实浏览器 + 真实进程下是否还能跑」。
"""
import json
import re

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

# 被测流程里唯一需要断言的用户输入（用固定值，便于在磁盘文件与输入框之间做等值比较）
PRODUCT_NAME = "E2E测试女包"
SKU_COLOR = "米白"
CATEGORY = "女包"

# 五个阶段导航按钮 → 该阶段独有的渲染锚点（用于确认「真的切过去了」）
# 锚点选取约束：必须是该阶段**空态也渲染**的文案。阶段五冷启动时没有实拍图，
# `_render_normal_video` 会提前 return 只留下警告条，故不能用中段文案做锚点。
STAGE_ANCHORS = [
    ("阶段一：基础字段", "产品基本信息"),
    ("阶段二：AI 详细字段", "生成详细字段"),
    ("阶段三：平台适配", "平台 & 类目"),
    ("阶段四：图片生成", "图片生成设置"),
    # 2027-01-02：原锚点「普通带货」已在 B-7/B-11 拆分阶段五时从 UI 文案中消失
    # （现仅作为一键流程的日志文本存在），改为阶段五首个 subheader。
    ("阶段五：带货视频", "选择参考图"),
]

EXCEPTION_BLOCK = '[data-testid="stException"]'


def _assert_no_exception(page, where: str) -> None:
    """断言页面上没有 Streamlit 异常块，也没有裸 Traceback 文案。"""
    blocks = page.locator(EXCEPTION_BLOCK)
    assert blocks.count() == 0, (
        f"{where} 出现 {blocks.count()} 个 st.exception 渲染块：{blocks.first.inner_text()[:500]}"
    )
    traceback_text = page.get_by_text("Traceback (most recent call last)")
    assert traceback_text.count() == 0, f"{where} 页面出现 Traceback 文案"


def _wait_nav_ready(page) -> None:
    """等导航栏渲染完成（非当前阶段的按钮是普通按钮，可点）。"""
    expect(page.get_by_role("button", name="阶段二：AI 详细字段", exact=True)).to_be_visible()


def _goto_stage(page, label: str) -> None:
    """点击导航进入某阶段。

    当前阶段的按钮文案带 "▶ " 前缀且 disabled，因此已在该阶段时只做可见性断言，
    避免对 disabled 按钮执行 click（Playwright 会一直等到超时）。
    """
    active = page.get_by_role("button", name=f"▶ {label}", exact=True)
    if active.count():
        expect(active).to_be_visible()
        return
    page.get_by_role("button", name=label, exact=True).click()
    expect(active).to_be_visible()


def test_冷启动与五阶段导航(streamlit_server, page):
    """测试场景：冷启动真实 streamlit 服务，依次进入五个阶段。

    验证点：
    1. 首页标题渲染成功（服务真的起来了，不是 502/空白页）；
    2. 五个阶段导航按钮都能点击，且切换后各自独有的区块（subheader/文案）可见；
    3. 全程没有 st.exception 渲染块、没有 Traceback 文案。

    预期结果：5 个阶段全部可进入且无异常块。

    运行命令：python3 -m pytest tests/e2e -m e2e -q -s -k 冷启动
    """
    server = streamlit_server()
    page.goto(server.url)

    expect(page.get_by_text("多平台跨境电商 · 商品录入")).to_be_visible()
    _wait_nav_ready(page)
    _assert_no_exception(page, "冷启动首屏")

    for label, anchor in STAGE_ANCHORS:
        _goto_stage(page, label)
        expect(page.get_by_text(anchor).first).to_be_visible()
        _assert_no_exception(page, f"进入「{label}」")


def test_阶段一录入后保存并重新加载(streamlit_server, page):
    """测试场景：阶段一录入最小商品（类目 + 产品名 + 1 个 SKU 行）→ 保存 → 刷新后重新加载。

    验证点：
    1. 点「💾 保存」后，`<tmp>/output/products/product_*.json` 真实出现，且内容含刚填的名称/
       类目/SKU 颜色（证明写盘闭环，不是只弹了个 success 提示）；
    2. 刷新页面 → 阶段一「选择已有商品 + 📂 加载」→ SKU 行颜色输入框回显磁盘里的值；
    3. 顶部「📂 商品存档」面板的「加载商品存档 + ✅ 加载商品」→ 产品名称输入框回显磁盘里的名称
       （证明「磁盘 → session_state → 输入框」完整闭环）。

    预期结果：存档文件内容与用户输入逐项一致；重新加载后输入框回显磁盘值。

    已知生产行为（**本次不改生产代码**，仅记录）：阶段一快捷「📂 加载」路径会把带
    `on_change` 的字段（如产品名称）在重跑时用旧控件值覆盖回去，故该路径下只有不带
    `on_change` 的 SKU 行字段能回显；名称回显因此改由顶部存档面板路径验证。

    运行命令：python3 -m pytest tests/e2e -m e2e -q -s -k 保存并重新加载
    """
    server = streamlit_server()
    page.goto(server.url)
    name_input = page.get_by_label("产品名称（中文）*")
    expect(name_input).to_be_visible()
    _wait_nav_ready(page)

    # ── ① 类目 ──
    # 下拉项在 BaseWeb 里是虚拟列表，直接点 option 会因滚动/虚拟化点错行，
    # 故先用 selectbox 自带的输入过滤（输入 "女包" 后只剩一项）再回车确认。
    category_input = page.get_by_label("产品类目 *")
    category_input.click()
    expect(page.get_by_role("option").first).to_be_visible()
    category_input.type(CATEGORY)
    page.keyboard.press("Enter")
    expect(category_input).to_have_value(CATEGORY)

    # ── ② 一个 SKU 行（空商品默认没有行，需先点「＋ 添加颜色」）──
    page.get_by_role("button", name="＋ 添加颜色").click()
    color_input = page.get_by_placeholder("如：黑色")
    expect(color_input).to_be_visible()
    color_input.fill(SKU_COLOR)
    color_input.press("Enter")
    price_input = page.get_by_role("textbox", name="单买价", exact=True)
    price_input.fill("89.00")
    price_input.press("Enter")

    # ── ③ 产品名 + 保存 ──
    name_input.fill(PRODUCT_NAME)
    name_input.press("Enter")
    expect(name_input).to_have_value(PRODUCT_NAME)
    page.get_by_role("button", name="💾 保存", exact=True).click()
    expect(page.get_by_text("已保存")).to_be_visible()

    # ── ④ 磁盘断言：文件真实存在且内容正确 ──
    saved_files = sorted(server.products_dir.glob("product_*.json"))
    assert saved_files, f"保存后未在 {server.products_dir} 找到 product_*.json"
    archive = json.loads(saved_files[-1].read_text(encoding="utf-8"))
    stage1 = archive["stage1"]
    assert stage1["name_zh"] == PRODUCT_NAME, f"存档名称不符：{stage1['name_zh']!r}"
    assert stage1["category"] == CATEGORY, f"存档类目不符：{stage1['category']!r}"
    assert [row["color"] for row in stage1["sku_rows"]] == [SKU_COLOR], (
        f"存档 SKU 行不符：{stage1['sku_rows']}"
    )

    # ── ⑤ 阶段一快捷「📂 加载」：SKU 行（无 on_change 字段）回显磁盘值 ──
    page.goto(server.url)
    expect(page.get_by_label("产品名称（中文）*")).to_be_visible()
    _wait_nav_ready(page)
    page.get_by_label("选择已有商品").click()
    page.get_by_role("option", name=PRODUCT_NAME, exact=False).click()
    page.get_by_role("button", name="📂 加载").click()
    expect(page.get_by_placeholder("如：黑色")).to_have_value(SKU_COLOR)
    _assert_no_exception(page, "阶段一快捷加载后")

    # ── ⑥ 顶部存档面板「✅ 加载商品」：名称输入框回显磁盘值 ──
    #    先切到阶段二卸载阶段一控件，再走存档面板加载，避免旧控件值覆盖（见 docstring）。
    page.goto(server.url)
    expect(page.get_by_label("产品名称（中文）*")).to_be_visible()
    _wait_nav_ready(page)
    _goto_stage(page, "阶段二：AI 详细字段")

    page.get_by_text("📂 商品存档 / 上架数据").click()
    listing_sel = page.get_by_label("加载商品存档")
    expect(listing_sel).to_be_visible()
    # 只有一份存档时 selectbox 默认就已选中它，无需再点开下拉（虚拟列表易点错行）
    expect(listing_sel).to_have_value(re.compile(re.escape(PRODUCT_NAME)))
    page.get_by_role("button", name="✅ 加载商品").click()

    # 阶段二会用 stage1 的实际值渲染这句话，说明读取的内存态已来自磁盘
    expect(
        page.get_by_text(re.compile(rf"将根据「.*{re.escape(PRODUCT_NAME)}」生成详细字段。"))
    ).to_be_visible()

    _goto_stage(page, "阶段一：基础字段")
    expect(page.get_by_label("产品名称（中文）*")).to_have_value(PRODUCT_NAME)
    expect(page.get_by_placeholder("如：黑色")).to_have_value(SKU_COLOR)
    _assert_no_exception(page, "存档面板加载后")


def test_配置缺失时给出可见提示(streamlit_server, page):
    """测试场景：把全部 AI 服务环境变量置空后启动服务，检查启动横幅。

    验证点：
    1. 页面顶部出现「检测到 N 项 AI 服务未配置」的可读警告（N 由 config.FEATURES 决定）；
    2. 提示里点名了具体缺失的功能组（清空 `YUNWU_API_KEY` 后必须出现「AI 文案与识图」）；
    3. **不阻断**：页面其余部分（阶段一输入框、保存按钮、五阶段导航）照常渲染，无异常块。

    预期结果：出现可见且可读的缺失提示，同时录入/查看/导出链路仍可用。

    运行命令：python3 -m pytest tests/e2e -m e2e -q -s -k 配置缺失
    """
    server = streamlit_server(clear_config=True)
    page.goto(server.url)

    banner = page.get_by_text(re.compile(r"检测到 \d+ 项 AI 服务未配置"))
    expect(banner).to_be_visible()
    assert "AI 文案与识图" in banner.inner_text(), (
        f"清空 YUNWU_API_KEY 后横幅未点名该功能组：{banner.inner_text()!r}"
    )
    assert "数据录入、查看、导出不受影响" in banner.inner_text()

    # 不阻断：其余 UI 正常
    expect(page.get_by_label("产品名称（中文）*")).to_be_visible()
    expect(page.get_by_role("button", name="💾 保存", exact=True)).to_be_visible()
    for idx, (label, _) in enumerate(STAGE_ANCHORS):
        # 首屏停在阶段一，它的按钮文案带 "▶ " 前缀
        name = f"▶ {label}" if idx == 0 else label
        expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()
    _assert_no_exception(page, "配置缺失启动")
