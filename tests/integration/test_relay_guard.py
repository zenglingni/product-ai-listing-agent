"""中转上传的缺失配置保护测试（T0-4）。

目标：未配置中转地址时，错误信息必须可读（指出缺失键与修复方式），
而不是 requests 抛出的 MissingSchema。
"""
import pytest
import requests

import cozedaihuo
import llm


def test_llm_未配置中转地址时报可读错误(monkeypatch):
    monkeypatch.setattr(llm, "IMAGE_RELAY_URL", "")
    with pytest.raises(RuntimeError) as exc:
        llm._upload_to_relay(b"\x89PNG\r\n", "a.png")
    msg = str(exc.value)
    assert "PT_IMAGE_RELAY_URL" in msg
    assert ".env" in msg
    assert not isinstance(exc.value, requests.exceptions.MissingSchema)


def test_cozedaihuo_未配置中转地址时报可读错误(monkeypatch):
    monkeypatch.setattr(cozedaihuo, "IMAGE_RELAY_URL", "")
    with pytest.raises(RuntimeError) as exc:
        cozedaihuo._upload_image(b"\x89PNG\r\n", "a.png")
    assert "PT_IMAGE_RELAY_URL" in str(exc.value)


def test_旧行为对照_空地址直接请求会抛MissingSchema():
    """锁定缺陷成因：不加保护时 requests 对空 URL 抛 MissingSchema。"""
    with pytest.raises(requests.exceptions.MissingSchema):
        requests.post("", data={}, timeout=1)
