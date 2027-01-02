"""app.py 主页面级回归测试：主页面需要在各种已存档数据下可正常渲染。

用 streamlit.testing.v1.AppTest 真实执行 app.py 脚本，捕获未处理异常。
"""
import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parents[2] / "src" / "app.py"  # tests/component/ → 上两级是仓库根，再下到 src/

LISTING_SAMPLE = {
    "saved_at": "2027-01-01 23:35:42.123456",
    "product_name": "女士手提包",
    "platform": "pdd",
    "category": "箱包皮具/女包/男包 > 女包 > 手提包",
    "filled_form": {},
    "sku_matrix": [],
}


def _run_app() -> AppTest:
    """用 AppTest.from_file("src/app.py") 真实跑一遍主页面（不预置 session_state），返回可供断言的实例。"""
    return AppTest.from_file(str(APP_PATH), default_timeout=120).run()


def test_无任何存档时主页面可渲染():
    """测试场景：仓库内无任何上架存档 → 验证点：主页面走空态分支 → 预期结果：无未捕获 exception。"""
    at = _run_app()
    assert not at.exception, at.exception[0].message


def test_存在上架存档时主页面不崩溃(tmp_path, monkeypatch):
    """回归 BUG-1：list_listings 返回键为 name，主页面曾按 product_name 读取而 KeyError。"""
    import listing

    listings_dir = tmp_path / "listings"
    listings_dir.mkdir()
    (listings_dir / "pdd_test_20270101.json").write_text(
        json.dumps(LISTING_SAMPLE, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(listing, "LISTINGS_DIR", listings_dir)

    at = _run_app()
    assert not at.exception, at.exception[0].message


def _png_bytes() -> bytes:
    """生成一张真实可解码的小 PNG，供 st.image 使用。"""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (139, 69, 19)).save(buf, "PNG")
    return buf.getvalue()


def _stage5_product() -> dict:
    """构造一个已填到阶段五的 product（参考图用 bytes，不依赖真实文件）。"""
    from ziduan import empty_product

    png = _png_bytes()
    product = empty_product()
    product["stage1"].update({
        "name_zh": "女士手提包", "category": "女包", "ship_from": "广东省广州市",
    })
    product["stage1"]["sku_rows"] = [{
        "color": "棕色", "sku_image": None, "images": [png],
        "composite": "", "sku_code": "BAG-BR", "price": "129.00", "stock": "200",
    }]
    product["stage2"]["selling_points"] = ["头层牛皮", "大容量", "通勤百搭"]
    product["stage5"]["script1"] = "视频1脚本"
    product["stage5"]["script2"] = "视频2脚本"
    product["stage5"]["selected_images"] = [
        {"color": "棕色", "label": "棕色 参考图1", "img_idx": 0, "bytes": png},
    ]
    return product


def test_阶段五智谱成功状态也会下载并写拼接清单(tmp_path, monkeypatch):
    """回归 BUG-2 / BUG-3：

    - BUG-2：智谱返回 task_status=SUCCESS 时，阶段五必须真的下载视频，而不是直接标记完成；
    - BUG-3：ffmpeg concat 清单每个 file 行之间必须有换行，否则 ffmpeg 必然报错。
    """
    import video_gen

    monkeypatch.setattr(video_gen, "POLL_INTERVAL", 0)
    monkeypatch.setattr(video_gen, "SAVE_DIR", str(tmp_path))
    monkeypatch.setattr(video_gen, "create_video",
                        lambda prompt, image_bytes, filename="x.png": f"task-{prompt}")
    monkeypatch.setattr(video_gen, "query_task",
                        lambda tid: {"task_status": "SUCCESS",
                                     "video_result": [{"url": f"https://cdn.fake/{tid}.mp4"}]})

    def fake_download(url):
        """模拟 video_gen.download_video：不真的下网络视频，把假 mp4 字节落到 tmp_path 并返回本地路径。"""
        p = tmp_path / url.rsplit("/", 1)[-1]
        p.write_bytes(b"fake-mp4")
        return str(p)

    monkeypatch.setattr(video_gen, "download_video", fake_download)

    at = AppTest.from_file(str(APP_PATH), default_timeout=120)
    at.session_state["product"] = _stage5_product()
    at.session_state["stage"] = 5
    at.session_state["ai_generated"] = True
    at.run()
    assert not at.exception, at.exception[0].message

    btn = next(b for b in at.button if b.label == "🎬 生成两段视频")
    btn.click()
    at.run()
    assert not at.exception, at.exception[0].message

    s5 = at.session_state["product"]["stage5"]
    assert s5["video_status"] == "done"
    assert s5["path1"] and s5["path2"], "智谱 SUCCESS 必须触发下载"

    listfile = tmp_path / "concat_list.txt"
    assert listfile.exists(), "应当生成 ffmpeg concat 清单"
    lines = [ln for ln in listfile.read_text().splitlines() if ln.strip()]
    assert len(lines) == 2 and all(ln.startswith("file '") for ln in lines)
