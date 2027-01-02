"""L7 性能基准：核心纯函数的 p50/p95 与内存峰值（docs/test-plan.md §2.3 L7 / §3.2）。

每条用例统一三步：
1. 造固定输入（规模写死、无随机、无网络、不读大目录）；
2. 断言「量到的是真实工作」——否则函数退化成空实现也会"变快即通过"；
3. 记录或比对 p95（阈值策略与取舍理由见 `tests/perf/conftest.py` 顶部注释）。

执行方式（默认 `pytest -q` 不会收集本层，见 pytest.ini 的 `-m "not e2e and not perf"`）：
    pytest -m perf --perf-record -q   # 重写基线
    pytest -m perf -q                 # 与基线比对
"""
import gc
import json

import pytest

from prompt import build_stage2_prompt
from prompt_pdd import build_pdd_form_prompt, build_xiangxitu_prompts
from ziduan import (
    build_sku_matrix,
    empty_product,
    export_product,
    export_sku_rows,
    load_product,
    make_sku_row,
)

pytestmark = pytest.mark.perf

COLORS = ["黑色", "白色", "米白", "棕色", "深蓝", "酒红", "灰色", "红色", "粉色", "绿色"]
SIZES = ["S", "M", "L", "XL", "XXL"]


# ══════════════════════════════════════════════
# 固定输入工厂（无随机、无 I/O）
# ══════════════════════════════════════════════

def _sku_rows(count):
    """造 count 个内存态 SKU 行，颜色按 COLORS 循环。"""
    rows = []
    for index in range(count):
        row = make_sku_row(COLORS[index % len(COLORS)], "BAG")
        row.update({"price": f"{89 + index}.00", "stock": str(10 + index), "composite": ""})
        rows.append(row)
    return rows


def _stage1(row_count=10, axis2=None):
    """造 stage1 基础字段；axis2 非空时带上第二轴，用于笛卡尔积。"""
    stage1 = empty_product()["stage1"]
    stage1.update({
        "category": "女包",
        "name_zh": "通勤手提包",
        "name_en": "Tote Bag",
        "brand": "无",
        "material": "PU皮革",
        "size_l": "30",
        "size_w": "12",
        "size_h": "22",
        "weight_g": "800",
        "sku_prefix": "BAG",
        "packaging": "单件独立包装",
        "ship_from": "广东省广州市",
        "ship_time": "48小时内",
        "return_policy": "7天无理由",
        "company": "示例箱包厂",
        "certification": "无",
        "pin_price_diff": "1",
        "sku_axis1_name": "颜色",
        "sku_axis2_name": "尺寸" if axis2 else "",
        "sku_axis2_values": list(axis2 or []),
        "sku_rows": _sku_rows(row_count),
    })
    return stage1


def _stage2():
    """造 stage2 通用文案字段（固定五条卖点 / 三个场景）。"""
    stage2 = empty_product()["stage2"]
    stage2.update({
        "title_core": "通勤手提包女大容量单肩斜挎包",
        "selling_points": [
            "PU皮革耐磨易打理", "内置多隔层收纳有序", "可拆卸肩带单肩斜挎两用",
            "五金件电镀不易褪色", "通勤容量可放A4纸",
        ],
        "description": "适合通勤与日常出行的手提包，材质耐磨，内部隔层清晰。",
        "use_scenes": ["日常通勤", "休闲出行", "短途旅行"],
        "differentiation": "同价位中隔层最多，肩带可拆卸",
        "detail_page_structure": "整体形象/材质细节/内部结构/尺寸对比/卖点/场景/参数",
        "after_sale_notes": "避免长时间暴晒，脏污用湿布擦拭",
        "keywords_core": ["手提包", "女包", "通勤包", "大容量", "斜挎包"],
        "keywords_longtail": [f"长尾词{i}" for i in range(1, 9)],
        "keywords_backend": "handbag tote shoulder bag",
        "target_audience": ["上班族", "学生", "年轻女性", "宝妈"],
    })
    return stage2


def _impression():
    """造识图结果（build_stage2_prompt 的可选上下文）。"""
    return {
        "colors_detected": ["黑色", "白色"],
        "material_guess": "PU皮革",
        "style_tags": ["简约", "通勤"],
        "texture_detail": "哑光皮面，纹理细腻",
        "hardware_detail": "金色拉链，磁扣开合",
        "structure_detail": "双层主仓，内置卡槽",
        "scene_description": "白色背景棚拍",
    }


def _field_map():
    """造平台字段定义（含 text/select/upload/sku_axis 四类，走真实分支）。"""
    return {
        "category": "箱包皮具/女包/男包 > 女包 > 手提包",
        "sections": [
            {"name": "基本信息", "fields": [
                {"name": "商品标题", "type": "text", "required": True, "max_length": 60},
                {"name": "品牌", "type": "select", "required": False, "options": ["无品牌", "其他"]},
                {"name": "风格", "type": "select", "required": False,
                 "options": ["简约", "韩版", "欧美", "复古", "通勤"]},
                {"name": "主图", "type": "upload", "required": True},
            ]},
            {"name": "详情描述", "fields": [
                {"name": "商品描述", "type": "text_area", "required": True, "max_length": 500},
                {"name": "发货地", "type": "text", "required": True, "note": "填省市"},
                {"name": "重量", "type": "number", "required": False, "note": "单位g"},
            ]},
            {"name": "规格与库存", "fields": [
                {"name": "颜色", "type": "sku_axis", "required": True},
            ]},
        ],
    }


def _assert_positive(result):
    """所有耗时测量必须量到正数，否则说明基准空转（保护用例本身）。"""
    assert result["p50_ms"] > 0
    assert result["p95_ms"] >= result["p50_ms"]


# ══════════════════════════════════════════════
# 8 项基准
# ══════════════════════════════════════════════

def test_基准_build_sku_matrix_10色5尺(perf_baseline, perf_measure):
    """测试场景：10 个颜色 SKU 行 × 5 个尺码第二轴，构建 50 行矩阵。
    验证点：矩阵必须真的是 50 行且两轴都填满（防止空转）；采集 p50/p95 并与基线比对。
    预期结果：p95 不超过基线 3 倍（超 1.2 倍仅打印 WARNING）；首跑记录则写入基线。
    """
    stage1 = _stage1(10, SIZES)
    result = perf_measure(lambda: build_sku_matrix(stage1), inner=100)

    matrix = build_sku_matrix(stage1)
    assert len(matrix) == 50
    assert matrix[0]["axis2"] == "S" and matrix[-1]["axis2"] == "XXL"

    _assert_positive(result)
    perf_baseline.record_or_compare("build_sku_matrix", result)


def test_基准_export_sku_rows_50行(perf_baseline, perf_measure):
    """测试场景：50 行内存态 SKU 行走导出归一化（库存字符串 → int）。
    验证点：50 行全部导出且库存已归一化为整数；采集 p50/p95 并与基线比对。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    rows = _sku_rows(50)
    result = perf_measure(lambda: export_sku_rows(rows), inner=100)

    exported = export_sku_rows(rows)
    assert len(exported) == 50
    assert exported[0]["stock"] == 10 and exported[-1]["stock"] == 59

    _assert_positive(result)
    perf_baseline.record_or_compare("export_sku_rows", result)


def test_基准_export_product与load_product往返50行(perf_baseline, perf_measure):
    """测试场景：50 行 SKU 的 product 走「序列化为 JSON → 反序列化恢复」完整往返。
    验证点：恢复后 SKU 行数仍为 50 且 bytes 字段被清空（证明真的做了完整序列化）；
    采集往返的 p50/p95 并与基线比对。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    product = empty_product()
    product["stage1"]["sku_rows"] = _sku_rows(50)

    def _roundtrip():
        """跑一次「序列化 → 反序列化」完整往返，作为被计时的操作本身（真实落盘路径，不造假）。"""
        return load_product(export_product(product))

    result = perf_measure(_roundtrip, repeat=7)

    restored = _roundtrip()
    assert len(restored["stage1"]["sku_rows"]) == 50
    assert restored["stage1"]["sku_rows"][0]["sku_image"] is None

    _assert_positive(result)
    perf_baseline.record_or_compare("export_product_load_product_roundtrip", result)


def test_基准_build_stage2_prompt(perf_baseline, perf_measure):
    """测试场景：用固定的 stage1（10 行 SKU）+ 识图结果拼接阶段二提示词。
    验证点：提示词必须包含产品名与视觉印象块（证明真的拼装了全文）；采集 p50/p95 比对基线。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    stage1 = _stage1(10)
    impression = _impression()
    result = perf_measure(lambda: build_stage2_prompt(stage1, impression), inner=200)

    text = build_stage2_prompt(stage1, impression)
    assert "通勤手提包" in text
    assert "商品视觉印象" in text

    _assert_positive(result)
    perf_baseline.record_or_compare("build_stage2_prompt", result)


def test_基准_build_pdd_form_prompt(perf_baseline, perf_measure):
    """测试场景：固定 stage1/stage2 + 含 7 个字段（含 select 选项、字数限制）的平台字段映射，
    拼接阶段三「表单 1:1 填写」提示词。
    验证点：提示词必须出现类目、select 可选值与字段 schema（证明遍历了全部字段）；
    采集 p50/p95 比对基线。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    stage1 = _stage1(10)
    stage2 = _stage2()
    field_map = _field_map()
    result = perf_measure(lambda: build_pdd_form_prompt(stage1, stage2, {}, field_map), inner=100)

    text = build_pdd_form_prompt(stage1, stage2, {}, field_map)
    assert "箱包皮具/女包/男包 > 女包 > 手提包" in text
    assert "无品牌|其他" in text
    assert '"商品标题": ""' in text

    _assert_positive(result)
    perf_baseline.record_or_compare("build_pdd_form_prompt", result)


def test_基准_build_xiangxitu_prompts_12张详情图(perf_baseline, perf_measure):
    """测试场景：固定 stage1/stage2 直接拼接 12 条详情图提示词（不走 LLM）。
    验证点：必须返回 12 条非空字符串（证明 12 条模板全部生成）；采集 p50/p95 比对基线。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    stage1 = _stage1(10)
    stage2 = _stage2()
    result = perf_measure(lambda: build_xiangxitu_prompts(stage1, stage2, _impression()), inner=300)

    prompts = build_xiangxitu_prompts(stage1, stage2, _impression())
    assert len(prompts) == 12
    assert all(item.strip() for item in prompts)

    _assert_positive(result)
    perf_baseline.record_or_compare("build_xiangxitu_prompts", result)


def test_基准_load_product大存档200行(perf_baseline, perf_measure):
    """测试场景：反序列化一份含 200 行 SKU 的存档 JSON（模拟多色多码老商品）。
    验证点：恢复后 SKU 行数为 200（证明真的逐行处理）；采集 load_product 的 p50/p95 比对基线。
    预期结果：p95 不超过基线 3 倍；首跑记录则写入基线。
    """
    product = empty_product()
    product["stage1"]["sku_rows"] = _sku_rows(200)
    archive_json = export_product(product)
    assert len(json.loads(archive_json)["stage1"]["sku_rows"]) == 200

    result = perf_measure(lambda: load_product(archive_json), repeat=7)

    restored = load_product(archive_json)
    assert len(restored["stage1"]["sku_rows"]) == 200

    _assert_positive(result)
    perf_baseline.record_or_compare("load_product_200_sku", result)


def test_基准_build_sku_matrix内存峰值(perf_baseline, perf_measure_peak_kb):
    """测试场景：用 tracemalloc 观察 10 色 × 5 尺（50 行）矩阵构建期间的内存分配峰值。
    验证点：峰值必须为正数（证明真的分配了 50 行 dict）；与基线比对峰值，防止内存量级劣化。
    预期结果：峰值不超过基线 3 倍（超 1.2 倍仅打印 WARNING）。
    """
    stage1 = _stage1(10, SIZES)
    result = perf_measure_peak_kb(lambda: build_sku_matrix(stage1))

    assert result["peak_kb"] > 0
    perf_baseline.record_or_compare("build_sku_matrix_memory_peak", result)


# ══════════════════════════════════════════════
# 基础设施用例（保证门禁本身不会静默失效）
# ══════════════════════════════════════════════

def test_基线缺失时必须失败并提示生成命令(baseline_factory, tmp_path):
    """测试场景：基线文件不存在时执行比对。
    验证点：必须抛 pytest.fail（而不是 skip / 静默通过），且错误文案含 `--perf-record` 提示。
    预期结果：捕获到 Failed 异常，消息里能直接看到生成基线的命令。
    """
    store = baseline_factory(tmp_path / "不存在.json", False)
    assert store.data is None

    with pytest.raises(pytest.fail.Exception) as excinfo:
        store.record_or_compare("build_sku_matrix", {"p50_ms": 1.0, "p95_ms": 1.0})

    assert "--perf-record" in str(excinfo.value)
    assert "基线缺失" in str(excinfo.value)


def test_阈值规则超1_2倍仅告警超3倍失败(baseline_factory, tmp_path, capsys):
    """测试场景：基线 p95 为 1.0ms，分别喂入 1.5 倍与 3.01 倍的结果。
    验证点：1.5 倍只打印 WARNING 不失败；3.01 倍抛 pytest.fail 且消息含倍数与阈值。
    预期结果：告警不拦截执行，超过 3 倍才真正红。
    """
    path = tmp_path / "baseline.json"
    path.write_text(
        json.dumps({
            "meta": {"note": "基础设施用例临时基线"},
            "threshold": {"p95_ratio_fail": 3.0, "p95_ratio_warn": 1.2},
            "metrics": {"demo": {"p50_ms": 1.0, "p95_ms": 1.0}},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    store = baseline_factory(path, False)
    assert store.threshold["p95_ratio_fail"] == 3.0

    store.record_or_compare("demo", {"p50_ms": 1.1, "p95_ms": 1.5})
    warning = capsys.readouterr().out
    assert "WARNING" in warning
    assert "demo.p95_ms" in warning

    with pytest.raises(pytest.fail.Exception) as excinfo:
        store.record_or_compare("demo", {"p50_ms": 1.2, "p95_ms": 3.01})
    message = str(excinfo.value)
    assert "demo.p95_ms" in message
    assert "失败阈值" in message


def test_测量工具迭代期间关闭GC并恢复分位数有序(perf_measure):
    """测试场景：被测函数内部读取 gc.isenabled()，观察测量期间的 GC 状态。
    验证点：迭代期（末 repeat 次调用）GC 必须是关闭的，测量结束后恢复为开启；
    p50 必须为正且 p95 >= p50。
    预期结果：GC 不会在测量窗口内制造离群值，且分位数关系自洽。
    """
    states = []
    result = perf_measure(lambda: states.append(gc.isenabled()), repeat=5, warmup=1)

    assert len(states) == 6  # 1 轮预热 + 5 轮迭代
    assert states[0] is True  # 预热期不干预 GC
    assert all(state is False for state in states[-5:])
    assert gc.isenabled() is True  # 测量结束按原状态恢复

    assert result["p50_ms"] > 0
    assert result["p95_ms"] >= result["p50_ms"]
