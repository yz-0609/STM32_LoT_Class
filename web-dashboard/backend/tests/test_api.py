"""模拟模式 API 回归测试。

覆盖：健康检查、最新属性、历史分页、三路 LED、蜂鸣器、阈值批量下发、
非法输入拦截、鉴权缺失、失败回执与陈旧数据判断。
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.fields import parse_bool, parse_enum, parse_number, parse_time_ms
from app.main import build_overview, create_app
from app.onenet import OneNetError


def mock_settings() -> Settings:
    return Settings(
        mock_mode=True,
        product_id="86XzdyZ2xJ",
        device_name="stm32f407_01",
        stale_seconds=30.0,
        control_timeout=10.0,
        history_max_points=1200,
    )


@pytest.fixture()
def client():
    with TestClient(create_app(mock_settings())) as test_client:
        yield test_client


def overview(client: TestClient) -> dict:
    response = client.get("/api/overview")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    return body


def wait_until(predicate, timeout: float = 4.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.1)
    assert last, f"等待条件超时（{timeout}s）"


def test_health_and_overview_shape(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["mock"] is True
    assert health.json()["device_name"] == "stm32f407_01"

    body = overview(client)
    assert body["mock"] is True
    assert body["source_label"] == "模拟数据"
    assert body["device"]["status"] == "live"
    assert body["device"]["last_report_time"]
    assert body["device"]["online_known"] is False
    assert set(body["sensors"]) == {"CurrentTemperature", "CurrentHumidity"}
    assert isinstance(body["sensors"]["CurrentTemperature"]["value"], float)
    assert isinstance(body["sensors"]["CurrentHumidity"]["value"], float)
    assert set(body["controls"]["leds"]) == {"led_1", "led_2", "led_3"}
    assert all(isinstance(value, bool) for value in body["controls"]["leds"].values())
    assert body["controls"]["buzzer_mode"] == 2
    assert isinstance(body["controls"]["buzzer_active"], bool)
    assert body["controls"]["thresholds"] == {
        "temp_min": 0.0,
        "temp_threshold": 30.0,
        "humidity_min": 0.0,
        "humidity_max": 100.0,
    }


def test_history_is_sorted_and_bounded(client):
    response = client.get("/api/history", params={"minutes": 30})
    assert response.status_code == 200
    body = response.json()
    assert body["page_limit"] == 100
    assert body["minutes"] == 30
    for identifier in ("CurrentTemperature", "CurrentHumidity"):
        points = body["series"][identifier]
        assert len(points) > 100
        assert len(points) <= 1200
        times = [point["time"] for point in points]
        assert times == sorted(times)
        assert all(isinstance(point["value"], (int, float)) for point in points)

    assert client.get("/api/history", params={"minutes": 4}).status_code == 422
    assert client.get("/api/history", params={"minutes": 121}).status_code == 422


def test_led_command_waits_for_property_report(client):
    before = overview(client)["controls"]["leds"]["led_1"]
    target = not before
    response = client.post("/api/control/led/led_1", json={"value": target})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["stage"] in {"awaiting_report", "confirmed"}
    assert body["request"]["ok"] is True
    assert body["receipt"]["code"] == 200
    assert body["receipt"]["received"] is True
    assert body["receipt"]["msg"] == "success"

    wait_until(lambda: overview(client)["controls"]["leds"]["led_1"] is target)

    # 恢复初始状态，模拟用例之间互不影响
    restored = client.post("/api/control/led/led_1", json={"value": before})
    assert restored.status_code == 200
    wait_until(lambda: overview(client)["controls"]["leds"]["led_1"] is before)


def test_buzzer_modes_and_actual_state(client):
    response = client.post("/api/control/buzzer", json={"mode": 1})
    assert response.status_code == 200
    assert response.json()["receipt"]["code"] == 200
    wait_until(lambda: overview(client)["controls"]["buzzer_mode"] == 1)
    assert overview(client)["controls"]["buzzer_active"] is True

    response = client.post("/api/control/buzzer", json={"mode": 0})
    assert response.status_code == 200
    wait_until(lambda: overview(client)["controls"]["buzzer_mode"] == 0)
    assert overview(client)["controls"]["buzzer_active"] is False

    response = client.post("/api/control/buzzer", json={"mode": 2})
    assert response.status_code == 200
    wait_until(lambda: overview(client)["controls"]["buzzer_mode"] == 2)


def test_thresholds_batch_and_validation(client):
    payload = {
        "temp_min": 10.0,
        "temp_threshold": 32.5,
        "humidity_min": 20.0,
        "humidity_max": 88.8,
    }
    response = client.post("/api/control/thresholds", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["receipt"]["code"] == 200
    wait_until(
        lambda: overview(client)["controls"]["thresholds"]
        == {
            "temp_min": 10.0,
            "temp_threshold": 32.5,
            "humidity_min": 20.0,
            "humidity_max": 88.8,
        }
    )

    cases = [
        {**payload, "temp_min": 40, "temp_threshold": 30},  # 下限 > 上限
        {**payload, "humidity_min": 99, "humidity_max": 50},  # 湿度下限 > 上限
        {**payload, "temp_threshold": 30.05},  # 超过 1 位小数
        {**payload, "temp_threshold": 50.1},  # 越界
        {**payload, "humidity_max": -0.1},  # 越界
        {**payload, "temp_min": True},  # 布尔值不是数字
    ]
    for invalid in cases:
        response = client.post("/api/control/thresholds", json=invalid)
        assert response.status_code == 422, (invalid, response.text)
        assert response.json()["ok"] is False
        assert "fields" in response.json()["error"]

    missing = dict(payload)
    missing.pop("humidity_max")
    assert client.post("/api/control/thresholds", json=missing).status_code == 422


def test_control_input_validation(client):
    assert client.post("/api/control/led/led_1", json={"value": "true"}).status_code == 422
    assert client.post("/api/control/led/led_1", json={"value": 1}).status_code == 422
    assert client.post("/api/control/led/led_4", json={"value": True}).status_code == 422
    assert client.post("/api/control/led/led_1", json={"value": True, "extra": 1}).status_code == 422
    assert client.post("/api/control/buzzer", json={"mode": 3}).status_code == 422
    assert client.post("/api/control/buzzer", json={"mode": True}).status_code == 422
    assert client.post("/api/control/buzzer", json={"mode": "1"}).status_code == 422


def test_control_failure_keeps_http_200_for_frontend(client, monkeypatch):
    async def fail(_params):
        raise OneNetError("模拟上游失败", code=500, status=502)

    monkeypatch.setattr(client.app.state.engine, "set_properties", fail)
    response = client.post("/api/control/led/led_2", json={"value": True})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["stage"] == "api_failed"
    assert "模拟上游失败" in body["message"]


def test_real_mode_without_auth_is_rejected():
    settings = Settings(mock_mode=False, access_key="", auth_resource="")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["auth_configured"] is False
        for path in ("/api/overview", "/api/history"):
            response = client.get(path)
            assert response.status_code == 503, path
            assert response.json()["ok"] is False
        response = client.post("/api/control/led/led_1", json={"value": True})
        assert response.status_code == 503
        assert "鉴权" in response.json()["error"]["message"]


def test_stale_and_typed_parsing():
    now = int(time.time() * 1000)
    old = now - 120_000
    props = {
        "CurrentTemperature": {"value": 25.5, "time": old},
        "CurrentHumidity": {"value": "60.0", "time": old},
        "led_1": {"value": "false", "time": old},
        "buzzer_mode": {"value": "2", "time": old},
    }
    result = build_overview(props, mock_settings(), "mock")
    assert result["device"]["status"] == "stale"
    assert result["sensors"]["CurrentHumidity"]["value"] == 60.0

    assert parse_bool("false") is False
    assert parse_bool("true") is True
    assert parse_bool("2") is None
    assert parse_number(" 12.5 ") == 12.5
    assert parse_number(True) is None
    assert parse_enum("2") == 2
    assert parse_enum("2.5") is None
    assert parse_time_ms("1764590000000") == 1764590000000
    assert parse_time_ms("1764590000") == 1764590000000


@pytest.mark.parametrize("arrives", [True, False])
def test_led_ack_retries_reads_not_writes(client, monkeypatch, arrives):
    engine = client.app.state.engine
    writes = []
    reads = []

    async def send(params):
        writes.append(params)
        return {"code": 0, "receipt": {"received": True, "code": 200, "id": "26"}}

    async def read_back():
        reads.append(1)
        return {"led_1": {"value": arrives and len(reads) >= 2}}

    monkeypatch.setattr(engine, "set_properties", send)
    monkeypatch.setattr(engine, "get_properties", read_back)
    result = client.post("/api/control/led/led_1", json={"value": True}).json()
    assert writes == [{"led_1": True}]
    assert result["report"]["confirmed"] is arrives
    assert len(reads) == (2 if arrives else 4)
    assert result["stage"] == ("confirmed" if arrives else "awaiting_report")
