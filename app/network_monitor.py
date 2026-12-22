"""Whole-house network health, gateway latency, dynamic Huawei FTTR topology & live client monitor."""

from __future__ import annotations

import asyncio
import base64
import http.cookiejar
import json
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def _normalize_router_nodes(
    gw_ip: str,
    fttr_topo: dict[str, Any] | None,
    custom_nodes: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Build router node list dynamically from FTTR topology + optional user labels."""
    by_ip: dict[str, dict[str, str]] = {}
    for idx, n in enumerate(custom_nodes or []):
        if not isinstance(n, dict) or not n.get("ip"):
            continue
        ip = str(n["ip"]).strip()
        by_ip[ip] = {
            "node_id": str(n.get("node_id") or ("master" if ip == gw_ip else f"sub{idx}")),
            "name": str(n.get("name") or (f"主路由 ({ip})" if ip == gw_ip else f"子节点 ({ip})")),
            "floor": str(n.get("floor") or "全屋"),
            "ip": ip,
            "mode": str(n.get("mode") or ("主光猫 / 主路由" if ip == gw_ip else "FTTR 从光猫 / 子路由")),
            "lan_mac": normalize_mac(n.get("lan_mac") or n.get("mac")),
            "bssid_prefix": str(n.get("bssid_prefix") or "").upper(),
        }

    ap_meta = (fttr_topo or {}).get("ap_meta_by_ip") or {}
    sub_idx = 1
    for ip in sorted(ap_meta.keys(), key=_ip_sort_key):
        meta = ap_meta[ip]
        mac = normalize_mac(meta.get("mac"))
        if ip in by_ip:
            if mac and not by_ip[ip]["lan_mac"]:
                by_ip[ip]["lan_mac"] = mac
            continue
        is_master = ip == gw_ip or int(meta.get("level") or 0) == 0
        dev_type = str(meta.get("dev_type") or "").strip()
        if is_master:
            name = f"主光猫 ({ip})" if not dev_type else f"华为 {dev_type} 主光猫"
            mode = "FTTR 主光猫"
            node_id = "master"
        else:
            name = f"从光猫 / 子路由 #{sub_idx} ({ip})"
            mode = f"FTTR {dev_type}" if dev_type else "FTTR 从光猫 / 子路由"
            node_id = f"sub{sub_idx}"
            sub_idx += 1
        by_ip[ip] = {
            "node_id": node_id,
            "name": name,
            "floor": "全屋",
            "ip": ip,
            "mode": mode,
            "lan_mac": mac,
            "bssid_prefix": "",
        }

    if not by_ip and gw_ip:
        by_ip[gw_ip] = {
            "node_id": "master",
            "name": f"主路由 ({gw_ip})",
            "floor": "全屋",
            "ip": gw_ip,
            "mode": "家庭主路由 / 网关",
            "lan_mac": "",
            "bssid_prefix": "",
        }

    nodes = list(by_ip.values())
    nodes.sort(key=lambda r: (0 if r["ip"] == gw_ip else 1, _ip_sort_key(r["ip"])))
    return nodes


def normalize_mac(mac: str | None) -> str:
    if not mac:
        return ""
    raw = re.sub(r"[^0-9a-fA-F]", "", mac)
    if len(raw) == 12:
        return ":".join(raw[i : i + 2] for i in range(0, 12, 2)).upper()
    parts = [p.zfill(2) for p in mac.strip().split(":") if p]
    if len(parts) == 6:
        return ":".join(parts).upper()
    return mac.strip().upper()


def _ip_sort_key(ip: str) -> list[int]:
    try:
        return [int(p) for p in ip.split(".")]
    except Exception:
        return [999, 999, 999, 999]


def _derive_8080_base(router_url: str) -> str:
    parsed = urllib.parse.urlparse(router_url.strip())
    host = parsed.hostname or "192.168.1.1"
    scheme = parsed.scheme or "http"
    return f"{scheme}://{host}:8080"


def _parse_js_object_array(raw_js: str) -> list[dict[str, Any]]:
    """Parse Huawei getTopoInfo.asp JS object-literal array safely into Python dicts."""
    text = raw_js.strip().lstrip("\ufeff")
    if not text.startswith("["):
        return []
    # Quote unquoted JS identifier keys (only outside string literals)
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    esc = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch in "{,":
            out.append(ch)
            i += 1
            # Copy whitespace
            while i < n and text[i] in " \t\r\n":
                out.append(text[i])
                i += 1
            # Check for unquoted key followed by ':'
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", text[i:])
            if m:
                out.append(f'"{m.group(1)}":')
                i += m.end()
            continue
        out.append(ch)
        i += 1
    try:
        data = json.loads("".join(out))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _human_wifi_mode(mode: str, access_type: str) -> str:
    if access_type.lower() == "ethernet":
        return "网线"
    m = mode.lower()
    if "ax" in m:
        return "Wi-Fi 6"
    if "be" in m:
        return "Wi-Fi 7"
    if "ac" in m:
        return "Wi-Fi 5"
    if "n" in m or "bg" in m:
        return "Wi-Fi 4"
    return mode or "无线"


class _HuaweiRouterClient:
    """Thread-safe LuCI (80) session client for Huawei China Telecom V173 master gateway."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self._cj),
        )
        self._logged_in_for: tuple[str, str, str] | None = None
        self._mac_cache: dict[str, dict[str, Any]] = {}
        self._mac_cache_at: float = 0.0

    def _login(self, base_url: str, user: str, password: str) -> bool:
        self._cj.clear()
        data = urllib.parse.urlencode({"username": user, "psd": password}).encode("utf-8")
        req = urllib.request.Request(f"{base_url}/cgi-bin/luci", data=data, method="POST")
        with self._opener.open(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
        if "login_form" in body:
            self._logged_in_for = None
            return False
        self._logged_in_for = (base_url, user, password)
        return True

    def _get_json(self, base_url: str, path: str, user: str, password: str) -> dict[str, Any] | None:
        creds = (base_url, user, password)
        if self._logged_in_for != creds:
            if not self._login(base_url, user, password):
                return None

        for attempt in range(2):
            try:
                with self._opener.open(f"{base_url}{path}", timeout=5) as resp:
                    txt = resp.read().decode("utf-8", errors="ignore").strip()
                if txt.startswith("{"):
                    return json.loads(txt)
            except Exception:
                pass
            if attempt == 0:
                if not self._login(base_url, user, password):
                    return None
        return None

    def fetch_snapshot(self, router_url: str, user: str, password: str) -> dict[str, Any] | None:
        base_url = router_url.strip().rstrip("/")
        if not base_url or not user or not password:
            return None
        with self._lock:
            try:
                all_info = self._get_json(base_url, "/cgi-bin/luci/admin/allInfo", user, password)
                if not isinstance(all_info, dict):
                    return None

                now = time.monotonic()
                if not self._mac_cache or now - self._mac_cache_at > 25.0:
                    dev_pc = self._get_json(base_url, "/cgi-bin/luci/admin/device/devInfo?type=pc", user, password)
                    if isinstance(dev_pc, dict):
                        parsed: dict[str, dict[str, Any]] = {}
                        for v in dev_pc.values():
                            if isinstance(v, dict) and v.get("ip"):
                                parsed[str(v["ip"])] = {
                                    "mac": normalize_mac(v.get("mac")),
                                    "ipv6": "" if v.get("ipv6") in (None, "--") else str(v.get("ipv6")),
                                    "dev_type": str(v.get("type") or ""),
                                    "system": str(v.get("system") or ""),
                                }
                        if parsed:
                            self._mac_cache = parsed
                            self._mac_cache_at = now
                return {"all_info": all_info, "dev_meta": dict(self._mac_cache)}
            except Exception:
                return None


class _HuaweiFttrTopoClient:
    """Thread-safe Huawei 8080 native WebUI client for FTTR per-node STA topology."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self._cj),
        )
        self._logged_in_for: tuple[str, str, str] | None = None

    def _login(self, base_8080: str, user: str, password: str) -> bool:
        self._cj.clear()
        req_tok = urllib.request.Request(f"{base_8080}/asp/GetRandCount.asp", data=b"", method="POST")
        with self._opener.open(req_tok, timeout=5) as resp:
            tok = resp.read().decode("utf-8-sig", errors="ignore").strip()
        if not tok:
            self._logged_in_for = None
            return False

        body = urllib.parse.urlencode(
            {
                "UserName": user,
                "PassWord": base64.b64encode(password.encode("utf-8")).decode("ascii"),
                "Language": "chinese",
                "x.X_HW_Token": tok,
            }
        ).encode("utf-8")
        req_login = urllib.request.Request(
            f"{base_8080}/login.cgi",
            data=body,
            headers={
                "Cookie": "Cookie=body:Language:chinese:SubmitType=Login:id=-1",
                "Referer": f"{base_8080}/",
            },
            method="POST",
        )
        with self._opener.open(req_login, timeout=6) as resp:
            resp_html = resp.read().decode("utf-8", errors="ignore")
        has_sid = any(c.name == "Cookie" and "sid=" in c.value for c in self._cj)
        if not has_sid or "login.asp" in resp_html and "CustomApp" not in resp_html:
            self._logged_in_for = None
            return False
        self._logged_in_for = (base_8080, user, password)
        return True

    def fetch_fttr_topology(self, router_url: str, user: str, password: str) -> dict[str, Any] | None:
        if not router_url or not user or not password:
            return None
        base_8080 = _derive_8080_base(router_url)
        creds = (base_8080, user, password)
        with self._lock:
            try:
                if self._logged_in_for != creds:
                    if not self._login(base_8080, user, password):
                        return None

                raw = ""
                for attempt in range(2):
                    try:
                        with self._opener.open(f"{base_8080}/html/amp/wificoverinfo/getTopoInfo.asp", timeout=6) as resp:
                            raw = resp.read().decode("utf-8-sig", errors="ignore").strip()
                        if raw.startswith("[") and "APInst" in raw:
                            break
                    except Exception:
                        raw = ""
                    if attempt == 0:
                        if not self._login(base_8080, user, password):
                            return None

                nodes_tree = _parse_js_object_array(raw)
                if not nodes_tree:
                    return None

                by_mac: dict[str, dict[str, Any]] = {}
                by_ip: dict[str, dict[str, Any]] = {}
                ap_meta_by_ip: dict[str, dict[str, Any]] = {}

                def _walk(ap_list: list[dict[str, Any]]) -> None:
                    for ap in ap_list:
                        if not isinstance(ap, dict):
                            continue
                        ap_ip = str(ap.get("IP") or "").strip()
                        ap_mac = normalize_mac(ap.get("MAC"))
                        if ap_ip:
                            ap_meta_by_ip[ap_ip] = {
                                "ip": ap_ip,
                                "mac": ap_mac,
                                "dev_type": str(ap.get("DevType") or ""),
                                "speed_mbps": int(ap.get("SpeedInfo") or 0) if str(ap.get("SpeedInfo") or "").isdigit() else 0,
                                "level": int(ap.get("Level") or 0) if str(ap.get("Level") or "").isdigit() else 0,
                            }
                        for sta in ap.get("sub_sta") or []:
                            if not isinstance(sta, dict):
                                continue
                            sta_mac = normalize_mac(sta.get("MAC"))
                            sta_ip = str(sta.get("IP") or "").strip()
                            access_type = str(sta.get("AccessType") or "")
                            wifi_freq = str(sta.get("WifiFreq") or "").strip()
                            if access_type.lower() == "ethernet":
                                wifi_freq = "有线"
                            raw_rssi = str(sta.get("RSSI") or "0").strip()
                            rssi_int = int(raw_rssi) if raw_rssi.lstrip("-").isdigit() else 0
                            # Huawei wlancoverinfo.asp GetRssi(rssi): (rssi == 0) ? '--' : (rssi - 100)
                            rssi_dbm = (rssi_int - 100) if (rssi_int > 0 and access_type.lower() != "ethernet") else None
                            tx = int(sta.get("TX") or 0) if str(sta.get("TX") or "").isdigit() else 0
                            rx = int(sta.get("RX") or 0) if str(sta.get("RX") or "").isdigit() else 0
                            link_mbps = max(tx, rx)
                            entry = {
                                "parent_ip": ap_ip,
                                "parent_mac": ap_mac,
                                "mac": sta_mac,
                                "ip": sta_ip,
                                "hostname": str(sta.get("HostName") or "").strip(),
                                "access_type": access_type,
                                "access_port": str(sta.get("AccessPort") or "").strip(),
                                "wifi_freq": wifi_freq or ("有线" if access_type.lower() == "ethernet" else "无线"),
                                "wireless_mode": _human_wifi_mode(str(sta.get("WirelessMode") or ""), access_type),
                                "rssi_dbm": rssi_dbm,
                                "tx_mbps": tx,
                                "rx_mbps": rx,
                                "link_speed_mbps": link_mbps,
                                "online_seconds": int(sta.get("OnTime") or 0) if str(sta.get("OnTime") or "").isdigit() else 0,
                            }
                            if sta_mac:
                                by_mac[sta_mac] = entry
                            if sta_ip:
                                by_ip[sta_ip] = entry
                        sub = ap.get("sub")
                        if isinstance(sub, list) and sub:
                            _walk(sub)

                _walk(nodes_tree)
                return {"by_mac": by_mac, "by_ip": by_ip, "ap_meta_by_ip": ap_meta_by_ip}
            except Exception:
                return None


_huawei_client = _HuaweiRouterClient()
_huawei_topo_client = _HuaweiFttrTopoClient()


def _tcp_latency_ms(host: str, port: int, timeout: float = 1.5) -> float | None:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.perf_counter() - t0) * 1000, 1)
    except Exception:
        return None


def _ping_ms(host: str) -> float | None:
    try:
        proc = subprocess.run(
            ["ping", "-c", "1", "-W", "1000", host],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        m = re.search(r"time=([0-9.]+)", proc.stdout)
        if m:
            return round(float(m.group(1)), 1)
    except Exception:
        pass
    return None


def _get_local_net_info() -> dict[str, Any]:
    local_ip = None
    gateway_ip = None
    try:
        out = subprocess.check_output(["ifconfig"], text=True, timeout=2.0)
        for m in re.finditer(r"inet (192\.168\.\d+\.\d+)", out):
            local_ip = m.group(1)
            break
    except Exception:
        pass

    try:
        rt = subprocess.check_output(["netstat", "-rn", "-f", "inet"], text=True, timeout=2.0)
        for line in rt.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "default" and parts[1].startswith("192.168."):
                gateway_ip = parts[1]
                break
    except Exception:
        pass

    arp_entries: list[dict[str, str]] = []
    try:
        arp_out = subprocess.check_output(["arp", "-an"], text=True, timeout=2.0)
        for line in arp_out.splitlines():
            m = re.search(r"\((192\.168\.\d+\.\d+)\)\s+at\s+([0-9a-f:]+)", line, re.I)
            if m and "incomplete" not in line:
                ip = m.group(1)
                if not ip.endswith(".255"):
                    arp_entries.append({"ip": ip, "mac": normalize_mac(m.group(2))})
    except Exception:
        pass

    arp_entries.sort(key=lambda x: _ip_sort_key(x["ip"]))
    return {
        "local_ip": local_ip,
        "gateway_ip": gateway_ip,
        "subnet_mode": "电信云宽带 (192.168.71.x)" if (gateway_ip or "").startswith("192.168.71.") else "本地主路由 (192.168.1.x)",
        "arp_devices": arp_entries,
    }


def _probe_router_ms(ip: str) -> float | None:
    """Measure real reachability of a router node (ICMP ping, fallback TCP:80)."""
    ms = _ping_ms(ip)
    if ms is not None:
        return ms
    return _tcp_latency_ms(ip, 80, 1.0)


def detect_default_gateway() -> dict[str, Any]:
    """Quickly detect the current machine's LAN IP and default router gateway."""
    info = _get_local_net_info()
    gw = info.get("gateway_ip") or "192.168.1.1"
    return {
        "local_ip": info.get("local_ip") or "",
        "gateway_ip": gw,
        "router_url": f"http://{gw}",
    }


def test_router_connection(router_url: str, user: str, password: str) -> dict[str, Any]:
    """Synchronously test router connectivity, credentials, and auto-discover FTTR nodes."""
    raw = (router_url or "").strip().rstrip("/")
    if not raw:
        return {"ok": False, "error": "请输入主路由 / 光猫管理地址（例如 http://192.168.1.1）"}
    if not raw.startswith("http://") and not raw.startswith("https://"):
        raw = f"http://{raw}"
    parsed = urllib.parse.urlparse(raw)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        return {"ok": False, "error": "路由器地址格式不正确，请输入如 http://192.168.1.1"}
    if not (user or "").strip() or not (password or "").strip():
        return {"ok": False, "error": "请输入路由器管理员用户名和密码"}

    ms = _tcp_latency_ms(host, port, 2.5)
    if ms is None:
        return {"ok": False, "error": f"无法连接到 {host}:{port}，请确认路由器地址正确且与本机在同一局域网"}

    probe_luci = _HuaweiRouterClient()
    snap = probe_luci.fetch_snapshot(raw, user.strip(), password.strip())
    probe_topo = _HuaweiFttrTopoClient()
    topo = probe_topo.fetch_fttr_topology(raw, user.strip(), password.strip())

    if not snap and not topo:
        return {
            "ok": False,
            "error": f"已连上 {host}（{ms}ms），但管理员账号或密码验证失败（或该型号不支持华为 LuCI/FTTR 接口），请核对用户名和密码",
        }

    nodes = _normalize_router_nodes(host, topo, None)
    client_count = 0
    if snap and isinstance(snap.get("all_info"), dict):
        client_count = sum(1 for v in snap["all_info"].values() if isinstance(v, dict) and v.get("ip"))
    elif topo:
        client_count = len(topo.get("by_ip") or {})

    mode_label = "华为光猫 + FTTR 全拓扑" if topo else "华为光猫 LuCI"
    return {
        "ok": True,
        "router_url": raw,
        "latency_ms": ms,
        "mode": mode_label,
        "fttr_topo": bool(topo),
        "client_count": client_count,
        "nodes": nodes,
        "message": f"连接成功（{mode_label}，延迟 {ms}ms）！自动发现 {len(nodes)} 台路由节点、{client_count} 台在线终端",
    }


def _classify_client(
    ip: str,
    mac: str,
    brand: str,
    model: str,
    dev_name: str,
    dev_type: str,
    system: str,
    xiaomi_match: dict[str, Any] | None,
    midea_match: dict[str, Any] | None,
    router_by_ip: dict[str, dict[str, str]],
    router_by_mac: dict[str, dict[str, str]],
) -> tuple[str, str]:
    """Return (category, device_kind_label)."""
    if ip in router_by_ip or mac in router_by_mac or dev_type.upper() in ("ROUTER", "FTTRSUB"):
        return "router", "路由节点"
    if midea_match:
        return "smart_home", "美的家电"
    if xiaomi_match:
        return "smart_home", "米家设备"

    dt = dev_type.lower()
    sys_l = system.lower()
    m_l = f"{brand} {model} {dev_name}".lower()

    if "海康" in m_l or "ds-2cd" in m_l or "hs-afs" in m_l:
        return "smart_home", "安防 / NAS"
    if any(k in m_l for k in ("米家", "小米", "天猫", "领普", "chuangmi", "mijia", "tmall", "linp")):
        return "smart_home", "智能家居"
    if dt == "phone" or "iphone" in m_l or "手机" in m_l:
        return "personal", "手机"
    if dt == "pad" or "ipad" in m_l:
        return "personal", "平板"
    if dt == "pc" and (sys_l in ("ios", "macos", "windows", "linux") or any(k in m_l for k in ("mac", "苹果", "pc", "windows", "laptop"))):
        return "personal", "电脑"
    if dt == "smtdev":
        return "smart_home", "智能设备"
    if any(k in m_l for k in ("apple", "苹果", "mac", "huawei", "oppo", "vivo", "android")):
        return "personal", "个人设备"
    return "other", "网络设备"


def _build_clients_list(
    router_snap: dict[str, Any] | None,
    fttr_topo: dict[str, Any] | None,
    arp_devices: list[dict[str, str]],
    local_ip: str | None,
    xiaomi_by_ip: dict[str, dict[str, Any]],
    midea_by_ip: dict[str, dict[str, Any]],
    router_nodes: list[dict[str, str]],
    gw_ip: str,
    lan_aliases: dict[str, str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    router_by_ip = {r["ip"]: r for r in router_nodes if r.get("ip")}
    router_by_mac = {r["lan_mac"].upper(): r for r in router_nodes if r.get("lan_mac")}
    arp_by_ip = {a["ip"]: a["mac"] for a in arp_devices}
    topo_by_mac = (fttr_topo or {}).get("by_mac") or {}
    topo_by_ip = (fttr_topo or {}).get("by_ip") or {}
    clients: list[dict[str, Any]] = []

    if router_snap and isinstance(router_snap.get("all_info"), dict):
        all_info = router_snap["all_info"]
        dev_meta = router_snap.get("dev_meta") or {}

        for key, item in all_info.items():
            if not isinstance(item, dict) or not item.get("ip"):
                continue
            ip = str(item["ip"]).strip()
            meta = dev_meta.get(ip, {})
            topo_sta = topo_by_ip.get(ip)
            mac = meta.get("mac") or (topo_sta or {}).get("mac") or arp_by_ip.get(ip) or ""
            if not topo_sta and mac:
                topo_sta = topo_by_mac.get(mac)

            brand = str(item.get("brand") or "").strip()
            model = str(item.get("model") or "").strip()
            dev_name = str(item.get("devName") or "").strip() or (topo_sta or {}).get("hostname", "")
            dev_type = meta.get("dev_type") or str(item.get("type") or "")
            system = meta.get("system") or ""
            ipv6 = meta.get("ipv6") or ""
            up_bps = int(item.get("upSpeed") or 0)
            down_bps = int(item.get("downSpeed") or 0)
            online_sec = int(item.get("onlineTime") or 0) or int((topo_sta or {}).get("online_seconds") or 0)
            direct_master_wifi = key.startswith("wifi")

            xm = xiaomi_by_ip.get(ip)
            md = midea_by_ip.get(ip)
            rt = router_by_ip.get(ip) or router_by_mac.get(mac)

            category, kind_label = _classify_client(
                ip, mac, brand, model, dev_name, dev_type, system, xm, md, router_by_ip, router_by_mac
            )

            # Determine best human-readable default name
            if rt:
                default_name = rt["name"]
            elif xm:
                default_name = xm["name"]
            elif md:
                default_name = f"美的电暖器 · {md.get('cloud_name') or md.get('floor') or ''}".strip(" ·")
            elif model:
                default_name = model
            elif dev_name:
                default_name = dev_name
            elif brand:
                default_name = f"{brand}设备"
            else:
                default_name = f"设备 {ip.split('.')[-1]}"

            custom_alias = lan_aliases.get(mac) if mac else None
            display_name = custom_alias or default_name

            sub_parts: list[str] = []
            if custom_alias and default_name != custom_alias:
                sub_parts.append(default_name)
            elif model and model != display_name:
                sub_parts.append(model)
            elif brand and brand not in display_name:
                sub_parts.append(brand)
            if dev_name and dev_name not in display_name and dev_name not in " ".join(sub_parts):
                if not dev_name.lower().startswith("chuangmi-plug"):
                    sub_parts.append(dev_name)
            subtitle = " · ".join(sub_parts)

            # Exact FTTR node attachment: prefer real 8080 getTopoInfo.asp parent_ip, fallback to Xiaomi BSSID
            attached_node_ip: str | None = None
            attached_node: str | None = None
            wifi_freq = ""
            wireless_mode = ""
            access_type = ""
            access_port = ""
            link_speed_mbps = 0
            rssi: int | None = None

            if topo_sta:
                attached_node_ip = topo_sta.get("parent_ip") or None
                if attached_node_ip and attached_node_ip in router_by_ip:
                    attached_node = router_by_ip[attached_node_ip]["name"]
                elif attached_node_ip:
                    attached_node = f"光猫 ({attached_node_ip})"
                wifi_freq = topo_sta.get("wifi_freq") or ""
                wireless_mode = topo_sta.get("wireless_mode") or ""
                access_type = topo_sta.get("access_type") or ""
                access_port = topo_sta.get("access_port") or ""
                link_speed_mbps = int(topo_sta.get("link_speed_mbps") or 0)
                rssi = topo_sta.get("rssi_dbm")
            elif xm:
                rssi = xm.get("rssi")
                bssid = xm.get("bssid") or ""
                for r in router_nodes:
                    pref = (r.get("bssid_prefix") or "").upper()
                    if pref and bssid.startswith(pref):
                        attached_node_ip = r["ip"]
                        attached_node = r["name"]
                        break
                wifi_freq = "2.4G"
                access_type = "Wireless"
            elif direct_master_wifi and gw_ip in router_by_ip:
                attached_node_ip = gw_ip
                attached_node = router_by_ip[gw_ip]["name"]
                access_type = "Wireless"

            is_wired = access_type.lower() == "ethernet"
            weak_signal = (not is_wired) and (rssi is not None) and (rssi <= -70)

            clients.append(
                {
                    "ip": ip,
                    "mac": mac,
                    "display_name": display_name,
                    "default_name": default_name,
                    "custom_alias": custom_alias,
                    "subtitle": subtitle,
                    "brand": brand,
                    "model": model,
                    "hostname": dev_name,
                    "category": category,
                    "kind_label": kind_label,
                    "system": system,
                    "ipv6": bool(ipv6),
                    "is_self": bool(local_ip and ip == local_ip),
                    "up_bps": up_bps,
                    "down_bps": down_bps,
                    "online_seconds": online_sec,
                    "attached_node_ip": attached_node_ip,
                    "attached_node": attached_node,
                    "wifi_freq": wifi_freq,
                    "wireless_mode": wireless_mode,
                    "is_wired": is_wired,
                    "access_port": access_port,
                    "link_speed_mbps": link_speed_mbps,
                    "rssi": rssi,
                    "weak_signal": weak_signal,
                    "access_label": (
                        "光纤 / 网线级联"
                        if category == "router"
                        else (f"网线 LAN{access_port}" if is_wired and access_port else (wifi_freq or "FTTR 全屋网络"))
                    ),
                }
            )

        cat_rank = {"personal": 0, "smart_home": 1, "other": 2, "router": 3}
        clients.sort(
            key=lambda c: (
                cat_rank.get(c["category"], 2),
                -(c["up_bps"] + c["down_bps"]),
                _ip_sort_key(c["ip"]),
            )
        )

        counts = {
            "total": len(clients),
            "personal": sum(1 for c in clients if c["category"] == "personal"),
            "smart_home": sum(1 for c in clients if c["category"] == "smart_home"),
            "router": sum(1 for c in clients if c["category"] == "router"),
            "other": sum(1 for c in clients if c["category"] == "other"),
        }
        summary = {
            "source": "huawei_v173_fttr" if fttr_topo else "huawei_v173",
            "source_label": "华为 V173 主光猫 + FTTR 全拓扑实时同步" if fttr_topo else "华为 V173 主光猫实时同步",
            "fttr_topo_connected": bool(fttr_topo),
            "wan_connected": str(all_info.get("wanConnect") or "").upper() == "CONNECTED",
            "wan_uptime_seconds": int(all_info.get("wanUpTime") or 0),
            "total_up_bps": int(all_info.get("tWUp") or 0) + int(all_info.get("tWlUp") or 0),
            "total_down_bps": int(all_info.get("tWDown") or 0) + int(all_info.get("tWlDown") or 0),
            "counts": counts,
        }
        return clients, summary

    # Fallback: build minimal client rows from local ARP table
    for a in arp_devices:
        ip = a["ip"]
        mac = a["mac"]
        xm = xiaomi_by_ip.get(ip)
        md = midea_by_ip.get(ip)
        rt = router_by_ip.get(ip) or router_by_mac.get(mac)
        category, kind_label = _classify_client(ip, mac, "", "", "", "", "", xm, md, router_by_ip, router_by_mac)
        default_name = (
            rt["name"]
            if rt
            else (xm["name"] if xm else (f"美的电暖器 · {md.get('cloud_name') or ''}".strip(" ·") if md else f"设备 {ip.split('.')[-1]}"))
        )
        custom_alias = lan_aliases.get(mac) if mac else None
        clients.append(
            {
                "ip": ip,
                "mac": mac,
                "display_name": custom_alias or default_name,
                "default_name": default_name,
                "custom_alias": custom_alias,
                "subtitle": default_name if custom_alias else "",
                "brand": "",
                "model": "",
                "hostname": "",
                "category": category,
                "kind_label": kind_label,
                "system": "",
                "ipv6": False,
                "is_self": bool(local_ip and ip == local_ip),
                "up_bps": 0,
                "down_bps": 0,
                "online_seconds": 0,
                "attached_node_ip": None,
                "attached_node": None,
                "wifi_freq": "",
                "wireless_mode": "",
                "is_wired": False,
                "access_port": "",
                "link_speed_mbps": 0,
                "rssi": xm.get("rssi") if xm else None,
                "weak_signal": False,
                "access_label": "局域网 ARP",
            }
        )
    summary = {
        "source": "arp_fallback",
        "source_label": "本机 ARP 缓存（未连主光猫）",
        "fttr_topo_connected": False,
        "wan_connected": None,
        "wan_uptime_seconds": 0,
        "total_up_bps": 0,
        "total_down_bps": 0,
        "counts": {
            "total": len(clients),
            "personal": sum(1 for c in clients if c["category"] == "personal"),
            "smart_home": sum(1 for c in clients if c["category"] == "smart_home"),
            "router": sum(1 for c in clients if c["category"] == "router"),
            "other": sum(1 for c in clients if c["category"] == "other"),
        },
    }
    return clients, summary


async def collect_network_status(
    raw_xiaomi_devs: dict[str, dict[str, Any]],
    router_cfg: dict[str, Any] | None = None,
    midea_appliances: list[dict[str, Any]] | None = None,
    lan_aliases: dict[str, str] | None = None,
    exclude_keywords: list[str] | None = None,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    net_info = await loop.run_in_executor(None, _get_local_net_info)
    r_url = str((router_cfg or {}).get("router_url") or "").strip()
    r_user = str((router_cfg or {}).get("router_user") or "").strip()
    r_pass = str((router_cfg or {}).get("router_pass") or "").strip()
    custom_nodes = (router_cfg or {}).get("router_nodes") or []
    parsed_r = urllib.parse.urlparse(r_url) if r_url else None
    gw_ip = (parsed_r.hostname if parsed_r and parsed_r.hostname else None) or net_info["gateway_ip"] or "192.168.1.1"
    has_router_creds = bool(r_url and r_user and r_pass)

    base_tasks: list[Any] = [
        loop.run_in_executor(None, _tcp_latency_ms, gw_ip, 80, 1.8),
        loop.run_in_executor(None, _ping_ms, gw_ip),
        loop.run_in_executor(None, _tcp_latency_ms, "www.baidu.com", 443, 2.5),
        loop.run_in_executor(None, _huawei_client.fetch_snapshot, r_url, r_user, r_pass)
        if has_router_creds
        else asyncio.sleep(0, result=None),
        loop.run_in_executor(None, _huawei_topo_client.fetch_fttr_topology, r_url, r_user, r_pass)
        if has_router_creds
        else asyncio.sleep(0, result=None),
    ]
    master_ms, gw_ms, internet_ms, router_snap, fttr_topo = await asyncio.gather(*base_tasks)

    router_nodes = _normalize_router_nodes(gw_ip, fttr_topo, custom_nodes)
    router_latencies = await asyncio.gather(
        *[loop.run_in_executor(None, _probe_router_ms, r["ip"]) for r in router_nodes]
    )

    excl = [k.strip() for k in (exclude_keywords or []) if str(k).strip()]
    wifi_clients: list[dict[str, Any]] = []
    xiaomi_by_ip: dict[str, dict[str, Any]] = {}
    for did, d in raw_xiaomi_devs.items():
        if excl and any(kw in (d.get("room_name") or "") or kw in (d.get("name") or "") for kw in excl):
            continue
        if d.get("connect_type") == 0 and d.get("online"):
            entry = {
                "name": d.get("name") or did,
                "ssid": d.get("ssid") or "",
                "bssid": (d.get("bssid") or "").upper(),
                "rssi": d.get("rssi"),
                "local_ip": d.get("local_ip") or "",
                "model": d.get("model") or "",
            }
            wifi_clients.append(entry)
            if entry["local_ip"]:
                xiaomi_by_ip[entry["local_ip"]] = entry

    midea_by_ip = {
        str(m["ip"]).strip(): m
        for m in (midea_appliances or [])
        if isinstance(m, dict) and m.get("ip")
    }

    clients, client_summary = _build_clients_list(
        router_snap=router_snap,
        fttr_topo=fttr_topo,
        arp_devices=net_info["arp_devices"],
        local_ip=net_info["local_ip"],
        xiaomi_by_ip=xiaomi_by_ip,
        midea_by_ip=midea_by_ip,
        router_nodes=router_nodes,
        gw_ip=gw_ip,
        lan_aliases=lan_aliases or {},
    )

    clients_by_router_ip: dict[str, list[dict[str, Any]]] = {}
    for c in clients:
        if c["category"] == "router":
            continue
        rip = c.get("attached_node_ip")
        if rip:
            clients_by_router_ip.setdefault(rip, []).append(c)

    cat_order = {"personal": 0, "smart_home": 1, "other": 2}
    nodes: list[dict[str, Any]] = []
    unmatched_wifi: list[dict[str, Any]] = []
    matched_names: set[str] = set()

    for r, r_ms in zip(router_nodes, router_latencies):
        pref = (r.get("bssid_prefix") or "").upper()
        attached_xm = [c for c in wifi_clients if pref and c["bssid"].startswith(pref)]
        for c in attached_xm:
            matched_names.add(c["name"])
        attached_xm.sort(key=lambda x: -(x["rssi"] if x["rssi"] is not None else -99))

        attached_all = clients_by_router_ip.get(r["ip"], [])
        attached_all.sort(
            key=lambda x: (
                cat_order.get(x["category"], 2),
                1 if x.get("is_wired") else 0,
                -(x["rssi"] if x.get("rssi") is not None else -99),
                _ip_sort_key(x["ip"]),
            )
        )

        is_master = r["ip"] == gw_ip
        eff_ms = (master_ms if master_ms is not None else r_ms) if is_master else r_ms
        node_online = eff_ms is not None
        nodes.append(
            {
                **r,
                "online": node_online,
                "latency_ms": eff_ms,
                "attached_clients": attached_all,
                "attached_xiaomi": attached_xm,
                "attached_count": len(attached_all) if attached_all else len(attached_xm),
            }
        )

    for c in wifi_clients:
        if c["name"] not in matched_names:
            unmatched_wifi.append(c)

    return {
        "timestamp": datetime.now(TZ).isoformat(timespec="seconds"),
        "local_ip": net_info["local_ip"],
        "gateway_ip": gw_ip,
        "subnet_mode": net_info["subnet_mode"],
        "latency": {
            "master_optical_ms": master_ms,
            "broadband_gateway_ms": gw_ms,
            "internet_dns_ms": internet_ms,
            "internet_online": internet_ms is not None,
        },
        "routers": nodes,
        "other_wifi_devices": unmatched_wifi,
        "clients": clients,
        "client_summary": client_summary,
        "lan_arp_count": len(net_info["arp_devices"]),
        "lan_arp_devices": net_info["arp_devices"],
    }
