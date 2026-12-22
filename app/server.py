"""Open Home Hub — Modular Whole-House Smart Home Console with Guided Setup & Interactive Demo."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import auth
import config_store
import demo_data
import midea_direct
import mihome_direct
from ble_models import infer_floor
from camera_stream import (
    _get_hik_creds,
    fetch_hik_snapshot,
    probe_camera_online,
    stop_all_streams,
    stop_stream,
    stream_hik_mjpeg,
    test_camera_connection,
)
from db import HomeDB
from ha_client import HAClient, SENSOR_FRESH_SECONDS
from network_monitor import (
    collect_network_status,
    detect_default_gateway,
    normalize_mac,
    test_router_connection,
)

TZ = ZoneInfo("Asia/Shanghai")
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = config_store.DATA_DIR
CONFIG_FILE = config_store.CONFIG_FILE
HA_CONFIG_DIR = Path(os.getenv("HA_CONFIG_DIR", str(BASE_DIR.parent / "ha-config")))

db = HomeDB(DATA_DIR / "home_history.db")


def _build_ha_client() -> HAClient:
    c = config_store.load_config()
    return HAClient(
        c.get("ha_url") or "http://127.0.0.1:8123",
        c.get("ha_token") or "",
        HA_CONFIG_DIR,
        exclude_keywords=c.get("exclude_keywords") or [],
    )


ha = _build_ha_client()
mihome = mihome_direct.MiHomeDirectClient(
    auth_loader=lambda: config_store.load_config().get("mihome_auth") or {},
    auth_saver=lambda a: config_store.update_config({"mihome_auth": a}),
    exclude_keywords=config_store.load_config().get("exclude_keywords") or [],
)
_pending_oauth_sessions: dict[str, dict[str, str]] = {}
latest_snapshot: dict[str, Any] = {}
collector_status: dict[str, Any] = {
    "last_sync": None,
    "last_error": None,
    "records_written_session": 0,
}
_heater_last_power: dict[str, bool] = {}
_heater_timer_next_retry: dict[str, float] = {}
_heater_turn_on_grace: dict[str, float] = {}
_switch_last_power: dict[str, bool] = {}
_switch_timer_next_retry: dict[str, float] = {}
_switch_turn_on_grace: dict[str, float] = {}


def _reload_ha_from_config() -> None:
    c = config_store.load_config()
    excl = [k.strip() for k in (c.get("exclude_keywords") or []) if str(k).strip()]
    ha.ha_url = (c.get("ha_url") or "http://127.0.0.1:8123").strip().rstrip("/")
    ha.token = (c.get("ha_token") or "").strip()
    ha.exclude_keywords = excl
    mihome.exclude_keywords = excl


def _has_mihome_backend() -> bool:
    return mihome.is_configured or ha.is_configured


def _serialize_heater_timer(timer: dict[str, Any] | None, now_ts: int | None = None) -> dict[str, Any] | None:
    if not timer:
        return None
    now = int(time.time()) if now_ts is None else int(now_ts)
    off_at_ts = int(timer["off_at_ts"])
    return {
        "active": True,
        "off_at_ts": off_at_ts,
        "off_at": datetime.fromtimestamp(off_at_ts, TZ).isoformat(timespec="seconds"),
        "remaining_sec": max(0, off_at_ts - now),
        "duration_minutes": int(timer["duration_minutes"]),
        "source": timer.get("source") or "manual",
        "retry_count": int(timer.get("retry_count") or 0),
        "last_error": timer.get("last_error"),
    }


def _reconcile_heater_timers(heaters: list[dict[str, Any]], now_ts: int | None = None) -> None:
    now = int(time.time()) if now_ts is None else int(now_ts)
    for h in heaters:
        did = h["device_id"]
        if not h.get("online"):
            continue
        is_on = bool(h.get("is_on"))
        was_on = _heater_last_power.get(did)
        if not is_on:
            if time.monotonic() < _heater_turn_on_grace.get(did, 0.0):
                continue
            db.clear_heater_timer(did)
            _heater_timer_next_retry.pop(did, None)
        else:
            _heater_turn_on_grace.pop(did, None)
            if was_on is False and db.get_heater_timer(did) is None:
                default_min = db.get_heater_default_off_minutes(did)
                if default_min > 0:
                    db.set_heater_timer(did, now + default_min * 60, default_min, source="auto_on")
                    _heater_timer_next_retry.pop(did, None)
        _heater_last_power[did] = is_on


def _attach_heater_timers(heaters: list[dict[str, Any]], now_ts: int | None = None) -> list[dict[str, Any]]:
    now = int(time.time()) if now_ts is None else int(now_ts)
    timers = db.get_all_heater_timers()
    out: list[dict[str, Any]] = []
    for h in heaters:
        did = h["device_id"]
        item = dict(h)
        item["auto_off"] = _serialize_heater_timer(timers.get(did), now)
        item["default_off_minutes"] = db.get_heater_default_off_minutes(did)
        out.append(item)
    return out


async def _turn_off_heater_device(h: dict[str, Any], source: str = "auto_off_timer") -> None:
    if h.get("direct_midea"):
        cfg = config_store.load_config()
        await midea_direct.control_direct_heater(cfg.get("midea_devices") or [], h["device_id"], "power", False)
        db.log_switch_event(f"midea.{h['device_id']}", h["display_name"], "off", source=source)
        return
    if h.get("power_entity"):
        await ha.call_service("switch", "turn_off", {"entity_id": h["power_entity"]})
        entity_id = h["power_entity"]
    else:
        await ha.call_service("climate", "set_hvac_mode", {"entity_id": h["climate_entity"], "hvac_mode": "off"})
        entity_id = h["climate_entity"]
    db.log_switch_event(entity_id, h["display_name"], "off", source=source)


async def check_due_heater_timers(now_ts: int | None = None) -> list[dict[str, Any]]:
    cfg = config_store.load_config()
    if not ha.is_configured and not cfg.get("midea_devices"):
        return []
    now = int(time.time()) if now_ts is None else int(now_ts)
    timers = db.get_all_heater_timers()
    due = [(did, t) for did, t in timers.items() if int(t["off_at_ts"]) <= now]
    if not due:
        return []
    if not latest_snapshot:
        try:
            await sync_once()
        except Exception as exc:
            for did, _ in due:
                db.record_heater_timer_error(did, f"同步设备状态失败: {exc}")
                _heater_timer_next_retry[did] = time.monotonic() + 30.0
            return []

    heaters_by_id = {h["device_id"]: h for h in (latest_snapshot or {}).get("heaters", [])}
    executed: list[dict[str, Any]] = []
    need_sync = False
    for did, _t in due:
        if time.monotonic() < _heater_timer_next_retry.get(did, 0.0):
            continue
        h = heaters_by_id.get(did)
        if not h:
            db.record_heater_timer_error(did, "未找到电暖器设备，稍后重试")
            _heater_timer_next_retry[did] = time.monotonic() + 30.0
            continue
        if not h.get("online"):
            db.record_heater_timer_error(did, "设备离线，上线后将继续尝试关闭")
            _heater_timer_next_retry[did] = time.monotonic() + 30.0
            continue
        if not h.get("is_on"):
            db.clear_heater_timer(did)
            _heater_timer_next_retry.pop(did, None)
            _heater_last_power[did] = False
            continue
        try:
            await _turn_off_heater_device(h, source="auto_off_timer")
            db.clear_heater_timer(did)
            _heater_timer_next_retry.pop(did, None)
            _heater_last_power[did] = False
            executed.append({"device_id": did, "display_name": h["display_name"], "status": "turned_off"})
            need_sync = True
        except Exception as exc:
            db.record_heater_timer_error(did, f"定时关机失败: {exc}")
            _heater_timer_next_retry[did] = time.monotonic() + 30.0
    if need_sync:
        try:
            await asyncio.sleep(0.5)
            await sync_once()
        except Exception:
            pass
    return executed


def _reconcile_switch_timers(switches: list[dict[str, Any]], now_ts: int | None = None) -> None:
    now = int(time.time()) if now_ts is None else int(now_ts)
    for sw in switches:
        eid = sw["entity_id"]
        if not sw.get("online"):
            continue
        is_on = bool(sw.get("is_on"))
        was_on = _switch_last_power.get(eid)
        if not is_on:
            if time.monotonic() < _switch_turn_on_grace.get(eid, 0.0):
                continue
            db.clear_switch_timer(eid)
            _switch_timer_next_retry.pop(eid, None)
        else:
            _switch_turn_on_grace.pop(eid, None)
            if was_on is False and db.get_switch_timer(eid) is None:
                default_min = db.get_switch_default_off_minutes(eid)
                if default_min > 0:
                    db.set_switch_timer(eid, now + default_min * 60, default_min, source="auto_on")
                    _switch_timer_next_retry.pop(eid, None)
        _switch_last_power[eid] = is_on


def _attach_switch_timers(switches: list[dict[str, Any]], now_ts: int | None = None) -> list[dict[str, Any]]:
    now = int(time.time()) if now_ts is None else int(now_ts)
    timers = db.get_all_switch_timers()
    out: list[dict[str, Any]] = []
    for sw in switches:
        eid = sw["entity_id"]
        item = dict(sw)
        item["auto_off"] = _serialize_heater_timer(timers.get(eid), now)
        item["default_off_minutes"] = db.get_switch_default_off_minutes(eid)
        out.append(item)
    return out


async def check_due_switch_timers(now_ts: int | None = None) -> list[dict[str, Any]]:
    if not _has_mihome_backend():
        return []
    now = int(time.time()) if now_ts is None else int(now_ts)
    timers = db.get_all_switch_timers()
    due = [(eid, t) for eid, t in timers.items() if int(t["off_at_ts"]) <= now]
    if not due:
        return []
    if not latest_snapshot:
        try:
            await sync_once()
        except Exception as exc:
            for eid, _ in due:
                db.record_switch_timer_error(eid, f"同步设备状态失败: {exc}")
                _switch_timer_next_retry[eid] = time.monotonic() + 30.0
            return []

    switches_by_id = {sw["entity_id"]: sw for sw in (latest_snapshot or {}).get("switches", [])}
    executed: list[dict[str, Any]] = []
    need_sync = False
    for eid, _t in due:
        if time.monotonic() < _switch_timer_next_retry.get(eid, 0.0):
            continue
        sw = switches_by_id.get(eid)
        if not sw:
            db.record_switch_timer_error(eid, "未找到开关设备，稍后重试")
            _switch_timer_next_retry[eid] = time.monotonic() + 30.0
            continue
        if not sw.get("online"):
            db.record_switch_timer_error(eid, "设备离线，上线后将继续尝试关闭")
            _switch_timer_next_retry[eid] = time.monotonic() + 30.0
            continue
        if not sw.get("is_on"):
            db.clear_switch_timer(eid)
            _switch_timer_next_retry.pop(eid, None)
            _switch_last_power[eid] = False
            continue
        try:
            if sw.get("domain") == "mihome_direct" and sw.get("xm_did"):
                await mihome.set_switch_power(sw["xm_did"], int(sw.get("siid") or 2), int(sw.get("piid") or 1), False)
            else:
                domain = sw.get("domain") or eid.split(".")[0]
                await ha.call_service(domain, "turn_off", {"entity_id": eid})
            db.log_switch_event(eid, sw.get("display_name") or eid, "off", source="auto_off_timer")
            db.clear_switch_timer(eid)
            _switch_timer_next_retry.pop(eid, None)
            _switch_last_power[eid] = False
            executed.append({"entity_id": eid, "display_name": sw.get("display_name") or eid, "status": "turned_off"})
            need_sync = True
        except Exception as exc:
            db.record_switch_timer_error(eid, f"定时关闭失败: {exc}")
            _switch_timer_next_retry[eid] = time.monotonic() + 30.0
    if need_sync:
        try:
            await asyncio.sleep(0.5)
            await sync_once()
        except Exception:
            pass
    return executed


async def heater_timer_loop() -> None:
    while True:
        try:
            await check_due_heater_timers()
        except Exception:
            pass
        try:
            await check_due_switch_timers()
        except Exception:
            pass
        await asyncio.sleep(10)


async def sync_once(force_cloud_ts: bool = False) -> dict[str, Any]:
    global latest_snapshot
    cfg = config_store.load_config()
    midea_devs = cfg.get("midea_devices") or []
    db_devices = db.get_all_devices()

    if mihome.is_configured:
        snap = await mihome.get_enriched_snapshot(db_devices)
    elif ha.is_configured:
        snap = await ha.get_enriched_snapshot(db_devices, force_cloud_ts=force_cloud_ts)
    else:
        snap = {
            "timestamp": datetime.now(TZ).isoformat(timespec="seconds"),
            "climate_sensors": [],
            "switches": [],
            "gateways": [],
            "heaters": [],
            "devices": [],
            "raw_entity_count": 0,
        }

    # Merge direct LAN Midea heaters (skipping any already managed via HA midea_ac_lan)
    if midea_devs:
        ha_midea_ids = {str(h.get("midea_id") or "") for h in snap.get("heaters", []) if h.get("midea_id")}
        direct_heaters = await midea_direct.poll_direct_heaters(midea_devs, db_devices, ha_midea_ids)
        if direct_heaters:
            snap["heaters"] = list(snap.get("heaters", [])) + direct_heaters
            for dh in direct_heaters:
                db.upsert_device(
                    device_id=dh["device_id"],
                    name=dh["name"],
                    room=dh["room"],
                    model=dh["model"],
                    device_type="heater",
                    has_ble_gateway=False,
                    inferred_floor=dh["floor"],
                )

    latest_snapshot = snap

    written = 0
    for d in snap.get("devices", []):
        db.upsert_device(
            device_id=d["device_id"],
            name=d["name"],
            room=d["room"],
            model=d["model"],
            device_type=d["device_type"],
            has_ble_gateway=d["has_ble_gateway"],
            inferred_floor=infer_floor(d["name"], d["room"]),
        )

    def _parse_iso_ts(val: str | None) -> int | None:
        if not val:
            return None
        try:
            return int(datetime.fromisoformat(val).timestamp())
        except Exception:
            return None

    now_ts = int(datetime.now(TZ).timestamp())
    for s in snap.get("climate_sensors", []):
        if not s["online"] or s.get("signal_status") != "healthy":
            continue
        for metric in ("temperature", "humidity"):
            ts = _parse_iso_ts(s.get(f"{metric}_updated"))
            if ts is None or not 0 <= now_ts - ts <= SENSOR_FRESH_SECONDS:
                continue
            entity = s.get(f"{metric}_entity")
            if entity and s.get(metric) is not None and db.record_reading(
                entity, s["device_id"], metric, s[metric], recorded_ts=ts,
            ):
                written += 1
        if s["battery"] is not None and s["battery_entity"]:
            if db.record_reading(
                s["battery_entity"],
                s["device_id"],
                "battery",
                s["battery"],
                min_interval_sec=3600,
                recorded_ts=_parse_iso_ts(s.get("last_updated")),
            ):
                written += 1

    _reconcile_heater_timers(snap.get("heaters", []), now_ts=now_ts)
    _reconcile_switch_timers(snap.get("switches", []), now_ts=now_ts)
    collector_status["last_sync"] = datetime.now(TZ).isoformat(timespec="seconds")
    collector_status["last_error"] = None
    collector_status["records_written_session"] += written
    return snap


async def collector_loop() -> None:
    while True:
        try:
            if not auth.is_demo_server():
                cfg = config_store.load_config()
                if _has_mihome_backend() or cfg.get("midea_devices"):
                    await sync_once()
        except Exception as exc:
            collector_status["last_error"] = str(exc)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(collector_loop())
    timer_task = asyncio.create_task(heater_timer_loop())
    try:
        yield
    finally:
        task.cancel()
        timer_task.cancel()
        await asyncio.gather(task, timer_task, return_exceptions=True)
        await stop_all_streams()


app = FastAPI(title="Open Home Hub", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(auth.AuthMiddleware)


# ── Health, Auth, Demo & Guided Setup Routes ──────────────────────────────────

@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    return {"ok": True, "configured": config_store.is_any_module_configured()}


@app.get("/login")
async def login_form(request: Request, next: str = "/"):
    if not auth.password_enabled() or auth.token_valid(request.cookies.get(auth.COOKIE_NAME)):
        return RedirectResponse(auth.safe_next(next), status_code=303)
    return auth.login_page(nxt=auth.safe_next(next))


@app.post("/login")
async def login_submit(request: Request, next: str = "/"):
    nxt = auth.safe_next(next)
    ip = auth.client_ip(request)
    if auth.is_locked(ip):
        return auth.login_page("尝试次数过多，请 15 分钟后再试。", nxt)
    body = (await request.body()).decode("utf-8", "ignore")
    pw = parse_qs(body).get("password", [""])[0]
    if not auth.check_password(pw):
        auth.note_fail(ip)
        await asyncio.sleep(0.8)
        return auth.login_page("密码不正确，请再试一次。", nxt)
    auth.clear_fails(ip)
    resp = RedirectResponse(nxt, status_code=303)
    resp.set_cookie(
        auth.COOKIE_NAME,
        auth.make_token(),
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=auth.is_https(request),
        path="/",
    )
    return resp


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/login" if auth.password_enabled() else "/", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@app.get("/demo")
async def enter_demo():
    resp = FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})
    resp.set_cookie("hub_demo", "1", max_age=7200, samesite="lax", path="/")
    return resp


@app.get("/exit-demo")
async def exit_demo():
    target = "/" if config_store.is_any_module_configured() else "/setup"
    resp = RedirectResponse(target, status_code=303)
    resp.delete_cookie("hub_demo", path="/")
    return resp


@app.get("/setup")
async def setup_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "setup.html", headers={"Cache-Control": "no-store"})


@app.get("/api/setup/state")
async def api_setup_state() -> dict[str, Any]:
    if auth.is_demo_server():
        return {
            **config_store.public_config_view(),
            "demo_server": True,
            "detected_network": {
                "gateway_url": "http://192.168.1.1",
                "gateway_ip": "192.168.1.1",
                "local_ip": "192.168.1.10",
            },
        }
    loop = asyncio.get_running_loop()
    net = await loop.run_in_executor(None, detect_default_gateway)
    return {
        **config_store.public_config_view(),
        "demo_server": False,
        "detected_network": net,
    }


class SetupHomePayload(BaseModel):
    home_name: str = "全屋智能中控"
    home_subtitle: str = ""
    floors: list[str] = ["一楼", "二楼", "三楼", "地下室"]
    exclude_keywords: list[str] = []
    family_password: str | None = None
    clear_password: bool = False


@app.post("/api/setup/home")
async def api_setup_home(payload: SetupHomePayload, request: Request) -> Response:
    floors = [f.strip() for f in payload.floors if f.strip()] or list(config_store.DEFAULT_FLOORS)
    patch: dict[str, Any] = {
        "home_name": payload.home_name.strip() or "全屋智能中控",
        "home_subtitle": payload.home_subtitle.strip() or f"{floors[0]} — {floors[-1]}",
        "floors": floors,
        "exclude_keywords": [k.strip() for k in payload.exclude_keywords if k.strip()],
    }
    if payload.clear_password:
        patch["family_password_sha256"] = ""
    elif payload.family_password and payload.family_password.strip():
        patch["family_password_sha256"] = config_store.hash_password(payload.family_password.strip())

    config_store.update_config(patch)
    _reload_ha_from_config()
    resp = Response(
        content=json.dumps(
            {"ok": True, "message": "基础信息已保存", "state": config_store.public_config_view()},
            ensure_ascii=False,
        ),
        media_type="application/json",
    )
    if auth.password_enabled():
        resp.set_cookie(
            auth.COOKIE_NAME,
            auth.make_token(),
            max_age=auth.SESSION_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=auth.is_https(request),
            path="/",
        )
    return resp


class SetupMiHomePayload(BaseModel):
    ha_url: str = "http://127.0.0.1:8123"
    ha_token: str = ""
    save: bool = True


class SetupMiHomeOAuthStartPayload(BaseModel):
    cloud_server: str = "cn"


class SetupMiHomeOAuthCompletePayload(BaseModel):
    callback_url: str
    device_id: str = ""
    cloud_server: str = "cn"


@app.post("/api/setup/mihome/oauth/start")
async def api_setup_mihome_oauth_start(payload: SetupMiHomeOAuthStartPayload) -> dict[str, Any]:
    flow = mihome_direct.start_oauth_flow(cloud_server=payload.cloud_server)
    _pending_oauth_sessions[flow["device_id"]] = flow
    return {"ok": True, **flow}


@app.post("/api/setup/mihome/oauth/complete")
async def api_setup_mihome_oauth_complete(payload: SetupMiHomeOAuthCompletePayload) -> dict[str, Any]:
    device_id = payload.device_id.strip()
    cloud_server = payload.cloud_server.strip() or "cn"
    if not device_id and _pending_oauth_sessions:
        last = list(_pending_oauth_sessions.values())[-1]
        device_id = last["device_id"]
        cloud_server = last["cloud_server"]
    if not device_id:
        return {"ok": False, "error": "请先点击「第 1 步：打开小米官方登录页」生成授权链接"}

    res = await mihome_direct.exchange_oauth_code(payload.callback_url, device_id=device_id, cloud_server=cloud_server)
    if not res.get("ok"):
        return res

    cfg = config_store.load_config()
    skipped = [m for m in (cfg.get("skipped_modules") or []) if m != "mihome"]
    config_store.update_config({"mihome_auth": res["auth"], "skipped_modules": skipped})
    _reload_ha_from_config()

    try:
        snap = await sync_once()
    except Exception as exc:
        return {"ok": False, "error": f"授权已保存，但同步米家设备失败: {exc}"}
    nick = res["auth"].get("nickname") or "小米用户"
    s_cnt = len(snap.get("climate_sensors") or [])
    sw_cnt = len(snap.get("switches") or [])
    gw_cnt = len(snap.get("gateways") or [])
    total = len(snap.get("devices") or [])
    return {
        "ok": True,
        "nickname": nick,
        "counts": {"total": total, "sensors": s_cnt, "switches": sw_cnt, "gateways": gw_cnt},
        "message": f"小米账号授权成功（{nick}）！免 Docker 直连发现 {total} 台设备（温湿度计 {s_cnt}、开关插座 {sw_cnt}、蓝牙网关 {gw_cnt}）",
        "state": config_store.public_config_view(),
    }


@app.post("/api/setup/test/mihome")
async def api_setup_test_mihome(payload: SetupMiHomePayload) -> dict[str, Any]:
    url = payload.ha_url.strip().rstrip("/")
    tok = payload.ha_token.strip()
    if not tok:
        # Allow reusing already-saved token when user only clicks re-test
        tok = (config_store.load_config().get("ha_token") or "").strip()
    probe = HAClient(url, tok, HA_CONFIG_DIR, exclude_keywords=config_store.load_config().get("exclude_keywords") or [])
    conn = await probe.check_connection()
    if not conn.get("connected"):
        return {"ok": False, "error": conn.get("reason") or "无法连接 Home Assistant"}

    # Fetch live states count to give rich immediate feedback
    sensor_cnt = 0
    switch_cnt = 0
    heater_cnt = 0
    total_states = 0
    try:
        states = await probe.get_states()
        total_states = len(states)
        sensor_cnt = sum(1 for s in states if s["entity_id"].startswith("sensor.") and ("temperature" in s["entity_id"] or "humidity" in s["entity_id"]))
        switch_cnt = sum(1 for s in states if s["entity_id"].startswith("switch."))
        heater_cnt = sum(1 for s in states if s["entity_id"].startswith("climate."))
    except Exception:
        pass

    if payload.save:
        cfg = config_store.load_config()
        skipped = [m for m in (cfg.get("skipped_modules") or []) if m != "mihome"]
        config_store.update_config({"ha_url": url, "ha_token": tok, "skipped_modules": skipped})
        _reload_ha_from_config()
        try:
            await sync_once()
        except Exception:
            pass

    return {
        "ok": True,
        "message": f"Home Assistant 连接成功！读取到 {total_states} 个实体（温湿度相关 {sensor_cnt}、开关 {switch_cnt}、温控/暖气 {heater_cnt}）",
        "counts": {"states": total_states, "sensors": sensor_cnt, "switches": switch_cnt, "heaters": heater_cnt},
        "state": config_store.public_config_view(),
    }


class SetupMideaPayload(BaseModel):
    account: str = ""
    password: str = ""
    cloud: str = "美的美居"
    save: bool = True


@app.post("/api/setup/test/midea")
async def api_setup_test_midea(payload: SetupMideaPayload) -> dict[str, Any]:
    cfg = config_store.load_config()
    account = payload.account.strip() or (cfg.get("midea_account") or "")
    password = payload.password.strip() or (cfg.get("midea_password") or "")
    cloud = payload.cloud.strip() or "美的美居"

    res = await midea_direct.test_and_discover_midea(account, password, cloud_name=cloud)
    if not res.get("ok"):
        return res

    devices = res.get("devices") or []
    if payload.save:
        skipped = [m for m in (cfg.get("skipped_modules") or []) if m != "midea"]
        config_store.update_config(
            {
                "midea_account": account,
                "midea_password": password,
                "midea_cloud": cloud,
                "midea_devices": devices,
                "skipped_modules": skipped,
            }
        )
        try:
            await sync_once()
        except Exception:
            pass

    safe_devices = [
        {"id": d["id"], "name": d["name"], "ip": d["ip"], "type": d["type"], "online": d["online"]}
        for d in devices
    ]
    return {
        "ok": True,
        "message": res.get("message") or "美的设备连接成功",
        "devices": safe_devices,
        "state": config_store.public_config_view(),
    }


class SetupRouterPayload(BaseModel):
    router_url: str = ""
    router_user: str = ""
    router_pass: str = ""
    save: bool = True


@app.post("/api/setup/test/router")
async def api_setup_test_router(payload: SetupRouterPayload) -> dict[str, Any]:
    cfg = config_store.load_config()
    r_url = payload.router_url.strip() or (cfg.get("router_url") or "")
    r_user = payload.router_user.strip() or (cfg.get("router_user") or "")
    r_pass = payload.router_pass.strip() or (cfg.get("router_pass") or "")

    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, test_router_connection, r_url, r_user, r_pass)
    if not res.get("ok"):
        return res

    if payload.save:
        skipped = [m for m in (cfg.get("skipped_modules") or []) if m != "router"]
        config_store.update_config(
            {
                "router_url": res["router_url"],
                "router_user": r_user,
                "router_pass": r_pass,
                "router_nodes": res.get("nodes") or [],
                "skipped_modules": skipped,
            }
        )
    return {
        **res,
        "state": config_store.public_config_view(),
    }


class SetupCameraPayload(BaseModel):
    name: str = "门前监控摄像头"
    host: str = ""
    http_port: int = 80
    rtsp_port: int = 554
    user: str = "admin"
    password: str = ""
    channel: int = 101
    save: bool = True


@app.post("/api/setup/test/camera")
async def api_setup_test_camera(payload: SetupCameraPayload) -> dict[str, Any]:
    cfg = config_store.load_config()
    host = payload.host.strip() or (cfg.get("hik_http_url") or "")
    user = payload.user.strip() or (cfg.get("hik_user") or "admin")
    pwd = payload.password.strip() or (cfg.get("hik_pass") or "")

    res = await test_camera_connection(
        host_or_url=host,
        user=user,
        password=pwd,
        http_port=payload.http_port,
        rtsp_port=payload.rtsp_port,
        channel=payload.channel,
    )
    if not res.get("ok"):
        return res

    if payload.save:
        skipped = [m for m in (cfg.get("skipped_modules") or []) if m != "camera"]
        config_store.update_config(
            {
                "hik_name": payload.name.strip() or "门前监控摄像头",
                "hik_http_url": res["http_url"],
                "hik_rtsp_host": res["rtsp_host"],
                "hik_user": user,
                "hik_pass": pwd,
                "hik_channel": res["channel"],
                "skipped_modules": skipped,
            }
        )
    return {
        **res,
        "state": config_store.public_config_view(),
    }


class SetupSkipPayload(BaseModel):
    module: str
    skipped: bool = True


@app.post("/api/setup/skip")
async def api_setup_skip(payload: SetupSkipPayload) -> dict[str, Any]:
    mod = payload.module.strip()
    if mod not in ("mihome", "midea", "router", "camera"):
        raise HTTPException(400, "未知模块")
    cfg = config_store.load_config()
    skipped = set(cfg.get("skipped_modules") or [])
    if payload.skipped:
        skipped.add(mod)
    else:
        skipped.discard(mod)
    config_store.update_config({"skipped_modules": sorted(skipped)})
    return {"ok": True, "state": config_store.public_config_view()}


@app.post("/api/setup/complete")
async def api_setup_complete(request: Request) -> Response:
    config_store.update_config({"setup_completed": True})
    resp = Response(
        content=json.dumps({"ok": True, "redirect": "/"}, ensure_ascii=False),
        media_type="application/json",
    )
    resp.delete_cookie("hub_demo", path="/")
    if auth.password_enabled():
        resp.set_cookie(
            auth.COOKIE_NAME,
            auth.make_token(),
            max_age=auth.SESSION_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=auth.is_https(request),
            path="/",
        )
    return resp


# ── Main Console APIs ─────────────────────────────────────────────────────────

class ConfigPayload(BaseModel):
    ha_url: str = "http://127.0.0.1:8123"
    ha_token: str


class DeviceMetaPayload(BaseModel):
    custom_name: str | None = None
    floor: str | None = None
    sort_order: int | None = None


class SwitchActionPayload(BaseModel):
    action: str
    domain: str = "switch"


@app.get("/api/ble-history/status")
async def api_ble_history_status() -> dict[str, Any]:
    return {"available": False, "running": False, "sensors": [], "message": "通用版按需采集实时温湿度"}


@app.post("/api/ble-history/sync")
async def api_ble_history_sync() -> dict[str, Any]:
    return {"started": False, "busy": False, "status": {"available": False, "running": False}}


@app.get("/api/status")
async def api_status(request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {
            "configured": True,
            "demo_mode": True,
            "site": {
                "home_name": "全屋智能中控 · 样板间演示",
                "home_subtitle": "Demo Villa · B1 — 3F",
                "floors": ["地下室", "一楼", "二楼", "三楼"],
                "has_family_password": False,
                "modules": {
                    "mihome": {"configured": True},
                    "midea": {"configured": True},
                    "router": {"configured": True},
                    "camera": {"configured": True},
                },
            },
            "connection": {"connected": True, "message": "Demo Mode"},
            "collector": {"last_sync": datetime.now(TZ).isoformat(timespec="seconds"), "last_error": None},
            "db_stats": demo_data.demo_overview()["db_stats"],
        }
    conn = await ha.check_connection() if ha.is_configured else {"connected": False, "reason": "未启用米家 / HA 模块"}
    return {
        "configured": config_store.is_any_module_configured(),
        "demo_mode": False,
        "site": config_store.public_config_view(),
        "ha_url": ha.ha_url,
        "connection": conn,
        "collector": collector_status,
        "db_stats": db.get_db_stats(),
    }


@app.post("/api/config")
async def api_set_config(payload: ConfigPayload) -> dict[str, Any]:
    res = await api_setup_test_mihome(SetupMiHomePayload(ha_url=payload.ha_url, ha_token=payload.ha_token, save=True))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "无法连接 Home Assistant")
    return {"ok": True, "connection": {"connected": True}, "synced": True, "warning": None}


@app.get("/api/overview")
async def api_overview(request: Request, refresh: bool = False) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {
            **demo_data.demo_overview(),
            "site": {
                "home_name": "全屋智能中控 · 样板间演示",
                "home_subtitle": "Demo Villa · B1 — 3F",
                "floors": ["地下室", "一楼", "二楼", "三楼"],
                "demo_mode": True,
                "has_family_password": False,
            },
        }
    cfg = config_store.load_config()
    site = config_store.public_config_view(cfg)
    has_devices_backend = _has_mihome_backend() or bool(cfg.get("midea_devices"))
    if not has_devices_backend:
        return {
            "configured": config_store.is_any_module_configured(cfg),
            "site": site,
            "climate_sensors": [],
            "switches": [],
            "gateways": [],
            "heaters": [],
            "devices": [],
            "heaters_known": [],
            "collector": collector_status,
            "db_stats": db.get_db_stats(),
        }
    if refresh or not latest_snapshot:
        try:
            await sync_once(force_cloud_ts=refresh)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"同步设备状态失败: {exc}")
    return {
        "configured": True,
        "site": site,
        **latest_snapshot,
        "switches": _attach_switch_timers(latest_snapshot.get("switches", [])),
        "switch_default_off_minutes": db.get_switch_default_off_minutes(),
        "heaters": _attach_heater_timers(latest_snapshot.get("heaters", [])),
        "heater_default_off_minutes": db.get_heater_default_off_minutes(),
        "heaters_known": cfg.get("midea_devices") or [],
        "collector": collector_status,
        "db_stats": db.get_db_stats(),
    }


@app.patch("/api/devices/{device_id}")
async def api_update_device(device_id: str, payload: DeviceMetaPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"ok": True, "demo": True}
    db.update_device_meta(
        device_id=device_id,
        custom_name=payload.custom_name,
        floor=payload.floor,
        sort_order=payload.sort_order,
    )
    if _has_mihome_backend() or config_store.load_config().get("midea_devices"):
        await sync_once()
    return {"ok": True}


class SwitchTimerPayload(BaseModel):
    minutes: Any


class SwitchDefaultTimerPayload(BaseModel):
    minutes: Any
    entity_id: str | None = None


@app.post("/api/switches/default-timer")
async def api_switch_default_timer(payload: SwitchDefaultTimerPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"ok": True, "default_off_minutes": payload.minutes, "demo": True}
    v = payload.minutes
    if type(v) is not int or not (0 <= v <= 1440):
        raise HTTPException(status_code=400, detail="开启默认定时须为 0 至 1440 的整数")
    target = (payload.entity_id or "").strip() or "__default__"
    db.set_switch_default_off_minutes(v, entity_id=target)
    return {"ok": True, "entity_id": target, "default_off_minutes": v}


@app.post("/api/switches/{entity_id:path}/timer")
async def api_switch_timer(entity_id: str, payload: SwitchTimerPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"ok": True, "entity_id": entity_id, "demo": True}
    if not _has_mihome_backend():
        raise HTTPException(status_code=400, detail="米家尚未接入，请在接入向导中登录小米账号")
    sw = next((x for x in (latest_snapshot or {}).get("switches", []) if x["entity_id"] == entity_id), None)
    if not sw:
        raise HTTPException(status_code=404, detail="未找到该开关或插座")
    if not sw.get("online"):
        raise HTTPException(status_code=409, detail="开关或插座离线")
    minutes = _parse_timer_minutes(payload.minutes)
    if minutes is None:
        db.clear_switch_timer(entity_id)
        _switch_timer_next_retry.pop(entity_id, None)
        return {"ok": True, "entity_id": entity_id, "synced": True, "warning": None, "auto_off": None}
    if not sw.get("is_on"):
        raise HTTPException(status_code=409, detail="开关当前已关闭，开启后才能设置定时关闭")
    now_ts = int(time.time())
    timer = db.set_switch_timer(entity_id, now_ts + minutes * 60, minutes, source="manual")
    _switch_timer_next_retry.pop(entity_id, None)
    return {"ok": True, "entity_id": entity_id, "synced": True, "warning": None, "auto_off": _serialize_heater_timer(timer, now_ts)}


@app.post("/api/switches/{entity_id:path}/action")
async def api_switch_action(entity_id: str, payload: SwitchActionPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_toggle_switch(entity_id, payload.action)
    if not _has_mihome_backend():
        raise HTTPException(status_code=400, detail="米家尚未接入，请在接入向导中登录小米账号")
    domain = payload.domain or entity_id.split(".")[0]
    service_map = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}
    act_key = (payload.action or "").strip().lower()
    if act_key not in service_map:
        raise HTTPException(status_code=400, detail=f"无效开关指令: {payload.action!r}")
    service = service_map[act_key]
    sw = next((x for x in (latest_snapshot or {}).get("switches", []) if x["entity_id"] == entity_id), None)
    turning_on = act_key == "on" or (act_key == "toggle" and sw is not None and not sw.get("is_on"))
    turning_off = act_key == "off" or (act_key == "toggle" and sw is not None and bool(sw.get("is_on")))
    auto_off_result: dict[str, Any] | None = None
    try:
        if sw and sw.get("domain") == "mihome_direct" and sw.get("xm_did"):
            target_on = True if turning_on else False
            await mihome.set_switch_power(sw["xm_did"], int(sw.get("siid") or 2), int(sw.get("piid") or 1), target_on)
        else:
            await ha.call_service(domain, service, {"entity_id": entity_id})
        db.log_switch_event(entity_id, (sw.get("display_name") if sw else None) or entity_id, payload.action)
        if turning_on:
            _switch_turn_on_grace[entity_id] = time.monotonic() + 15.0
            default_min = db.get_switch_default_off_minutes(entity_id)
            if default_min > 0:
                now_ts = int(time.time())
                timer = db.set_switch_timer(entity_id, now_ts + default_min * 60, default_min, source="auto_on")
                _switch_timer_next_retry.pop(entity_id, None)
                auto_off_result = _serialize_heater_timer(timer, now_ts)
            _switch_last_power[entity_id] = True
        elif turning_off:
            _switch_turn_on_grace.pop(entity_id, None)
            db.clear_switch_timer(entity_id)
            _switch_timer_next_retry.pop(entity_id, None)
            _switch_last_power[entity_id] = False
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"控制开关失败: {exc}")
    synced = True
    warning = None
    try:
        await asyncio.sleep(0.35)
        await sync_once()
    except Exception as exc:
        synced = False
        warning = f"指令已发送，但状态刷新失败: {exc}"
    return {"ok": True, "entity_id": entity_id, "action": payload.action, "synced": synced, "warning": warning, "auto_off": auto_off_result}


class HeaterActionPayload(BaseModel):
    action: str
    value: Any = None


class HeaterDefaultTimerPayload(BaseModel):
    minutes: Any


def _parse_timer_minutes(v: Any) -> int | None:
    if v is None or v is False:
        return None
    if v is True:
        raise HTTPException(status_code=400, detail="定时分钟数无效")
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("", "0", "off", "cancel", "none"):
            return None
        if not s.isdigit():
            raise HTTPException(status_code=400, detail=f"定时分钟数无效: {v!r}")
        minutes = int(s)
    elif type(v) is int:
        if v == 0:
            return None
        minutes = v
    else:
        raise HTTPException(status_code=400, detail=f"定时分钟数须为 1 至 1440 的整数: {v!r}")
    if not (1 <= minutes <= 1440):
        raise HTTPException(status_code=400, detail="定时时长需在 1 分钟至 24 小时之间")
    return minutes


def _parse_strict_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "on", "yes"):
            return True
        if s in ("false", "0", "off", "no"):
            return False
    raise HTTPException(status_code=400, detail=f"无效的布尔开关参数: {v!r}")


@app.post("/api/heaters/default-timer")
async def api_heater_default_timer(payload: HeaterDefaultTimerPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"ok": True, "default_off_minutes": payload.minutes, "demo": True}
    v = payload.minutes
    if type(v) is not int or not (0 <= v <= 1440):
        raise HTTPException(status_code=400, detail="开机默认定时须为 0 至 1440 的整数")
    db.set_heater_default_off_minutes(v)
    return {"ok": True, "default_off_minutes": v}


@app.post("/api/heaters/{device_id}/action")
async def api_heater_action(device_id: str, payload: HeaterActionPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        act = "temperature" if payload.action == "target" else ("child_lock" if payload.action == "lock" else payload.action)
        return demo_data.demo_control_heater(device_id, act, payload.value)

    h = next((x for x in (latest_snapshot or {}).get("heaters", []) if x["device_id"] == device_id), None)
    if not h:
        raise HTTPException(status_code=404, detail="未找到该电暖器")
    if not h["online"]:
        raise HTTPException(status_code=409, detail="电暖器离线或未通电")
    a, v = payload.action, payload.value
    if a == "timer":
        minutes = _parse_timer_minutes(v)
        if minutes is None:
            db.clear_heater_timer(device_id)
            _heater_timer_next_retry.pop(device_id, None)
            return {"ok": True, "synced": True, "warning": None, "auto_off": None}
        if not h.get("is_on"):
            raise HTTPException(status_code=409, detail="电暖器当前已关闭，开机后才能设置定时关机")
        now_ts = int(time.time())
        timer = db.set_heater_timer(device_id, now_ts + minutes * 60, minutes, source="manual")
        _heater_timer_next_retry.pop(device_id, None)
        return {"ok": True, "synced": True, "warning": None, "auto_off": _serialize_heater_timer(timer, now_ts)}

    auto_off_result: dict[str, Any] | None = None
    try:
        if h.get("direct_midea"):
            cfg = config_store.load_config()
            mdevs = cfg.get("midea_devices") or []
            if a == "power":
                on = _parse_strict_bool(v)
                await midea_direct.control_direct_heater(mdevs, device_id, "power", on)
                db.log_switch_event(f"midea.{device_id}", h["display_name"], "on" if on else "off")
                if on:
                    _heater_turn_on_grace[device_id] = time.monotonic() + 15.0
                    default_min = db.get_heater_default_off_minutes(device_id)
                    if default_min > 0:
                        now_ts = int(time.time())
                        timer = db.set_heater_timer(device_id, now_ts + default_min * 60, default_min, source="auto_on")
                        auto_off_result = _serialize_heater_timer(timer, now_ts)
                    _heater_last_power[device_id] = True
                else:
                    _heater_turn_on_grace.pop(device_id, None)
                    db.clear_heater_timer(device_id)
                    _heater_last_power[device_id] = False
            elif a == "level":
                await midea_direct.control_direct_heater(mdevs, device_id, "level", int(v))
            elif a == "target":
                await midea_direct.control_direct_heater(mdevs, device_id, "temperature", float(v))
            elif a == "lock":
                await midea_direct.control_direct_heater(mdevs, device_id, "child_lock", _parse_strict_bool(v))
            else:
                raise HTTPException(status_code=400, detail="未知操作")
        else:
            if a == "power":
                on = _parse_strict_bool(v)
                if h.get("power_entity"):
                    await ha.call_service("switch", "turn_on" if on else "turn_off", {"entity_id": h["power_entity"]})
                else:
                    await ha.call_service("climate", "set_hvac_mode", {"entity_id": h["climate_entity"], "hvac_mode": "heat" if on else "off"})
                db.log_switch_event(h.get("power_entity") or h["climate_entity"], h["display_name"], "on" if on else "off")
                if on:
                    _heater_turn_on_grace[device_id] = time.monotonic() + 15.0
                    default_min = db.get_heater_default_off_minutes(device_id)
                    if default_min > 0:
                        now_ts = int(time.time())
                        timer = db.set_heater_timer(device_id, now_ts + default_min * 60, default_min, source="auto_on")
                        auto_off_result = _serialize_heater_timer(timer, now_ts)
                    _heater_last_power[device_id] = True
                else:
                    _heater_turn_on_grace.pop(device_id, None)
                    db.clear_heater_timer(device_id)
                    _heater_last_power[device_id] = False
            elif a == "level":
                lv = max(int(h.get("level_min") or 1), min(int(h.get("level_max") or 10), int(v)))
                await ha.call_service("number", "set_value", {"entity_id": h["level_entity"], "value": lv})
            elif a == "target":
                t = max(float(h.get("min_temp") or 5), min(float(h.get("max_temp") or 35), float(v)))
                await ha.call_service("climate", "set_temperature", {"entity_id": h["climate_entity"], "temperature": t})
            elif a == "lock":
                locked = _parse_strict_bool(v)
                await ha.call_service("lock", "lock" if locked else "unlock", {"entity_id": h["lock_entity"]})
            else:
                raise HTTPException(status_code=400, detail="未知操作")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"控制电暖器失败: {exc}")

    synced = True
    warning = None
    try:
        await asyncio.sleep(0.5)
        await sync_once()
    except Exception as exc:
        synced = False
        warning = f"指令已发送，但状态刷新失败: {exc}"
    return {"ok": True, "synced": synced, "warning": warning, "auto_off": auto_off_result}


@app.get("/api/history/compare")
async def api_history_compare(
    request: Request,
    metric: str = Query("temperature", pattern="^(temperature|humidity|battery)$"),
    date: str | None = Query(None),
) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"metric": metric, "date": date or datetime.now(TZ).strftime("%Y-%m-%d"), "devices": [], "demo_mode": True}
    if date is not None:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail=f"日期格式无效: {date!r}")
    return db.get_day_comparison(metric=metric, date_str=date)


@app.get("/api/history/range")
async def api_history_range(
    request: Request,
    metric: str = Query("temperature", pattern="^(temperature|humidity|battery)$"),
    hours: int = Query(24, ge=0, le=24 * 3650),
) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_history_range(metric=metric, hours=hours)
    now_dt = datetime.now(TZ)
    end_ts = int(now_dt.timestamp())
    start_ts = 0 if hours == 0 else int((now_dt - timedelta(hours=hours)).timestamp())
    rows = db.get_readings_range(metric=metric, start_ts=start_ts, end_ts=end_ts)
    return {"metric": metric, "hours": hours, "rows": rows}


@app.get("/api/history/daily")
async def api_history_daily(
    request: Request,
    metric: str = Query("temperature", pattern="^(temperature|humidity|battery)$"),
    days: int = Query(30, ge=0, le=3650),
) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_history_daily(metric=metric, days=days)
    return {"metric": metric, "days": days, "summary": db.get_daily_summary(metric, days)}


@app.get("/api/export.csv")
async def api_export_csv(days: int = Query(30, ge=1, le=3650)) -> PlainTextResponse:
    content = db.export_csv(days=days)
    return PlainTextResponse(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="open-home-history-{days}d.csv"'},
    )


@app.get("/api/diagnostics")
async def api_diagnostics(request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_diagnostics()
    if not _has_mihome_backend():
        return {"configured": False}
    snap = await sync_once()
    sensors = snap.get("climate_sensors", [])
    gateways = snap.get("gateways", [])
    switches = snap.get("switches", [])

    floors: dict[str, dict[str, Any]] = {}
    for s in sensors:
        floors.setdefault(s["floor"], {"sensors": [], "gateways": [], "switches": []})["sensors"].append(s)
    for g in gateways:
        floors.setdefault(g["floor"], {"sensors": [], "gateways": [], "switches": []})["gateways"].append(g)
    for sw in switches:
        floors.setdefault(sw["floor"], {"sensors": [], "gateways": [], "switches": []})["switches"].append(sw)

    recommendations: list[str] = []
    offline_sensors = [s for s in sensors if not s["online"] or s["signal_status"] != "healthy"]
    online_gateways = [g for g in gateways if g["online"]]
    for fl, data in floors.items():
        bad = [s for s in data["sensors"] if s["signal_status"] != "healthy"]
        gws = [g for g in data["gateways"] if g["online"]]
        if bad and not gws:
            names = "、".join(s["display_name"] for s in bad)
            recommendations.append(f"【{fl}】检测到 {len(bad)} 个温湿度计信号异常/离线（{names}），且本层未发现已在线的蓝牙网关，建议增加蓝牙网关覆盖。")
        elif bad and gws:
            names = "、".join(s["display_name"] for s in bad)
            gw_names = "、".join(g["display_name"] for g in gws)
            recommendations.append(f"【{fl}】已有网关（{gw_names}），但 {names} 未正常上报：请检查网关蓝牙开关与传感器电池电量。")
    if not recommendations and sensors:
        recommendations.append("所有已识别温湿度计目前均在线且数据正常上报，网关覆盖良好！")

    return {
        "configured": True,
        "summary": {
            "total_devices": len(snap.get("devices", [])),
            "climate_sensor_count": len(sensors),
            "offline_sensor_count": len(offline_sensors),
            "switch_count": len(switches),
            "gateway_capable_count": len(gateways),
            "online_gateway_count": len(online_gateways),
        },
        "floors": floors,
        "offline_sensors": offline_sensors,
        "gateways": gateways,
        "recommendations": recommendations,
        "all_devices": snap.get("devices", []),
    }


@app.get("/api/cameras")
async def api_cameras(request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_cameras()
    creds = _get_hik_creds(CONFIG_FILE)
    cfg = config_store.load_config()
    cam_online = await probe_camera_online(CONFIG_FILE) if creds else False
    cam_host = urlparse(creds[2]).hostname if creds else ""
    return {
        "configured": creds is not None,
        "storage_nas": {"mounted": False, "enabled": False},
        "cameras": [
            {
                "id": "cam1",
                "name": cfg.get("hik_name") or "门前监控摄像头 · Camera 01",
                "model": "海康威视 ISAPI / RTSP",
                "resolution": "1920×1080 (1080P)",
                "ip": f"{cam_host} (局域网直连)" if cam_host else "未配置",
                "online": cam_online,
                "snapshot_url": "/api/cameras/cam1/snapshot",
                "mjpeg_url": "/api/cameras/cam1/mjpeg",
            }
        ]
        if creds
        else [],
    }


@app.get("/api/cameras/cam1/snapshot")
async def api_camera_snapshot(request: Request) -> Response:
    if auth.is_demo_request(request):
        return Response(
            content=demo_data.demo_camera_svg(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    try:
        jpg = await fetch_hik_snapshot(CONFIG_FILE)
        return Response(
            content=jpg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"获取摄像头画面失败: {exc}")


@app.get("/api/cameras/cam1/mjpeg")
async def api_camera_mjpeg(request: Request, sid: str | None = Query(None)):
    if auth.is_demo_request(request):
        return Response(content=demo_data.demo_camera_svg(), media_type="image/svg+xml")
    if not _get_hik_creds(CONFIG_FILE):
        raise HTTPException(status_code=400, detail="尚未配置海康摄像头")
    return StreamingResponse(
        stream_hik_mjpeg(CONFIG_FILE, fps=8, request=request, sid=sid),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@app.post("/api/cameras/cam1/stop")
async def api_camera_stop(sid: str | None = Query(None)) -> dict[str, Any]:
    if not sid:
        return {"ok": True, "stopped": 0}
    stopped = await stop_stream(sid)
    return {"ok": True, "stopped": stopped}


@app.get("/api/network")
async def api_network(request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return demo_data.demo_network()
    if mihome.is_configured:
        raw_devs = await mihome.get_live_wifi_devices()
    elif ha.is_configured:
        raw_devs = await ha.fetch_live_cloud_wifi_devices()
    else:
        raw_devs = {}
    cfg = config_store.load_config()
    router_cfg = {
        "router_url": cfg.get("router_url", ""),
        "router_user": cfg.get("router_user", ""),
        "router_pass": cfg.get("router_pass", ""),
        "router_nodes": cfg.get("router_nodes") or [],
    }
    aliases = db.get_lan_aliases()
    return await collect_network_status(
        raw_devs,
        router_cfg=router_cfg,
        midea_appliances=cfg.get("midea_devices") or [],
        lan_aliases=aliases,
        exclude_keywords=cfg.get("exclude_keywords") or [],
    )


class LanAliasPayload(BaseModel):
    alias: str = ""


@app.patch("/api/network/clients/{mac}")
async def api_update_lan_alias(mac: str, payload: LanAliasPayload, request: Request) -> dict[str, Any]:
    if auth.is_demo_request(request):
        return {"ok": True, "mac": mac, "alias": payload.alias, "demo": True}
    norm = normalize_mac(mac)
    if len(norm) != 17 or norm.count(":") != 5:
        raise HTTPException(400, "无效的 MAC 地址")
    saved = db.set_lan_alias(norm, payload.alias)
    return {"ok": True, "mac": norm, "alias": saved}


# Serve static frontend
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    p = STATIC_DIR / "favicon.ico"
    if p.exists():
        return FileResponse(p, media_type="image/x-icon")
    return FileResponse(STATIC_DIR / "logo.svg", media_type="image/svg+xml")


@app.get("/apple-touch-icon.png")
async def apple_touch_icon() -> FileResponse:
    return FileResponse(STATIC_DIR / "apple-touch-icon.png", media_type="image/png")


@app.get("/")
async def index(request: Request):
    if auth.is_demo_request(request):
        resp = FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})
        resp.set_cookie("hub_demo", "1", max_age=7200, samesite="lax", path="/")
        return resp
    if not config_store.is_any_module_configured():
        return RedirectResponse("/setup", status_code=302)
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})
