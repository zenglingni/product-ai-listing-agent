"""提示词构建与解析的特征测试（T1-1）。

只断言"输出里必然出现/必然不出现什么"，不比对全文，避免提示词微调即红。
"""
import pytest

from prompt import build_image_analysis_prompt, build_stage2_prompt
from prompt_pdd import build_pdd_form_prompt, build_xiangxitu_prompts, build_zhutu_prompts_llm
from prompt_video import build_premium_script_prompt, build_video_script_prompt, parse_two_scripts
from ziduan import empty_product


def _p():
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
    text = build_stage2_prompt(_p()["stage1"])
    assert "通勤手提包" in text
    assert "黑色、白色" in text
    assert "¥89.00" in text
    for key in ("title_core", "selling_points", "keywords_longtail", "target_audience"):
        assert key in text


def test_stage2提示词无识图结果时不出现视觉印象块():
    assert "商品视觉印象" not in build_stage2_prompt(_p()["stage1"])


def test_stage2提示词有识图结果时追加视觉印象():
    imp = {"material_guess": "PU皮革", "style_tags": ["简约", "通勤"], "texture_detail": "哑光"}
    text = build_stage2_prompt(_p()["stage1"], imp)
    assert "商品视觉印象" in text
    assert "PU皮革" in text
    assert "简约、通勤" in text


def test_stage2提示词在无任何基础信息时给出占位():
    assert "（无基础信息）" in build_stage2_prompt({})


def test_识图提示词包含现有schema键():
    text = build_image_analysis_prompt()
    for key in ("colors_detected", "material_guess", "hardware_detail", "structure_detail"):
        assert key in text


# ── 主图 / 详情图提示词 ───────────────────────────────────────

def test_主图提示词包含五行要求与JSON数组格式():
    text = build_zhutu_prompts_llm(_p()["stage1"], _p()["stage2"], {})
    assert "通勤手提包" in text
    assert text.count("第") >= 4
    assert "JSON数组" in text


def test_主图提示词带海报文案时注入该文案():
    text = build_zhutu_prompts_llm(_p()["stage1"], _p()["stage2"], {}, wenan="HOT SALE")
    assert "HOT SALE" in text


def test_详情图提示词固定返回12条且均非空():
    prompts = build_xiangxitu_prompts(_p()["stage1"], _p()["stage2"], {})
    assert isinstance(prompts, list)
    assert len(prompts) == 12
    assert all(isinstance(x, str) and x.strip() for x in prompts)


def test_详情图提示词在缺字段时使用兜底词():
    prompts = build_xiangxitu_prompts({"sku_rows": []}, {}, {})
    assert len(prompts) == 12
    joined = "".join(prompts)
    assert "产品" in joined


# ── 平台表单填写提示词 ────────────────────────────────────────

def _field_map():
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
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())
    assert "箱包皮具/女包/男包 > 女包 > 手提包" in text
    assert "通勤手提包" in text


def test_表单提示词列出select可选值():
    assert "无品牌|其他" in build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())


def test_表单提示词跳过upload与sku_axis字段():
    text = build_pdd_form_prompt(_p()["stage1"], _p()["stage2"], {}, _field_map())
    assert "主图" not in text
    assert '"商品标题": ""' in text
    assert '"颜色": ""' not in text


# ── 视频脚本 ──────────────────────────────────────────────────

def test_视频脚本提示词包含产品名与卖点列表():
    text = build_video_script_prompt(_p()["stage1"], _p()["stage2"])
    assert "通勤手提包" in text
    assert "1. 卖点1" in text
    assert "两段" in text


def test_精品脚本提示词要求15秒():
    assert "15秒" in build_premium_script_prompt(_p()["stage1"], _p()["stage2"])


def test_脚本解析按分隔符切分():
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
    assert parse_two_scripts("") == ("", "")
