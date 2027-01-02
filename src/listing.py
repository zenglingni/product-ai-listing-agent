# 商品与上架数据持久化：负责保存、读取和导出本地商品与平台表单。
"""
listing.py — 商品存档 + 平台上架数据管理

商品存档：output/products/product_{name}_{ts}.json  （stage1+stage2）
上架存档：output/listings/{platform}_{category}_{ts}.json （stage3数据）

设计约束：
1. 两个目录以相对 CWD 的路径定位（`./output/...`），所以启动与测试的工作目录必须是
   仓库根（docs/design.md §1 路径口径）；目录在 import 期即创建，缺目录不影响启动。
2. 本模块是"存档态"的唯一读写入口：写盘前经 `ziduan.export_sku_rows` 类型收敛，
   读回时经 `_normalize_price_str` / `_normalize_stock_str` 还原内存态类型
   （A-1 / A-2，2027-01-02）—— 归一化只发生在这两个边界，UI 层不要再重复转换。
3. 文件名里的商品名、平台 key、类目全路径都是用户可控字符串，拼路径前必须过
   `ziduan.safe_filename_segment`（2027-01-02 路径穿越修复，AGENTS P7 / T5-3）。

容错与踩坑点：
- 存档可能被手工编辑、旧版本写入或写入中断：读档一律以 EMPTY_PRODUCT 补键，
  对 `null` / 非 dict 回落默认结构，绝不崩溃（P6 缺陷①，2027-01-02）；
- 列表接口遇到无法解析的存档只跳过 + 记 warning，不能静默吞掉（B-4）；
- 索引缓存 C-3 / C-5 以"文件本身是否变化"为唯一失效条件，故 save_* 里不需要
  手工清缓存；也正因如此，缓存的键必须带 mtime 与 size，否则同秒覆盖会读到旧数据。
"""
import json
import logging
from collections import OrderedDict
from pathlib import Path
from datetime import datetime

import config as _config

logger = logging.getLogger(__name__)

PRODUCTS_DIR = Path("./output/products")
LISTINGS_DIR = Path("./output/listings")
# import 期即建目录（幂等）：save_* 只负责写文件，不必每次判断目录是否存在
PRODUCTS_DIR.mkdir(parents=True, exist_ok=True)
LISTINGS_DIR.mkdir(parents=True, exist_ok=True)

# ── 存档目录索引缓存（C-3 / T3-4，2027-01-02；C-5 加上限，2027-01-02）────────
# `list_products` / `list_listings` 在 Streamlit 每次 rerun 都会执行一遍，
# 旧实现每次都把目录下所有存档 JSON 全量 `json.loads` 一遍；存档一多，这一步
# 就成了每次交互的固定开销（M-11 记录在案）。
# 这里按「文件路径 → (mtime_ns, size) → 解析结果」做记忆化：文件没变就直接复用。
# 之所以用 mtime_ns 而不是秒级 mtime：同秒覆盖保存（A-5 采纳的行为）也必须被识别为变更。
#
# C-5：缓存不能再无限增长。每条缓存保存的是**整个解析后的 dict**，条目数等于被访问过的
# 存档数，所以内存随"存档数量 × 单个存档体积"一起涨。改为有上限的 LRU：
# 命中即提升为最近使用，超出 `INDEX_CACHE_MAX` 时淘汰最久未使用的条目。
# 换出只是丢掉副本，下次访问会重新解析（结果不变，只是慢一次），因此不影响正确性。
_JSON_CACHE: OrderedDict[str, tuple[tuple[int, int], dict]] = OrderedDict()

# 容量上限：默认 512（足够覆盖常见存档规模），可用 INDEX_CACHE_MAX 覆盖。
# 作为模块级变量暴露是刻意的 —— 测试可 monkeypatch 成 2/3 来验证淘汰顺序，
# 因此所有读写都必须在**调用时**读它，不能固化进默认参数。
INDEX_CACHE_MAX = _config.INDEX_CACHE_MAX


def clear_index_cache() -> None:
    """清空存档索引缓存（测试用，或需要强制重读磁盘时调用）。

    Args:
        无。

    Returns:
        None。

    Raises:
        无。
    """
    _JSON_CACHE.clear()


def _remember(cache_key: str, fingerprint: tuple[int, int], data: dict) -> None:
    """写入缓存，并按 LRU 淘汰超出上限的最久未用条目。

    淘汰只丢副本、不丢正确性：被淘汰文件下次访问会重新解析并按当下的 mtime/size 建条目。
    """
    _JSON_CACHE[cache_key] = (fingerprint, data)
    _JSON_CACHE.move_to_end(cache_key)
    limit = max(1, INDEX_CACHE_MAX)          # 调用时读模块级变量，便于打桩
    while len(_JSON_CACHE) > limit:
        _JSON_CACHE.popitem(last=False)      # last=False：弹出最久未使用的一端


def _load_json_cached(path: Path) -> dict:
    """读取并解析存档 JSON；文件未变化时直接命中缓存，不再解析。

    缓存键包含 `st_mtime_ns` 与 `st_size`，因此任何写回（含同秒覆盖）都会失效，
    不需要在 `save_*` 里手工清理缓存，也就不会出现"保存后列表还是旧数据"。
    """
    cache_key = str(path)
    stat = path.stat()
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    cached = _JSON_CACHE.get(cache_key)
    if cached is not None and cached[0] == fingerprint:
        _JSON_CACHE.move_to_end(cache_key)   # C-5：命中即刷新"最近使用"次序
        return cached[1]
    data = json.loads(path.read_text(encoding="utf-8"))
    _remember(cache_key, fingerprint, data)
    return data


def _prune_cache(directory: Path, seen: set[str]) -> None:
    """丢弃已不存在文件的缓存条目，避免缓存随"删档/改名"无限增长。

    C-5：归属判断改为 `Path(key).parent == directory` 精确比较，不再用字符串前缀。
    前缀比较会把互为前缀的目录混在一起（`output/products` 与 `output/products_bak`），
    导致清理 A 目录时误删 B 目录的条目 —— 表现为"另一个列表莫名重新解析"。
    """
    for key in [k for k in _JSON_CACHE if Path(k).parent == directory and k not in seen]:
        del _JSON_CACHE[key]



# ── 商品存档 ──────────────────────────────────────────────────

def save_product(product: dict) -> str:
    """保存 stage1+stage2 为商品存档，返回文件路径。

    Args:
        product: 内存态 product；只取 `stage1` / `stage2`，图片 bytes 不在存档范围内。

    Returns:
        str: 落盘文件的绝对/相对路径字符串（由 PRODUCTS_DIR 拼接而来）。

    Raises:
        无显式抛出；product 缺 `stage1` 或 `sku_rows` 时由 KeyError 上抛（调用方保证 schema）。
    """
    from ziduan import export_sku_rows, safe_filename_segment
    # 商品名是用户输入，必须中性化后再拼文件名（P7：未中性化可写穿 PRODUCTS_DIR）
    name = safe_filename_segment(product["stage1"].get("name_zh"), "未命名", 80)
    # 秒级时间戳：同秒内重复保存会命中同一文件名并覆盖（A-5 采纳的行为，不做内容指纹去重）
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = PRODUCTS_DIR / f"product_{name}_{ts}.json"
    data = {
        "saved_at": str(datetime.now()),
        "stage1":   {**product["stage1"],
                     "sku_rows": export_sku_rows(product["stage1"]["sku_rows"])},
        "stage2":   {k: v for k, v in product["stage2"].items()
                     if k != "image_impression"},
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def list_products() -> list[dict]:
    """列出所有商品存档，返回 [{name, path, saved_at}]。

    C-3：解析走 `_load_json_cached`，同一份未变更的存档在多次 rerun 之间只解析一次。

    Args:
        无。

    Returns:
        list[dict]: 每项含 name（取 `stage1.name_zh`，缺失回落文件名 stem）、
            path、saved_at；按文件名倒序，即最新存档在前。

    Raises:
        无。单份存档解析失败只记 warning 并跳过，不影响其余存档列出。
    """
    result = []
    seen: set[str] = set()
    # 文件名带秒级时间戳，"倒序"等价于"新存档排前面"（UI 直接按此顺序展示）
    for f in sorted(PRODUCTS_DIR.glob("product_*.json"), reverse=True):
        seen.add(str(f))
        try:
            d = _load_json_cached(f)
            result.append({
                "name":     d.get("stage1", {}).get("name_zh", f.stem),
                "path":     str(f),
                "saved_at": d.get("saved_at", ""),
            })
        except Exception as e:
            # B-4（2027-01-02）：原本是纯 pass，损坏/半截存档会被静默跳过，
            # 用户只会看到"存档少了一个"却无从排查。改为告警并保留原有"跳过"语义。
            logger.warning(f"跳过无法解析的商品存档 {f.name}: {e}")
    _prune_cache(PRODUCTS_DIR, seen)
    return result


def load_product_base(path: str) -> dict:
    """加载商品存档，返回含 stage1+stage2 的 dict。

    容错约定（P6 缺陷①，2027-01-02 修复）：存档可能被手工编辑、旧版本写入或写入中断，
    因此 `stage1`/`stage2` 缺失或为 `null`、`sku_rows` 不是列表时一律回落默认结构，
    绝不对 None 做下标/迭代；同时用 `EMPTY_PRODUCT` 补齐缺失键 —— app.py 是按
    `s1["category"]` 这类下标取值的，存档少一个键就会把整页打成 KeyError（点一下就用不了）。

    Args:
        path: 商品存档文件路径（通常来自 `list_products` 返回的 path）。

    Returns:
        dict: 含完整 schema 的 `stage1` / `stage2`（以 EMPTY_PRODUCT 补键，
            价格与库存已还原为内存态字符串，图片 bytes 字段为空待重传）。

    Raises:
        FileNotFoundError: 路径不存在。
        ValueError: 存档顶层不是 JSON 对象。
        json.JSONDecodeError: 文件内容不是合法 JSON（损坏 / 半截写入）。
    """
    from ziduan import empty_product, _normalize_price_str, _normalize_stock_str

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("存档格式错误：顶层必须是 JSON 对象")

    # 用 EMPTY_PRODUCT 的深拷贝打底，保证加载结果始终是"完整 schema"
    defaults = empty_product()
    raw_s1 = data.get("stage1")
    stage1 = {**defaults["stage1"], **(raw_s1 if isinstance(raw_s1, dict) else {})}
    rows = stage1.get("sku_rows")
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    for row in rows:
        # 补齐 images/composite 字段（导出时丢失，重置为空）
        row["images"]    = []
        row["sku_image"] = None
        row.pop("_image_count", None)       # 记录字段不渗进内存态（与 ziduan.load_product 对称）
        row.pop("_sku_image_count", None)
        # A-1（2027-01-02）：这里也是"入内存"的归一化边界。旧存档（A-1 修复前落盘）
        # 的价格可能是数字，必须在读入时收敛为字符串，否则 int 会继续流向矩阵与平台表单。
        row["price"] = _normalize_price_str(row.get("price"))
        # A-2（2027-01-02）：存档里的库存是整数（契约允许），内存态必须是字符串，
        # 否则整数会一路漂移到 SKU 矩阵、平台表单与上架存档（违反 LISTING_SCHEMA）。
        row["stock"] = _normalize_stock_str(row.get("stock"))
    stage1["sku_rows"] = rows

    raw_s2 = data.get("stage2")
    stage2 = {**defaults["stage2"], **(raw_s2 if isinstance(raw_s2, dict) else {})}
    stage2["image_impression"] = {}

    data["stage1"] = stage1
    data["stage2"] = stage2
    return data


# ── 平台上架存档 ──────────────────────────────────────────────

def save_listing(product: dict, s3: dict) -> str:
    """保存平台上架数据，返回文件路径。

    Args:
        product: 内存态 product，仅用于取商品名写进存档摘要。
        s3: stage3 字典，读取 `platform` / `pdd_category` / `pdd.filled_form`
            （含 `sku_matrix`）。

    Returns:
        str: 落盘文件路径字符串，文件名形如 `{platform}_{category}_{ts}.json`。

    Raises:
        无显式抛出；product 缺 `stage1` 时由 KeyError 上抛（调用方保证 schema）。
    """
    from ziduan import export_sku_rows, build_sku_matrix, safe_filename_segment
    platform_raw = s3.get("platform", "unknown")
    # 平台 key 与类目全名都会拼进文件名：中性化后再用，落盘内容仍保留原值（P7 路径穿越）
    platform = safe_filename_segment(platform_raw, "unknown", 40)
    # 替换链先跑一遍再交给 safe_filename_segment：保持与历史文件名一致的形态，
    # 否则同一条上架记录会因文件名变化而无法与旧存档对上
    category = safe_filename_segment(
        s3.get("pdd_category", "未知类目").replace("/", "_").replace(" > ", "_").replace(" ", ""),
        "未知类目",
    )
    # 秒级时间戳：同秒重复保存会覆盖同名文件（与 save_product 同一口径，A-5）
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = LISTINGS_DIR / f"{platform}_{category}_{ts}.json"
    data = {
        "saved_at":    str(datetime.now()),
        "product_name": product["stage1"].get("name_zh", ""),
        "platform":    platform_raw,
        "category":    s3.get("pdd_category", ""),
        "filled_form": s3.get("pdd", {}).get("filled_form", {}),
        "sku_matrix":  s3.get("pdd", {}).get("filled_form", {}).get("sku_matrix", []),
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def list_listings(platform: str = "") -> list[dict]:
    """列出上架存档，可按平台筛选。

    C-3：与 `list_products` 共用同一份索引缓存（缓存键含文件路径，互不干扰）。

    Args:
        platform: 平台 key 前缀筛选，如 "pdd"；空串表示不筛选、列出全部。

    Returns:
        list[dict]: 每项含 name（`product_name`）、platform、category、path、saved_at，
            按文件名倒序（最新在前）；缺失字段回落空串，不返回 None。

    Raises:
        无。单份存档解析失败只记 warning 并跳过。
    """
    result = []
    seen: set[str] = set()
    # 文件名以平台 key 开头，故前缀匹配即可完成筛选，无需读文件再判断
    pattern = f"{platform}_*.json" if platform else "*.json"
    for f in sorted(LISTINGS_DIR.glob(pattern), reverse=True):
        seen.add(str(f))
        try:
            d = _load_json_cached(f)
            result.append({
                "name":     d.get("product_name", ""),
                "platform": d.get("platform", ""),
                "category": d.get("category", ""),
                "path":     str(f),
                "saved_at": d.get("saved_at", ""),
            })
        except Exception as e:
            # B-4（2027-01-02）：同上，上架存档解析失败必须留痕，不许静默吞掉。
            logger.warning(f"跳过无法解析的上架存档 {f.name}: {e}")
    _prune_cache(LISTINGS_DIR, seen)
    return result


def load_listing(path: str) -> dict:
    """加载上架存档。

    Args:
        path: 上架存档文件路径（通常来自 `list_listings` 返回的 path）。

    Returns:
        dict: 存档原始内容，键为 saved_at / product_name / platform / category /
            filled_form / sku_matrix。

    Raises:
        FileNotFoundError: 路径不存在。
        json.JSONDecodeError: 文件内容不是合法 JSON。
    """
    # 与 load_product_base 的分工差异：上架存档只被读取展示，不做 schema 补全与类型还原
    return json.loads(Path(path).read_text(encoding="utf-8"))