# 表单截图识别工具：从平台页面截图中提取字段定义并落盘。
"""
platform_maps/capture.py
────────────────────────────────────────────────────────────
识图提取平台表单字段，保存为 platform_maps/{platform}/{category}.json

用法：
    from platform_maps.capture import capture_fields_from_image
    result = capture_fields_from_image(img_bytes, "pdd", "女包")

设计约束：
1. 落盘位置是 `platform_maps/{platform}/{category}.json`，即**与源码同目录**
   （MAPS_DIR = 本文件所在目录），字段定义数据随代码一起分发，因此这里会往
   源码目录写文件，不写到仓库根的 output/。
2. `platform` 与 `category` 都来自用户/外部输入，拼路径前必须中性化
   （2027-01-02 路径穿越修复，P7 / T5-3）；`platform` 直接作一级目录名，
   所以只允许单段。
3. 文件名转换要保留历史替换链（见 `_category_to_filename`）：既有
   `platform_maps/*.json` 依赖这套命名，改了就读不出来。
4. 本模块不解析字段语义、不做校验，只负责"识图 → 补 captured_at → 落盘"，
   字段的 source / ai_fill 由后续系统填充。

踩坑点：目录列表要跳过 `_` 开头的目录（`__pycache__` 等），且单份 JSON 损坏时
不能让整个列表失败（`list_available_maps` 已按此处理）。
"""

import json
from pathlib import Path

from ziduan import safe_filename_segment

# 字段定义存储根目录：本文件所在目录，即 src/platform_maps/（数据与代码同目录）
MAPS_DIR = Path(__file__).parent


# 识图系统提示词：只保留"角色 + 输出约束"，字段细则放在 user prompt 里，
# 这样换平台/类目不用改 system prompt（也避免模型输出解释文字导致 JSON 解析失败）
CAPTURE_SYSTEM_PROMPT = """你是电商平台表单分析专家。
分析用户上传的电商平台发布商品表单截图，提取所有可见字段。
严格按照指定JSON格式输出，不输出任何多余文字。"""


def build_capture_prompt(platform: str, category: str) -> str:
    """拼出识图用的 user prompt：声明目标平台/类目、JSON 结构与字段类型字典。

    prompt 里的大括号都是 JSON 示例，因此在 f-string 中写作 `{{ }}`；改动结构时
    必须同步 `load_field_map` 的调用方（字段的 name/type/options 等键名是契约）。

    Args:
        platform: 平台显示名（同时写进 prompt 与结果 JSON），如 "拼多多"。
        category: 类目全路径，如 "箱包皮具/女包/男包 > 女包 > 手提包"。

    Returns:
        str: 单条 user prompt 文本，要求模型只输出 JSON。

    Raises:
        无。
    """
    return f"""请分析这张【{platform}】平台发布【{category}】商品的表单截图。

提取所有可见的表单字段，输出以下JSON格式：

{{
  "platform": "{platform}",
  "category": "{category}",
  "sections": [
    {{
      "name": "区域名称（如：基本信息/规格与库存/服务与承诺）",
      "fields": [
        {{
          "name": "字段名称",
          "type": "text/select/upload/richtext/number/radio/checkbox/sku_axis",
          "required": true或false,
          "max_length": null或数字,
          "note": "字段说明或填写要求（从页面提示文字提取）",
          "options": [],
          "source": "",
          "ai_fill": false
        }}
      ]
    }}
  ]
}}

字段类型说明：
- text: 文本输入框
- select: 下拉选择
- upload: 图片/视频上传
- richtext: 富文本编辑器
- number: 数字输入
- radio: 单选
- checkbox: 多选
- sku_axis: 规格轴（颜色/尺寸等）

注意：
- required为true的用橙色或红色*标注的字段
- source和ai_fill字段留空，后续系统自动填充
- 只提取字段信息，不描述页面布局"""


def capture_fields_from_image(
    img_bytes: bytes,
    platform: str,
    category: str,
    filename: str = "screenshot.png",
) -> dict:
    """
    识图提取平台表单字段。
    返回提取的字段定义dict，同时保存到本地JSON文件。
    失败时 raise Exception。

    Args:
        img_bytes: 表单截图原始字节（不落盘，直接内联给多模态接口）。
        platform: 平台 key，同时用作一级目录名，如 "pdd"。
        category: 类目全路径，经 `_category_to_filename` 转成文件名。
        filename: 传给多模态接口的图片名，仅用于标注，与实际文件无关。

    Returns:
        dict: 模型返回的字段定义（含 platform / category / sections），
            已补 `captured_at`，与落盘内容一致。

    Raises:
        Exception: 识图调用失败或模型输出无法解析为 JSON（由 llm 层抛出，本层不包装）。
    """
    from llm import call_llm_vision_json

    prompt = build_capture_prompt(platform, category)
    data = call_llm_vision_json(
        user_prompt=prompt,
        images=[img_bytes],
        system_prompt=CAPTURE_SYSTEM_PROMPT,
        filenames=[filename],   # 与 images 一一对应，供多模态接口标注图片名
    )

    # 自动补 captured_at
    from datetime import date
    data["captured_at"] = str(date.today())

    # 保存到本地（platform 是用户/外部输入，必须先中性化为单段目录名，P7）
    # 40 是平台 key 的字节余量：正常 key 只有几个字符，超长极可能是异常输入
    save_path = MAPS_DIR / safe_filename_segment(platform, "未知平台", 40) / f"{_category_to_filename(category)}.json"
    save_path.parent.mkdir(parents=True, exist_ok=True)
    save_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    return data


def _category_to_filename(category: str) -> str:
    """类目全路径 → 安全文件名，如：箱包皮具/女包/男包 > 女包 > 手提包 → 箱包皮具_女包_男包__女包__手提包

    保留历史替换链（"/"→"_"、" > "→"__"、去空格）以保证既有 `platform_maps/*.json`
    仍能被同名读出；随后再走 ziduan.safe_filename_segment 兜底中性化反斜杠、控制字符、
    前导点与超长名字（P7：这三类输入原本可写穿目录或直接抛 OSError）。
    """
    raw = str(category).replace("/", "_").replace(" > ", "__").replace(" ", "")
    return safe_filename_segment(raw, "未知类目")


def load_field_map(platform: str, category: str) -> dict | None:
    """
    读取已保存的字段定义。
    不存在返回 None。

    Args:
        platform: 平台 key（目录名），如 "pdd"。
        category: 类目全路径；与保存时用同一套转换规则，才能命中同一份 JSON。

    Returns:
        dict | None: 字段定义 dict；文件不存在（未录入）时返回 None，
            调用方据此决定是否让用户先截图录入。

    Raises:
        无自身的异常；文件存在但不是合法 JSON 时由 json 层上抛。
    """
    # 与 capture_fields_from_image 用完全相同的路径拼法，任一侧改了都得同步
    path = MAPS_DIR / safe_filename_segment(platform, "未知平台", 40) / f"{_category_to_filename(category)}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_available_maps() -> dict:
    """
    列出所有已录入的平台×类目组合。
    返回 {"pdd": ["箱包皮具/女包/男包 > 女包 > 手提包", ...]}
    读取JSON内的 category 字段作为显示名。

    Args:
        无。

    Returns:
        dict: 平台 key → 类目显示名列表；没有可读类目的平台不出现在结果里。

    Raises:
        无。目录不存在、单份 JSON 损坏都被就地兜底，不影响其余条目。
    """
    result = {}
    for platform_dir in MAPS_DIR.iterdir():
        # 只认目录，并跳过 `_` 开头的私有目录（如 __pycache__），否则会当成平台展示
        if not platform_dir.is_dir() or platform_dir.name.startswith("_"):
            continue
        categories = []
        for f in platform_dir.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                categories.append(data.get("category", f.stem))
            except Exception:
                # 单份 JSON 损坏时回落文件名作为显示名：列表整体不能因此失败
                categories.append(f.stem)
        if categories:
            result[platform_dir.name] = categories   # 空目录不进列表，避免出现空选择项
    return result
# 表单截图识别工具：从平台页面截图中提取字段定义并落盘。