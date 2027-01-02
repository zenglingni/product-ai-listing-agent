# 商品字段与 SKU 工具：定义数据结构、默认值和导出、矩阵逻辑。
"""
ziduan — 商品数据模型、SKU 矩阵展开与导出归一化

职责：集中定义商品全流程的数据结构（EMPTY_PRODUCT）、颜色→货号映射、
SKU 矩阵展开（build_sku_matrix），以及"进出内存"边界上的类型归一化
（export_sku_rows / _normalize_price_str / _normalize_stock / _normalize_stock_str）。

设计约束（真值来源：tests/contract/test_contract_product_json.py）：
1. 三种形态各有固定字段类型，不可越界：内存态 `price`/`stock` 恒为字符串；
   存档态 `price` 恒为字符串而 `stock` 为整数；矩阵态与平台表单要求全字段字符串。
   归一化只在两个边界发生 —— 出内存 `export_sku_rows`、入内存 `listing.load_product_base`；
   其他模块不得再做隐式转换（A-1 / A-2，2027-01-02）。
2. 所有 `_normalize_*` 一律"永不抛异常"：单行脏数据不能让整份商品保存失败。
   数值合法性属于 UI 录入校验的职责，导出层只做"能存下来"的兜底。
3. 用户可控字符串（商品名、平台 key、类目全路径）拼进落盘路径前必须过
   `safe_filename_segment`（2027-01-02 路径穿越修复，AGENTS P7 / T5-3），
   规则与历史原因见该函数上方注释。

踩坑点（动这里之前先读对应函数 docstring）：
- `EMPTY_PRODUCT` 是"完整 schema"的唯一模板，缺键会让 app.py 的 `s1["category"]`
  直接 KeyError，所以加载路径一律用它补键；
- 双轴展开时货号必须追加第二轴后缀，否则多规格行货号重复、上架被拒（A-4，2027-01-02）；
- 单轴时矩阵的 `axis2` 是空串占位，不代表"第二个轴名叫空字符串"（历史上的 BUG-5 脏键，
  A-3 已在表单层修复，本模块只负责占位）。
"""
import copy
import math
import re

# ── 颜色 → 英文 code（自动生成货号用）──
# 注意："米白"与"白色"共用 WHT，若同时上架这两种颜色，自动货号会撞码；
# 需要区分时由用户填 `sku_prefix` 或手改 sku_code，本层不做去重。
COLOR_MAP = {
    "黑色": "BLK", "白色": "WHT", "米白": "WHT", "棕色": "BRN",
    "深蓝": "NVY", "酒红": "WIN", "灰色": "GRY", "红色": "RED",
    "粉色": "PNK", "绿色": "GRN", "橙色": "ORG", "紫色": "PUR",
    "默认": "DEF",
}

# ── 类目选项 ──
CATEGORY_OPTIONS = [
    "女包", "男包", "钱包 / 卡包",
    "女装", "男装", "童装",
    "运动鞋", "休闲鞋", "高跟鞋",
    "手机配件", "电脑配件", "智能设备",
    "家居装饰", "厨房用品", "床上用品",
    "美妆护肤", "个人护理",
    "玩具", "母婴用品",
    "户外运动",
    "其他（自定义）",
]

# ── 默认库存 ──
DEFAULT_STOCK = 9999                      # SKU 行未填库存时的兜底值（矩阵层与导出层共用）

# ── 完整数据结构 ──
EMPTY_PRODUCT = {
    # 阶段一：用户手动填写，平台无关
    "stage1": {
        "category":         "",   # 类目
        "name_zh":          "",   # 产品名称（中文）
        "name_en":          "",   # 产品名称（英文）
        "brand":            "",   # 品牌
        "material":         "",   # 材质
        "size_l":           "",   # 长(cm)
        "size_w":           "",   # 宽(cm)
        "size_h":           "",   # 高(cm)
        "weight_g":         "",   # 重量(g)
        "sku_prefix":       "",   # 货号前缀（选填，用于自动生成货号）
        "packaging":        "",   # 包装方式
        "ship_from":        "",   # 发货地
        "ship_time":        "",   # 发货时效
        "return_policy":    "",   # 退货政策
        "company":          "",   # 公司/卖家名
        "certification":    "",   # 认证合规
        "freight_template": "",   # 运费模板

        # 目标平台类目（与阶段三串联）
        "target_platform": "pdd",   # 目标平台 key
        "target_category": "",      # 目标类目全名

        # SKU 规格轴配置（最多两个轴）
        "sku_axis1_name": "颜色",   # 第一轴名称（用户可改）
        "sku_axis2_name": "",       # 第二轴名称（空=只有一轴）
        "sku_axis2_values": [],     # 第二轴的值列表，如["S","M","L"]

        # 拼单价差值设置（单买价 - 差值 = 拼单价）
        "pin_price_diff": "1",      # 默认差1元

        # SKU 行（第一轴每个值一行）
        "sku_rows": [
            # {
            #   "color":     "黑色",
            #   "sku_image": None,   # bytes，单张SKU预览图（平台上架用）
            #   "images":    [],     # list[bytes]，参考图集（多视角，AI生成用）
            #   "composite": "",     # 合成参考图本地路径
            #   "sku_code":  "",
            #   "price":     "",
            #   "stock":     "",
            # }
        ],
    },

    # 阶段二：AI 生成 + 人工校对，平台无关
    "stage2": {
        "image_impression":       {},   # 识图结果（build_stage2_prompt 追加上下文用）
        "title_core":             "",
        "selling_points":         [],
        "description":            "",
        "use_scenes":             [],
        "differentiation":        "",
        "detail_page_structure":  "",
        "after_sale_notes":       "",
        "keywords_core":          [],
        "keywords_longtail":      [],
        "keywords_backend":       "",
        "target_audience":        [],
    },

    # 阶段三：平台适配
    "stage3": {
        "platform":     "",
        "pdd_category": "",   # 选中的完整类目路径
        "pdd": {
            "generated":      False,   # 旧文案生成标记（保留兼容）
            "form_generated": False,   # 表单AI填写标记
            "filled_form":    {},      # AI填写的表单结果（1:1对应平台字段）
            "title":         "",
            "selling_points":[],
            "description":   "",
            "keywords":      [],
            "attrs": {
                "风格":     "",
                "闭合方式": "",
                "适用场景": "",
                "流行元素": "",
                "内里材质": "",
            },
            "field_values": {},
        },
    },

    # 阶段五：带货视频
    "stage5": {
        "script1":         "",
        "script2":         "",
        "script_status":   "idle",
        "selected_images": [],
        "task_id1":        "",
        "task_id2":        "",
        "video_status":    "idle",
        "path1":           "",
        "path2":           "",
        "merged_path":     "",
        # 精致带货视频（已下线，字段保留以兼容旧存档，UI 不再读写）
        "premium_video_status": "idle",
        "premium_video_urls":   [],
        "premium_video_paths":  [],
    },

    # 阶段四：图片生成
    "stage4": {
        "ratio": "3:4",          # 图片比例，xiangxitu2 用
        # 主图：按颜色存，与 stage1.sku_rows 一一对应
        # sku_main_images[i] = {
        #   "color":        "黑色",
        #   "workflow":     "zhutu",        # 跑的是哪个工作流
        #   "status":       "idle",         # idle/running/done/error
        #   "image_paths":  [],             # 本地路径列表
        #   "image_urls":   [],             # 工作流返回的原始URL
        # }
        "sku_main_images": [],
        # 详情图：颜色无关，只跑一次
        "detail_images": {
            "workflow":    "",              # xiangxitu / xiangxitu2
            "status":      "idle",
            "image_paths": [],
            "image_urls":  [],
        },
    },
}

# ── stage2 AI字段类型声明（加减字段只改这里）──
OUTPUT_FIELDS = {
    "str": [
        "title_core",
        "description",
        "differentiation",
        "detail_page_structure",
        "after_sale_notes",
        "keywords_backend",
    ],
    "list": [
        "selling_points",
        "use_scenes",
        "keywords_core",
        "keywords_longtail",
        "target_audience",
    ],
}


def make_sku_row(axis1_val: str = "", sku_prefix: str = "") -> dict:
    """新建一行空 SKU（第一轴的一个取值一行），并按颜色映射预填货号。

    Args:
        axis1_val: 第一轴取值，通常是颜色名；空串表示用户尚未填写。
        sku_prefix: 货号前缀。只有"前缀非空且能推出颜色码"时才拼出
            `"{sku_prefix}-{颜色码}"`，否则货号留空交由用户自填（不凭空造码）。

    Returns:
        dict: 内存态 SKU 行，键为 color / sku_image / images / composite /
            sku_code / price / stock；`sku_image` 为 None、`images` 为空列表，
            图片 bytes 稍后由 UI 写入。

    Raises:
        无。纯构造，不校验输入也不抛异常。
    """
    # 未登记的颜色取中文前 3 字的大写近似（3 是货号后缀的惯例长度，命中 COLOR_MAP 则用标准码）
    c_code   = COLOR_MAP.get(axis1_val, axis1_val[:3].upper() if axis1_val else "")
    sku_code = f"{sku_prefix}-{c_code}" if sku_prefix and c_code else ""
    return {
        "color":     axis1_val,
        "sku_image": None,   # 单张SKU预览图 bytes
        "images":    [],     # 参考图集 bytes列表
        "composite": "",     # 合成参考图本地路径
        "sku_code":  sku_code,
        "price":     "",
        "stock":     "",
    }


def _compose_axis2_sku_code(base_code, axis2_value) -> str:
    """
    双轴展开时给货号追加第二轴后缀，保证同一颜色下多个规格的编码唯一（A-4，2027-01-02）。

    背景：平台侧要求 SKU 编码唯一。修复前 `build_sku_matrix` 把源行货号原样复制给
    每个第二轴取值，2 色 × 2 尺码会得到 4 行但只有 2 个编码，上架会被拒。

    规则：
    - 基码与第二轴都非空 → `{基码}-{第二轴}`（如 BAG-BLK-S）；
    - 基码为空 → 保持空串（不凭空造出 "-S" 这种脏码，货号仍需用户自己填）；
    - 第二轴为空/空白 → 保持基码（不产生尾随短横线）。
    """
    base = "" if base_code is None else str(base_code).strip()
    axis2 = "" if axis2_value is None else str(axis2_value).strip()
    if not base:
        return ""
    if not axis2:
        return base
    return f"{base}-{axis2}"


def build_sku_matrix(s1: dict) -> list[dict]:
    """
    根据 sku_rows（第一轴）× sku_axis2_values（第二轴）生成完整SKU矩阵。
    每项：{axis1, axis2, sku_code, price, pin_price, stock}

    单轴时每个源行产出一行；双轴时做笛卡尔积（行数 = 源行数 × 第二轴取值数），
    且双轴每行的货号追加第二轴后缀，保证编码唯一（A-4，2027-01-02）。

    Args:
        s1: stage1 字典，只读取 `sku_rows` / `sku_axis2_values` / `pin_price_diff`；
            键缺失时按"无第二轴、差值 1 元"处理，不会 KeyError。

    Returns:
        list[dict]: 矩阵行列表，每行含 axis1、axis2、sku_code、price、pin_price、stock；
            其中 price/pin_price/stock 一律为字符串，可直接写进平台表单。

    Raises:
        无。价格不可解析时不算拼单价而沿用原值，库存空值回落 DEFAULT_STOCK，
        脏数据在本层被吞掉，不向上抛。

    注意：单轴时 `axis2` 恒为空串，仅作矩阵占位；下游若把第二轴"名称"直接当字典键，
    会写出 `"": ""` 脏键（历史 BUG-5，已按 A-3 在表单层修复）。
    """
    rows       = s1.get("sku_rows", [])
    axis2_vals = s1.get("sku_axis2_values", [])
    diff_str   = s1.get("pin_price_diff", "1")
    try:
        diff = float(diff_str)
    except Exception:   # 差值是用户手填文本，非法（"" / "1元"）时回落 1 元，与 EMPTY_PRODUCT 默认值一致
        diff = 1.0

    matrix = []
    if not axis2_vals:
        # 只有一个轴
        for row in rows:
            price_str = _normalize_price_str(row.get("price"))   # 先归一再解析：数字型价格也能收敛成字符串
            try:
                price     = float(price_str)
                # 差额在 0 处封顶：拼单价不允许为负；保留 2 位小数与平台价格精度一致
                pin_price = str(round(max(price - diff, 0), 2))
            except Exception:
                # 价格不可解析（"" / "abc"）时不臆造拼单价，沿用原值交给用户核对
                pin_price = price_str
            matrix.append({
                "axis1":     row.get("color", ""),
                "axis2":     "",                 # 单轴占位：空串表示"没有第二轴"，不是"第二轴名叫空"
                "sku_code":  row.get("sku_code", ""),
                "price":     price_str,        # 单买价
                "pin_price": pin_price,        # 拼单价
                # `or` 只拦空串/None："0" 是合法的售罄库存，不能被兜底值顶掉
                "stock":     row.get("stock", "") or str(DEFAULT_STOCK),
            })
    else:
        # 两个轴，笛卡尔积
        for row in rows:
            price_str = _normalize_price_str(row.get("price"))
            try:
                price     = float(price_str)
                pin_price = str(round(max(price - diff, 0), 2))
            except Exception:
                # 与单轴分支同口径：解析失败就不算拼单价
                pin_price = price_str
            for a2 in axis2_vals:
                matrix.append({
                    "axis1":     row.get("color", ""),
                    "axis2":     a2,
                    # A-4：追加第二轴后缀，保证 4 行货号两两不同
                    "sku_code":  _compose_axis2_sku_code(row.get("sku_code", ""), a2),
                    "price":     price_str,
                    "pin_price": pin_price,
                    "stock":     row.get("stock", "") or str(DEFAULT_STOCK),
                })
    return matrix


def _normalize_stock(value) -> int:
    """
    库存归一化为整数，永不抛异常。
    - 空值（None / 空串 / 纯空白）→ DEFAULT_STOCK
    - 可解析为数值 → 取整数部分（"9999.0"→9999，"12.7"→12），负数原样保留
    - 无法解析或非有限值（"abc" / nan / inf）→ DEFAULT_STOCK

    设计意图：导出层只做"能存下来"的兜底，单行脏数据不应导致整个商品保存失败；
    数值合法性属于录入校验，由 UI 层负责。
    """
    if value is None:
        return DEFAULT_STOCK
    if isinstance(value, str):
        if not value.strip():
            return DEFAULT_STOCK
        value = value.strip()
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_STOCK
    if not math.isfinite(number):
        return DEFAULT_STOCK
    return int(number)


# ── 文件名安全化 ──────────────────────────────────────────────
# 背景（AGENTS P7 / T5-3）：类目全路径、平台 key、商品名都是用户可控字符串，
# 却会被直接拼进落盘路径（listing.save_product / listing.save_listing /
# platform_maps.capture）。未中性化时 `../escaped`、`..\..\evil` 这类输入会把
# 文件写到目标目录之外，超长名字还会让 write_text 抛裸 OSError。
MAX_FILENAME_SEGMENT_BYTES = 150          # 单段默认上限（POSIX 单段 255 字节，留出平台/时间戳余量）
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数截断，且不切断多字节字符（文件系统单段上限按字节计）。"""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", "ignore")


def safe_filename_segment(value, fallback: str = "未命名",
                          max_bytes: int = MAX_FILENAME_SEGMENT_BYTES) -> str:
    """
    把用户可控字符串收敛为"单段、无路径分隔符、长度受控"的文件名片段，永不抛异常。

    规则（按顺序）：
    1. `/` 与 `\\` 一律换成 `_`：两种分隔符都要挡，反斜杠在 Windows 上同样能穿越；
    2. 删除控制字符：NUL 等会让 write_text 直接抛错，也会污染目录名；
    3. 去掉首尾空白与前导点：前导点会生成隐藏文件，而 `..` 本身就是"上一级目录"；
    4. 清洗后为空（输入就是 `..` / `...` / `///`）→ 用 fallback；
    5. 按 UTF-8 字节截断到 max_bytes，避免单段超长落盘失败。

    返回值可直接拼进 Path，且保证不含任何路径分隔符。

    Args:
        value: 待中性化的用户可控字符串（商品名 / 平台 key / 类目全路径等）；None 视同空串。
        fallback: 清洗后为空时的兜底片段，默认 "未命名"。
        max_bytes: 单段最大 UTF-8 字节数，默认 MAX_FILENAME_SEGMENT_BYTES（150）。

    Returns:
        str: 单段、不含路径分隔符与控制字符、长度受控的文件名片段。

    Raises:
        无。任何输入都会得到一个可用片段（最差情况即 fallback）。
    """
    name = "" if value is None else str(value)
    name = name.replace("/", "_").replace("\\", "_")
    name = _CONTROL_CHARS.sub("", name)
    name = name.strip().lstrip(".").strip()
    if not name:
        return fallback
    return _truncate_utf8(name, max_bytes)


def _normalize_stock_str(value) -> str:
    """
    库存反向归一化为字符串，永不抛异常（A-2，2027-01-02）。

    背景：存档态 `stock` 按契约是整数（见 contract 层 `_row_schema(stock_type)`），
    但内存态、SKU 矩阵与上架存档的 `库存` 必须是字符串。
    修复前 `load_product_base` 不做还原，整数会沿"存档 → 矩阵 → 平台表单"漂移。

    规则：
    - None / bool / 空白 → ""（空串在 UI 表示"未填"，矩阵层会回落默认库存）；
    - 字符串 → strip（保持用户输入原样，如 "12 " → "12"）；
    - 整数 → str；整数值浮点 → 去掉 ".0"；非整数浮点 → `format(v, "g")`；
    - nan / inf → ""（不能把 "nan" 写进表单）。
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return str(int(value)) if value.is_integer() else format(value, "g")
    return str(value)


def _normalize_price_str(value) -> str:
    """
    价格归一化为字符串，永不抛异常。

    设计意图（A-1，2027-01-02）：存档契约要求 `price` 恒为字符串
    （见 tests/contract/test_contract_product_json.py 的 ARCHIVE_SCHEMA），
    但 AI 生成的 JSON 与手工编辑的存档经常把价格写成数字 89。
    原样透传会让落盘类型变成 int，并沿"存档 → SKU 矩阵 → 平台表单"
    一路溢出，最终违反 LISTING_SCHEMA 的 `单买价` 必须是字符串。

    与 `_normalize_stock` 的分工差异：库存要参与数值语义（归一为整数），
    价格**不做数值改写**，因为用户输入的小数位（"89.00"）对账时不能丢：
    - 字符串：只 strip，原样保留精度与格式；
    - int / float：用 `format(v, "g")` 去掉浮点尾零（89.0 → "89"）；
    - None / 空白 / bool / nan / inf：归一为空串，绝不把 "nan" 写进存档。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):        # bool 是 int 的子类，必须先挡掉再走数值分支
        return ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return ""
        return format(value, "g")
    return str(value).strip()


def export_sku_rows(sku_rows: list) -> list:
    """
    导出时处理 SKU 行：去掉 images，price 归一化为字符串，stock 归一化为整数，缺失字段取默认值。

    这是"出内存"的唯一归一化边界（design.md §7）：下游存档、矩阵、平台表单
    都依赖这里的类型收敛，因此禁止在其他模块重复做隐式转换。

    Args:
        sku_rows: 内存态 SKU 行列表，行内可含图片 bytes 与用户输入的字符串价格/库存。

    Returns:
        list[dict]: 存档态行列表，每行只保留 color / sku_code / price（字符串）/
            stock（整数）/ composite，丢弃 images 与 sku_image。

    Raises:
        无。所有字段缺失或脏值都被归一化，不向上抛。
    """
    result = []
    for row in sku_rows:
        result.append({
            "color":     row.get("color", ""),
            "sku_code":  row.get("sku_code", ""),
            "price":     _normalize_price_str(row.get("price")),
            "stock":     _normalize_stock(row.get("stock")),
            "composite": row.get("composite", ""),  # 保留合成图路径
        })
    return result


def empty_product() -> dict:
    """返回 EMPTY_PRODUCT 的深拷贝，作为一份"完整 schema"的空商品。

    Args:
        无。

    Returns:
        dict: 与 EMPTY_PRODUCT 同结构的深拷贝；调用方可任意增删键而不污染模板。

    Raises:
        无。
    """
    return copy.deepcopy(EMPTY_PRODUCT)

# ── stage3 拼多多字段类型声明 ──
PDD_OUTPUT_FIELDS = {
    "str":  ["title", "description"],
    "list": ["selling_points", "keywords"],
}


def export_product(product: dict) -> str:
    """
    完整序列化 product 为 JSON 字符串。
    处理不可序列化字段：
    - stage1.sku_rows[].images（bytes）→ 记录张数，不存内容
    - stage1.sku_rows[].sku_image（bytes）→ 置 None，记录是否存在（_sku_image_count）
    - stage4.sku_main_images[].status=running → 重置为 idle

    Args:
        product: 内存态 product（完整 EMPTY_PRODUCT 结构，含 bytes 图片字段）。

    Returns:
        str: 可直接写盘的 JSON 文本（ensure_ascii=False，中文不转义）。

    Raises:
        无。假设入参已具备完整 schema（bytes 字段缺失按空处理）。
    """
    import json

    p = copy.deepcopy(product)   # 深拷贝后再改：序列化不得反噬 app.py 里的会话状态

    # stage1: sku_rows 去掉 images / sku_image bytes，保留张数
    for row in p["stage1"]["sku_rows"]:
        image_count = len(row.get("images", []))
        row["images"] = []               # bytes 不序列化
        row["_image_count"] = image_count  # 记录张数，加载时提示用户重传
        has_sku_image = bool(row.get("sku_image"))
        row["sku_image"] = None          # bytes 不序列化
        row["_sku_image_count"] = 1 if has_sku_image else 0  # 记录是否存在，加载时提示重传

    # stage2: 去掉 image_impression（识图结果，重新上图会重新识）
    p["stage2"].pop("image_impression", None)

    # stage4: running 状态重置，error 信息保留
    for item in p["stage4"].get("sku_main_images", []):
        if item.get("status") == "running":
            item["status"] = "idle"
    detail = p["stage4"].get("detail_images", {})
    if detail.get("status") == "running":
        detail["status"] = "idle"

    return json.dumps(p, ensure_ascii=False, indent=2)


def load_product(json_str: str) -> dict:
    """
    从 JSON 字符串恢复 product。
    - 用 EMPTY_PRODUCT 作为基础，递归合并加载数据（缺字段自动补默认值）
    - sku_rows 恢复 images=[]、sku_image=None（需用户重新上传）
    - stage4 image_paths 校验本地文件是否存在，不存在则重置 status
    返回合并后的 product dict，失败时 raise ValueError。

    Args:
        json_str: 存档 JSON 文本（可能来自旧版本写入、手工编辑或 AI 生成）。

    Returns:
        dict: 以 EMPTY_PRODUCT 补全后的完整 product；图片 bytes 一律重置，
            需用户重新上传。

    Raises:
        ValueError: JSON 语法错误，或顶层不是对象（数组 / 标量）。
    """
    import json
    from pathlib import Path

    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 格式错误: {e}")
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层必须是对象（实际是数组或标量）")

    # 以 EMPTY_PRODUCT 为基础深拷贝，再逐层覆盖
    # 显式标注 dict：EMPTY_PRODUCT 是异构字面量，deepcopy 会被推断为 dict[str, object]，
    # 导致下面按层取子键时 mypy 报 "object is not indexable"（T1-3）
    product: dict = copy.deepcopy(EMPTY_PRODUCT)

    def merge(base: dict, loaded: dict):
        """loaded 里有的字段覆盖 base；`null` 视为"未填写"，保留 base 的默认结构。

        显式 null 不能覆盖默认结构（P6 缺陷③，2027-01-02 修复）：否则后续对 None
        做下标/迭代会抛 TypeError，导入一份手工改过的 JSON 就把整页打成堆栈。
        """
        for k, v in loaded.items():
            if v is None:
                continue
            if k in base and isinstance(base[k], dict) and isinstance(v, dict):
                merge(base[k], v)
            else:
                base[k] = v

    merge(product, data)

    # ── stage1: sku_rows 补 images / sku_image 字段 ──
    rows = product["stage1"].get("sku_rows")
    # 残缺存档容错：sku_rows 可能是 null，也可能混入非 dict 项，一律丢弃而不是抛错
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    for row in rows:
        row["images"]    = []     # bytes 无法从 JSON 恢复，重置为空
        row["sku_image"] = None   # bytes 无法从 JSON 恢复，重置为空
        row.pop("_image_count", None)      # 清掉记录字段
        row.pop("_sku_image_count", None)  # 清掉记录字段
    product["stage1"]["sku_rows"] = rows

    # ── stage2: 补 image_impression（加载后为空，需重新识图）──
    product["stage2"]["image_impression"] = {}

    # ── stage4: 校验 image_paths 本地文件是否存在 ──
    for item in product["stage4"].get("sku_main_images", []):
        if item.get("image_paths"):
            all_exist = all(Path(p).exists() for p in item["image_paths"])
            if not all_exist:
                item["status"]      = "idle"
                item["image_paths"] = []
                item["image_urls"]  = []

    detail = product["stage4"].get("detail_images", {})
    if detail.get("image_paths"):
        all_exist = all(Path(p).exists() for p in detail["image_paths"])
        if not all_exist:
            detail["status"]      = "idle"
            detail["image_paths"] = []
            detail["image_urls"]  = []

    return product
# 商品字段与 SKU 工具：定义数据结构、默认值和导出/矩阵逻辑。