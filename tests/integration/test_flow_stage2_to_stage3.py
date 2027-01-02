"""L3 集成：阶段二（通用文案）→ 阶段三（PDD 表单）的跨模块串联。

覆盖范围（任务书 §要建的文件-4）：
`prompt.build_image_analysis_prompt` → `llm.call_llm_vision_json`（识图）
→ `prompt.build_stage2_prompt` → `llm.call_llm_json`（通用文案）
→ `prompt_pdd.build_pdd_form_prompt` → `llm.call_llm_json`（平台表单 1:1 填写）。

约束（任务书 §关键约束 2）：
**只 mock 最外层 HTTP**（`requests.post`）。提示词构建、JSON 清洗、字段裁剪、
表单 schema 拼装全部真实执行，断言落在"最终产物"上（文案字段 / 表单字段）。
stage1 数据直接取自 `ziduan.EMPTY_PRODUCT`，保证与真实存档结构一致。
"""
import copy
import json

import pytest

import llm
import prompt
import prompt_pdd
import ziduan
from conftest import FakeResp  # noqa: F401  (同目录 conftest 已在 sys.path 上)

CHAT_URL = "https://chat.fake/v1/chat/completions"
IMG_URL = "https://cdn.fake/shot-1.png"


@pytest.fixture
def llm_env(monkeypatch, fake_http, sleep_calls):
    """固定 llm 的模块级配置；中转留空 → 识图 bytes 走内联。"""
    monkeypatch.setattr(llm, "API_KEY", "flow-fake")
    monkeypatch.setattr(llm, "BASE_URL", CHAT_URL)
    monkeypatch.setattr(llm, "MODEL_ID", "model-fake")
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    return fake_http


@pytest.fixture
def stage1() -> dict:
    """一个"填完"的阶段一：类目/名称/材质/尺寸/重量 + 2 个 SKU 行。"""
    product = copy.deepcopy(ziduan.EMPTY_PRODUCT)
    s1 = product["stage1"]
    s1.update({
        "category": "女包",
        "name_zh": "黑色PU手提包",
        "name_en": "Black PU Tote",
        "brand": "无品牌",
        "material": "PU皮革",
        "size_l": "30", "size_w": "12", "size_h": "22",
        "weight_g": "650",
        "packaging": "防尘袋+纸箱",
        "ship_from": "广东广州",
        "ship_time": "48小时内",
        "return_policy": "7天无理由",
        "sku_rows": [
            {"color": "黑色", "price": "89", "stock": "9999", "images": [], "sku_image": None},
            {"color": "米白", "price": "95", "stock": "500", "images": [], "sku_image": None},
        ],
    })
    return s1


@pytest.fixture
def impression() -> dict:
    """识图结果（stage2.image_impression 的结构）。"""
    return {
        "colors_detected": ["黑色"],
        "material_guess": "PU皮革",
        "style_tags": ["简约", "通勤"],
        "texture_detail": "哑光皮面，纹理细腻",
        "hardware_detail": "金色拉链",
        "structure_detail": "双层主仓",
        "scene_description": "白色背景棚拍",
    }


@pytest.fixture
def field_map() -> dict:
    """PDD 表单字段定义（结构同 platform_maps 录入的 JSON）。"""
    return {
        "category": "女包 > 手提包",
        "sections": [
            {"name": "基础信息", "fields": [
                {"name": "标题", "type": "text", "required": True,
                 "max_length": 60, "note": "不含极限词"},
                {"name": "材质", "type": "select", "required": True,
                 "options": ["PU", "帆布", "真皮"]},
                {"name": "主图", "type": "upload", "note": "5 张"},
            ]},
            {"name": "销售属性", "fields": [
                {"name": "颜色", "type": "sku_axis"},
                {"name": "产地", "type": "text", "required": False},
            ]},
        ],
    }


def _stage2_payload() -> dict:
    """造一份阶段二 LLM 输出的标准文案结构，作为断言比对基准。"""
    return {
        "title_core": "黑色PU手提包 通勤大容量",
        "selling_points": ["哑光PU皮面耐脏", "双层主仓好收纳", "可调节肩带",
                           "金色五金显质感", "轻量650g不压肩"],
        "description": "这款黑色PU手提包采用哑光皮面…（略）",
        "use_scenes": ["通勤", "约会", "旅行"],
        "differentiation": "同价位少见的双层主仓",
        "detail_page_structure": "主图 → 材质 → 结构 → 尺寸",
        "after_sale_notes": "避免长时间暴晒，脏污用湿布擦拭",
        "keywords_core": ["手提包", "女包", "通勤包", "PU包", "大容量"],
        "keywords_longtail": ["黑色手提包 通勤", "哑光PU包 女", "大容量托特包",
                              "轻便单肩包", "简约通勤包", "女包 2027新款",
                              "上班手提包", "学生大容量包"],
        "keywords_backend": "手提包 女包 tote bag",
        "target_audience": ["上班族", "学生", "通勤女性", "轻熟风"],
    }


def _form_payload() -> dict:
    """造一份阶段三 PDD 表单 1:1 填写结果（键与 field_map 可填字段一致）。"""
    return {
        "标题": "通勤大容量黑色PU手提包女2027新款",
        "材质": "PU",
        "产地": "广东",
        "颜色": "黑色、米白",
    }


def _vision_content_of(call: dict) -> list:
    """从一次识图请求记录里取出 user 消息的 content 块列表（用于核对图片 URL）。"""
    return call["kwargs"]["json"]["messages"][1]["content"]


# ══════════════════════════════════════════════
# 一、阶段二：识图 → 提示词 → 文案
# ══════════════════════════════════════════════

def test_识图结果进入阶段二提示词并解析文案字段(llm_env, stage1, impression):
    """测试场景：识图接口返回商品印象 JSON，随后用该印象构建阶段二提示词并出文案。
    验证点：识图 → 提示词 → 解析三段必须真实串联；视觉印象要出现在阶段二提示词里。
    预期结果：call_llm_vision_json 返回印象 dict；阶段二文案字段与模型输出一致。
    """
    llm_env.route_post(CHAT_URL,
                       FakeResp({"choices": [{"message": {
                           "content": json.dumps(impression, ensure_ascii=False)}}]}),
                       FakeResp({"choices": [{"message": {
                           "content": json.dumps(_stage2_payload(), ensure_ascii=False)}}]}))

    imp = llm.call_llm_vision_json(prompt.build_image_analysis_prompt(), [IMG_URL],
                                   prompt.VISION_SYSTEM_PROMPT)
    assert imp["material_guess"] == "PU皮革"

    s2_prompt = prompt.build_stage2_prompt(stage1, imp)
    s2 = llm.call_llm_json(s2_prompt, prompt.SYSTEM_PROMPT)

    assert s2["title_core"] == "黑色PU手提包 通勤大容量"
    assert s2["keywords_core"][0] == "手提包"
    assert len(s2["selling_points"]) == 5

    vision_req = llm_env.posts_to(CHAT_URL)[0]["kwargs"]["json"]
    assert vision_req["messages"][0]["content"] == prompt.VISION_SYSTEM_PROMPT
    assert vision_req["messages"][1]["content"][1]["image_url"]["url"] == IMG_URL

    stage2_req = llm_env.posts_to(CHAT_URL)[1]["kwargs"]["json"]
    assert stage2_req["messages"][0]["content"] == prompt.SYSTEM_PROMPT
    text = stage2_req["messages"][1]["content"]
    assert "【商品视觉印象（来自实拍图AI分析）】" in text
    assert "- AI识别材质：PU皮革" in text
    assert "- 风格标签：简约、通勤" in text, "列表型印象字段必须用顿号拼接"


def test_无识图结果时阶段二提示词不含视觉块(llm_env, stage1):
    """测试场景：跳过识图（impression=None），只带基础信息出文案。
    验证点：提示词必须退化为"仅基础信息"，且 SKU 颜色/价格从 sku_rows 汇总。
    预期结果：无视觉印象标题；含颜色款式与参考价格；文案照常解析。
    """
    llm_env.route_post(CHAT_URL, FakeResp({"choices": [{"message": {
        "content": json.dumps(_stage2_payload(), ensure_ascii=False)}}]}))

    text = prompt.build_stage2_prompt(stage1)
    assert "商品视觉印象" not in text
    assert "- 颜色款式：黑色、米白" in text
    assert "- 参考价格：¥89" in text
    assert "- 尺寸（长×宽×高 cm）：30×12×22" in text

    assert llm.call_llm_json(text)["title_core"] == "黑色PU手提包 通勤大容量"


def test_阶段二空基础信息时的兜底文案(stage1):
    """测试场景：stage1 全空（用户刚进阶段二）。
    验证点：提示词不得崩，必须用"（无基础信息）"占位。
    预期结果：提示词含占位文案，且不含尺寸/颜色行。
    """
    blank = copy.deepcopy(ziduan.EMPTY_PRODUCT)["stage1"]

    text = prompt.build_stage2_prompt(blank)

    assert "（无基础信息）" in text
    assert "- 颜色款式" not in text and "- 参考价格" not in text


# ══════════════════════════════════════════════
# 二、阶段三：表单提示词 → 1:1 表单数据
# ══════════════════════════════════════════════

def test_表单提示词只包含可填字段并带约束信息(llm_env, stage1, field_map):
    """测试场景：用真实字段定义构建阶段三表单提示词。
    验证点：upload/sku_axis 字段必须被跳过；select 选项、必填标记、字数上限、说明都要写进提示词。
    预期结果：提示词含"标题/材质/产地"，不含"主图/颜色"；schema 只列可填字段。
    """
    s2 = _stage2_payload()

    text = prompt_pdd.build_pdd_form_prompt(stage1, s2, {}, field_map)

    assert "填写拼多多【女包 > 手提包】类目" in text
    assert "- 标题 【必填】 类型:text 最多60字 说明:不含极限词" in text
    assert "- 材质 【必填】 类型:select 可选值:[PU|帆布|真皮]" in text
    assert "- 产地 【选填】 类型:text" in text
    assert "主图" not in text, "upload 字段不由 AI 填写"
    assert "颜色" not in text.replace("颜色款式", ""), "sku_axis 字段由 SKU 矩阵生成"
    assert '"标题": ""' in text and '"材质": ""' in text and '"产地": ""' in text


def test_表单提示词包含阶段二与平台已有文案参考(llm_env, stage1, field_map):
    """测试场景：阶段二文案 + 已有的 PDD 文案都存在。
    验证点：通用标题/描述(截断 400)/卖点(前 5 条) 与 PDD 参考文案都要进提示词。
    预期结果：关键参考行逐一出现，长描述被截断。
    """
    s2 = _stage2_payload()
    pdd = {"title": "旧标题", "description": "旧描述" * 200, "keywords": ["包", "女包"]}

    text = prompt_pdd.build_pdd_form_prompt(stage1, s2, pdd, field_map)

    assert "- 通用标题：黑色PU手提包 通勤大容量" in text
    assert "- 卖点：哑光PU皮面耐脏；双层主仓好收纳" in text
    assert "- 拼多多标题（参考）：旧标题" in text
    assert "- 拼多多关键词（参考）：包、女包" in text
    assert len("旧描述" * 200) > 300, "样本必须真的超过截断阈值"
    assert "旧描述" * 150 not in text, "描述必须截断到 300 字"


@pytest.mark.parametrize("raw", [
    json.dumps(_form_payload(), ensure_ascii=False),
    "```json\n" + json.dumps(_form_payload(), ensure_ascii=False) + "\n```",
])
def test_表单JSON解析成最终表单数据(llm_env, stage1, field_map, raw):
    """测试场景：模型返回裸 JSON 与 ```json 围栏两种形态。
    验证点：围栏清洗后必须能解析成 dict，且键与字段定义一致。
    预期结果：解析结果等于 _form_payload()。
    """
    llm_env.route_post(CHAT_URL, FakeResp({"choices": [{"message": {"content": raw}}]}))

    text = prompt_pdd.build_pdd_form_prompt(stage1, _stage2_payload(), {}, field_map)
    form = llm.call_llm_json(text, prompt_pdd.FORM_FILL_SYSTEM_PROMPT)

    assert form == _form_payload()
    assert set(form) == {"标题", "材质", "产地", "颜色"}


def test_表单解析失败时抛出带原文的ValueError(llm_env, stage1, field_map):
    """测试场景：模型在 JSON 前后多写了一句解释（P1-7 已知缺陷）。
    验证点：解析失败必须抛 ValueError 并回显原始输出，禁止静默返回空表单。
    预期结果：ValueError 文本含"JSON解析失败"与原始解释文本。
    """
    raw = '好的，以下是表单：\n{"标题": "x"}'
    llm_env.route_post(CHAT_URL, FakeResp({"choices": [{"message": {"content": raw}}]}))

    text = prompt_pdd.build_pdd_form_prompt(stage1, _stage2_payload(), {}, field_map)
    with pytest.raises(ValueError) as exc:
        llm.call_llm_json(text)
    assert "JSON解析失败" in str(exc.value) and "好的，以下是表单" in str(exc.value)


# ══════════════════════════════════════════════
# 三、端到端串联（一次请求路由分发到三处）
# ══════════════════════════════════════════════

def test_识图到表单的全链路一次跑通(llm_env, stage1, field_map):
    """测试场景：识图 → 阶段二 → 阶段三 依次调用（同一个 chat 端点，按提示词路由响应）。
    验证点：三个阶段的产物必须首尾衔接，最终表单字段取自模型输出。
    预期结果：stage2 文案进入 stage3 提示词；表单 4 个字段与模型输出完全一致。
    """
    seen_prompts: list[str] = []

    def router(kwargs):
        """假 `requests.post`：按提示词特征（识图/表单/文案）分发不同 payload，供三阶段共用一个端点。"""
        content = kwargs["json"]["messages"][1]["content"]
        text = content if isinstance(content, str) else content[0]["text"]
        seen_prompts.append(text)
        if "请仔细分析以下所有商品实拍图" in text:
            payload = json.dumps({"材料": "PU"}, ensure_ascii=False)
        elif "填写拼多多【" in text:
            payload = json.dumps(_form_payload(), ensure_ascii=False)
        else:
            payload = json.dumps(_stage2_payload(), ensure_ascii=False)
        return FakeResp({"choices": [{"message": {"content": payload}}]})

    llm_env.route_post(CHAT_URL, router)

    imp = llm.call_llm_vision_json(prompt.build_image_analysis_prompt(), [IMG_URL])
    s2 = llm.call_llm_json(prompt.build_stage2_prompt(stage1, {"material_guess": imp["材料"]}))
    form = llm.call_llm_json(prompt_pdd.build_pdd_form_prompt(stage1, s2, {}, field_map),
                             prompt_pdd.FORM_FILL_SYSTEM_PROMPT)

    assert len(seen_prompts) == 3
    assert "请仔细分析以下所有商品实拍图" in seen_prompts[0]
    assert "- AI识别材质：PU" in seen_prompts[1]
    assert "黑色PU手提包 通勤大容量" in seen_prompts[2], "阶段二标题必须进入阶段三提示词"
    assert form["标题"] == "通勤大容量黑色PU手提包女2027新款"
    assert form["材质"] == "PU"


# ══════════════════════════════════════════════
# 四、图生图提示词（阶段四的输入）
# ══════════════════════════════════════════════

def test_详情图提示词由阶段二产出生出12条(stage1):
    """测试场景：直接用 stage1 + 阶段二文案构建详情图提示词（不走 LLM）。
    验证点：必须恰好 12 条，且卖点/场景取自阶段二、材质取自 stage1。
    预期结果：12 条互不相同的中文提示词，含卖点与场景关键词。
    """
    prompts = prompt_pdd.build_xiangxitu_prompts(stage1, _stage2_payload())

    assert len(prompts) == 12
    assert len(set(prompts)) == 12
    assert "哑光PU皮面耐脏" in prompts[4]
    assert "通勤" in prompts[9]
    assert "PU皮革" in prompts[11]


def test_主图提示词经LLM返回5条JSON数组(llm_env, stage1):
    """测试场景：主图提示词交给 LLM 生成 5 条英文提示词。
    验证点：JSON 数组形态必须被 `call_llm_json` 正确解析（不是 dict 也要能用）。
    预期结果：解析出 5 个字符串，且海报文案关键词写进了提示词。
    """
    five = ["a", "b", "c", "d", "e"]
    llm_env.route_post(CHAT_URL, FakeResp({"choices": [{"message": {
        "content": json.dumps(five)}}]}))

    text = prompt_pdd.build_zhutu_prompts_llm(stage1, _stage2_payload(),
                                              {"style_tags": ["简约"]}, wenan="NEW ARRIVAL")
    out = llm.call_llm_json(text, prompt_pdd.ZHUTU_SYSTEM_PROMPT)

    assert out == five
    assert "海报文案关键词（必须用）：NEW ARRIVAL" in text
    assert "- 风格标签：简约" in text
