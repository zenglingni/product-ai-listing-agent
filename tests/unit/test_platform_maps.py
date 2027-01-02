"""平台映射与工作流解析的特征测试（T1-1）。

覆盖：类目文件名归一化、发货时效映射、Coze 返回内容中的 URL 提取。
这些函数是"纯逻辑"，最适合作为重构时的回归锚点。

P2 补充：platform_maps/capture.py 的识图录入链路 —— 全部通过 monkeypatch 把
MAPS_DIR 重定向到 tmp_path、把 llm.call_llm_vision_json 打桩，绝不写入仓库
platform_maps/pdd/，也不发真实网络请求。
"""
import json
from datetime import date

import pytest

import llm
from coze_workflow import _extract_urls
from platform_maps import capture
from platform_maps.capture import (
    CAPTURE_SYSTEM_PROMPT,
    _category_to_filename,
    build_capture_prompt,
    capture_fields_from_image,
    list_available_maps,
    load_field_map,
)
from platform_maps.mapper import _map_ship_time


# ── 类目 → 文件名 ─────────────────────────────────────────────

@pytest.mark.parametrize("category, expected", [
    ("女包", "女包"),
    ("箱包皮具/女包", "箱包皮具_女包"),
    ("箱包皮具/女包/男包 > 女包 > 手提包", "箱包皮具_女包_男包__女包__手提包"),
    ("A > B", "A__B"),
    ("带 空格 的类目", "带空格的类目"),
])
def test_类目名转安全文件名(category, expected):
    assert _category_to_filename(category) == expected


# ── 发货时效映射 ──────────────────────────────────────────────

@pytest.mark.parametrize("value, expected", [
    ("当日发", "当日发货及晚点"),
    ("24h", "24小时发货及晚点"),
    ("48h", "48小时发货及晚点"),
    ("72h", "48小时发货及晚点"),   # 现状：72h 降级为 48h
])
def test_发货时效映射到平台选项(value, expected):
    assert _map_ship_time(value) == expected


@pytest.mark.parametrize("value", ["", None])
def test_空发货时效回落48小时(value):
    assert _map_ship_time(value) == "48小时发货及晚点"


def test_未知非空发货时效原样透传():
    """锁定现状：mapping 未命中且值非空时原样返回，不回落默认值。"""
    assert _map_ship_time("未知值") == "未知值"


# ── Coze 返回内容 → URL ───────────────────────────────────────

def test_从JSON内容提取全部URL():
    content = json.dumps({"output": {"images": ["https://a.com/1.png", "https://a.com/2.jpg"]}})
    assert _extract_urls(content) == ["https://a.com/1.png", "https://a.com/2.jpg"]


def test_视频类型只保留视频扩展名():
    content = json.dumps({"data": ["https://a.com/x.mp4", "https://a.com/y.png"]})
    assert _extract_urls(content, "video") == ["https://a.com/x.mp4"]


def test_视频类型无视频扩展名时返回全部():
    """锁定现状：无扩展名的 URL 也返回，由调用方兜底。"""
    content = json.dumps({"data": ["https://a.com/x.png"]})
    assert _extract_urls(content, "video") == ["https://a.com/x.png"]


def test_非JSON内容走正则兜底():
    content = '结果: ![img](https://cdn.example.com/a/b.png) 完成'
    assert _extract_urls(content) == ["https://cdn.example.com/a/b.png"]


def test_非JSON且无扩展名时捕获全部http链接():
    content = "视频地址 https://cdn.example.com/video/abc 请查收"
    assert _extract_urls(content, "video") == ["https://cdn.example.com/video/abc"]


def test_无URL时返回空列表():
    assert _extract_urls("没有任何链接") == []
    assert _extract_urls("{}") == []


def test_嵌套结构中的URL也能递归提取():
    content = json.dumps({"a": [{"b": {"c": "https://x.com/deep.jpeg"}}]})
    assert _extract_urls(content) == ["https://x.com/deep.jpeg"]


# ── capture.py：识图录入链路（P2 补充）───────────────────────

@pytest.fixture
def maps_root(monkeypatch, tmp_path):
    """把 capture.MAPS_DIR 重定向到 tmp_path，返回该目录。"""
    monkeypatch.setattr(capture, "MAPS_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def fake_vision(monkeypatch):
    """打桩 llm.call_llm_vision_json，记录调用参数并返回可控字段定义。"""
    state = {"kwargs": {}, "result": {"platform": "pdd", "category": "女包", "sections": []}}

    def _fake(**kwargs):
        state["kwargs"] = kwargs
        return dict(state["result"])

    monkeypatch.setattr(llm, "call_llm_vision_json", _fake)
    return state


def test_捕获提示词包含平台类目与全部字段类型():
    """测试场景：按 pdd / 女包 生成表单截图识图提示词。
    验证点：平台类目必须出现在标题位与 JSON 样例中，且 8 种字段类型说明齐全。
    预期结果：'【pdd】'、'【女包】'、'"platform": "pdd"' 与 8 个类型词全部命中。
    """
    text = build_capture_prompt("pdd", "女包")
    assert "【pdd】" in text
    assert "【女包】" in text
    assert '"platform": "pdd"' in text
    for ftype in ("text", "select", "upload", "richtext", "number", "radio", "checkbox", "sku_axis"):
        assert ftype in text


def test_识图捕获结果落盘到映射目录(maps_root, fake_vision):
    """测试场景：识图返回字段定义后调用 capture_fields_from_image。
    验证点：必须自动补 captured_at 并写入 {MAPS_DIR}/{platform}/{类目}.json。
    预期结果：返回 dict 含当天日期，落盘 JSON 与返回值完全一致。
    """
    out = capture_fields_from_image(b"\x89PNG", "pdd", "女包")
    assert out["captured_at"] == str(date.today())
    assert out["platform"] == "pdd"
    path = maps_root / "pdd" / "女包.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8")) == out


def test_识图捕获按类目路径生成子目录与安全文件名(maps_root, fake_vision):
    """测试场景：类目为含 "/" 与 " > " 的全路径，且平台目录尚不存在。
    验证点：文件名必须清洗（"/"→"_"，" > "→"__"），父目录必须被自动创建。
    预期结果：{MAPS_DIR}/taobao/箱包皮具_女包__手提包.json 存在。
    """
    capture_fields_from_image(b"\x89PNG", "taobao", "箱包皮具/女包 > 手提包")
    target = maps_root / "taobao" / "箱包皮具_女包__手提包.json"
    assert target.exists()
    assert target.parent.is_dir()


def test_识图捕获把图片与提示词透传给LLM(maps_root, fake_vision):
    """测试场景：指定自定义截图文件名上传。
    验证点：图片 bytes、文件名列表、系统角色、用户提示词必须原样透传给 LLM。
    预期结果：四个参数逐一相等。
    """
    capture_fields_from_image(b"\x89PNG", "pdd", "女包", filename="shot.png")
    kwargs = fake_vision["kwargs"]
    assert kwargs["images"] == [b"\x89PNG"]
    assert kwargs["filenames"] == ["shot.png"]
    assert kwargs["system_prompt"] == CAPTURE_SYSTEM_PROMPT
    assert kwargs["user_prompt"] == build_capture_prompt("pdd", "女包")


def test_识图捕获默认截图文件名(maps_root, fake_vision):
    """测试场景：不传 filename 参数。
    验证点：默认文件名必须为 "screenshot.png"（LLM 侧据此推断 MIME）。
    预期结果：filenames == ["screenshot.png"]。
    """
    capture_fields_from_image(b"\x89PNG", "pdd", "女包")
    assert fake_vision["kwargs"]["filenames"] == ["screenshot.png"]


def test_加载不存在的映射返回None(maps_root):
    """测试场景：平台类目尚未录入过字段定义。
    验证点：缺失映射必须返回 None（调用方据此提示"请先录入"），不得抛异常。
    预期结果：None。
    """
    assert load_field_map("pdd", "未知类目") is None


def test_加载已保存的映射返回内容(maps_root):
    """测试场景：映射文件已被录入并落盘。
    验证点：load_field_map 必须按同样的文件名规则定位并解析 JSON。
    预期结果：返回内容与写入的 dict 相等。
    """
    payload = {"platform": "pdd", "category": "女包", "sections": [{"name": "基本信息"}]}
    folder = maps_root / "pdd"
    folder.mkdir()
    (folder / "女包.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert load_field_map("pdd", "女包") == payload


def test_加载映射时类目全路径被清洗后匹配(maps_root):
    """测试场景：以含 "/" 与 " > " 的类目全路径读取映射。
    验证点：读取侧与写入侧必须使用同一套清洗规则，否则永远读不到。
    预期结果：能读到按 _category_to_filename 命名的文件内容。
    """
    category = "箱包皮具/女包 > 手提包"
    folder = maps_root / "pdd"
    folder.mkdir()
    (folder / f"{_category_to_filename(category)}.json").write_text(
        json.dumps({"category": category}, ensure_ascii=False), encoding="utf-8")
    assert load_field_map("pdd", category) == {"category": category}


def test_列出可用映射跳过下划线目录空目录与损坏文件(maps_root):
    """测试场景：映射根目录同时存在正常平台目录、下划线目录、空平台目录、
    根级普通文件，以及平台目录内的损坏 JSON。
    验证点：只收集真实平台目录；下划线目录与根级文件跳过；空目录不入结果；
    损坏 JSON 回落到文件名 stem，不影响其他类目。
    预期结果：仅 pdd 一个平台，类目集合为 {女包, broken}。
    """
    (maps_root / "notes.txt").write_text("x", encoding="utf-8")
    scratch = maps_root / "_scratch"
    scratch.mkdir()
    (scratch / "x.json").write_text(json.dumps({"category": "不该出现"}), encoding="utf-8")
    (maps_root / "empty_platform").mkdir()
    pdd = maps_root / "pdd"
    pdd.mkdir()
    (pdd / "a.json").write_text(json.dumps({"category": "女包"}, ensure_ascii=False), encoding="utf-8")
    (pdd / "broken.json").write_text("{oops", encoding="utf-8")

    result = list_available_maps()
    assert set(result) == {"pdd"}
    assert sorted(result["pdd"]) == ["broken", "女包"]


def test_空映射根目录列出为空字典(maps_root):
    """测试场景：映射根目录下没有任何平台目录。
    验证点：列举必须返回空 dict 而非抛异常。
    预期结果：{}。
    """
    assert list_available_maps() == {}
