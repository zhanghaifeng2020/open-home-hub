"""Atomic, merge-safe configuration store for Open Home Hub.

All user credentials live strictly inside git-ignored `app/data/config.json`.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"

DEFAULT_FLOORS = ["一楼", "二楼", "三楼", "地下室"]

DEFAULT_CONFIG: dict[str, Any] = {
    "setup_completed": False,
    "home_name": "全屋智能中控",
    "home_subtitle": "Smart Home Console",
    "floors": DEFAULT_FLOORS,
    "exclude_keywords": [],
    "family_password_sha256": "",
    # Module 1: Mi Home Direct OAuth2 (default, zero Docker/HA) + optional HA
    "mihome_auth": {},
    "ha_url": "http://127.0.0.1:8123",
    "ha_token": "",
    # Module 2: Midea Direct Cloud + LAN
    "midea_account": "",
    "midea_password": "",
    "midea_cloud": "美的美居",
    "midea_devices": [],
    # Module 3: Router / Huawei FTTR
    "router_url": "",
    "router_user": "",
    "router_pass": "",
    "router_nodes": [],
    # Module 4: Hikvision Camera
    "hik_name": "门前监控摄像头",
    "hik_http_url": "",
    "hik_rtsp_host": "",
    "hik_user": "",
    "hik_pass": "",
    "hik_channel": 101,
    # Module skip flags (user explicitly skipped a module they don't own)
    "skipped_modules": [],
}


def load_config() -> dict[str, Any]:
    cfg: dict[str, Any] = {**DEFAULT_CONFIG}
    if os.getenv("HA_URL"):
        cfg["ha_url"] = os.getenv("HA_URL", "").strip().rstrip("/")
    if os.getenv("HA_TOKEN"):
        cfg["ha_token"] = os.getenv("HA_TOKEN", "").strip()
    if os.getenv("FAMILY_PASSWORD_SHA256"):
        cfg["family_password_sha256"] = os.getenv("FAMILY_PASSWORD_SHA256", "").strip()

    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    if not isinstance(cfg.get("floors"), list) or not cfg["floors"]:
        cfg["floors"] = list(DEFAULT_FLOORS)
    if not isinstance(cfg.get("exclude_keywords"), list):
        cfg["exclude_keywords"] = []
    if not isinstance(cfg.get("midea_devices"), list):
        cfg["midea_devices"] = []
    if not isinstance(cfg.get("router_nodes"), list):
        cfg["router_nodes"] = []
    if not isinstance(cfg.get("skipped_modules"), list):
        cfg["skipped_modules"] = []
    if not isinstance(cfg.get("mihome_auth"), dict):
        cfg["mihome_auth"] = {}
    return cfg


def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    """Atomically merge `patch` into `config.json` without wiping unrelated fields."""
    current = load_config()
    for k, v in patch.items():
        current[k] = v
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)
    try:
        CONFIG_FILE.chmod(0o600)
    except OSError:
        pass
    return current


def hash_password(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def is_any_module_configured(cfg: dict[str, Any] | None = None) -> bool:
    c = cfg if cfg is not None else load_config()
    mi_direct_ok = bool((c.get("mihome_auth") or {}).get("access_token"))
    return bool(
        c.get("setup_completed")
        or mi_direct_ok
        or c.get("ha_token")
        or c.get("midea_devices")
        or (c.get("router_url") and c.get("router_user") and c.get("router_pass"))
        or (c.get("hik_http_url") and (c.get("hik_pass") or c.get("hik_auth")))
    )


def public_config_view(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a secret-free snapshot safe to send to the browser UI."""
    c = cfg if cfg is not None else load_config()
    mi_auth = c.get("mihome_auth") or {}
    mi_direct_ok = bool(mi_auth.get("access_token"))
    ha_ok = bool(c.get("ha_url") and c.get("ha_token"))
    midea_ok = bool(c.get("midea_devices"))
    router_ok = bool(c.get("router_url") and c.get("router_user") and c.get("router_pass"))
    cam_ok = bool(c.get("hik_http_url") and ((c.get("hik_user") and c.get("hik_pass")) or c.get("hik_auth")))
    return {
        "setup_completed": bool(c.get("setup_completed")),
        "any_configured": is_any_module_configured(c),
        "demo_mode_env": os.getenv("DEMO_MODE", "").strip().lower() in ("1", "true", "yes"),
        "home_name": c.get("home_name") or "全屋智能中控",
        "home_subtitle": c.get("home_subtitle") or "Smart Home Console",
        "floors": c.get("floors") or list(DEFAULT_FLOORS),
        "exclude_keywords": c.get("exclude_keywords") or [],
        "has_family_password": bool(c.get("family_password_sha256")),
        "modules": {
            "mihome": {
                "configured": mi_direct_ok or ha_ok,
                "mode": "direct" if mi_direct_ok else ("ha" if ha_ok else "none"),
                "direct_connected": mi_direct_ok,
                "nickname": mi_auth.get("nickname") or "",
                "cloud_server": mi_auth.get("cloud_server") or "cn",
                "ha_url": c.get("ha_url") or "http://127.0.0.1:8123",
                "has_token": bool(c.get("ha_token")),
            },
            "midea": {
                "configured": midea_ok,
                "account": c.get("midea_account") or "",
                "cloud": c.get("midea_cloud") or "美的美居",
                "has_password": bool(c.get("midea_password")),
                "device_count": len(c.get("midea_devices") or []),
                "devices": [
                    {
                        "id": str(d.get("id") or ""),
                        "name": d.get("name") or d.get("cloud_name") or "美的设备",
                        "ip": d.get("ip") or "",
                        "type": d.get("type") or "",
                        "online": bool(d.get("online", True)),
                    }
                    for d in (c.get("midea_devices") or [])
                    if isinstance(d, dict)
                ],
            },
            "router": {
                "configured": router_ok,
                "router_url": c.get("router_url") or "",
                "router_user": c.get("router_user") or "",
                "has_password": bool(c.get("router_pass")),
                "node_count": len(c.get("router_nodes") or []),
                "nodes": c.get("router_nodes") or [],
            },
            "camera": {
                "configured": cam_ok,
                "name": c.get("hik_name") or "门前监控摄像头",
                "http_url": c.get("hik_http_url") or "",
                "rtsp_host": c.get("hik_rtsp_host") or "",
                "user": c.get("hik_user") or "admin",
                "has_password": bool(c.get("hik_pass") or c.get("hik_auth")),
                "channel": int(c.get("hik_channel") or 101),
            },
        },
        "skipped_modules": c.get("skipped_modules") or [],
    }
