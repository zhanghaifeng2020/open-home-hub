"""Interactive Demo Mode dataset for public preview website (?demo=1 or DEMO_MODE=1).

Allows visitors to explore a full realistic 3-floor smart home console — toggling switches,
adjusting heaters, viewing 24h/30d climate curves, FTTR router topology, and live-style
camera preview — before installing it for their own home.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")

# Mutable in-memory demo controls so visitors can click switches & heaters live
_DEMO_SWITCH_STATES: dict[str, bool] = {
    "switch.demo_1f_gateway": True,
    "switch.demo_1f_coffee": False,
    "switch.demo_2f_study": True,
    "switch.demo_3f_cam": True,
    "switch.demo_b1_dehumidifier": True,
    "switch.demo_b1_gateway": True,
}

_DEMO_HEATER_STATES: dict[str, dict[str, Any]] = {
    "demo_heater_1f": {"is_on": False, "current_temperature": 19.0, "target_temperature": 24.0, "heating_level": 6, "child_lock": False, "timer": None},
    "demo_heater_2f": {"is_on": True, "current_temperature": 22.0, "target_temperature": 26.0, "heating_level": 8, "child_lock": False, "timer": None},
    "demo_heater_3f": {"is_on": False, "current_temperature": 16.0, "target_temperature": 22.0, "heating_level": 5, "child_lock": True, "timer": None},
}


def demo_overview() -> dict[str, Any]:
    now = datetime.now(TZ)
    now_iso = now.isoformat(timespec="seconds")
    now_ts = int(now.timestamp())

    sensors = [
        {"device_id": "demo_s_3f", "name": "三楼书房", "display_name": "三楼书房", "floor": "三楼", "room": "三楼书房", "model": "miaomiaoce.sensor_ht.t1", "online": True, "stale": False, "signal_status": "healthy", "temperature": 16.8, "humidity": 58.0, "battery": 86, "last_updated": (now - timedelta(minutes=2)).isoformat(timespec="seconds"), "last_updated_ts": now_ts - 120},
        {"device_id": "demo_s_2f_s", "name": "二楼主卧", "display_name": "二楼主卧", "floor": "二楼", "room": "二楼主卧", "model": "miaomiaoce.sensor_ht.t2", "online": True, "stale": False, "signal_status": "healthy", "temperature": 21.4, "humidity": 52.0, "battery": 94, "last_updated": (now - timedelta(minutes=1)).isoformat(timespec="seconds"), "last_updated_ts": now_ts - 60},
        {"device_id": "demo_s_2f_n", "name": "二楼次卧", "display_name": "二楼次卧", "floor": "二楼", "room": "二楼次卧", "model": "miaomiaoce.sensor_ht.t1", "online": True, "stale": False, "signal_status": "healthy", "temperature": 19.1, "humidity": 56.0, "battery": 78, "last_updated": (now - timedelta(minutes=3)).isoformat(timespec="seconds"), "last_updated_ts": now_ts - 180},
        {"device_id": "demo_s_1f", "name": "一楼客厅", "display_name": "一楼客厅", "floor": "一楼", "room": "一楼客厅", "model": "miaomiaoce.sensor_ht.t1", "online": True, "stale": False, "signal_status": "healthy", "temperature": 20.2, "humidity": 54.0, "battery": 100, "last_updated": now_iso, "last_updated_ts": now_ts},
        {"device_id": "demo_s_b1", "name": "地下室影音厅", "display_name": "地下室影音厅", "floor": "地下室", "room": "地下室", "model": "miaomiaoce.sensor_ht.t2", "online": True, "stale": False, "signal_status": "healthy", "temperature": 18.6, "humidity": 51.0, "battery": 92, "last_updated": (now - timedelta(minutes=4)).isoformat(timespec="seconds"), "last_updated_ts": now_ts - 240},
    ]

    def _sw(eid: str, name: str, floor: str, power_on: float, kwh: float, ble: bool = True) -> dict[str, Any]:
        is_on = _DEMO_SWITCH_STATES.get(eid, False)
        return {
            "device_id": eid.replace("switch.", ""),
            "entity_id": eid,
            "domain": "switch",
            "name": name,
            "display_name": name,
            "floor": floor,
            "room": floor,
            "model": "cuco.plug.v3",
            "online": True,
            "is_on": is_on,
            "power_w": power_on if is_on else 0.0,
            "energy_kwh": kwh,
            "is_ble_gateway": ble,
            "rssi": -54,
            "timer": None,
        }

    switches = [
        _sw("switch.demo_1f_gateway", "一楼蓝牙网关插座", "一楼", 1.8, 12.4),
        _sw("switch.demo_1f_coffee", "一楼咖啡机插座", "一楼", 1180.0, 48.2),
        _sw("switch.demo_2f_study", "二楼书桌排插", "二楼", 64.5, 92.6),
        _sw("switch.demo_3f_cam", "三楼阳台监控电源", "三楼", 5.2, 18.1),
        _sw("switch.demo_b1_dehumidifier", "地下室除湿机", "地下室", 285.0, 156.8),
        _sw("switch.demo_b1_gateway", "地下室网关插座", "地下室", 1.4, 9.7),
    ]

    heaters = []
    heater_defs = [
        ("demo_heater_1f", "一楼客厅电暖器", "一楼"),
        ("demo_heater_2f", "二楼主卧电暖器", "二楼"),
        ("demo_heater_3f", "三楼书房电暖器", "三楼"),
    ]
    for did, name, floor in heater_defs:
        st = _DEMO_HEATER_STATES[did]
        timer = st["timer"]
        if st["is_on"] and timer is None:
            off_at = now_ts + 5400
            timer = {
                "active": True,
                "off_at_ts": off_at,
                "off_at": datetime.fromtimestamp(off_at, TZ).isoformat(timespec="seconds"),
                "remaining_sec": 5400,
                "duration_minutes": 120,
                "source": "auto_on",
                "retry_count": 0,
                "last_error": None,
            }
        heaters.append(
            {
                "device_id": did,
                "name": name,
                "display_name": name,
                "floor": floor,
                "room": floor,
                "model": "Midea HD22X000 (样板演示)",
                "online": True,
                "is_on": st["is_on"],
                "mode": "heat" if st["is_on"] else "off",
                "current_temperature": st["current_temperature"],
                "target_temperature": st["target_temperature"],
                "min_temp": 5.0,
                "max_temp": 35.0,
                "heating_level": st["heating_level"],
                "level_min": 1,
                "level_max": 10,
                "child_lock": st["child_lock"],
                "timer": timer if st["is_on"] else None,
                "entities": {"climate": f"climate.{did}", "power": f"switch.{did}_power"},
            }
        )

    gateways = [
        {"device_id": "demo_gw_1f", "display_name": "一楼蓝牙网关插座", "floor": "一楼", "online": True, "rssi": -49, "model": "cuco.plug.v3"},
        {"device_id": "demo_gw_2f", "display_name": "二楼小爱触屏音箱", "floor": "二楼", "online": True, "rssi": -56, "model": "xiaomi.wifispeaker.lx04"},
        {"device_id": "demo_gw_3f", "display_name": "三楼阳台监控电源", "floor": "三楼", "online": True, "rssi": -61, "model": "cuco.plug.v3"},
        {"device_id": "demo_gw_b1", "display_name": "地下室网关插座", "floor": "地下室", "online": True, "rssi": -52, "model": "cuco.plug.v3"},
    ]

    return {
        "configured": True,
        "demo_mode": True,
        "timestamp": now_iso,
        "climate_sensors": sensors,
        "switches": switches,
        "gateways": gateways,
        "heaters": heaters,
        "devices": sensors + switches + heaters,
        "raw_entity_count": 48,
        "switch_default_off_minutes": 0,
        "heater_default_off_minutes": 120,
        "heaters_known": [{"id": h["device_id"], "name": h["display_name"]} for h in heaters],
        "collector": {"last_sync": now_iso, "last_error": None, "records_written_session": 128},
        "db_stats": {
            "total_readings": 68420,
            "first_recorded_at": (now - timedelta(days=180)).isoformat(timespec="seconds"),
            "last_recorded_at": now_iso,
        },
    }


def demo_toggle_switch(entity_id: str, action: str) -> dict[str, Any]:
    cur = _DEMO_SWITCH_STATES.get(entity_id, False)
    if action == "on":
        nxt = True
    elif action == "off":
        nxt = False
    else:
        nxt = not cur
    _DEMO_SWITCH_STATES[entity_id] = nxt
    return {"ok": True, "entity_id": entity_id, "is_on": nxt, "demo": True}


def demo_control_heater(device_id: str, action: str, value: Any = None) -> dict[str, Any]:
    st = _DEMO_HEATER_STATES.get(device_id)
    if not st:
        return {"ok": False, "error": "demo heater not found"}
    if action == "power":
        st["is_on"] = value if isinstance(value, bool) else str(value).lower() in ("true", "1", "on")
        if not st["is_on"]:
            st["timer"] = None
    elif action == "temperature" and value is not None:
        st["target_temperature"] = max(5.0, min(35.0, float(value)))
    elif action == "level" and value is not None:
        st["heating_level"] = max(1, min(10, int(value)))
    elif action == "child_lock":
        st["child_lock"] = bool(value)
    return {"ok": True, "device_id": device_id, "state": st, "demo": True}


def demo_history_range(metric: str = "temperature", hours: int = 24) -> dict[str, Any]:
    now_ts = int(time.time())
    eff_hours = hours if hours > 0 else 24 * 30
    steps = min(96, max(24, eff_hours))
    interval = max(900, int((eff_hours * 3600) / steps))
    profiles = [
        ("demo_s_3f", "三楼书房", "三楼", 16.5 if metric == "temperature" else 58.0, 1.4),
        ("demo_s_2f_s", "二楼主卧", "二楼", 21.0 if metric == "temperature" else 52.0, 1.8),
        ("demo_s_2f_n", "二楼次卧", "二楼", 18.8 if metric == "temperature" else 56.0, 1.2),
        ("demo_s_1f", "一楼客厅", "一楼", 19.9 if metric == "temperature" else 54.0, 1.5),
        ("demo_s_b1", "地下室影音厅", "地下室", 18.5 if metric == "temperature" else 51.0, 0.5),
    ]
    rows: list[dict[str, Any]] = []
    for idx, (did, name, floor, base, amp) in enumerate(profiles):
        for i in range(steps):
            ts = now_ts - (steps - 1 - i) * interval
            wave = math.sin((i / max(1, steps)) * math.pi * 2 + idx * 0.7) * amp
            rows.append(
                {
                    "entity_id": f"sensor.{did}_{metric}",
                    "device_id": did,
                    "metric": metric,
                    "value": round(base + wave, 1),
                    "recorded_at": datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds"),
                    "ts": ts,
                    "display_name": name,
                    "floor": floor,
                }
            )
    rows.sort(key=lambda r: r["ts"])
    return {"metric": metric, "hours": hours, "rows": rows, "demo_mode": True}


def demo_history_daily(metric: str = "temperature", days: int = 30) -> dict[str, Any]:
    now = datetime.now(TZ)
    eff_days = min(days if days > 0 else 30, 30)
    summary: list[dict[str, Any]] = []
    sensors = [
        ("demo_s_1f", "一楼客厅", "一楼", 20.1 if metric == "temperature" else 54.0),
        ("demo_s_2f_s", "二楼主卧", "二楼", 21.3 if metric == "temperature" else 52.0),
        ("demo_s_3f", "三楼书房", "三楼", 16.8 if metric == "temperature" else 58.0),
        ("demo_s_b1", "地下室影音厅", "地下室", 18.5 if metric == "temperature" else 51.0),
    ]
    for d in range(eff_days):
        day_str = (now - timedelta(days=d)).strftime("%Y-%m-%d")
        for idx, (did, name, floor, base) in enumerate(sensors):
            delta = math.sin(d * 0.4 + idx) * 1.1
            avg_v = round(base + delta, 1)
            summary.append(
                {
                    "day": day_str,
                    "device_id": did,
                    "display_name": name,
                    "floor": floor,
                    "min_val": round(avg_v - 1.4, 1),
                    "max_val": round(avg_v + 1.5, 1),
                    "avg_val": avg_v,
                    "samples": 144,
                }
            )
    return {"metric": metric, "days": days, "summary": summary, "demo_mode": True}


def demo_diagnostics() -> dict[str, Any]:
    ov = demo_overview()
    sensors = ov["climate_sensors"]
    gateways = ov["gateways"]
    switches = ov["switches"]
    floors: dict[str, dict[str, Any]] = {}
    for s in sensors:
        s["signal_status"] = "healthy"
        floors.setdefault(s["floor"], {"sensors": [], "gateways": [], "switches": []})["sensors"].append(s)
    for g in gateways:
        floors.setdefault(g["floor"], {"sensors": [], "gateways": [], "switches": []})["gateways"].append(g)
    for sw in switches:
        floors.setdefault(sw["floor"], {"sensors": [], "gateways": [], "switches": []})["switches"].append(sw)
    return {
        "configured": True,
        "demo_mode": True,
        "summary": {
            "total_devices": len(ov["devices"]),
            "climate_sensor_count": len(sensors),
            "offline_sensor_count": 0,
            "switch_count": len(switches),
            "gateway_capable_count": len(gateways),
            "online_gateway_count": len(gateways),
        },
        "floors": floors,
        "offline_sensors": [],
        "gateways": gateways,
        "recommendations": ["样板间全部 5 台温湿度计均在线且覆盖 4 台蓝牙网关，信号健康！"],
        "all_devices": ov["devices"],
    }


def demo_cameras() -> dict[str, Any]:
    return {
        "configured": True,
        "demo_mode": True,
        "storage_nas": {"mounted": False, "enabled": False},
        "cameras": [
            {
                "id": "cam1",
                "name": "庭院入口监控 · Camera 01（样板演示）",
                "model": "海康威视 ISAPI / RTSP",
                "resolution": "1920×1080 (1080P)",
                "ip": "192.168.1.21 (示例地址)",
                "online": True,
                "snapshot_url": "/api/cameras/cam1/snapshot?demo=1",
                "mjpeg_url": "/api/cameras/cam1/snapshot?demo=1",
            }
        ],
    }


def demo_network() -> dict[str, Any]:
    now = datetime.now(TZ).isoformat(timespec="seconds")
    clients = [
        {"ip": "192.168.1.10", "mac": "AA:BB:CC:00:01:10", "display_name": "Mac Mini 中控主机", "default_name": "Mac-mini", "category": "personal", "kind_label": "个人设备", "is_self": True, "up_bps": 124000, "down_bps": 468000, "online_seconds": 864200, "attached_node_ip": "192.168.1.1", "attached_node": "地下室 · 主光猫", "wifi_freq": "有线", "is_wired": True, "access_port": "1", "link_speed_mbps": 1000, "rssi": None, "weak_signal": False, "access_label": "网线 LAN1"},
        {"ip": "192.168.1.15", "mac": "AA:BB:CC:00:01:15", "display_name": "iPhone 16 Pro", "default_name": "iPhone", "category": "personal", "kind_label": "个人设备", "is_self": False, "up_bps": 82000, "down_bps": 1920000, "online_seconds": 43200, "attached_node_ip": "192.168.1.2", "attached_node": "一楼客厅 · 从光猫", "wifi_freq": "5G", "is_wired": False, "link_speed_mbps": 1200, "rssi": -46, "weak_signal": False, "access_label": "5G"},
        {"ip": "192.168.1.18", "mac": "AA:BB:CC:00:01:18", "display_name": "iPad Pro", "default_name": "iPad", "category": "personal", "kind_label": "个人设备", "is_self": False, "up_bps": 45000, "down_bps": 640000, "online_seconds": 19800, "attached_node_ip": "192.168.1.3", "attached_node": "二楼主卧 · 从光猫", "wifi_freq": "5G", "is_wired": False, "link_speed_mbps": 866, "rssi": -41, "weak_signal": False, "access_label": "5G"},
        {"ip": "192.168.1.21", "mac": "AA:BB:CC:00:01:21", "display_name": "海康门前摄像头", "default_name": "Hikvision", "category": "smart_home", "kind_label": "智能家居", "is_self": False, "up_bps": 4200000, "down_bps": 32000, "online_seconds": 1240000, "attached_node_ip": "192.168.1.2", "attached_node": "一楼客厅 · 从光猫", "wifi_freq": "有线", "is_wired": True, "access_port": "2", "link_speed_mbps": 100, "rssi": None, "weak_signal": False, "access_label": "网线 LAN2"},
        {"ip": "192.168.1.31", "mac": "AA:BB:CC:00:01:31", "display_name": "一楼客厅电暖器", "default_name": "Midea-FB", "category": "smart_home", "kind_label": "智能家居", "is_self": False, "up_bps": 1200, "down_bps": 1600, "online_seconds": 540000, "attached_node_ip": "192.168.1.2", "attached_node": "一楼客厅 · 从光猫", "wifi_freq": "2.4G", "is_wired": False, "link_speed_mbps": 72, "rssi": -53, "weak_signal": False, "access_label": "2.4G"},
        {"ip": "192.168.1.32", "mac": "AA:BB:CC:00:01:32", "display_name": "二楼主卧电暖器", "default_name": "Midea-FB", "category": "smart_home", "kind_label": "智能家居", "is_self": False, "up_bps": 1500, "down_bps": 1900, "online_seconds": 540000, "attached_node_ip": "192.168.1.3", "attached_node": "二楼主卧 · 从光猫", "wifi_freq": "2.4G", "is_wired": False, "link_speed_mbps": 72, "rssi": -49, "weak_signal": False, "access_label": "2.4G"},
        {"ip": "192.168.1.41", "mac": "AA:BB:CC:00:01:41", "display_name": "三楼蓝牙网关插座", "default_name": "cuco-plug-v3", "category": "smart_home", "kind_label": "智能家居", "is_self": False, "up_bps": 800, "down_bps": 900, "online_seconds": 980000, "attached_node_ip": "192.168.1.4", "attached_node": "三楼书房 · 从光猫", "wifi_freq": "2.4G", "is_wired": False, "link_speed_mbps": 72, "rssi": -58, "weak_signal": False, "access_label": "2.4G"},
    ]
    by_ip: dict[str, list[dict[str, Any]]] = {}
    for cl in clients:
        by_ip.setdefault(cl["attached_node_ip"], []).append(cl)
    routers = [
        {"node_id": "master", "name": "地下室 · 主光猫", "floor": "地下室", "ip": "192.168.1.1", "mode": "FTTR 主光猫", "online": True, "latency_ms": 1.2, "attached_clients": by_ip.get("192.168.1.1", []), "attached_count": len(by_ip.get("192.168.1.1", []))},
        {"node_id": "sub1", "name": "一楼客厅 · 从光猫", "floor": "一楼", "ip": "192.168.1.2", "mode": "FTTR 光纤从光猫", "online": True, "latency_ms": 1.6, "attached_clients": by_ip.get("192.168.1.2", []), "attached_count": len(by_ip.get("192.168.1.2", []))},
        {"node_id": "sub2", "name": "二楼主卧 · 从光猫", "floor": "二楼", "ip": "192.168.1.3", "mode": "FTTR 光纤从光猫", "online": True, "latency_ms": 1.9, "attached_clients": by_ip.get("192.168.1.3", []), "attached_count": len(by_ip.get("192.168.1.3", []))},
        {"node_id": "sub3", "name": "三楼书房 · 从光猫", "floor": "三楼", "ip": "192.168.1.4", "mode": "FTTR 光纤从光猫", "online": True, "latency_ms": 2.1, "attached_clients": by_ip.get("192.168.1.4", []), "attached_count": len(by_ip.get("192.168.1.4", []))},
    ]
    return {
        "timestamp": now,
        "demo_mode": True,
        "local_ip": "192.168.1.10",
        "gateway_ip": "192.168.1.1",
        "subnet_mode": "本地主路由 (192.168.1.x)",
        "latency": {"master_optical_ms": 1.2, "broadband_gateway_ms": 1.4, "internet_dns_ms": 8.6, "internet_online": True},
        "routers": routers,
        "other_wifi_devices": [],
        "clients": clients,
        "client_summary": {
            "source": "huawei_v173_fttr",
            "source_label": "样板间演示 · FTTR 全拓扑实时同步",
            "fttr_topo_connected": True,
            "wan_connected": True,
            "wan_uptime_seconds": 864200,
            "total_up_bps": 4450000,
            "total_down_bps": 3060000,
            "counts": {"total": len(clients), "personal": 3, "smart_home": 4, "router": 0, "other": 0},
        },
        "lan_arp_count": len(clients),
        "lan_arp_devices": [],
    }


def demo_camera_svg() -> bytes:
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#1f2937"/>
      <stop offset="60%" stop-color="#334155"/>
      <stop offset="100%" stop-color="#1e293b"/>
    </linearGradient>
  </defs>
  <rect width="1280" height="720" fill="url(#sky)"/>
  <rect x="0" y="480" width="1280" height="240" fill="#18202c"/>
  <path d="M120 480 L380 310 L680 310 L920 480 Z" fill="#273244" stroke="#475569" stroke-width="2"/>
  <rect x="440" y="360" width="160" height="120" fill="#0f172a" stroke="#64748b" stroke-width="2"/>
  <rect x="470" y="385" width="44" height="44" fill="#f59e0b" opacity="0.72"/>
  <rect x="526" y="385" width="44" height="44" fill="#f59e0b" opacity="0.52"/>
  <circle cx="980" cy="180" r="36" fill="#fef3c7" opacity="0.22"/>
  <g font-family="-apple-system, BlinkMacSystemFont, sans-serif">
    <rect x="36" y="32" width="290" height="42" rx="8" fill="rgba(15,23,42,0.72)"/>
    <circle cx="58" cy="53" r="6" fill="#22c55e"/>
    <text x="74" y="59" fill="#f8fafc" font-size="18" font-weight="600">CAM 01 · 庭院入口（样板演示）</text>
    <rect x="948" y="32" width="296" height="42" rx="8" fill="rgba(15,23,42,0.72)"/>
    <text x="968" y="59" fill="#e2e8f0" font-size="18" font-family="monospace">{now_str}</text>
    <text x="640" y="650" text-anchor="middle" fill="#94a3b8" font-size="20">演示画面 · 安装到本地并填入自家海康摄像头 IP 与密码后将显示真实 1080p 监控流</text>
  </g>
</svg>"""
    return svg.encode("utf-8")
