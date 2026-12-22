"""Direct Midea Cloud discovery & local LAN control via `midea-local` (no HA plugin required).

Allows users to simply enter their 美的美居 account + password in the Setup Wizard:
1. Logs into Midea Cloud and fetches appliance list + V3 LAN token/key.
2. Broadcasts UDP LAN discovery to find local IPs on the current subnet.
3. Polls and controls Midea 0xFB electric heaters directly over local TCP:6444.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from ble_models import infer_floor

try:
    import aiohttp
    from midealocal.cloud import get_midea_cloud
    from midealocal.device import ProtocolVersion
    from midealocal.devices import device_selector
    from midealocal.discover import discover as midea_udp_discover

    MIDEA_AVAILABLE = True
except Exception:
    MIDEA_AVAILABLE = False


def _device_id_for(appliance_id: int | str) -> str:
    return hashlib.md5(f"midea_direct_{appliance_id}".encode()).hexdigest()


def _discover_lan_sync() -> dict[int, dict[str, Any]]:
    """Run midealocal UDP discovery on a standard asyncio event loop.

    uvicorn runs on uvloop, which raises NotImplementedError for loop.sock_sendto().
    Running asyncio.run() in a worker thread guarantees a SelectorEventLoop.
    """
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        raw = loop.run_until_complete(midea_udp_discover())
        return {int(k): v for k, v in raw.items()} if isinstance(raw, dict) else {}
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def test_and_discover_midea(
    account: str,
    password: str,
    cloud_name: str = "美的美居",
) -> dict[str, Any]:
    """Authenticate against Midea Cloud, discover LAN devices, and return structured results."""
    if not MIDEA_AVAILABLE:
        return {"ok": False, "error": "本机未安装 midea-local 依赖，请运行 pip install midea-local"}
    acc = (account or "").strip()
    pwd = (password or "").strip()
    if not acc or not pwd:
        return {"ok": False, "error": "请输入美的美居账号（手机号/邮箱）和密码"}

    try:
        async with aiohttp.ClientSession() as session:
            cloud = get_midea_cloud(cloud_name, session, acc, pwd)
            logged_in = await cloud.login()
            if not logged_in:
                return {"ok": False, "error": "美的美居账号或密码错误，请核对后重新输入"}

            homes = await cloud.list_home()
            if not homes:
                return {"ok": True, "devices": [], "message": "登录成功，但该账号下未找到任何家庭或设备"}

            # Run UDP LAN discovery in a standard asyncio loop thread (uvloop lacks sock_sendto)
            lan_found: dict[int, dict[str, Any]] = {}
            try:
                loop = asyncio.get_running_loop()
                lan_found = await loop.run_in_executor(None, _discover_lan_sync)
            except Exception:
                lan_found = {}

            discovered: list[dict[str, Any]] = []
            seen_ids: set[int] = set()

            for home_id in homes.keys():
                appliances = await cloud.list_appliances(home_id)
                if not isinstance(appliances, dict):
                    continue
                for aid_raw, info in appliances.items():
                    aid = int(aid_raw)
                    if aid in seen_ids:
                        continue
                    seen_ids.add(aid)

                    name = str(info.get("name") or f"美的设备 {aid}").strip()
                    dev_type = int(info.get("type") or 0)
                    sn = str(info.get("sn") or "")
                    lan = lan_found.get(aid) or {}
                    ip = str(lan.get("ip_address") or "")
                    port = int(lan.get("port") or 6444)
                    protocol = int(lan.get("protocol") or 3)
                    subtype = int(lan.get("subtype") or 0)

                    token = ""
                    key = ""
                    lan_online = False
                    candidate_keys: list[tuple[str, str]] = []
                    try:
                        keys = await cloud.get_cloud_keys(aid)
                        if isinstance(keys, dict) and keys:
                            seen_vers: set[Any] = set()
                            for ver in (1, 2, *keys.keys()):
                                if ver in seen_vers or ver not in keys or not isinstance(keys[ver], dict):
                                    continue
                                seen_vers.add(ver)
                                t = str(keys[ver].get("token") or "")
                                k = str(keys[ver].get("key") or "")
                                if t and k:
                                    candidate_keys.append((t, k))
                    except Exception:
                        pass

                    # Verify LAN connectivity trying each cloud key version until one authenticates
                    if candidate_keys:
                        token, key = candidate_keys[0]
                    if ip and candidate_keys and dev_type:
                        for cand_token, cand_key in candidate_keys:
                            dev = None
                            try:
                                dev = device_selector(
                                    name=name,
                                    device_id=aid,
                                    device_type=dev_type,
                                    ip_address=ip,
                                    port=port,
                                    token=cand_token,
                                    key=cand_key,
                                    device_protocol=ProtocolVersion.V3 if protocol == 3 else ProtocolVersion.V2,
                                    model=str(lan.get("model") or info.get("model_number") or ""),
                                    subtype=subtype,
                                )
                                connected = await asyncio.wait_for(dev.connect(check_protocol=True), timeout=4.5)
                                if connected:
                                    token, key = cand_token, cand_key
                                    lan_online = True
                                    break
                            except Exception:
                                pass
                            finally:
                                if dev is not None:
                                    try:
                                        await dev.close_socket()
                                    except Exception:
                                        pass

                    discovered.append(
                        {
                            "id": str(aid),
                            "device_id": _device_id_for(aid),
                            "name": name,
                            "cloud_name": name,
                            "type": hex(dev_type),
                            "type_int": dev_type,
                            "subtype": subtype,
                            "protocol": protocol,
                            "ip": ip,
                            "port": port,
                            "token": token,
                            "key": key,
                            "sn": sn,
                            "online": lan_online,
                            "floor": infer_floor(name, ""),
                        }
                    )

            online_cnt = sum(1 for d in discovered if d["online"])
            msg = (
                f"登录成功！发现 {len(discovered)} 台美的设备（{online_cnt} 台局域网在线直连）"
                if discovered
                else "美的美居账号验证通过，但名下暂未绑定设备"
            )
            return {"ok": True, "devices": discovered, "message": msg}
    except Exception as exc:
        err_text = str(exc)
        if any(k in err_text.lower() for k in ("password", "login", "auth", "10004", "3106", "account")):
            return {"ok": False, "error": f"美的美居登录失败，请检查账号和密码: {err_text}"}
        return {"ok": False, "error": f"连接美的美居服务失败: {err_text}"}


async def poll_direct_heaters(
    midea_devices: list[dict[str, Any]],
    db_devices: dict[str, dict[str, Any]],
    existing_midea_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Poll configured Midea 0xFB heaters directly over LAN (skipping any already managed by HA)."""
    if not MIDEA_AVAILABLE or not midea_devices:
        return []
    skip_ids = existing_midea_ids or set()
    results: list[dict[str, Any]] = []

    async def _poll_one(d: dict[str, Any]) -> dict[str, Any] | None:
        aid_str = str(d.get("id") or "")
        if not aid_str or aid_str in skip_ids:
            return None
        type_int = int(d.get("type_int") or (int(str(d.get("type", "0")), 16) if str(d.get("type", "")).startswith("0x") else 0))
        if type_int != 0xFB:
            return None

        did = d.get("device_id") or _device_id_for(aid_str)
        ov = db_devices.get(did, {})
        name = d.get("name") or d.get("cloud_name") or f"美的电暖器 {aid_str[-4:]}"
        display_name = ov.get("custom_name") or name
        floor = ov.get("floor") or d.get("floor") or infer_floor(display_name, "")
        ip = str(d.get("ip") or "")
        token = str(d.get("token") or "")
        key = str(d.get("key") or "")

        online = False
        is_on = False
        cur_temp: float | None = None
        tgt_temp: float | None = None
        level: int | None = None
        child_lock: bool | None = None
        mode = "off"

        if ip and token and key:
            dev = None
            try:
                dev = device_selector(
                    name=name,
                    device_id=int(aid_str),
                    device_type=0xFB,
                    ip_address=ip,
                    port=int(d.get("port") or 6444),
                    token=token,
                    key=key,
                    device_protocol=ProtocolVersion.V3,
                    model=str(d.get("model") or "HD22X000"),
                    subtype=int(d.get("subtype") or 5),
                )
                if await asyncio.wait_for(dev.connect(check_protocol=True), timeout=4.5):
                    await asyncio.wait_for(dev.refresh_status(check_protocol=True), timeout=4.5)
                    attrs = getattr(dev, "_attributes", {}) or {}
                    online = True
                    is_on = bool(attrs.get("power", False))
                    ct = attrs.get("current_temperature")
                    if ct is None:
                        ct = attrs.get("indoor_temperature")
                    tt = attrs.get("target_temperature")
                    lv = attrs.get("heating_level")
                    cl = attrs.get("child_lock")
                    cur_temp = float(ct) if ct is not None else None
                    tgt_temp = float(tt) if tt is not None else None
                    level = int(lv) if lv is not None else None
                    child_lock = bool(cl) if cl is not None else None
                    mode = "heat" if is_on else "off"
            except Exception:
                online = False
            finally:
                if dev is not None:
                    try:
                        await dev.close_socket()
                    except Exception:
                        pass

        return {
            "device_id": did,
            "midea_id": aid_str,
            "direct_midea": True,
            "name": name,
            "display_name": display_name,
            "floor": floor,
            "room": floor,
            "model": "Midea Electric Heater (LAN Direct)",
            "online": online,
            "is_on": is_on,
            "mode": mode,
            "current_temperature": cur_temp,
            "target_temperature": tgt_temp,
            "min_temp": 5.0,
            "max_temp": 35.0,
            "heating_level": level,
            "level_min": 1,
            "level_max": 10,
            "child_lock": child_lock,
            "entities": {
                "climate": f"direct.midea_{aid_str}_climate",
                "power": f"direct.midea_{aid_str}_power",
                "heating_level": f"direct.midea_{aid_str}_level",
                "child_lock": f"direct.midea_{aid_str}_lock",
            },
        }

    polled = await asyncio.gather(*[_poll_one(d) for d in midea_devices], return_exceptions=True)
    for item in polled:
        if isinstance(item, dict):
            results.append(item)
    return results


async def control_direct_heater(
    midea_devices: list[dict[str, Any]],
    device_id: str,
    action: str,
    value: Any = None,
) -> dict[str, Any]:
    """Send direct LAN control command to a Midea 0xFB heater."""
    if not MIDEA_AVAILABLE:
        raise RuntimeError("midea-local 未安装")
    target = next((d for d in midea_devices if (d.get("device_id") or _device_id_for(d.get("id", ""))) == device_id), None)
    if not target:
        raise KeyError("未找到对应的直连美的电暖器")
    aid = int(target["id"])
    dev = device_selector(
        name=target.get("name") or "美的电暖器",
        device_id=aid,
        device_type=0xFB,
        ip_address=str(target["ip"]),
        port=int(target.get("port") or 6444),
        token=str(target["token"]),
        key=str(target["key"]),
        device_protocol=ProtocolVersion.V3,
        model=str(target.get("model") or "HD22X000"),
        subtype=int(target.get("subtype") or 5),
    )
    try:
        ok = await asyncio.wait_for(dev.connect(check_protocol=True), timeout=4.5)
        if not ok:
            raise RuntimeError(f"无法连接美的电暖器 {target['ip']}:6444")
        if action == "power":
            if isinstance(value, bool):
                on = value
            elif isinstance(value, str):
                on = value.strip().lower() in ("true", "1", "on")
            else:
                on = bool(value)
            dev.set_attribute("power", on)
        elif action == "temperature":
            dev.set_attribute("target_temperature", int(round(float(value))))
        elif action == "level":
            dev.set_attribute("heating_level", max(1, min(10, int(value))))
        elif action == "child_lock":
            dev.set_attribute("child_lock", bool(value))
        else:
            raise ValueError(f"不支持的动作: {action}")
        await asyncio.sleep(0.35)
        return {"ok": True, "device_id": device_id, "action": action}
    finally:
        try:
            await dev.close_socket()
        except Exception:
            pass
