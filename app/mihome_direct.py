"""Pure-Python Xiaomi Home (MIoT Cloud + Official OAuth2) direct integration.

Requires ZERO Docker and ZERO Home Assistant:
- Official Xiaomi OAuth2 authorization (`client_id=2882303761520251711`) with automatic
  refresh_token renewal.
- Automatic MIoT Spec resolution via public `miot-spec.org` (cached locally) so ANY
  Xiaomi/Mijia hygrometer or smart plug/switch model works automatically.
- Outputs the exact same snapshot schema as HAClient so all UI panels, permanent SQLite
  history, auto-off timers, and BLE gateway diagnostics work seamlessly out of the box.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
from zoneinfo import ZoneInfo

import httpx

from ble_models import detect_ble_gateway, infer_floor

TZ = ZoneInfo("Asia/Shanghai")

OAUTH2_CLIENT_ID = "2882303761520251711"
OAUTH2_AUTH_URL = "https://account.xiaomi.com/oauth2/authorize"
OAUTH_REDIRECT_URL = "http://homeassistant.local:8123"
DEFAULT_OAUTH2_API_HOST = "ha.api.io.mi.com"
SENSOR_FRESH_SECONDS = 3600 * 3
SPEC_CACHE_FILE = Path(__file__).resolve().parent / "data" / "miot_spec_cache.json"

CLOUD_SERVERS = {
    "cn": DEFAULT_OAUTH2_API_HOST,
    "de": f"de.{DEFAULT_OAUTH2_API_HOST}",
    "us": f"us.{DEFAULT_OAUTH2_API_HOST}",
    "ru": f"ru.{DEFAULT_OAUTH2_API_HOST}",
    "sg": f"sg.{DEFAULT_OAUTH2_API_HOST}",
    "i2": f"i2.{DEFAULT_OAUTH2_API_HOST}",
}

_spec_cache: dict[str, dict[str, Any]] | None = None


def _api_host(cloud_server: str = "cn") -> str:
    return CLOUD_SERVERS.get((cloud_server or "cn").strip().lower(), DEFAULT_OAUTH2_API_HOST)


def _load_spec_cache() -> dict[str, dict[str, Any]]:
    global _spec_cache
    if _spec_cache is not None:
        return _spec_cache
    if SPEC_CACHE_FILE.exists():
        try:
            data = json.loads(SPEC_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _spec_cache = data
                return _spec_cache
        except Exception:
            pass
    _spec_cache = {}
    return _spec_cache


def _save_spec_cache(cache: dict[str, dict[str, Any]]) -> None:
    try:
        SPEC_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SPEC_CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SPEC_CACHE_FILE)
    except Exception:
        pass


def start_oauth_flow(cloud_server: str = "cn") -> dict[str, str]:
    """Generate a fresh Xiaomi official OAuth2 authorization URL."""
    device_id = secrets.token_hex(8)
    state = hashlib.sha1(f"d={device_id}".encode("utf-8")).hexdigest()
    params = {
        "redirect_uri": OAUTH_REDIRECT_URL,
        "client_id": OAUTH2_CLIENT_ID,
        "response_type": "code",
        "device_id": device_id,
        "state": state,
        "skip_confirm": False,
    }
    return {
        "auth_url": f"{OAUTH2_AUTH_URL}?{urlencode(params)}",
        "device_id": device_id,
        "state": state,
        "cloud_server": (cloud_server or "cn").strip().lower(),
        "redirect_uri": OAUTH_REDIRECT_URL,
    }


def extract_oauth_code(raw_input: str) -> str:
    """Extract OAuth `code` from either a full redirect URL or a bare code string."""
    s = (raw_input or "").strip()
    if not s:
        return ""
    if "code=" in s:
        parsed = urlparse(s if "://" in s else f"http://dummy/?{s.lstrip('?')}")
        qs = parse_qs(parsed.query)
        if qs.get("code"):
            return qs["code"][0].strip()
    # Strip accidental whitespace or fragments
    return s.split("&")[0].split("#")[0].strip()


async def exchange_oauth_code(
    code_or_url: str,
    device_id: str,
    cloud_server: str = "cn",
) -> dict[str, Any]:
    """Exchange Xiaomi OAuth2 code for access_token & refresh_token."""
    code = extract_oauth_code(code_or_url)
    if not code:
        return {"ok": False, "error": "请粘贴跳转后的完整网址（包含 code=...）或授权码"}
    host = _api_host(cloud_server)
    payload = {
        "client_id": OAUTH2_CLIENT_ID,
        "redirect_uri": OAUTH_REDIRECT_URL,
        "code": code,
        "device_id": device_id,
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            r = await client.get(
                f"https://{host}/app/v2/ha/oauth/get_token",
                params={"data": json.dumps(payload)},
                headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": f"open-home-hub/1.0 client/{device_id}"},
            )
            if r.status_code == 401:
                return {"ok": False, "error": "授权码无效或已过期（401），请重新点击「打开小米登录页」获取新链接"}
            r.raise_for_status()
            obj = r.json()
            res = obj.get("result") if isinstance(obj, dict) else None
            if not obj or obj.get("code") != 0 or not isinstance(res, dict) or "access_token" not in res:
                return {"ok": False, "error": f"小米授权换取令牌失败（授权码可能已失效，请重新登录获取）: {obj.get('message') or obj}"}

            expires_in = int(res.get("expires_in") or 7200)
            auth_info = {
                "access_token": str(res["access_token"]),
                "refresh_token": str(res.get("refresh_token") or ""),
                "expires_in": expires_in,
                "expires_ts": int(time.time() + expires_in * 0.8),
                "device_id": device_id,
                "cloud_server": (cloud_server or "cn").strip().lower(),
                "nickname": "",
            }

            # Best-effort fetch user nickname
            try:
                pr = await client.get(
                    "https://open.account.xiaomi.com/user/profile",
                    params={"clientId": OAUTH2_CLIENT_ID, "token": auth_info["access_token"]},
                )
                if pr.status_code == 200:
                    pdata = pr.json().get("data") or {}
                    auth_info["nickname"] = str(pdata.get("miliaoNick") or "")
            except Exception:
                pass

            return {"ok": True, "auth": auth_info}
    except httpx.TimeoutException:
        return {"ok": False, "error": "连接小米授权服务器超时，请检查网络后重试"}
    except Exception as exc:
        return {"ok": False, "error": f"小米授权失败: {exc}"}


async def refresh_oauth_token(auth_info: dict[str, Any]) -> dict[str, Any] | None:
    """Refresh expired Xiaomi access_token using refresh_token."""
    refresh_tok = (auth_info.get("refresh_token") or "").strip()
    if not refresh_tok:
        return None
    cloud_server = auth_info.get("cloud_server") or "cn"
    host = _api_host(cloud_server)
    payload = {
        "client_id": OAUTH2_CLIENT_ID,
        "redirect_uri": OAUTH_REDIRECT_URL,
        "refresh_token": refresh_tok,
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            r = await client.get(
                f"https://{host}/app/v2/ha/oauth/get_token",
                params={"data": json.dumps(payload)},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if r.status_code != 200:
                return None
            obj = r.json()
            res = obj.get("result") if isinstance(obj, dict) else None
            if not obj or obj.get("code") != 0 or not isinstance(res, dict) or "access_token" not in res:
                return None
            expires_in = int(res.get("expires_in") or 7200)
            return {
                **auth_info,
                "access_token": str(res["access_token"]),
                "refresh_token": str(res.get("refresh_token") or refresh_tok),
                "expires_in": expires_in,
                "expires_ts": int(time.time() + expires_in * 0.8),
            }
    except Exception:
        return None


async def _resolve_spec(urn: str) -> dict[str, Any]:
    """Fetch and summarize MIoT spec properties for a device URN (cached on disk)."""
    if not urn:
        return {}
    cache = _load_spec_cache()
    if urn in cache:
        return cache[urn]

    parsed: dict[str, Any] = {"kind": "other"}
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
            r = await client.get("https://miot-spec.org/miot-spec-v2/instance", params={"type": urn})
            if r.status_code == 200:
                spec = r.json()
                dev_type = str(spec.get("type") or urn)
                props: dict[str, Any] = {}
                for svc in spec.get("services") or []:
                    st = str(svc.get("type") or "")
                    siid = svc.get("iid")
                    for p in svc.get("properties") or []:
                        pt = str(p.get("type") or "")
                        piid = p.get("iid")
                        vr = p.get("value-range") or []
                        vmax = vr[1] if len(vr) >= 2 and isinstance(vr[1], (int, float)) else 0
                        fmt = str(p.get("format") or "")
                        if ":temperature:" in pt and (":temperature-humidity-sensor:" in st or ":environment:" in st) and "temperature" not in props:
                            props["temperature"] = [siid, piid]
                        elif ":relative-humidity:" in pt and "humidity" not in props:
                            props["humidity"] = [siid, piid]
                        elif ":battery-level:" in pt and "battery" not in props:
                            props["battery"] = [siid, piid]
                        elif ":switch:" in st and ":on:" in pt and "on" not in props:
                            props["on"] = [siid, piid]
                        elif ":electric-power:" in pt and "power_w" not in props:
                            scale = 0.01 if (fmt != "float" and vmax >= 100000) else 1.0
                            props["power_w"] = [siid, piid, scale]
                        elif ":power-consumption:" in pt and "energy_kwh" not in props:
                            scale = 0.001 if vmax >= 1000000 else (0.01 if vmax >= 65535 and fmt != "float" else 1.0)
                            props["energy_kwh"] = [siid, piid, scale]

                if ":outlet:" in dev_type or ":switch:" in dev_type or "on" in props:
                    parsed["kind"] = "switch"
                elif ":temperature-humidity-sensor:" in dev_type or ("temperature" in props and "humidity" in props):
                    parsed["kind"] = "climate"
                parsed["props"] = props
    except Exception:
        # Fallback heuristics from URN/model name
        u_low = urn.lower()
        if "temperature-humidity-sensor" in u_low or "sensor_ht" in u_low:
            parsed = {"kind": "climate", "props": {"temperature": [2, 1], "humidity": [2, 2], "battery": [3, 1]}}
        elif ":outlet:" in u_low or ":switch:" in u_low or "plug" in u_low:
            parsed = {"kind": "switch", "props": {"on": [2, 1]}}

    cache[urn] = parsed
    _save_spec_cache(cache)
    return parsed


class MiHomeDirectClient:
    """Direct pure-Python Xiaomi Cloud client with automatic OAuth token refresh."""

    def __init__(self, auth_loader, auth_saver, exclude_keywords: list[str] | None = None) -> None:
        self._load_auth = auth_loader
        self._save_auth = auth_saver
        self.exclude_keywords = [k.strip() for k in (exclude_keywords or []) if str(k).strip()]
        self._raw_devices_cache: dict[str, dict[str, Any]] = {}

    @property
    def is_configured(self) -> bool:
        a = self._load_auth() or {}
        return bool(a.get("access_token"))

    async def _valid_auth(self) -> dict[str, Any] | None:
        auth_info = self._load_auth() or {}
        if not auth_info.get("access_token"):
            return None
        expires_ts = int(auth_info.get("expires_ts") or 0)
        if expires_ts and time.time() >= expires_ts - 300:
            refreshed = await refresh_oauth_token(auth_info)
            if refreshed:
                self._save_auth(refreshed)
                return refreshed
        return auth_info

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer{token}",
            "X-Client-BizId": "haapi",
            "X-Client-AppId": OAUTH2_CLIENT_ID,
        }

    async def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        auth_info = await self._valid_auth()
        if not auth_info:
            raise RuntimeError("小米账号尚未授权")
        host = _api_host(auth_info.get("cloud_server") or "cn")
        url = f"https://{host}{path}"
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            r = await client.post(url, headers=self._headers(auth_info["access_token"]), json=data)
            if r.status_code == 401:
                refreshed = await refresh_oauth_token(auth_info)
                if refreshed:
                    self._save_auth(refreshed)
                    r = await client.post(url, headers=self._headers(refreshed["access_token"]), json=data)
            if r.status_code == 401:
                raise RuntimeError("小米登录状态已过期（401），请在接入向导重新扫码授权")
            r.raise_for_status()
            return r.json()

    async def fetch_raw_devices(self) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        """Fetch all Mi Home devices + did->room_name map."""
        did_to_room: dict[str, str] = {}
        try:
            home_res = await self._post(
                "/app/v2/homeroom/gethome",
                {"limit": 150, "fetch_share": True, "fetch_share_dev": True, "plat_form": 0, "app_ver": 9},
            )
            result = home_res.get("result") or {}
            for src in ("homelist", "share_home_list"):
                for h in result.get(src) or []:
                    for room in h.get("roomlist") or []:
                        rname = str(room.get("name") or "").strip()
                        for did in room.get("dids") or []:
                            did_to_room[str(did)] = rname
        except Exception:
            pass

        devices: dict[str, dict[str, Any]] = {}
        start_did: str | None = None
        for _ in range(8):
            body: dict[str, Any] = {"getVirtualModel": False, "getHuamiDevices": 0, "limit": 200}
            if start_did:
                body["start_did"] = start_did
            res = await self._post("/app/v2/home/device_list_page", body)
            page = res.get("result") or {}
            for item in page.get("list") or []:
                did = str(item.get("did") or "")
                if not did:
                    continue
                devices[did] = {
                    "did": did,
                    "name": str(item.get("name") or did),
                    "model": str(item.get("model") or ""),
                    "urn": str(item.get("spec_type") or ""),
                    "online": bool(item.get("isOnline")),
                    "bssid": str(item.get("bssid") or ""),
                    "ssid": str(item.get("ssid") or ""),
                    "rssi": item.get("rssi"),
                    "local_ip": str(item.get("localip") or ""),
                    "connect_type": 0 if item.get("localip") or item.get("ssid") else 1,
                    "room_name": did_to_room.get(did, ""),
                    "mac": str(item.get("mac") or ""),
                }
            if page.get("has_more") and page.get("next_start_did"):
                start_did = str(page["next_start_did"])
            else:
                break

        self._raw_devices_cache = devices
        return devices, did_to_room

    async def get_live_wifi_devices(self) -> dict[str, dict[str, Any]]:
        if not self.is_configured:
            return {}
        try:
            devs, _ = await self.fetch_raw_devices()
            return devs
        except Exception:
            return self._raw_devices_cache

    async def set_switch_power(self, did: str, siid: int, piid: int, on: bool) -> dict[str, Any]:
        res = await self._post(
            "/app/v2/miotspec/prop/set",
            {"params": [{"did": did, "siid": int(siid), "piid": int(piid), "value": bool(on)}]},
        )
        items = res.get("result") or []
        if items and isinstance(items[0], dict) and items[0].get("code", 0) != 0:
            raise RuntimeError(f"米家返回错误码 {items[0].get('code')}")
        return {"ok": True, "did": did, "on": bool(on)}

    async def get_enriched_snapshot(self, db_devices: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Build the unified dashboard snapshot purely from official Xiaomi Cloud APIs."""
        raw_devs, _ = await self.fetch_raw_devices()

        # Filter excluded rooms/keywords
        filtered: dict[str, dict[str, Any]] = {}
        for did, d in raw_devs.items():
            if self.exclude_keywords and any(
                kw in d["room_name"] or kw in d["name"] for kw in self.exclude_keywords
            ):
                continue
            filtered[did] = d

        # Resolve MIoT specs for all distinct URNs
        specs_by_did: dict[str, dict[str, Any]] = {}
        for did, d in filtered.items():
            urn = d.get("urn") or ""
            if urn:
                specs_by_did[did] = await _resolve_spec(urn)
            else:
                m_low = d["model"].lower()
                if "sensor_ht" in m_low or "lywsd" in m_low:
                    specs_by_did[did] = {"kind": "climate", "props": {"temperature": [2, 1], "humidity": [2, 2], "battery": [3, 1]}}
                elif "plug" in m_low or "switch" in m_low:
                    specs_by_did[did] = {"kind": "switch", "props": {"on": [2, 1]}}
                else:
                    specs_by_did[did] = {"kind": "other", "props": {}}

        # Batch fetch MIoT properties (chunked by 150)
        prop_params: list[dict[str, Any]] = []
        for did, sp in specs_by_did.items():
            kind = sp.get("kind")
            props = sp.get("props") or {}
            if kind == "climate":
                for k in ("temperature", "humidity", "battery"):
                    if k in props:
                        prop_params.append({"did": did, "siid": props[k][0], "piid": props[k][1]})
            elif kind == "switch" and filtered[did]["online"]:
                for k in ("on", "power_w", "energy_kwh"):
                    if k in props:
                        prop_params.append({"did": did, "siid": props[k][0], "piid": props[k][1]})

        prop_values: dict[tuple[str, int, int], dict[str, Any]] = {}
        for i in range(0, len(prop_params), 150):
            chunk = prop_params[i : i + 150]
            try:
                res = await self._post("/app/v2/miotspec/prop/get", {"datasource": 1, "params": chunk})
                for item in res.get("result") or []:
                    if isinstance(item, dict) and item.get("did") and "siid" in item and "piid" in item:
                        prop_values[(str(item["did"]), int(item["siid"]), int(item["piid"]))] = item
            except Exception:
                pass

        now_ts = int(time.time())
        now_iso = datetime.now(TZ).isoformat(timespec="seconds")

        climate_sensors: list[dict[str, Any]] = []
        switches: list[dict[str, Any]] = []
        gateways: list[dict[str, Any]] = []
        all_devices: list[dict[str, Any]] = []

        for did, d in filtered.items():
            device_id = hashlib.md5(f"mihome_{did}".encode()).hexdigest()
            ov = db_devices.get(device_id, {})
            display_name = ov.get("custom_name") or d["name"]
            floor = ov.get("floor") or infer_floor(display_name, d["room_name"])
            sp = specs_by_did.get(did) or {}
            kind = sp.get("kind") or "other"
            props = sp.get("props") or {}
            has_gw, gw_note = detect_ble_gateway(d["model"], d["name"])

            if has_gw:
                gateways.append(
                    {
                        "device_id": device_id,
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "online": d["online"],
                        "rssi": d["rssi"],
                        "note": gw_note or "支持蓝牙网关",
                    }
                )

            if kind == "climate":
                def _get_prop(key: str) -> tuple[float | None, int | None]:
                    spec_p = props.get(key)
                    if not spec_p:
                        return None, None
                    rec = prop_values.get((did, int(spec_p[0]), int(spec_p[1])))
                    if not rec or rec.get("code", 0) != 0 or rec.get("value") is None:
                        return None, None
                    try:
                        val = float(rec["value"])
                    except Exception:
                        return None, None
                    ut = rec.get("updateTime")
                    ut_int = int(ut) if isinstance(ut, (int, float)) and ut > 0 else None
                    return val, ut_int

                temp, t_ts = _get_prop("temperature")
                hum, h_ts = _get_prop("humidity")
                bat, b_ts = _get_prop("battery")
                latest_ts = max([x for x in (t_ts, h_ts, b_ts) if x is not None], default=None)
                age_sec = (now_ts - latest_ts) if latest_ts else None
                is_fresh = age_sec is not None and 0 <= age_sec <= SENSOR_FRESH_SECONDS
                # Xiaomi cloud frequently leaves dead BLE sensors marked isOnline=True for years.
                if latest_ts is not None:
                    online = bool(is_fresh)
                else:
                    online = bool(d["online"] and temp is not None)
                signal_status = "healthy" if (online and is_fresh and temp is not None) else ("stale" if temp is not None else "offline")

                climate_sensors.append(
                    {
                        "device_id": device_id,
                        "xm_did": did,
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "online": online,
                        "stale": signal_status == "stale",
                        "signal_status": signal_status,
                        "temperature": round(temp, 1) if temp is not None else None,
                        "humidity": round(hum, 1) if hum is not None else None,
                        "battery": round(bat, 0) if bat is not None else None,
                        "temperature_entity": f"mihome.{did}.temperature",
                        "humidity_entity": f"mihome.{did}.humidity",
                        "battery_entity": f"mihome.{did}.battery",
                        "temperature_updated": datetime.fromtimestamp(t_ts, TZ).isoformat(timespec="seconds") if t_ts else None,
                        "humidity_updated": datetime.fromtimestamp(h_ts, TZ).isoformat(timespec="seconds") if h_ts else None,
                        "last_updated": datetime.fromtimestamp(latest_ts, TZ).isoformat(timespec="seconds") if latest_ts else None,
                        "last_updated_ts": latest_ts,
                        "age_minutes": round(age_sec / 60, 1) if age_sec is not None else None,
                    }
                )
                all_devices.append(
                    {
                        "device_id": device_id,
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "device_type": "climate",
                        "has_ble_gateway": has_gw,
                        "online": online,
                        "signal_status": signal_status,
                    }
                )

            elif kind == "switch":
                on_spec = props.get("on") or [2, 1]
                on_rec = prop_values.get((did, int(on_spec[0]), int(on_spec[1])))
                is_on = bool(on_rec.get("value")) if (on_rec and on_rec.get("code", 0) == 0) else False

                power_w: float | None = None
                if "power_w" in props:
                    ps = props["power_w"]
                    prec = prop_values.get((did, int(ps[0]), int(ps[1])))
                    if prec and prec.get("code", 0) == 0 and prec.get("value") is not None:
                        try:
                            power_w = round(float(prec["value"]) * float(ps[2]), 1)
                        except Exception:
                            pass

                energy_kwh: float | None = None
                if "energy_kwh" in props:
                    es = props["energy_kwh"]
                    erec = prop_values.get((did, int(es[0]), int(es[1])))
                    if erec and erec.get("code", 0) == 0 and erec.get("value") is not None:
                        try:
                            energy_kwh = round(float(erec["value"]) * float(es[2]), 2)
                        except Exception:
                            pass

                entity_id = f"mihome_switch.{did}.{on_spec[0]}.{on_spec[1]}"
                switches.append(
                    {
                        "device_id": device_id,
                        "entity_id": entity_id,
                        "domain": "mihome_direct",
                        "xm_did": did,
                        "siid": int(on_spec[0]),
                        "piid": int(on_spec[1]),
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "online": d["online"],
                        "is_on": is_on,
                        "power_w": power_w,
                        "energy_kwh": energy_kwh,
                        "is_ble_gateway": has_gw,
                        "rssi": d["rssi"],
                    }
                )
                all_devices.append(
                    {
                        "device_id": device_id,
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "device_type": "switch",
                        "has_ble_gateway": has_gw,
                        "online": d["online"],
                        "signal_status": "healthy" if d["online"] else "offline",
                    }
                )
            else:
                all_devices.append(
                    {
                        "device_id": device_id,
                        "name": d["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": d["room_name"],
                        "model": d["model"],
                        "device_type": "gateway" if has_gw else "other",
                        "has_ble_gateway": has_gw,
                        "online": d["online"],
                        "signal_status": "healthy" if d["online"] else "offline",
                    }
                )

        floor_rank = {"一楼": 1, "二楼": 2, "三楼": 3, "四楼": 4, "地下室": 5, "未分组": 9}
        climate_sensors.sort(key=lambda x: (floor_rank.get(x["floor"], 8), x["display_name"]))
        switches.sort(key=lambda x: (floor_rank.get(x["floor"], 8), x["display_name"]))
        gateways.sort(key=lambda x: (floor_rank.get(x["floor"], 8), x["display_name"]))

        return {
            "timestamp": now_iso,
            "climate_sensors": climate_sensors,
            "switches": switches,
            "gateways": gateways,
            "heaters": [],
            "devices": all_devices,
            "raw_entity_count": len(filtered),
        }
