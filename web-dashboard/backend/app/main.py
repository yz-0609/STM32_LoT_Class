"""FastAPI 应用：为前端提供经过校验的 OneNET 数据与控制接口。"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT_DIR, Settings, get_settings
from .fields import (
    FIELD_SPECS,
    LED_IDENTIFIERS,
    THRESHOLD_IDENTIFIERS,
    number_matches,
    typed_value,
)
from .mock import MockEngine
from .onenet import OneNetClient, OneNetConfigError, OneNetError
from .schemas import BuzzerCommand, LedCommand, ThresholdCommand

logger = logging.getLogger("env_dashboard")
DIST_DIR = ROOT_DIR / "frontend" / "dist"
APP_VERSION = "1.0.0"

LedIdentifier = Literal["led_1", "led_2", "led_3"]
LED_LABELS = {"led_1": "红灯", "led_2": "绿灯", "led_3": "蓝灯"}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso_utc(timestamp_ms: int | None) -> str | None:
    if timestamp_ms is None:
        return None
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).isoformat()


def _value_of(props: dict[str, dict[str, Any]], identifier: str) -> Any:
    raw = (props.get(identifier) or {}).get("value")
    if identifier not in FIELD_SPECS:
        return raw
    return typed_value(identifier, raw)


def _time_of(props: dict[str, dict[str, Any]], identifier: str) -> int | None:
    return (props.get(identifier) or {}).get("time")


def build_overview(
    props: dict[str, dict[str, Any]], settings: Settings, engine_kind: str
) -> dict[str, Any]:
    now = _now_ms()
    times = [item["time"] for item in props.values() if item.get("time")]
    last_report = max(times) if times else None
    age_seconds = round(max(0.0, (now - last_report) / 1000), 1) if last_report else None
    if last_report is None:
        status = "no_data"
    elif age_seconds is not None and age_seconds > settings.stale_seconds:
        status = "stale"
    else:
        status = "live"

    sensors = {}
    for identifier in ("CurrentTemperature", "CurrentHumidity"):
        raw = _value_of(props, identifier)
        sensors[identifier] = {
            "value": raw,
            "time": _time_of(props, identifier),
            "iso": _iso_utc(_time_of(props, identifier)),
            "available": raw is not None,
            "label": FIELD_SPECS[identifier].label,
            "unit": FIELD_SPECS[identifier].unit,
        }

    leds = {identifier: _value_of(props, identifier) for identifier in LED_IDENTIFIERS}
    thresholds = {
        identifier: _value_of(props, identifier)
        for identifier in THRESHOLD_IDENTIFIERS
    }
    control_times = [
        _time_of(props, identifier)
        for identifier in (*LED_IDENTIFIERS, "buzzer_mode", *THRESHOLD_IDENTIFIERS)
        if _time_of(props, identifier)
    ]
    control_time = max(control_times) if control_times else None

    missing = [
        identifier
        for identifier in FIELD_SPECS
        if _value_of(props, identifier) is None
    ]
    return {
        "ok": True,
        "mode": engine_kind,
        "mock": engine_kind == "mock",
        "source_label": "模拟数据" if engine_kind == "mock" else "OneNET 物模型",
        "server_time": now,
        "server_time_iso": _iso_utc(now),
        "product_id": settings.product_id,
        "device_name": settings.device_name,
        "device": {
            "status": status,
            "online_known": False,
            "last_report_time": last_report,
            "last_report_iso": _iso_utc(last_report),
            "age_seconds": age_seconds,
            "stale_after_seconds": settings.stale_seconds,
        },
        "sensors": sensors,
        "controls": {
            "leds": leds,
            "buzzer_mode": _value_of(props, "buzzer_mode"),
            "buzzer_active": _value_of(props, "buzzer_active"),
            "thresholds": thresholds,
            "reported_at": control_time,
        },
        "warnings": (
            [f"设备尚未回报以下字段：{', '.join(missing)}"] if missing and props else []
        ),
        "auth_configured": settings.auth_configured,
    }


def _control_actual(
    props: dict[str, dict[str, Any]], expected: dict[str, Any]
) -> tuple[bool, dict[str, Any]]:
    actual: dict[str, Any] = {}
    matched = True
    for identifier, expected_value in expected.items():
        value = _value_of(props, identifier)
        actual[identifier] = value
        if isinstance(expected_value, bool):
            if value is not expected_value:
                matched = False
        elif isinstance(expected_value, int):
            if value is None or isinstance(value, bool) or int(value) != expected_value:
                matched = False
        else:
            if not number_matches(float(expected_value), value):
                matched = False
    return matched, actual


async def _run_control(
    engine: Any,
    settings: Settings,
    *,
    params: dict[str, Any],
    expected: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    if not settings.mock_mode and not settings.auth_configured:
        raise HTTPException(
            status_code=503,
            detail=(
                "未配置 OneNET 应用鉴权。请在 .env 中填写 ONENET_ACCESS_KEY，"
                "或开启 MOCK_MODE=true 使用模拟数据。"
            ),
        )

    try:
        result = await engine.set_properties(params)
    except OneNetConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OneNetError as exc:
        logger.warning("OneNET set failed: code=%s status=%s %s", exc.code, exc.status, exc)
        return {
            "ok": False,
            "stage": "api_failed",
            "label": label,
            "request": {
                "ok": False,
                "code": exc.code,
                "msg": exc.message,
                "request_id": None,
            },
            "receipt": None,
            "report": None,
            "expected": expected,
            "message": f"OneNET 接口请求失败：{exc.message}",
            "timeout_seconds": settings.control_timeout,
        }

    request_info = {
        "ok": True,
        "code": result.get("code"),
        "msg": result.get("msg"),
        "request_id": result.get("request_id"),
    }
    receipt = result.get("receipt")
    if not receipt or not receipt.get("received"):
        return {
            "ok": False,
            "stage": "receipt_missing",
            "label": label,
            "request": request_info,
            "receipt": receipt,
            "report": None,
            "expected": expected,
            "message": "OneNET 已受理请求，但未收到设备执行回执，设备可能离线。",
            "timeout_seconds": settings.control_timeout,
        }
    if receipt.get("code") != 200:
        return {
            "ok": False,
            "stage": "receipt_failed",
            "label": label,
            "request": request_info,
            "receipt": receipt,
            "report": None,
            "expected": expected,
            "message": (
                f"设备拒绝执行：{receipt.get('msg') or '未知原因'}"
                f"（回执 code {receipt.get('code')}）"
            ),
            "timeout_seconds": settings.control_timeout,
        }

    report: dict[str, Any] = {
        "confirmed": False,
        "values": None,
        "checked_at": _now_ms(),
        "timeout_seconds": settings.control_timeout,
        "error": None,
    }
    # A successful set_reply often precedes the property update. Retry reads
    # only: replaying a write could override a later command from another client.
    is_led = len(expected) == 1 and next(iter(expected)) in LED_IDENTIFIERS
    delays = (0.0, 0.45, 0.85, 1.2) if is_led else (0.0,)
    started = time.monotonic()
    confirmed = False
    deadline = started + 3.5
    report["attempts"] = 0
    for attempt, delay in enumerate(delays, 1):
        if delay:
            await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if is_led and remaining <= 0:
            break
        report["attempts"] = attempt
        try:
            props = await asyncio.wait_for(engine.get_properties(), remaining if is_led else None)
            confirmed, actual = _control_actual(props, expected)
            report.update(confirmed=confirmed, values=actual, error=None)
        except asyncio.TimeoutError:
            report["error"] = "属性查询超时"
            break
        except OneNetError as exc:
            report["error"] = exc.message
            break
        finally:
            report["checked_at"] = _now_ms()
        if confirmed:
            break
    if is_led:
        report["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        if not confirmed:
            logger.warning(
                "LED pending after device ACK: id=%s expected=%s observed=%s reads=%s elapsed_ms=%s",
                receipt.get("id"), expected, report["values"], report["attempts"], report["elapsed_ms"],
            )

    return {
        "ok": True,
        "stage": "confirmed" if confirmed else "awaiting_report",
        "label": label,
        "request": request_info,
        "receipt": receipt,
        "report": report,
        "expected": expected,
        "message": (
            "下发成功，设备状态回报已确认。"
            if confirmed
            else "设备已回执成功，正在等待设备属性回报。"
        ),
        "timeout_seconds": settings.control_timeout,
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine: Any = MockEngine(settings) if settings.mock_mode else OneNetClient(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info(
            "环境监控后端启动：mode=%s product=%s device=%s auth=%s",
            settings.source,
            settings.product_id,
            settings.device_name,
            settings.auth_configured,
        )
        try:
            yield
        finally:
            await engine.close()

    app = FastAPI(
        title="云岚环境监控中枢 API",
        version=APP_VERSION,
        description="STM32F407 / OneNET 物模型温湿度监控与设备控制",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.engine = engine

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        fields: dict[str, str] = {}
        for error in exc.errors():
            location = [str(part) for part in error.get("loc", []) if part != "body"]
            message = error.get("msg", "输入不合法").replace("Value error, ", "")
            fields[".".join(location) or "body"] = message
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "error": {
                    "message": "请求参数不合法，请检查输入。",
                    "fields": fields,
                },
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        detail = exc.detail
        message = detail if isinstance(detail, str) else str(detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "ok": False,
                "error": {"message": message, "status": exc.status_code},
            },
            headers=exc.headers,
        )

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "env-dashboard",
            "version": APP_VERSION,
            "mode": settings.source,
            "mock": settings.mock_mode,
            "product_id": settings.product_id,
            "device_name": settings.device_name,
            "auth_configured": settings.auth_configured,
            "server_time": _now_ms(),
            "stale_after_seconds": settings.stale_seconds,
            "control_timeout_seconds": settings.control_timeout,
        }

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        if not settings.mock_mode and not settings.auth_configured:
            raise HTTPException(
                status_code=503,
                detail=(
                    "未配置 OneNET 应用鉴权。请在 web-dashboard/.env 中填写 "
                    "ONENET_ACCESS_KEY，或设置 MOCK_MODE=true 体验模拟数据。"
                ),
            )
        try:
            props = await engine.get_properties()
        except OneNetConfigError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except OneNetError as exc:
            logger.warning("OneNET overview failed: %s", exc)
            raise HTTPException(
                status_code=502, detail=f"读取 OneNET 设备属性失败：{exc.message}"
            ) from exc
        except Exception as exc:  # pragma: no cover - 防御性兜底
            logger.exception("overview failed")
            raise HTTPException(status_code=502, detail="读取设备属性时发生内部错误。") from exc
        return build_overview(props, settings, settings.source)

    @app.get("/api/history")
    async def history(
        minutes: int = Query(default=30, ge=5, le=120, description="最近 N 分钟")
    ) -> dict[str, Any]:
        if not settings.mock_mode and not settings.auth_configured:
            raise HTTPException(
                status_code=503,
                detail=(
                    "未配置 OneNET 应用鉴权。请在 .env 中填写 ONENET_ACCESS_KEY，"
                    "或设置 MOCK_MODE=true。"
                ),
            )
        end = _now_ms()
        start = end - minutes * 60 * 1000
        try:
            temperature, humidity = await asyncio.gather(
                engine.get_history(
                    "CurrentTemperature", start, end, settings.history_max_points
                ),
                engine.get_history(
                    "CurrentHumidity", start, end, settings.history_max_points
                ),
            )
        except OneNetConfigError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except OneNetError as exc:
            logger.warning("OneNET history failed: %s", exc)
            raise HTTPException(
                status_code=502, detail=f"读取 OneNET 历史数据失败：{exc.message}"
            ) from exc
        return {
            "ok": True,
            "mode": settings.source,
            "mock": settings.mock_mode,
            "minutes": minutes,
            "start_time": start,
            "end_time": end,
            "page_limit": 100,
            "max_points": settings.history_max_points,
            "series": {
                "CurrentTemperature": temperature,
                "CurrentHumidity": humidity,
            },
        }

    @app.post("/api/control/led/{identifier}")
    async def control_led(identifier: LedIdentifier, command: LedCommand):
        return await _run_control(
            engine,
            settings,
            params={identifier: command.value},
            expected={identifier: command.value},
            label=LED_LABELS[identifier],
        )

    @app.post("/api/control/buzzer")
    async def control_buzzer(command: BuzzerCommand):
        return await _run_control(
            engine,
            settings,
            params={"buzzer_mode": command.mode},
            expected={"buzzer_mode": command.mode},
            label="蜂鸣器",
        )

    @app.post("/api/control/thresholds")
    async def control_thresholds(command: ThresholdCommand):
        values = {
            "temp_min": command.temp_min,
            "temp_threshold": command.temp_threshold,
            "humidity_min": command.humidity_min,
            "humidity_max": command.humidity_max,
        }
        return await _run_control(
            engine,
            settings,
            params=dict(values),
            expected=dict(values),
            label="报警阈值",
        )

    if DIST_DIR.joinpath("index.html").exists():

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(DIST_DIR / "index.html")

        app.mount("/", StaticFiles(directory=DIST_DIR, html=True), name="frontend")
    else:

        @app.get("/", include_in_schema=False)
        async def missing_frontend() -> JSONResponse:
            return JSONResponse(
                status_code=200,
                content={
                    "ok": False,
                    "message": "前端尚未构建。请在 web-dashboard/frontend 执行 npm install && npm run build。",
                },
            )

    return app


app = create_app()
