"""L1 单元层：提示词构建与输出的特征测试（T1-1 / P2）。

覆盖对象：`prompt.build_stage2_prompt` / `prompt.build_image_analysis_prompt`、
`prompt_pdd` 的 `build_zhutu_prompts_llm` / `build_xiangxitu_prompts` /
`build_pdd_prompt` / `build_pdd_form_prompt` / `PDD_ATTR_OPTIONS`，以及
`prompt_video.build_video_script_prompt` / `parse_two_scripts`。

测试场景：1) stage2 文案提示词：字段齐全、无识图结果、有识图结果、识图结果全空、
完全无基础信息四种输入；2) 带海报文案与不带海报文案；3) 详情图/主图在卖点、
场景、尺寸、材质等字段缺失时的兜底；4) 平台表单提示词：select 可选值渲染、
upload/sku_axis 跳过、无 sections、字段缺 type、拼多多参考文案截断；
5) 视频脚本提示词与两段脚本解析（有分隔符 / 无分隔符 / 空串）。

验证点与预期结果：只断言"输出里必然出现 / 必然不出现什么"，不比对全文，避免
提示词微调即红；关键预期是——缺字段必须给出可读兜底词而不是渲染空行，详情图恒
12 条，描述与参考文案截断到 300 字，无 separation 的脚本按下标中点硬切且不抛异常。

打桩边界（L1）：全部为纯字符串拼接，**不调用任何 LLM、不发网络请求、不落盘**；
`_p()` 只是构造内存态 product，不写存档。
"""
from prompt import build_image_analysis_prompt, build_stage2_prompt
from prompt_pdd import (
    PDD_ATTR_OPTIONS,
    build_pdd_form_prompt,
    build_pdd_prompt,
    build_xiangxitu_prompts,
    build_zhutu_prompts_llm,
)
from prompt_video import build_video_script_prompt, parse_two_scripts
from ziduan import empty_product


def _p():
    """构造一份 stage1/stage2 字段齐全的内存态产品字典，作为提示词渲染的输入；纯内存、不落盘、不调 LLM。"""
    p = empty_product()
    p["stage1"].update({
        "category": "女包", "name_zh": "通勤手提包", "name_en": "Tote", "brand": "无",
        "material": "PU", "size_l": "30", "size_w": "12", "size_h": "22",
        "weight_g": "800", "ship_from": "广东省广州市", "packaging": "单件",
        "sku_rows": [
            {"color": "黑色", "sku_code": "BAG-BLK", "price": "89.00", "stock": ""},
            {"color": "白色", "sku_code": "BAG-WHT", "price": "99.00", "stock": ""},
        ],
    })
    p["stage2"].update({
        "title_core": "核心标题", "selling_points": ["卖点1", "卖点2", "卖点3"],
        "description": "描述内容", "keywords_core": ["关键词A"],
        "differentiation": "差异优势",
    })
    return p


# ── stage2 文案提示词 ─────────────────────────────────────────

def test_stage2提示词包含基础信息与输出schema():
    """stage1 字段齐全（含两个颜色与两个价格） → 渲染 stage2 文案提示词 → 名称/颜色串/最低价与输出 schema 的 4 个键全部命中。"""
    text = build_stage2_prompt(_p()["stage1"])
    assert "通勤手提包" in text
    assert "黑色、白色" in text
    assert "¥89.00" in text
    for key in ("title_core", "selling_points", "keywords_longtail", "target_audience"):
        assert key in text


def test_stage2提示词无识图结果时不出现视觉印象块():
    """不传 impression（用户还没上传实拍图） → 提示词不拼视觉印象块 → 输出中不含"商品视觉印象"，避免用空块拉低模型输出质量。"""
    assert "商品视觉印象" not in build_stage2_prompt(_p()["stage1"])


def test_stage2提示词有识图结果时追加视觉印象():
    """传了材质/风格/质感三项识图结果 → 追加视觉印象块 → 出现块标题且风格标签以"、"连接注入。"""
    imp = {"material_guess": "PU皮革", "style_tags": ["简约", "通勤"], "texture_detail": "哑光"}
    text = build_stage2_prompt(_p()["stage1"], imp)
    assert "商品视觉印象" in text
    assert "PU皮革" in text
    assert "简约、通勤" in text


def test_stage2提示词在无任何基础信息时给出占位():
    """stage1 是空 dict（用户刚进页面） → 基础信息块用占位兜底 → 输出含"（无基础信息）"，不得渲染空条目。"""
    assert "（无基础信息）" in build_stage2_prompt({})


def test_识图提示词包含现有schema键():
    """不带任何入参生成识图提示词 → 输出必须描述既有 schema → 4 个被下游读取的键名全部出现（改键即破坏识图解析）。"""
    text = build_image_analysis_prompt()
    for key in ("colors_detected", "material_guess", "hardware_detail", "structure_detail"):
        assert key in text


# ── 主图 / 详情图提示词 ───────────────────────────────────────

def test_主图提示词包含五行要求与JSON数组格式():
    """stage1/stage2 有值、无海报文案 → 生成主图提示词 → 含产品名、"第"序号列举（≥4 处）与"JSON数组"输出格式要求。"""
    text = build_zhutu_prompts_llm(_p()["stage1"], _p()["stage2"], {})
    assert "通勤手提包" in text
    assert text.count("第") >= 4
    assert "JSON数组" in text


def test_主图提示词带海报文案时注入该文案():
    """显式传入海报文案 wenan="HOT SALE" → 文案原样注入提示词 → 输出中出现该串（用户指定文案优先于模型自动选词）。"""
    text = build_zhutu_prompts_llm(_p()["stage1"], _p()["stage2"], {}, wenan="HOT SALE")
    assert "HOT SALE" in text


def test_详情图提示词固定返回12条且均非空():
    """stage1/stage2 有值、无识图结果 → 生成详情图提示词 → 恒为 12 条非空字符串（条数对应 12 张详情图槽位，下游按下标取用）。"""
    prompts = build_xiangxitu_prompts(_p()["stage1"], _p()["stage2"], {})
    assert isinstance(prompts, list)
    assert len(prompts) == 12
    assert all(isinstance(x, str) and x.strip() for x in prompts)


def test_详情图提示词在缺字段时使用兜底词():
    """stage1 只剩空 SKU 列表、stage2 与识图结果全空 → 仍必须产出 12 条 → 合并文本含兜底词"产品"，条数不缩水。"""
    prompts = build_xiangxitu_prompts({"sku_rows": []}, {}, {})
    assert len(prompts) == 12
    joined = "".join(prompts)
    assert "产品" in joined


# ── 平台表单填写提示词 ────────────────────────────────────────

def _field_map():
    """提供一份识图得到的平台表单字段定义（含 text/select/upload/sku_axis 四种类型），用于渲染表单填写提示词。"""
    return {
        "category": "箱包皮具/女包/男包 > 女包 > 手提包",
        "sections": [
            {"name": "基本信息", "fields": [
                {"name": "商品标题", "type": "text", "required": True, "max_length": 60},
                {"name": "品牌", "type": "select", "required": False,
                 "options": ["无品牌", "其他"]},
                {"name": "主图", "type": "upload", "required": True},
            ]},
            {"name": "规格与库存", "fields": [
                {"name": "颜色", "type": "sku_axis", "required": True},
            ]},
        ],
    }


def test_表单提示词包含类目与商品信息():
    """字段定义含两级类目全路径（sections：文本/下拉/上传 + SKU 轴） → 渲染平台表单填写提示词 → 类目全路径与商品中文名都出现。"""
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())
    assert "箱包皮具/女包/男包 > 女包 > 手提包" in text
    assert "通勤手提包" in text


def test_表单提示词列出select可选值():
    """字段定义里有一个 select 字段（选项 ["无品牌", "其他"]） → 渲染字段说明行 → 选项以 "|" 连接注入，约束模型只能从枚举值里选。"""
    assert "无品牌|其他" in build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())


def test_表单提示词跳过upload与sku_axis字段():
    """字段定义含 upload（主图）与 sku_axis（颜色）两种非文本字段 → 渲染提示词 → 二者整项跳过（图片与规格由系统生成），只保留文本类字段的空值占位。"""
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())
    assert "主图" not in text
    assert '"商品标题": ""' in text
    assert '"颜色": ""' not in text


# ── 视频脚本 ──────────────────────────────────────────────────

def test_视频脚本提示词包含产品名与卖点列表():
    """stage1 有名称、stage2 有 3 条卖点 → 渲染视频脚本提示词 → 含产品名、编号排版的卖点与"两段"输出要求。"""
    text = build_video_script_prompt(_p()["stage1"], _p()["stage2"])
    assert "通勤手提包" in text
    assert "1. 卖点1" in text
    assert "两段" in text


def test_脚本解析按分隔符切分():
    """模型按约定输出 "=== 视频1 ===" / "=== 视频2 ===" 两段 → 按分隔符切分 → 两段内容各自去空白后返回，顺序不颠倒。"""
    raw = "=== 视频1 ===\n外观描述\n=== 视频2 ===\n场景描述"
    s1, s2 = parse_two_scripts(raw)
    assert s1 == "外观描述"
    assert s2 == "场景描述"


def test_脚本解析无分隔符时对半切():
    """锁定现状：解析失败时按长度中点硬切，不抛异常。"""
    raw = "A" * 10 + "B" * 10
    s1, s2 = parse_two_scripts(raw)
    assert (s1, s2) == ("A" * 10, "B" * 10)


def test_脚本解析空串返回两个空串():
    """模型返回空串（拒答或请求失败） → 解析走空值分支 → 返回两个空串的二元组，不抛异常。"""
    assert parse_two_scripts("") == ("", "")


# ── stage2 提示词的识图分支（P2 补充）─────────────────────────

def test_stage2提示词识图结果全为空时不追加视觉印象块():
    """测试场景：传入了 impression 字典，但其所有值都是空串/空列表/None。
    验证点：只有真正取到值时才拼视觉印象块；空值不得产生空标题。
    预期结果：输出中无"商品视觉印象"，且与完全不传 impression 时逐字相同。
    """
    imp = {"material_guess": "", "style_tags": [], "texture_detail": None, "hardware_detail": ""}
    text = build_stage2_prompt(_p()["stage1"], imp)
    assert "商品视觉印象" not in text
    assert text == build_stage2_prompt(_p()["stage1"])


# ── 主图提示词：全缺字段兜底 ──────────────────────────────────

def test_主图提示词无数据时给出占位与自动选词提示():
    """测试场景：s1/s2/impression 全为空（用户还没填任何字段）。
    验证点：缺英文名/颜色/卖点/差异/材质/风格时都要给可读占位；未给 wenan 时要求模型自动选词。
    预期结果：出现"请自动翻译""未指定""未提供""留空"四种兜底文案。
    """
    text = build_zhutu_prompts_llm({}, {}, None)
    assert "请自动翻译" in text
    assert "未指定" in text
    assert "留空" in text
    assert "未提供" in text


# ── 详情图提示词：补齐与重量分支 ──────────────────────────────

def test_详情图提示词补齐缺失的使用场景():
    """测试场景：stage2 只给了 1 个使用场景，但详情图需要 2 条场景提示词。
    验证点：场景数不足 2 条时必须用"多场景适用"补位，不能索引越界。
    预期结果：第 10 条含该场景词，第 11 条含"多场景适用"，总数仍为 12。
    """
    s2 = _p()["stage2"]
    s2["use_scenes"] = ["通勤"]
    prompts = build_xiangxitu_prompts(_p()["stage1"], s2)
    assert len(prompts) == 12
    assert "通勤" in prompts[9]
    assert "多场景适用" in prompts[10]


def test_详情图提示词带重量时尺寸与规格条含重量():
    """测试场景：stage1 填了重量 800g。
    验证点：重量只应出现在"尺寸对比"与"规格参数"两条，且格式为 800g / 重量800g。
    预期结果：第 4 条含"30×12×22 cm，800g"，第 12 条含"重量800g"。
    """
    prompts = build_xiangxitu_prompts(_p()["stage1"], _p()["stage2"])
    assert "30×12×22 cm，800g" in prompts[3]
    assert "重量800g" in prompts[11]


def test_详情图提示词单卖点时补足到5条():
    """测试场景：stage2 只给了 1 条卖点，但详情图需要 5 条卖点提示词。
    验证点：卖点数不足 5 条时必须用"品质保障"补齐，不得索引越界。
    预期结果：第 5 条含唯一卖点，第 6~9 条均含"品质保障"，总数仍为 12。
    """
    s2 = _p()["stage2"]
    s2["selling_points"] = ["唯一卖点"]
    prompts = build_xiangxitu_prompts(_p()["stage1"], s2)
    assert len(prompts) == 12
    assert "唯一卖点" in prompts[4]
    assert all("品质保障" in p for p in prompts[5:9])


def test_详情图提示词无材质等字段时使用兜底词():
    """测试场景：s1/s2/impression 全空，材质、颜色、尺寸、五金、结构、卖点全部缺失。
    验证点：每条兜底文案都必须出现，避免生成"空描述"的提示词。
    预期结果：7 个兜底词均命中，总数仍为 12。
    """
    prompts = build_xiangxitu_prompts({"sku_rows": []}, {}, None)
    joined = "".join(prompts)
    for fallback in ("优质材料", "多色可选", "标准尺寸", "精致五金件",
                     "多层收纳设计", "多场景适用", "品质优良"):
        assert fallback in joined
    assert len(prompts) == 12


# ── 平台文案提示词 build_pdd_prompt ───────────────────────────

def test_平台文案提示词包含商品基础信息():
    """测试场景：stage1 字段齐全（含颜色/价格/尺寸/重量）。
    验证点：基础信息块逐项渲染，价格取最低价、尺寸用 × 连接。
    预期结果：类目/名称/材质/颜色款式/价格区间/尺寸/重量 7 行均命中。
    """
    text = build_pdd_prompt(_p()["stage1"], _p()["stage2"])
    assert "- 类目：女包" in text
    assert "- 产品名称：通勤手提包" in text
    assert "- 材质：PU" in text
    assert "- 颜色款式：黑色、白色" in text
    assert "- 价格区间：¥89.00" in text
    assert "- 尺寸：30×12×22 cm" in text
    assert "- 重量：800 g" in text


def test_平台文案提示词包含通用字段与平台规则():
    """测试场景：stage2 有标题/卖点/描述/关键词/差异化优势。
    验证点：通用内容必须标注为"参考改写"，并带上禁用极限词与输出 schema。
    预期结果：5 类通用字段与平台规则、title/attrs schema 键均出现。
    """
    text = build_pdd_prompt(_p()["stage1"], _p()["stage2"])
    assert "- 通用标题：核心标题" in text
    assert "- 通用卖点：\n  1. 卖点1" in text
    assert "- 通用描述：描述内容..." in text
    assert "- 核心关键词：关键词A" in text
    assert "- 差异化优势：差异优势" in text
    assert "拼多多平台规则" in text
    assert "最、第一、唯一" in text
    assert '"title"' in text and '"attrs"' in text


def test_平台文案提示词列出全部属性选项():
    """测试场景：提示词需要约束 attrs 只能从固定选项中选择。
    验证点：PDD_ATTR_OPTIONS 的每个字段名与全量选项都必须出现在提示词里。
    预期结果：5 个属性字段的"从以下选一个"与选项串全部命中。
    """
    text = build_pdd_prompt(_p()["stage1"], _p()["stage2"])
    for name, options in PDD_ATTR_OPTIONS.items():
        assert f"{name}：从以下选一个" in text
        assert " / ".join(options) in text


def test_平台文案提示词无信息时给出占位():
    """测试场景：stage1 与 stage2 都是空 dict。
    验证点：两块内容都必须给可读占位，且不得渲染出空的行标题。
    预期结果：出现"（无基础信息）""（无通用字段）"，且无"颜色款式""价格区间"行。
    """
    text = build_pdd_prompt({}, {})
    assert "（无基础信息）" in text
    assert "（无通用字段）" in text
    assert "颜色款式" not in text
    assert "价格区间" not in text


def test_平台文案提示词尺寸缺项时用问号占位():
    """测试场景：只填了长 30cm，宽高留空。
    验证点：缺失维度必须用 "?" 占位，保持三段式尺寸格式。
    预期结果：出现"- 尺寸：30×?×? cm"。
    """
    s1 = _p()["stage1"]
    s1["size_l"], s1["size_w"], s1["size_h"] = "30", "", ""
    assert "- 尺寸：30×?×? cm" in build_pdd_prompt(s1, _p()["stage2"])


def test_平台文案提示词描述截断到300字():
    """测试场景：stage2 描述长达 400 字。
    验证点：为控制 token，描述必须截断到 300 字并补 "..."。
    预期结果：300 字连写 + "..." 命中，301 字连写不出现。
    """
    s2 = _p()["stage2"]
    s2["description"] = "描" * 400
    text = build_pdd_prompt(_p()["stage1"], s2)
    assert "描" * 300 + "..." in text
    assert "描" * 301 not in text


# ── 表单填写提示词：分支补充 ──────────────────────────────────

def test_表单提示词缺卖点时不出现卖点行():
    """测试场景：stage2 没有 selling_points（键被删掉）。
    验证点：卖点行必须整行跳过，不得渲染出"卖点："空标题。
    预期结果：输出中不含"- 卖点："。
    """
    s2 = _p()["stage2"]
    s2.pop("selling_points")
    text = build_pdd_form_prompt(_p()["stage1"], s2, {}, _field_map())
    assert "- 卖点：" not in text


def test_表单提示词无sections时输出空schema():
    """测试场景：字段定义里没有任何 sections（尚未录入表单截图）。
    验证点：字段块为空但模板仍完整；输出 schema 必须为空对象 {}。
    预期结果：类目名来自 field_map，schema 为 "{\n\n}"，不得出现空字段名键。
    """
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, {"category": "无类目"})
    assert "【无类目】类目的上架表单" in text
    assert "{\n\n}" in text
    assert '"": ""' not in text


def test_表单提示词渲染选填标记与可选值字数说明():
    """测试场景：字段为选填的 number 字段，且带 options / max_length / note。
    验证点：字段说明行必须按固定顺序拼接【选填】、类型、可选值、字数、说明。
    预期结果：整行逐字命中，且该字段出现在输出 schema 中。
    """
    field_map = {"category": "测试类目", "sections": [{"name": "基本信息", "fields": [
        {"name": "库存数量", "type": "number", "required": False,
         "options": ["少", "多"], "max_length": 20, "note": "填写实际库存"},
    ]}]}
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, field_map)
    assert "- 库存数量 【选填】 类型:number 可选值:[少|多] 最多20字 说明:填写实际库存" in text
    assert '"库存数量": ""' in text


def test_表单提示词字段缺类型时默认text选填():
    """测试场景：字段定义只给了 name，没有 type/required/options/max_length/note。
    验证点：缺省值必须为 类型:text、选填，且不拼接可选值/字数/说明片段。
    预期结果：该字段行恰为"- 备注 【选填】 类型:text"。
    """
    field_map = {"category": "测试类目", "sections": [{"fields": [{"name": "备注"}]}]}
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, field_map)
    line = [ln for ln in text.splitlines() if ln.startswith("- 备注")][0]
    assert line == "- 备注 【选填】 类型:text"


def test_表单提示词包含拼多多参考文案():
    """测试场景：stage3 的 pdd 已有标题/描述/关键词。
    验证点：已有文案必须作为参考注入，且描述截断到 300 字。
    预期结果：三行参考文案命中，300 字连写出现、301 字不出现。
    """
    pdd = {"title": "拼多多标题", "description": "描" * 400, "keywords": ["k1", "k2"]}
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], pdd, _field_map())
    assert "- 拼多多标题（参考）：拼多多标题" in text
    assert "- 拼多多描述（参考）：" + "描" * 300 in text
    assert "- 拼多多关键词（参考）：k1、k2" in text
    assert "描" * 301 not in text
