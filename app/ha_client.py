"""Home Assistant client + Xiaomi Cloud metadata & real last-report timestamp enricher."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ble_models import detect_ble_gateway, infer_floor

TZ = ZoneInfo("Asia/Shanghai")
SENSOR_FRESH_SECONDS = 180 * 60
SYSTEM_IGNORE_MODELS = {"Home Assistant Backup", "Google Translate TTS", ""}
SYSTEM_IGNORE_NAMES = {"Backup", "Google Translate en com", "Sun"}


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_miot_dict(path: Path) -> dict[str, Any]:
    """Load ha_xiaomi_home .dict file (JSON followed by trailing binary checksum).

    Uses JSONDecoder.raw_decode from the opening brace so trailing binary bytes
    that happen to contain 0x7D ('}') never corrupt parsing.
    """
    if not path.exists():
        return {}
    try:
        b = path.read_bytes()
        start = b.find(b"{")
        if start < 0:
            return {}
        text = b[start:].decode("utf-8", errors="ignore")
        obj, _ = json.JSONDecoder().raw_decode(text)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _measurement_ts(entity: dict[str, Any] | None, cloud_ts: int | None, now: int) -> int | None:
    """Use only this metric's cloud or HA observation time, never its sibling's."""
    if not entity or entity.get("state") in (None, "unknown", "unavailable", ""):
        return None
    if isinstance(cloud_ts, int) and 0 < cloud_ts <= now:
        return cloud_ts
    try:
        stamp = datetime.fromisoformat(entity["last_updated"])
        if stamp.tzinfo is None:
            return None
        ts = int(stamp.timestamp())
        return ts if 0 < ts <= now else None
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


class HAClient:
    def __init__(
        self,
        ha_url: str,
        token: str,
        ha_config_dir: str | Path,
        exclude_keywords: list[str] | None = None,
    ) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.token = token.strip()
        self.ha_config_dir = Path(ha_config_dir)
        self.exclude_keywords = [k.strip() for k in (exclude_keywords or []) if str(k).strip()]
        self._cloud_ts_cache: dict[str, dict[str, int]] = {}
        self._cloud_ts_fetched_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    async def check_connection(self) -> dict[str, Any]:
        if not self.ha_url:
            return {"connected": False, "reason": "请输入 Home Assistant 地址（例如 http://127.0.0.1:8123）"}
        if not self.token:
            return {"connected": False, "reason": "请输入 Home Assistant 长期访问令牌（Token）"}
        try:
            async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
                resp = await client.get(f"{self.ha_url}/api/", headers=self._headers())
                if resp.status_code == 200:
                    return {"connected": True, "message": resp.json().get("message", "API running")}
                if resp.status_code == 401:
                    return {"connected": False, "reason": "长期访问令牌（Token）无效或已过期（401），请在 HA 重新生成"}
                return {"connected": False, "reason": f"Home Assistant 返回异常状态 HTTP {resp.status_code}"}
        except httpx.TimeoutException:
            return {"connected": False, "reason": f"连接 {self.ha_url} 超时，请确认 Home Assistant 已启动"}
        except httpx.ConnectError:
            return {"connected": False, "reason": f"无法连接到 {self.ha_url}，请检查地址端口或确认 Docker/HA 正在运行"}
        except Exception as exc:
            return {"connected": False, "reason": f"连接失败: {exc}"}

    async def get_states(self) -> list[dict[str, Any]]:
        if not self.token:
            return []
        async with httpx.AsyncClient(timeout=12.0, trust_env=False) as client:
            resp = await client.get(f"{self.ha_url}/api/states", headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def call_service(
        self, domain: str, service: str, data: dict[str, Any]
    ) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=12.0, trust_env=False) as client:
            resp = await client.post(
                f"{self.ha_url}/api/services/{domain}/{service}",
                headers=self._headers(),
                json=data,
            )
            resp.raise_for_status()
            return resp.json()

    def _load_xiaomi_cloud_files(self) -> tuple[str | None, dict[str, dict[str, Any]]]:
        """Read access_token and raw device map (with RSSI, online, did) from xiaomi_home storage."""
        xm_dir = self.ha_config_dir / ".storage" / "xiaomi_home"
        token: str | None = None
        raw_devs: dict[str, dict[str, Any]] = {}
        if not xm_dir.exists():
            return None, {}

        for fp in (xm_dir / "miot_config").glob("*.dict") if (xm_dir / "miot_config").exists() else []:
            cfg = _load_miot_dict(fp)
            tok = cfg.get("auth_info", {}).get("access_token")
            if tok:
                token = tok
                break

        for fp in (xm_dir / "miot_devices").glob("*.dict") if (xm_dir / "miot_devices").exists() else []:
            data = _load_miot_dict(fp)
            for did, v in data.items():
                if isinstance(v, dict) and "model" in v:
                    raw_devs[did] = v
        return token, raw_devs

    async def fetch_live_cloud_wifi_devices(self) -> dict[str, dict[str, Any]]:
        """Query Xiaomi Cloud live device_list_page for real-time BSSID, RSSI, and LAN IP."""
        token, raw_devs = self._load_xiaomi_cloud_files()
        if not token:
            return raw_devs
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer{token}",
            "X-Client-BizId": "haapi",
            "X-Client-AppId": "2882303761520251711",
        }
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                r = await client.post(
                    "https://ha.api.io.mi.com/app/v2/home/device_list_page",
                    headers=headers,
                    json={"getVirtualModel": False, "getHuamiDevices": 0},
                )
                if r.status_code == 200:
                    for item in r.json().get("result", {}).get("list", []):
                        did = str(item.get("did") or "")
                        if did in raw_devs:
                            raw_devs[did] = {
                                **raw_devs[did],
                                "name": item.get("name") or raw_devs[did].get("name"),
                                "online": bool(item.get("isOnline")),
                                "bssid": item.get("bssid") or raw_devs[did].get("bssid"),
                                "ssid": item.get("ssid") or raw_devs[did].get("ssid"),
                                "rssi": item.get("rssi"),
                                "local_ip": item.get("localip") or raw_devs[did].get("local_ip"),
                            }
        except Exception:
            pass
        return raw_devs

    async def _fetch_cloud_sensor_timestamps(
        self, sensor_dids: list[str], force: bool = False
    ) -> dict[str, dict[str, int]]:
        """Fetch real Xiaomi Cloud updateTime for BLE hygrometers (cached for 2 min)."""
        if not sensor_dids:
            return {}
        now = time.time()
        if not force and self._cloud_ts_cache and (now - self._cloud_ts_fetched_at) < 120:
            return self._cloud_ts_cache

        token, _ = self._load_xiaomi_cloud_files()
        if not token:
            return self._cloud_ts_cache

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer{token}",
            "X-Client-BizId": "haapi",
            "X-Client-AppId": "2882303761520251711",
        }
        # Fetch BOTH temperature (siid=2,piid=1) and humidity (siid=2,piid=2) updateTime
        params: list[dict[str, Any]] = []
        for did in sensor_dids:
            params.append({"did": did, "siid": 2, "piid": 1})
            params.append({"did": did, "siid": 2, "piid": 2})
        try:
            async with httpx.AsyncClient(timeout=12.0, trust_env=False) as client:
                r = await client.post(
                    "https://ha.api.io.mi.com/app/v2/miotspec/prop/get",
                    headers=headers,
                    json={"params": params},
                )
                if r.status_code == 200:
                    res = r.json().get("result", [])
                    timestamps: dict[str, dict[str, int]] = {}
                    for item in res:
                        did = item.get("did")
                        ut = item.get("updateTime")
                        piid = item.get("piid")
                        if did and ut and piid in (1, 2):
                            key = "temp" if piid == 1 else "hum"
                            timestamps.setdefault(did, {})[key] = int(ut)
                    self._cloud_ts_cache = timestamps
                    self._cloud_ts_fetched_at = now
        except Exception:
            pass
        return self._cloud_ts_cache

    def load_registries(self) -> dict[str, Any]:
        """Read HA .storage registries + Xiaomi raw metadata."""
        storage = self.ha_config_dir / ".storage"
        area_reg = _load_json(storage / "core.area_registry")
        dev_reg = _load_json(storage / "core.device_registry")
        ent_reg = _load_json(storage / "core.entity_registry")
        _, raw_devs = self._load_xiaomi_cloud_files()

        areas: dict[str, str] = {}
        for a in area_reg.get("data", {}).get("areas", []):
            areas[a["id"]] = a.get("name", "")

        devices: dict[str, dict[str, Any]] = {}
        for d in dev_reg.get("data", {}).get("devices", []):
            if d.get("disabled_by"):
                continue
            name = d.get("name_by_user") or d.get("name") or "未命名设备"
            model = d.get("model") or ""
            model_id = d.get("model_id") or ""
            full_model = model_id or model
            # Skip non-Xiaomi HA system entries
            if name in SYSTEM_IGNORE_NAMES or full_model in SYSTEM_IGNORE_MODELS:
                continue

            # Extract Xiaomi did and Midea appliance_id from identifiers
            xm_did = ""
            midea_id = ""
            for ident in d.get("identifiers") or []:
                if isinstance(ident, list) and len(ident) >= 2:
                    if ident[0] == "xiaomi_home":
                        raw_id = str(ident[1])
                        candidate = raw_id.split("_", 1)[1] if "_" in raw_id else raw_id
                        if candidate in raw_devs:
                            xm_did = candidate
                        elif candidate.startswith("blt_"):
                            dotted = candidate.replace("_", ".")
                            xm_did = dotted if dotted in raw_devs else candidate
                        else:
                            xm_did = candidate
                    elif ident[0] == "midea_ac_lan":
                        midea_id = str(ident[1])

            raw_meta = raw_devs.get(xm_did, {})
            area_name = areas.get(d.get("area_id") or "", "") or raw_meta.get("room_name", "")
            latest_name = raw_meta.get("name") or name
            # Exclude user-configured rooms/keywords if any
            if self.exclude_keywords and any(
                kw in area_name or kw in latest_name or kw in name for kw in self.exclude_keywords
            ):
                continue
            devices[d["id"]] = {
                "device_id": d["id"],
                "xm_did": xm_did,
                "midea_id": midea_id,
                "name": latest_name,
                "manufacturer": d.get("manufacturer") or "",
                "model": full_model or raw_meta.get("model", ""),
                "model_display": model or model_id,
                "room": area_name,
                "rssi": raw_meta.get("rssi"),
                "cloud_online": raw_meta.get("online"),
                "connect_type": raw_meta.get("connect_type"),
            }

        entity_to_device: dict[str, str] = {}
        for e in ent_reg.get("data", {}).get("entities", []):
            if e.get("disabled_by"):
                continue
            if e.get("device_id"):
                entity_to_device[e["entity_id"]] = e["device_id"]

        return {
            "areas": areas,
            "devices": devices,
            "entity_to_device": entity_to_device,
            "raw_devs": raw_devs,
        }

    async def get_enriched_snapshot(
        self, db_devices: dict[str, dict[str, Any]], force_cloud_ts: bool = False
    ) -> dict[str, Any]:
        """Combine HA live states + registries + Xiaomi Cloud timestamps + DB overrides."""
        states = await self.get_states()
        regs = self.load_registries()
        reg_devices = regs["devices"]
        entity_to_device = regs["entity_to_device"]

        # Fetch real Xiaomi Cloud timestamps for all hygrometers
        sensor_dids = [
            d["xm_did"]
            for d in reg_devices.values()
            if "sensor_ht" in d["model"].lower() and d["xm_did"]
        ]
        cloud_ts_map = await self._fetch_cloud_sensor_timestamps(sensor_dids, force=force_cloud_ts)

        now_dt = datetime.now(TZ)
        now_ts = int(now_dt.timestamp())

        device_entities: dict[str, list[dict[str, Any]]] = {}
        for s in states:
            did = entity_to_device.get(s["entity_id"])
            if did and did in reg_devices:
                device_entities.setdefault(did, []).append(s)

        climate_sensors: list[dict[str, Any]] = []
        switches: list[dict[str, Any]] = []
        gateways: list[dict[str, Any]] = []
        heaters: list[dict[str, Any]] = []
        all_devices_diag: list[dict[str, Any]] = []

        def _parse_float(ent: dict[str, Any] | None, ndigits: int = 1) -> float | None:
            if not ent:
                return None
            raw = ent.get("state")
            if raw in (None, "unknown", "unavailable", ""):
                return None
            try:
                return round(float(raw), ndigits)
            except ValueError:
                return None

        for did, dev in reg_devices.items():
            ents = device_entities.get(did, [])
            db_meta = db_devices.get(did, {})
            display_name = db_meta.get("custom_name") or dev["name"]
            inferred = infer_floor(dev["name"], dev["room"])
            floor = db_meta.get("floor") or inferred
            model_l = dev["model"].lower()
            has_ble, ble_reason = detect_ble_gateway(dev["model"], dev["name"])

            is_hygrometer = "sensor_ht" in model_l
            is_heater = any(e["entity_id"].endswith("_heating_level") for e in ents) or (
                "midea" in dev.get("manufacturer", "").lower()
                and any(e["entity_id"].startswith("climate.") for e in ents)
            )
            is_plug_or_switch = any(k in model_l for k in ("plug", "outlet", "ctrl_neutral", "ctrl_ln", "switch"))
            is_speaker = "wifispeaker" in model_l or "speaker" in model_l

            temp_ent = None
            hum_ent = None
            bat_ent = None
            power_ent = None
            energy_ent = None
            main_switches: list[dict[str, Any]] = []

            for e in ents:
                eid = e["entity_id"]
                domain = eid.split(".")[0]
                attrs = e.get("attributes", {})
                dc = attrs.get("device_class", "")
                unit = attrs.get("unit_of_measurement", "")
                fname = attrs.get("friendly_name", "")

                if domain == "sensor":
                    if is_hygrometer and (dc == "temperature" or "temperature" in eid):
                        temp_ent = e
                    elif is_hygrometer and (dc == "humidity" or "humidity" in eid):
                        hum_ent = e
                    elif dc == "battery" or "battery_level" in eid:
                        bat_ent = e
                    elif "electric_power" in eid:
                        power_ent = e
                    elif "power_consumption" in eid or (dc == "energy" and unit.lower() == "kwh"):
                        energy_ent = e
                elif domain == "switch" and is_plug_or_switch:
                    # Strictly pick main power relay switch (_on_p_2_1 or "开关 开关")
                    if eid.endswith("_on_p_2_1") or "开关 开关" in fname:
                        main_switches.append(e)

            if is_hygrometer:
                dtype = "climate_sensor"
            elif is_heater:
                dtype = "heater"
            elif is_plug_or_switch:
                dtype = "switch"
            elif is_speaker:
                dtype = "speaker"
            elif has_ble:
                dtype = "gateway"
            else:
                dtype = "other"

            if is_hygrometer:
                stamps = cloud_ts_map.get(dev["xm_did"], {})
                if isinstance(stamps, int):  # Legacy cloud responses only queried temperature.
                    stamps = {"temp": stamps}
                temp_ts = _measurement_ts(temp_ent, stamps.get("temp"), now_ts)
                hum_ts = _measurement_ts(hum_ent, stamps.get("hum"), now_ts)
                latest = max(temp_ts or 0, hum_ts or 0)
                age_min = (now_ts - latest) // 60 if latest else None
                last_updated_iso = datetime.fromtimestamp(latest, TZ).isoformat(timespec="seconds") if latest else None
                bat_val = _parse_float(bat_ent)
                if not latest:
                    is_online = False
                    signal_status = "offline"
                    signal_note = "暂无有效测量时间"
                elif now_ts - latest <= SENSOR_FRESH_SECONDS:
                    is_online = True
                    signal_status = "healthy"
                    signal_note = "实时上报正常"
                elif age_min <= 24 * 60:
                    is_online = True
                    signal_status = "stale"
                    signal_note = f"{age_min // 60} 小时未上报，信号偏弱"
                else:
                    is_online = False
                    signal_status = "offline"
                    days_ago = age_min // (24 * 60)
                    bat_hint = f"（电量仅 {int(bat_val)}%，大概率没电）" if (bat_val is not None and bat_val <= 15) else "（缺蓝牙网关或电池耗尽）"
                    signal_note = f"已断联 {days_ago} 天{bat_hint}"
            else:
                primary_ent = (main_switches[0] if main_switches else None) or (ents[0] if ents else None)
                primary_state = primary_ent.get("state") if primary_ent else "unknown"
                cloud_online = dev.get("cloud_online")
                is_online = (
                    bool(cloud_online)
                    if cloud_online is not None
                    else primary_state not in ("unavailable", "unknown", None)
                )
                age_min = None
                last_updated_iso = primary_ent.get("last_updated") if primary_ent else None
                if is_online:
                    rssi = dev.get("rssi")
                    if rssi is not None and rssi <= -75:
                        signal_status = "stale"
                        signal_note = f"在线，但 Wi-Fi 信号偏弱 ({rssi} dBm)"
                    else:
                        signal_status = "healthy"
                        signal_note = f"在线正常{f' ({rssi} dBm)' if rssi is not None else ''}"
                else:
                    signal_status = "offline"
                    signal_note = "离线 / 未通电"

            if is_hygrometer:
                # Retain last known values for offline cards, but never present a
                # stale metric as live just because the other metric is fresh.
                temp_live = temp_ts is not None and now_ts - temp_ts <= SENSOR_FRESH_SECONDS
                hum_live = hum_ts is not None and now_ts - hum_ts <= SENSOR_FRESH_SECONDS
                climate_sensors.append(
                    {
                        "device_id": did,
                        "xm_did": dev["xm_did"],
                        "name": dev["name"],
                        "display_name": display_name,
                        "floor": floor,
                        "room": dev["room"],
                        "model": dev["model"],
                        "temperature": _parse_float(temp_ent) if temp_live or signal_status != "healthy" else None,
                        "temperature_entity": temp_ent["entity_id"] if temp_ent else None,
                        "humidity": _parse_float(hum_ent) if hum_live or signal_status != "healthy" else None,
                        "humidity_entity": hum_ent["entity_id"] if hum_ent else None,
                        "battery": _parse_float(bat_ent),
                        "battery_entity": bat_ent["entity_id"] if bat_ent else None,
                        "online": is_online,
                        "signal_status": signal_status,
                        "signal_note": signal_note,
                        "age_minutes": age_min,
                        "last_updated": last_updated_iso,
                        "temperature_updated": datetime.fromtimestamp(temp_ts, TZ).isoformat(timespec="seconds") if temp_ts else None,
                        "humidity_updated": datetime.fromtimestamp(hum_ts, TZ).isoformat(timespec="seconds") if hum_ts else None,
                        "sort_order": db_meta.get("sort_order", 100),
                    }
                )

            if main_switches:
                for idx, se in enumerate(main_switches):
                    se_state = se.get("state", "unknown")
                    se_online = se_state not in ("unavailable", "unknown")
                    switches.append(
                        {
                            "entity_id": se["entity_id"],
                            "domain": "switch",
                            "device_id": did,
                            "name": dev["name"],
                            "display_name": display_name if len(main_switches) == 1 else f"{display_name} #{idx+1}",
                            "floor": floor,
                            "room": dev["room"],
                            "model": dev["model"],
                            "state": se_state,
                            "is_on": se_state == "on",
                            "online": se_online,
                            "power_w": _parse_float(power_ent, 1) if idx == 0 else None,
                            "energy_kwh": _parse_float(energy_ent, 2) if idx == 0 else None,
                            "has_ble_gateway": has_ble,
                            "rssi": dev.get("rssi"),
                            "sort_order": db_meta.get("sort_order", 100),
                        }
                    )

            if is_heater:
                byk = {e["entity_id"].split(".", 1)[1].split("_", 1)[-1]: e for e in ents}
                cl = next((e for e in ents if e["entity_id"].startswith("climate.")), None)
                pw = byk.get("power")
                lv = byk.get("heating_level")
                ct = byk.get("current_temperature")
                lk = byk.get("child_lock")
                cl_attrs = (cl or {}).get("attributes", {})
                pw_state = (pw or cl or {}).get("state")
                h_online = pw_state not in (None, "unavailable", "unknown")
                heaters.append(
                    {
                        "device_id": did,
                        "appliance_id": dev.get("midea_id") or None,
                        "display_name": display_name,
                        "floor": floor,
                        "model": dev["model"],
                        "online": h_online,
                        "is_on": (pw_state == "on") if pw else (cl or {}).get("state") == "heat",
                        "power_entity": pw["entity_id"] if pw else None,
                        "climate_entity": cl["entity_id"] if cl else None,
                        "level": _parse_float(lv),
                        "level_entity": lv["entity_id"] if lv else None,
                        "level_min": (lv or {}).get("attributes", {}).get("min", 1),
                        "level_max": (lv or {}).get("attributes", {}).get("max", 10),
                        "current_temperature": _parse_float(ct) if ct else cl_attrs.get("current_temperature"),
                        "target_temperature": cl_attrs.get("temperature"),
                        "min_temp": cl_attrs.get("min_temp", 5),
                        "max_temp": cl_attrs.get("max_temp", 35),
                        "child_lock": (lk or {}).get("state") == "locked",
                        "lock_entity": lk["entity_id"] if lk else None,
                    }
                )

            if has_ble:
                gateways.append(
                    {
                        "device_id": did,
                        "display_name": display_name,
                        "floor": floor,
                        "room": dev["room"],
                        "model": dev["model"],
                        "reason": ble_reason,
                        "online": is_online,
                        "rssi": dev.get("rssi"),
                    }
                )

            all_devices_diag.append(
                {
                    "device_id": did,
                    "name": dev["name"],
                    "display_name": display_name,
                    "floor": floor,
                    "room": dev["room"],
                    "model": dev["model"],
                    "device_type": dtype,
                    "has_ble_gateway": has_ble,
                    "ble_reason": ble_reason,
                    "online": is_online,
                    "signal_status": signal_status,
                    "signal_note": signal_note,
                    "age_minutes": age_min,
                    "last_updated": last_updated_iso,
                    "rssi": dev.get("rssi"),
                    "entity_count": len(ents),
                }
            )

        floor_rank = {"一楼": 1, "二楼": 2, "三楼": 3, "四楼": 4, "地下室": 5, "未分组": 9}
        climate_sensors.sort(key=lambda x: (floor_rank.get(x["floor"], 8), x["sort_order"], x["display_name"]))
        switches.sort(key=lambda x: (0 if x["online"] else 1, floor_rank.get(x["floor"], 8), x["sort_order"], x["display_name"]))
        gateways.sort(key=lambda x: (0 if x["online"] else 1, floor_rank.get(x["floor"], 8), x["display_name"]))
        all_devices_diag.sort(key=lambda x: (floor_rank.get(x["floor"], 8), x["device_type"], x["display_name"]))

        return {
            "timestamp": now_dt.isoformat(timespec="seconds"),
            "climate_sensors": climate_sensors,
            "switches": switches,
            "gateways": gateways,
            "heaters": heaters,
            "devices": all_devices_diag,
            "raw_entity_count": len(states),
        }
