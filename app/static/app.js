/* 全屋中控 · front-end logic v2 */

// Session expired → back to the login page
const __fetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await __fetch(...args);
  if (res.status === 401) {
    location.href = `/login?next=${encodeURIComponent(location.pathname + location.hash)}`;
    throw new Error("登录已过期");
  }
  return res;
};

const state = {
  overview: null,
  network: null,
  netClientCategory: "all",
  switchFloor: "全部",
  historyFloor: "全部",
  metric: "temperature",
  mode: "compare",
  compareDate: localDateStr(new Date()),
  chart: null,
  spark: new Map(), // device_id -> [[ts, value], ...]
  sparkAt: 0,
  lastTimerReload: 0,
};

const FLOOR_ORDER = ["四楼", "三楼", "二楼", "一楼", "地下室"];
const FLOOR_CODE = { 四楼: "4F", 三楼: "3F", 二楼: "2F", 一楼: "1F", 地下室: "B1", 未分组: "—" };
const FLOOR_VAR = { 一楼: "--f1", 二楼: "--f2", 三楼: "--f3", 地下室: "--fb" };
const WEEK = ["日", "一", "二", "三", "四", "五", "六"];

/* ───────────── utils ───────────── */

function localDateStr(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
function floorVar(fl) {
  return FLOOR_VAR[fl] ? `var(${FLOOR_VAR[fl]})` : "var(--ink-3)";
}
function floorColor(fl) {
  return FLOOR_VAR[fl] ? cssVar(FLOOR_VAR[fl]) : cssVar("--ink-3");
}
function floorCode(fl) {
  return FLOOR_CODE[fl] || "—";
}
function sortFloors(list) {
  const idx = (f) => (FLOOR_ORDER.includes(f) ? FLOOR_ORDER.indexOf(f) : 99);
  return [...list].sort((a, b) => idx(a) - idx(b));
}
function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
function jsArg(str) {
  return escapeHtml(String(str ?? "").replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
}
function stripEmoji(s) {
  return String(s ?? "")
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
    .trim();
}
function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = stripEmoji(msg);
  el.classList.remove("hidden");
  el.style.animation = "none";
  void el.offsetWidth;
  el.style.animation = "";
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
}
function ageText(min, lastUpdated) {
  if (min === null || min === undefined) return "无记录";
  if (min < 1) return "刚刚";
  if (min < 60) return `${min} 分钟前`;
  if (min < 1440) return `${Math.floor(min / 60)} 小时前`;
  return `断联 ${Math.floor(min / 1440)} 天`;
}
function tempFeel(t) {
  if (t === null || t === undefined) return "";
  if (t < 16) return "偏冷";
  if (t < 20) return "偏凉";
  if (t <= 26) return "舒适";
  if (t <= 29) return "偏暖";
  return "炎热";
}
function humFeel(h) {
  if (h === null || h === undefined) return "";
  if (h < 35) return "干燥";
  if (h <= 65) return "适宜";
  return "潮湿";
}
function fmt1(v) {
  return v === null || v === undefined || isNaN(v) ? "—" : Number(v).toFixed(1);
}
function rssiBars(rssi) {
  if (rssi === null || rssi === undefined) return "";
  const lv = rssi >= -55 ? 4 : rssi >= -65 ? 3 : rssi >= -75 ? 2 : 1;
  return `<span class="bars l${lv}"><i></i><i></i><i></i><i></i></span>`;
}

/* ───────────── theme & clock ───────────── */

function applyThemeLabel() {
  const t = document.documentElement.getAttribute("data-theme");
  document.getElementById("btnTheme").textContent = t === "night" ? "日间" : "夜间";
  const m = document.getElementById("metaThemeColor");
  if (m) m.content = t === "night" ? "#121211" : "#f1eee8";
}
document.getElementById("btnTheme").addEventListener("click", () => {
  const next = document.documentElement.getAttribute("data-theme") === "night" ? "paper" : "night";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("hub-theme", next);
  applyThemeLabel();
  if (state.overview) renderClimate(state.overview.climate_sensors || [], state.overview.switches || []);
  if (document.getElementById("tab-history").classList.contains("active")) loadHistory();
});
applyThemeLabel();

function tick() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  const h = d.getHours();
  const greet = h < 5 ? "夜深了" : h < 11 ? "早上好" : h < 13 ? "中午好" : h < 18 ? "下午好" : h < 23 ? "晚上好" : "夜深了";
  document.getElementById("heroGreeting").textContent = greet;
  document.getElementById("heroClock").textContent = `${p(h)}:${p(d.getMinutes())}`;
  document.getElementById("heroDate").textContent =
    `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · 星期${WEEK[d.getDay()]}`;
  const tc = `${p(h)}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  const a = document.getElementById("camTimecode");
  const b = document.getElementById("ovCamTimecode");
  if (a) a.textContent = `${localDateStr(d)}  ${tc}`;
  if (b) b.textContent = tc;
  updateHeaterCountdowns();
}
tick();
setInterval(tick, 1000);

/* ───────────── navigation ───────────── */

function switchTab(tabName) {
  document.querySelectorAll(".tab").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tabName));
  document.querySelectorAll("#mobileDock .dock-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tabName));
  const ms = document.getElementById("btnMobileSettings");
  if (ms) ms.classList.toggle("active", tabName === "settings");
  document.querySelectorAll(".tab-panel").forEach((panel) => panel.classList.toggle("active", panel.id === `tab-${tabName}`));
  window.scrollTo(0, 0);

  const liveImg = document.getElementById("liveCamStream");
  if (liveImg) {
    if (tabName === "cameras") {
      state.camSid = `s${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      liveImg.src = `/api/cameras/cam1/mjpeg?sid=${encodeURIComponent(state.camSid)}`;
      loadCamerasMeta();
    } else if (liveImg.getAttribute("src")) {
      liveImg.src = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
      liveImg.removeAttribute("src");
      if (state.camSid) {
        navigator.sendBeacon?.(`/api/cameras/cam1/stop?sid=${encodeURIComponent(state.camSid)}`);
        state.camSid = null;
      }
    }
  }
  if (tabName === "history") {
    loadBleSyncStatus();
    loadHistory();
  } else if (tabName === "network") {
    loadNetwork();
  } else if (tabName === "diagnostics") {
    loadDiagnostics();
  } else if (tabName === "overview") {
    refreshOverviewCam();
  }
  if (location.hash.slice(1) !== tabName) history.replaceState(null, "", `#${tabName}`);
}
window.switchTab = switchTab;

document.getElementById("navTabs").addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (btn) switchTab(btn.dataset.tab);
});

document.getElementById("mobileDock")?.addEventListener("click", (e) => {
  const btn = e.target.closest(".dock-btn");
  if (btn) switchTab(btn.dataset.tab);
});

document.getElementById("btnRefresh").addEventListener("click", async () => {
  showToast("正在从设备刷新最新状态…");
  state.sparkAt = 0;
  const ok = await loadOverview(true);
  showToast(ok ? "已更新最新数据" : "刷新失败，请检查设备或网络");
});

document.getElementById("btnRunDiag").addEventListener("click", async () => {
  showToast("正在执行全屋体检…");
  await loadDiagnostics();
  showToast("体检完成");
});

/* ───────────── history controls ───────────── */

document.getElementById("compareDateInput").value = state.compareDate;
document.getElementById("compareDateInput").addEventListener("change", (e) => {
  state.compareDate = e.target.value;
  if (state.mode === "compare") loadHistory();
});
document.getElementById("metricToggle").addEventListener("click", (e) => {
  const btn = e.target.closest(".seg");
  if (!btn) return;
  state.metric = btn.dataset.metric;
  document.querySelectorAll("#metricToggle .seg").forEach((b) => b.classList.toggle("active", b === btn));
  loadHistory();
});
document.getElementById("modeToggle").addEventListener("click", (e) => {
  const btn = e.target.closest(".seg");
  if (!btn) return;
  state.mode = btn.dataset.mode;
  document.querySelectorAll("#modeToggle .seg").forEach((b) => b.classList.toggle("active", b === btn));
  document.getElementById("compareDateInput").style.display = state.mode === "compare" ? "" : "none";
  loadHistory();
});

/* ───────────── config & edit ───────────── */

document.getElementById("configForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ha_url = document.getElementById("haUrlInput").value.trim();
  const ha_token = document.getElementById("haTokenInput").value.trim();
  const msg = document.getElementById("configMsg");
  msg.textContent = "正在验证并同步设备…";
  try {
    const res = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ha_url, ha_token }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "连接失败");
    const retry = data.synced === false || Boolean(data.warning);
    msg.textContent = retry ? "配置已保存，首次同步失败，正在重试…" : "配置已保存，正在读取设备…";
    const loaded = await loadOverview(retry);
    if (!loaded) {
      msg.textContent = retry
        ? "配置已保存，设备同步重试失败，请检查连接后刷新。"
        : "配置已保存，设备列表读取失败，请稍后刷新。";
      showToast(msg.textContent);
      return;
    }
    msg.textContent = retry ? "配置已保存，重试同步成功。" : "配置已保存，设备已同步。";
    showToast(msg.textContent);
    switchTab("overview");
  } catch (err) {
    msg.textContent = err.message;
    showToast(err.message);
  }
});

window.openEditModal = function (deviceId, currentName, currentFloor) {
  document.getElementById("editDeviceId").value = deviceId;
  document.getElementById("editDeviceName").value = currentName;
  document.getElementById("editDeviceFloor").value = currentFloor || "未分组";
  document.getElementById("editModal").classList.remove("hidden");
  setTimeout(() => document.getElementById("editDeviceName").focus(), 50);
};
window.closeEditModal = function () {
  document.getElementById("editModal").classList.add("hidden");
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeEditModal();
});

document.getElementById("editDeviceForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const deviceId = document.getElementById("editDeviceId").value;
  const custom_name = document.getElementById("editDeviceName").value.trim();
  const floor = document.getElementById("editDeviceFloor").value;
  try {
    const res = await fetch(`/api/devices/${encodeURIComponent(deviceId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ custom_name, floor }),
    });
    if (!res.ok) throw new Error("保存失败");
    closeEditModal();
    showToast("已更新设备名称和楼层");
    await loadOverview(false);
    if (document.getElementById("tab-diagnostics").classList.contains("active")) await loadDiagnostics();
  } catch (err) {
    showToast(err.message);
  }
});

function editBtn(id, name, floor, label = "编辑") {
  return `<button class="edit-link" title="重命名 / 分楼层" onclick="event.stopPropagation(); openEditModal('${jsArg(id)}', '${jsArg(name)}', '${jsArg(floor)}')">${label}</button>`;
}

/* ───────────── overview ───────────── */

async function loadSparks(force = false) {
  if (!force && Date.now() - state.sparkAt < 5 * 60 * 1000) return;
  try {
    const res = await fetch(`/api/history/range?metric=temperature&hours=24`);
    const data = await res.json();
    const m = new Map();
    for (const r of data.rows || []) {
      if (!m.has(r.device_id)) m.set(r.device_id, []);
      m.get(r.device_id).push([r.ts, r.value]);
    }
    state.spark = m;
    state.sparkAt = Date.now();
  } catch (_) {}
}

async function loadOverview(refresh = false) {
  try {
    const [res] = await Promise.all([fetch(`/api/overview?refresh=${refresh ? "true" : "false"}`), loadSparks()]);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    state.overview = data;

    document.getElementById("setupBanner").classList.toggle("hidden", !!data.configured);
    const demoBanner = document.getElementById("demoBanner");
    if (demoBanner) demoBanner.classList.toggle("hidden", !data.demo_mode);
    if (data.site) {
      const bn = document.getElementById("brandName");
      const bs = document.getElementById("brandSub");
      if (bn && data.site.home_name) {
        bn.textContent = data.site.home_name;
        document.title = data.site.home_name;
      }
      if (bs && data.site.home_subtitle) bs.textContent = data.site.home_subtitle;
      const btnLogout = document.getElementById("btnLogout");
      if (btnLogout) btnLogout.style.display = data.site.has_family_password ? "" : "none";
    }
    document.getElementById("syncMeta").textContent = data.collector?.last_sync
      ? `最近同步 ${data.collector.last_sync.slice(11, 19)}`
      : data.configured
      ? "已连接"
      : "待接入设备";

    const sensors = data.climate_sensors || [];
    const switches = data.switches || [];
    const live = sensors.filter((s) => s.signal_status === "healthy");
    const offlineCount = sensors.length - live.length;
    const onSwitches = switches.filter((s) => s.is_on).length;
    const onlineSwitches = switches.filter((s) => s.online).length;

    document.getElementById("kpiSensors").innerHTML = `${live.length}<small>/ ${sensors.length}</small>`;
    document.getElementById("kpiSensorsSub").textContent = `${live.length} 个在线上报`;
    const kOff = document.getElementById("kpiOffline");
    kOff.textContent = offlineCount;
    kOff.className = `kpi-value ${offlineCount > 0 ? "tone-err" : "tone-ok"}`;
    document.getElementById("kpiOfflineSub").textContent = offlineCount > 0 ? "多为电池耗尽，详见下方" : "全部在线";
    document.getElementById("kpiSwitches").innerHTML = `${onSwitches}<small>/ ${switches.length}</small>`;
    document.getElementById("kpiSwitchesSub").textContent = `开启中 · ${onlineSwitches} 个在线`;
    document.getElementById("kpiRecords").textContent = (data.db_stats?.total_readings ?? 0).toLocaleString();
    document.getElementById("kpiRecordsSub").textContent = data.db_stats?.first_recorded_at
      ? `始于 ${data.db_stats.first_recorded_at.slice(0, 10)}`
      : "连接后开始永久记录";

    const readings = [];
    for (const [key, label, digits, unit] of [
      ["temperature", "室温", 1, "°"],
      ["humidity", "湿度", 0, "%"],
    ]) {
      const values = live.map((s) => s[key]).filter(Number.isFinite);
      if (!values.length) continue;
      const low = Math.min(...values).toFixed(digits) + unit;
      const high = Math.max(...values).toFixed(digits) + unit;
      readings.push(`${label} <b>${low === high ? low : low + " – " + high}</b>`);
    }
    let sentence = "暂无在线的温湿度计。";
    if (live.length) {
      const detail = readings.join("，") || "暂无有效读数";
      sentence = `家中 <b>${live.length}</b> 个点位在线，${detail}。<b>${onSwitches}</b> 个开关开启中。`;
    }
    document.getElementById("heroSummary").innerHTML = sentence;

    renderSwitches(switches, data.switch_default_off_minutes);
    renderHeaters(data.heaters || [], data.heaters_known || [], data.heater_default_off_minutes);
    renderClimate(sensors, switches);
    return true;
  } catch (err) {
    document.getElementById("syncMeta").textContent = `同步出错：${err.message}`;
    return false;
  }
}

function sparkSvg(points) {
  if (!points || points.length < 2) return { svg: `<div class="spark-axis"><span>近 24 小时暂无曲线</span></div>`, min: null, max: null };
  const W = 300, H = 50, pad = 4;
  const t0 = points[0][0], t1 = points[points.length - 1][0];
  const vals = points.map((p) => p[1]);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi - lo < 0.6) { const mid = (hi + lo) / 2; lo = mid - 0.3; hi = mid + 0.3; }
  const x = (t) => ((t - t0) / Math.max(1, t1 - t0)) * W;
  const y = (v) => pad + (1 - (v - lo) / (hi - lo)) * (H - pad * 2);
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
  const gid = `g${Math.random().toString(36).slice(2, 8)}`;
  const svg = `
    <svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="currentColor" stop-opacity=".16"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/>
      </linearGradient></defs>
      <path class="area" d="${d}L${W},${H}L0,${H}Z" fill="url(#${gid})"/>
      <path class="line" d="${d}"/>
    </svg>`;
  return { svg, min: Math.min(...vals), max: Math.max(...vals) };
}

function renderClimate(sensors, switches) {
  const el = document.getElementById("climateFloorsContainer");
  const offEl = document.getElementById("offlineSensors");
  if (!sensors.length) {
    el.innerHTML = `<div class="empty-state">暂无温湿度传感器</div>`;
    offEl.classList.add("hidden");
    return;
  }

  const floors = sortFloors(Array.from(new Set(sensors.map((s) => s.floor))));
  let html = `<svg class="roof" viewBox="0 0 1000 46" preserveAspectRatio="none" aria-hidden="true"><path d="M0,46 L500,2 L1000,46"/></svg>`;
  let first = true;

  for (const fl of floors) {
    const list = sensors.filter((s) => s.floor === fl);
    const live = list.filter((s) => s.signal_status === "healthy");
    const dead = list.filter((s) => s.signal_status !== "healthy");
    const swOn = switches.filter((w) => w.floor === fl && w.is_on).length;
    const swAll = switches.filter((w) => w.floor === fl).length;
    const isBase = fl === "地下室";
    if (isBase) html += `<div class="ground"><span>GROUND ±0.00</span></div>`;

    const roomHeading = (displayName) => {
      let clean = String(displayName || "").trim()
        .replace(/^温湿度计?[\s\-·_]*/, "")
        .replace(/^(?:黄色|白色|蓝色|黑色|灰色|客厅|主卧)[\s\-·_]*/, "")
        .replace(/^地下室[\s\-·_]+/, "地下室")
        .replace(/^1楼/, "一楼")
        .replace(/^2楼/, "二楼")
        .replace(/^3楼/, "三楼")
        .replace(/^4楼/, "四楼")
        .trim();
      if (!clean) return fl;
      return clean.length > 7 ? clean.slice(0, 7) : clean;
    };

    if (live.length) {
      live.forEach((s, idx) => {
        const isSub = idx > 0;
        const isLastInFloor = idx === live.length - 1;
        const cls = [
          "floor-band",
          isBase ? "is-basement" : "",
          first ? "is-top" : "",
          isSub ? "is-sub-room" : "",
          live.length > 1 && !isLastInFloor ? "has-next-room" : "",
        ]
          .filter(Boolean)
          .join(" ");
        first = false;

        const heading = live.length > 1 ? roomHeading(s.display_name) : fl;
        const label = `<div class="fb-label"><span class="fb-code">${floorCode(fl)}</span><span class="fb-cn">${escapeHtml(heading)}</span></div>`;
        const sp = sparkSvg(state.spark.get(s.device_id));
        const t = Number.isFinite(s.temperature) ? s.temperature.toFixed(1) : "--";
        const h = Number.isFinite(s.humidity) ? s.humidity.toFixed(0) : "--";
        const lowBat = s.battery !== null && s.battery <= 10;
        html += `
        <div class="${cls}" style="--fc:${floorVar(fl)}">
          ${label}
          <div class="fb-reading">
            <span class="fb-temp">${t}<sup>°C</sup></span>
            <div class="fb-meta">
              <span class="fb-hum"><span>湿度</span>${h}%</span>
              <span class="fb-feel">${[tempFeel(s.temperature), humFeel(s.humidity)].filter(Boolean).join(" · ")}</span>
            </div>
          </div>
          <div class="fb-chart" style="color:${floorVar(fl)}">
            ${sp.svg}
            ${sp.min !== null ? `<div class="spark-axis"><span>24 小时前</span><span>低 <b>${sp.min.toFixed(1)}°</b>　高 <b>${sp.max.toFixed(1)}°</b></span><span>现在</span></div>` : ""}
          </div>
          <div class="fb-foot">
            <span class="fb-name">${escapeHtml(s.display_name)}</span>
            <span>${ageText(s.age_minutes)}更新</span>
            <span class="${lowBat ? "tone-err" : ""}">电量 <b class="${lowBat ? "tone-err" : ""}">${s.battery !== null ? s.battery.toFixed(0) + "%" : "—"}</b></span>
            ${isLastInFloor && swAll ? `<span>开关 <b>${swOn}/${swAll}</b> 开启</span>` : ""}
            ${isLastInFloor && dead.length ? `<span>另有 ${dead.length} 个离线点位</span>` : ""}
            ${editBtn(s.device_id, s.display_name, s.floor)}
          </div>
        </div>`;
      });
    } else {
      const cls = ["floor-band", isBase ? "is-basement" : "", "no-live", first ? "is-top" : ""].filter(Boolean).join(" ");
      first = false;
      const label = `<div class="fb-label"><span class="fb-code">${floorCode(fl)}</span><span class="fb-cn">${escapeHtml(fl)}</span></div>`;
      const d0 = dead[0];
      html += `
        <div class="${cls}" style="--fc:${floorVar(fl)}">
          ${label}
          <div class="fb-reading"><span class="fb-temp is-empty">—</span></div>
          <p class="fb-dead-note">此层暂无在线温湿度计。${d0 ? `「${escapeHtml(d0.display_name)}」<b>${ageText(d0.age_minutes)}</b>，换电池后会自动恢复上报。` : ""}</p>
          <div class="fb-foot">
            <span>${list.length} 个离线点位</span>
            ${swAll ? `<span>开关 <b>${swOn}/${swAll}</b> 开启</span>` : ""}
          </div>
        </div>`;
    }
  }
  el.innerHTML = html;

  // Offline sensors ledger
  const deadAll = sensors.filter((s) => s.signal_status !== "healthy");
  if (!deadAll.length) {
    offEl.classList.add("hidden");
    return;
  }
  offEl.classList.remove("hidden");
  offEl.innerHTML = `
    <div class="offline-head"><h3>离线点位 · ${deadAll.length}</h3><span>划线数值为断联前最后一次读数</span></div>
    ${sortFloors(Array.from(new Set(deadAll.map((s) => s.floor))))
      .flatMap((fl) => deadAll.filter((s) => s.floor === fl))
      .map(
        (s) => `
      <div class="offline-row">
        <span class="code">${floorCode(s.floor)}</span>
        <span class="name">${escapeHtml(s.display_name)}</span>
        <span class="stale">${s.temperature !== null ? s.temperature.toFixed(1) + "°" : "--"} · ${s.humidity !== null ? s.humidity.toFixed(0) + "%" : "--"}</span>
        <span class="ago">${ageText(s.age_minutes)}${s.last_updated ? ` · ${s.last_updated.slice(0, 10)}` : ""}</span>
        ${editBtn(s.device_id, s.display_name, s.floor)}
      </div>`
      )
      .join("")}`;
}

const SWITCH_DEFAULT_PRESETS = [
  [0, "不自动"],
  [30, "30m"],
  [60, "1h"],
  [120, "2h"],
  [180, "3h"],
  [240, "4h"],
  [360, "6h"],
];

function renderSwitchDefaultBar(defaultMinutes) {
  const bar = document.getElementById("switchDefaultBar");
  if (!bar) return;
  const cur = Number.isInteger(defaultMinutes) ? defaultMinutes : 0;
  bar.innerHTML = `
    <span class="ht-default-label">开启自动定时 <b>${cur > 0 ? fmtDurationLabel(cur) + "后关" : "已关闭"}</b></span>
    <div class="ht-default-pills">
      ${SWITCH_DEFAULT_PRESETS.map(
        ([m, lbl]) => `<button type="button" class="ht-dpill ${cur === m ? "active" : ""}" data-sw-def-min="${m}">${lbl}</button>`
      ).join("")}
    </div>`;
  bar.onclick = async (e) => {
    const btn = e.target.closest("[data-sw-def-min]");
    if (!btn || bar.classList.contains("busy")) return;
    const minutes = Number(btn.dataset.swDefMin);
    bar.classList.add("busy");
    try {
      const res = await fetch("/api/switches/default-timer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ minutes }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || "设置失败");
      if (state.overview) state.overview.switch_default_off_minutes = minutes;
      renderSwitchDefaultBar(minutes);
      showToast(minutes > 0 ? `已设为开关开启后默认 ${fmtDurationLabel(minutes)}自动关闭` : "已关闭开关开启自动定时");
      await loadOverview(false);
    } catch (err) {
      showToast(err.message);
    } finally {
      bar.classList.remove("busy");
    }
  };
}

function renderSwitches(switches, defaultOffMinutes = 0) {
  renderSwitchDefaultBar(defaultOffMinutes);
  const filterEl = document.getElementById("switchFloorFilter");
  const grid = document.getElementById("switchGrid");
  const floors = ["全部", ...sortFloors(Array.from(new Set(switches.map((s) => s.floor))))];
  if (!floors.includes(state.switchFloor)) state.switchFloor = "全部";

  filterEl.innerHTML = floors
    .map((fl) => `<button class="pill ${fl === state.switchFloor ? "active" : ""}" data-fl="${escapeHtml(fl)}">${escapeHtml(fl)}</button>`)
    .join("");
  filterEl.onclick = (e) => {
    const p = e.target.closest(".pill");
    if (!p) return;
    state.switchFloor = p.dataset.fl;
    renderSwitches(state.overview?.switches || [], state.overview?.switch_default_off_minutes);
  };

  const visible = (state.switchFloor === "全部" ? switches : switches.filter((s) => s.floor === state.switchFloor))
    .slice()
    .sort((a, b) => Number(b.online) - Number(a.online));

  const powerMetaEl = document.getElementById("switchPowerMeta");
  if (powerMetaEl) {
    const onlineVisible = visible.filter((s) => s.online);
    const hasPower = onlineVisible.some((s) => s.power_w !== null && s.power_w !== undefined);
    const hasEnergy = onlineVisible.some((s) => s.energy_kwh !== null && s.energy_kwh !== undefined);
    const parts = [];
    if (hasPower) {
      const totalW = onlineVisible.reduce((sum, s) => sum + (Number(s.power_w) || 0), 0);
      const wText = Number.isInteger(totalW) ? `${totalW}` : totalW.toFixed(1);
      parts.push(`<span class="sw-total-item${totalW > 0 ? " active" : ""}">实时 ${wText} W</span>`);
    }
    if (hasEnergy) {
      const totalKwh = onlineVisible.reduce((sum, s) => sum + (Number(s.energy_kwh) || 0), 0);
      parts.push(`<span class="sw-total-item">耗电 ${totalKwh.toFixed(2)} 度</span>`);
    }
    powerMetaEl.innerHTML = parts.join(`<span class="sw-total-sep">·</span>`);
  }

  if (!visible.length) {
    grid.innerHTML = `<div class="empty-state">暂无开关设备</div>`;
    return;
  }

  const fmtPower = (w) => {
    const n = Number(w);
    if (!Number.isFinite(n)) return "";
    return `${Math.abs(n - Math.round(n)) < 0.05 ? Math.round(n) : n.toFixed(1)} W`;
  };

  grid.innerHTML = visible
    .map((sw) => {
      const cls = ["switch-card", sw.is_on ? "on" : "", !sw.online ? "offline" : ""].join(" ");
      const statusText = !sw.online ? "离线" : sw.is_on ? "开启" : "关闭";
      const hasPower = sw.online && sw.power_w !== null && sw.power_w !== undefined;
      const hasEnergy = sw.online && sw.energy_kwh !== null && sw.energy_kwh !== undefined;
      const metricsHtml =
        hasPower || hasEnergy
          ? `<div class="sw-metrics">
               ${hasPower ? `<span class="sw-power${Number(sw.power_w) > 0 ? " active" : ""}">${fmtPower(sw.power_w)}</span>` : `<span></span>`}
               ${hasEnergy ? `<span class="sw-energy${Number(sw.energy_kwh) > 0 ? " has-val" : ""}">${Number(sw.energy_kwh).toFixed(2)} 度</span>` : ``}
             </div>`
          : "";
      const ao = sw.auto_off && sw.auto_off.active ? sw.auto_off : null;
      const defMin = Number.isInteger(sw.default_off_minutes)
        ? sw.default_off_minutes
        : Number.isInteger(defaultOffMinutes)
        ? defaultOffMinutes
        : 0;
      let timerHtml = "";
      if (sw.online && sw.is_on) {
        const headHtml = ao
          ? `<span class="ht-timer-label is-armed"><i></i><b class="sw-timer-cd" data-off-at="${ao.off_at_ts}">${
              ao.remaining_sec > 0 ? fmtCountdown(ao.remaining_sec) + " 后关" : "即将自动关闭…"
            }</b></span><span class="sw-timer-at">${escapeHtml((ao.off_at || "").slice(11, 16))}</span>`
          : `<span class="ht-timer-label">定时关</span><span class="sw-timer-idle">常开中</span>`;
        const pills = HEATER_TIMER_PRESETS.map(
          ([m, lbl]) =>
            `<button type="button" class="sw-tpill ${ao && ao.duration_minutes === m ? "active" : ""}" data-sw-timer="${m}">${lbl}</button>`
        ).join("");
        timerHtml = `
          <div class="sw-timer">
            <div class="sw-timer-head">${headHtml}</div>
            ${ao && ao.last_error ? `<div class="ht-timer-err">${escapeHtml(ao.last_error)}</div>` : ""}
            <div class="sw-timer-pills">
              ${pills}
              ${ao ? `<button type="button" class="sw-tpill is-cancel" data-sw-timer="0">取消</button>` : ""}
            </div>
          </div>`;
      } else if (sw.online && !sw.is_on && defMin > 0) {
        timerHtml = `<div class="sw-timer-hint">开启后 ${fmtDurationLabel(defMin)}自动关</div>`;
      }
      return `
        <div class="${cls}" tabindex="0" role="switch" aria-checked="${sw.is_on ? "true" : "false"}"
             data-eid="${escapeHtml(sw.entity_id)}" data-domain="${escapeHtml(sw.domain)}" data-on="${sw.is_on ? "1" : "0"}">
          <div class="sw-head"><span class="sw-floor">${FLOOR_CODE[sw.floor] && sw.floor !== "未分组" ? floorCode(sw.floor) + " · " : ""}${escapeHtml(sw.floor)}</span>${editBtn(sw.device_id, sw.display_name, sw.floor)}</div>
          <div class="sw-name">${escapeHtml(sw.display_name)}</div>
          ${metricsHtml}
          <div class="sw-foot"><span class="sw-state">${statusText}</span><span class="toggle"><i></i></span></div>
          ${timerHtml}
        </div>`;
    })
    .join("");

  const act = async (card) => {
    if (!card || card.classList.contains("offline") || card.classList.contains("busy")) return;
    const nextAction = card.dataset.on === "1" ? "off" : "on";
    card.classList.add("busy");
    card.classList.toggle("on", nextAction === "on"); // optimistic
    try {
      const res = await fetch(`/api/switches/${encodeURIComponent(card.dataset.eid)}/action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: nextAction, domain: card.dataset.domain }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || "操作失败");
      if (d.warning) {
        showToast(d.warning);
      } else if (nextAction === "on" && d.auto_off?.duration_minutes) {
        showToast(`已开启，将在 ${fmtDurationLabel(d.auto_off.duration_minutes)}后自动关闭`);
      }
      const ok = await loadOverview(false);
      if (!ok && !d.warning) showToast("指令已发送，但状态回读失败");
    } catch (err) {
      showToast(err.message);
      card.classList.toggle("on", nextAction !== "on");
      card.classList.remove("busy");
    }
  };

  const setTimer = async (card, minutes) => {
    if (!card || card.classList.contains("offline") || card.classList.contains("busy")) return;
    card.classList.add("busy");
    try {
      const res = await fetch(`/api/switches/${encodeURIComponent(card.dataset.eid)}/timer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ minutes }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || "定时设置失败");
      showToast(minutes > 0 ? `已设定 ${fmtDurationLabel(minutes)}后自动关闭` : "已取消定时关闭");
      const ok = await loadOverview(false);
      if (!ok) showToast("定时已更新，但状态回读失败");
    } catch (err) {
      showToast(err.message);
      card.classList.remove("busy");
    }
  };

  grid.onclick = (e) => {
    const tBtn = e.target.closest("[data-sw-timer]");
    if (tBtn) {
      e.stopPropagation();
      setTimer(tBtn.closest(".switch-card"), Number(tBtn.dataset.swTimer));
      return;
    }
    if (e.target.closest("button")) return;
    act(e.target.closest(".switch-card"));
  };
  grid.onkeydown = (e) => {
    // Pressing Enter/Space while focused on the Edit or timer button must NOT toggle the switch
    if (e.target.closest("button")) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      act(e.target.closest(".switch-card"));
    }
  };
}

/* ───────────── heaters ───────────── */

const HEATER_DEFAULT_PRESETS = [
  [0, "不自动"],
  [60, "1h"],
  [120, "2h"],
  [180, "3h"],
  [240, "4h"],
  [360, "6h"],
];

const HEATER_TIMER_PRESETS = [
  [30, "30m"],
  [60, "1h"],
  [120, "2h"],
  [180, "3h"],
  [240, "4h"],
  [360, "6h"],
];

function fmtDurationLabel(mins) {
  const m = Number(mins) || 0;
  if (m <= 0) return "不自动";
  if (m < 60) return `${m} 分钟`;
  return m % 60 === 0 ? `${m / 60} 小时` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}

function fmtCountdown(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const hh = String(Math.floor(s / 3600)).padStart(2, "0");
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function updateHeaterCountdowns() {
  const nodes = document.querySelectorAll("#heaterList [data-off-at], #switchGrid [data-off-at]");
  if (!nodes || !nodes.length) return;
  const nowSec = Math.floor(Date.now() / 1000);
  let expired = false;
  nodes.forEach((node) => {
    const rem = Math.max(0, Number(node.dataset.offAt) - nowSec);
    node.textContent = rem > 0 ? `${fmtCountdown(rem)} 后关` : "即将自动关闭…";
    if (rem === 0) expired = true;
  });
  if (expired && Date.now() - state.lastTimerReload > 12000) {
    state.lastTimerReload = Date.now();
    setTimeout(() => loadOverview(false), 2500);
  }
}

function renderHeaterDefaultBar(defaultMinutes) {
  const bar = document.getElementById("heaterDefaultBar");
  if (!bar) return;
  const cur = Number.isInteger(defaultMinutes) ? defaultMinutes : 120;
  bar.innerHTML = `
    <span class="ht-default-label">开机自动定时 <b>${cur > 0 ? fmtDurationLabel(cur) + "后关" : "已关闭"}</b></span>
    <div class="ht-default-pills">
      ${HEATER_DEFAULT_PRESETS.map(
        ([m, lbl]) => `<button type="button" class="ht-dpill ${cur === m ? "active" : ""}" data-def-min="${m}">${lbl}</button>`
      ).join("")}
    </div>`;
  bar.onclick = async (e) => {
    const btn = e.target.closest("[data-def-min]");
    if (!btn || bar.classList.contains("busy")) return;
    const minutes = Number(btn.dataset.defMin);
    bar.classList.add("busy");
    try {
      const res = await fetch("/api/heaters/default-timer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ minutes }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || "设置失败");
      if (state.overview) state.overview.heater_default_off_minutes = minutes;
      renderHeaterDefaultBar(minutes);
      showToast(minutes > 0 ? `已设为开机默认 ${fmtDurationLabel(minutes)}后自动关闭` : "已关闭开机自动定时");
      await loadOverview(false);
    } catch (err) {
      showToast(err.message);
    } finally {
      bar.classList.remove("busy");
    }
  };
}

function heaterApplianceId(h) {
  if (h.appliance_id) return String(h.appliance_id);
  const m = String(h.climate_entity || h.power_entity || "").match(/\.(\d+)_/);
  return m ? m[1] : null;
}

function renderHeaters(heaters, known, defaultOffMinutes = 120) {
  renderHeaterDefaultBar(defaultOffMinutes);
  const el = document.getElementById("heaterList");
  const bound = new Map();
  for (const h of heaters) {
    const aid = heaterApplianceId(h);
    if (aid) bound.set(aid, h);
  }
  const matchedIds = new Set();
  const rows = [];
  for (const k of known) {
    const aid = String(k.appliance_id);
    const h = bound.get(aid) || heaters.find((x) => !matchedIds.has(x.device_id) && x.floor === k.floor && (x.display_name || "").includes(k.cloud_name));
    if (h) matchedIds.add(h.device_id);
    rows.push({ k, h: h || null });
  }
  for (const h of heaters) {
    if (!matchedIds.has(h.device_id)) rows.push({ k: null, h });
  }
  const fi = (f) => (FLOOR_ORDER.includes(f) ? FLOOR_ORDER.indexOf(f) : 99);
  rows.sort((a, b) => Number(!!b.h?.online) - Number(!!a.h?.online) || fi((b.h || b.k).floor) - fi((a.h || a.k).floor));

  const onCount = heaters.filter((h) => h.online && h.is_on).length;
  const onlineCount = heaters.filter((h) => h.online).length;
  document.getElementById("heaterSub").textContent =
    `美的 · ${rows.length} 台 · ${onlineCount} 台在线${onCount ? ` · ${onCount} 台加热中` : ""} · 局域网直连`;

  if (!rows.length) {
    el.innerHTML = `<div class="empty-state">暂无电暖器</div>`;
    return;
  }

  el.innerHTML = rows
    .map(({ k, h }) => {
      const floor = (h || k).floor;
      const name = h ? h.display_name : `${k.cloud_name}电暖器`;
      const head = `<div class="ht-title"><span class="code">${floorCode(floor)}</span><span class="name">${escapeHtml(name)}</span></div>`;
      if (!h || !h.online) {
        return `<div class="heater offline"><div class="ht-head">${head}<span class="ht-off-note">${
          h ? "离线 · 未通电" : "未开机 · 通电后告诉我即可接入"
        }</span></div></div>`;
      }
      const lv = Math.round(h.level || 0);
      const max = h.level_max || 10;
      const bars = Array.from({ length: max }, (_, i) => {
        const n = i + 1;
        const mix = Math.round(35 + (n / max) * 65);
        return `<button data-lv="${n}" class="${n <= lv ? "lit" : ""}" style="height:${30 + (n / max) * 70}%;--mix:${mix}%" title="${n} 档" aria-label="${n} 档"></button>`;
      }).join("");
      const ct = h.current_temperature;
      const ao = h.auto_off && h.auto_off.active ? h.auto_off : null;
      const defMin = Number.isInteger(h.default_off_minutes) ? h.default_off_minutes : (Number.isInteger(defaultOffMinutes) ? defaultOffMinutes : 120);
      let timerHtml = "";
      if (h.is_on) {
        const statusRight = ao
          ? `<span class="ht-timer-cd"><b data-off-at="${ao.off_at_ts}">${ao.remaining_sec > 0 ? fmtCountdown(ao.remaining_sec) + " 后关" : "即将自动关闭…"}</b><span>${escapeHtml((ao.off_at || "").slice(11, 16))}</span></span>`
          : `<span class="ht-timer-idle">未设定时 · 常开中</span>`;
        const pills = HEATER_TIMER_PRESETS.map(
          ([m, lbl]) =>
            `<button type="button" class="ht-tpill ${ao && ao.duration_minutes === m ? "active" : ""}" data-timer="${m}">${lbl}</button>`
        ).join("");
        timerHtml = `
          <div class="ht-timer">
            <div class="ht-timer-head">
              <span class="ht-timer-label ${ao ? "is-armed" : ""}">${ao ? "<i></i>" : ""}定时关机${ao && ao.source === "auto_on" ? " · 开机自动" : ""}</span>
              ${statusRight}
            </div>
            ${ao && ao.last_error ? `<div class="ht-timer-err">${escapeHtml(ao.last_error)}</div>` : ""}
            <div class="ht-timer-pills">
              ${pills}
              ${ao ? `<button type="button" class="ht-tpill is-cancel" data-timer="0">取消</button>` : ""}
            </div>
          </div>`;
      } else if (defMin > 0) {
        timerHtml = `<div class="ht-timer-hint">开机后将自动定时 ${fmtDurationLabel(defMin)}后关闭，防止忘记</div>`;
      }
      return `
        <div class="heater ${h.is_on ? "on" : ""}" data-id="${escapeHtml(h.device_id)}" style="--heat:${h.is_on ? lv * 10 : 0}">
          <div class="ht-head">
            ${head}
            <button class="ht-power" data-act="power" aria-pressed="${h.is_on}">${h.is_on ? "加热中" : "已关闭"}<span class="toggle"><i></i></span></button>
          </div>
          <div class="ht-body">
            <div>
              <div class="ht-temp">${ct !== null && ct !== undefined ? Number(ct).toFixed(0) : "--"}<sup>°C</sup></div>
              <div class="ht-temp-label">机身处室温</div>
            </div>
            <div class="ht-level">
              <div class="ht-level-head"><span>加热档位</span><span><b>${lv}</b> / ${max}</span></div>
              <div class="ht-bars">${bars}</div>
            </div>
          </div>
          ${timerHtml}
          <div class="ht-foot">
            <span class="ht-step">目标 <button data-act="t-" aria-label="降低目标温度">−</button><b>${h.target_temperature ?? "--"}°C</b><button data-act="t+" aria-label="升高目标温度">+</button></span>
            ${h.lock_entity ? `<button class="ht-lock ${h.child_lock ? "locked" : ""}" data-act="lock">${h.child_lock ? "童锁已开" : "童锁关闭"}</button>` : ""}
          </div>
        </div>`;
    })
    .join("");

  el.onclick = async (e) => {
    const card = e.target.closest(".heater[data-id]");
    if (!card || card.classList.contains("busy")) return;
    const h = heaters.find((x) => x.device_id === card.dataset.id);
    if (!h) return;
    let body = null;
    const lvBtn = e.target.closest("[data-lv]");
    const tBtn = e.target.closest("[data-timer]");
    const act = e.target.closest("[data-act]")?.dataset.act;
    if (lvBtn) body = { action: "level", value: Number(lvBtn.dataset.lv) };
    else if (tBtn) body = { action: "timer", value: Number(tBtn.dataset.timer) };
    else if (act === "power") body = { action: "power", value: !h.is_on };
    else if (act === "t-") body = { action: "target", value: (h.target_temperature ?? 22) - 1 };
    else if (act === "t+") body = { action: "target", value: (h.target_temperature ?? 22) + 1 };
    else if (act === "lock") body = { action: "lock", value: !h.child_lock };
    if (!body) return;

    // optimistic UI
    card.classList.add("busy");
    if (body.action === "power") card.classList.toggle("on", body.value);
    if (body.action === "level") {
      card.querySelectorAll("[data-lv]").forEach((b) => b.classList.toggle("lit", Number(b.dataset.lv) <= body.value));
      card.querySelector(".ht-level-head b").textContent = body.value;
    }
    try {
      const res = await fetch(`/api/heaters/${encodeURIComponent(h.device_id)}/action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || "操作失败");
      if (d.warning) {
        showToast(d.warning);
      } else if (body.action === "timer") {
        showToast(body.value > 0 ? `已设定 ${fmtDurationLabel(body.value)}后自动关闭` : "已取消定时关机");
      } else if (body.action === "power" && body.value && d.auto_off?.duration_minutes) {
        showToast(`已开机，将在 ${fmtDurationLabel(d.auto_off.duration_minutes)}后自动关闭`);
      }
      const ok = await loadOverview(false);
      if (!ok && !d.warning) showToast("指令已发送，但状态回读失败");
    } catch (err) {
      showToast(err.message);
      await loadOverview(false);
    }
  };
}

/* ───────────── history ───────────── */

function chartBase(unit) {
  const ink2 = cssVar("--ink-2"), ink3 = cssVar("--ink-3"), line = cssVar("--line"), lineS = cssVar("--line-strong");
  const surface = cssVar("--surface"), ink = cssVar("--ink");
  return {
    textStyle: { fontFamily: cssVar("--sans") || "sans-serif", color: ink2 },
    animationDuration: 600,
    animationEasing: "cubicOut",
    tooltip: {
      trigger: "axis",
      backgroundColor: surface,
      borderColor: lineS,
      borderWidth: 1,
      padding: [10, 12],
      textStyle: { color: ink, fontSize: 12 },
      extraCssText: "border-radius:12px;box-shadow:0 12px 32px -16px rgba(0,0,0,.35);",
      axisPointer: { type: "line", lineStyle: { color: lineS, type: "dashed" } },
    },
    legend: {
      type: "scroll",
      bottom: 0,
      icon: "roundRect",
      itemWidth: 14,
      itemHeight: 3,
      itemGap: 18,
      textStyle: { color: ink2, fontSize: 12 },
      pageIconColor: ink2,
      pageTextStyle: { color: ink3 },
    },
    yAxis: {
      type: "value",
      scale: true,
      splitNumber: 5,
      axisLabel: { formatter: `{value}${unit}`, color: ink3, fontSize: 11 },
      splitLine: { lineStyle: { color: line, type: [3, 4] } },
      axisLine: { show: false },
      axisTick: { show: false },
    },
  };
}
function xAxisStyle() {
  const ink3 = cssVar("--ink-3"), lineS = cssVar("--line-strong");
  return {
    axisLine: { lineStyle: { color: lineS } },
    axisTick: { show: false },
    axisLabel: { color: ink3, fontSize: 11 },
    splitLine: { show: false },
  };
}

let __histSeq = 0;

async function loadHistory() {
  const seq = ++__histSeq;
  if (!state.overview) await loadOverview(false);
  if (seq !== __histSeq) return;
  const unit = state.metric === "temperature" ? "°C" : "%";
  const filterEl = document.getElementById("historyFloorFilter");
  const allSensors = state.overview?.climate_sensors || [];
  const floors = ["全部", ...sortFloors(Array.from(new Set(allSensors.map((s) => s.floor))))];
  if (!floors.includes(state.historyFloor)) state.historyFloor = "全部";

  filterEl.innerHTML = floors
    .map((fl) => `<button class="pill ${fl === state.historyFloor ? "active" : ""}" data-fl="${escapeHtml(fl)}">${escapeHtml(fl)}</button>`)
    .join("");
  filterEl.onclick = (e) => {
    const p = e.target.closest(".pill");
    if (!p) return;
    state.historyFloor = p.dataset.fl;
    loadHistory();
  };

  if (!state.chart && window.echarts) {
    state.chart = echarts.init(document.getElementById("historyChart"), null, { renderer: "canvas" });
    window.addEventListener("resize", () => state.chart && state.chart.resize());
  }
  state.chart && state.chart.resize();

  const summaryDaysMap = { compare: 30, "24h": 30, "7d": 7, "30d": 30, "90d": 90, "210d": 0 };
  const sumDays = summaryDaysMap[state.mode] ?? 30;
  document.getElementById("dailySummaryHeading").textContent =
    sumDays === 0 ? "每日汇总 · 全部历史" : `每日汇总 · 近 ${sumDays} 天`;

  if (state.mode === "compare") {
    const res = await fetch(`/api/history/compare?metric=${state.metric}&date=${encodeURIComponent(state.compareDate)}`);
    const data = await res.json();
    if (seq !== __histSeq) return;
    renderCompareChart(data, unit);
  } else {
    const hoursMap = { "24h": 24, "7d": 24 * 7, "30d": 24 * 30, "90d": 24 * 90, "210d": 0 };
    const hours = hoursMap[state.mode] ?? 24;
    const res = await fetch(`/api/history/range?metric=${state.metric}&hours=${hours}`);
    const data = await res.json();
    if (seq !== __histSeq) return;
    renderRangeChart(data.rows || [], unit, hours);
  }

  const sumRes = await fetch(`/api/history/daily?metric=${state.metric}&days=${sumDays}`);
  const sumData = await sumRes.json();
  if (seq !== __histSeq) return;
  const rows = (sumData.summary || []).filter((r) => state.historyFloor === "全部" || r.floor === state.historyFloor);
  const tbody = document.querySelector("#dailySummaryTable tbody");
  tbody.innerHTML = rows.length
    ? rows
        .map(
          (r) => `
          <tr>
            <td class="mono">${escapeHtml(r.day)}</td>
            <td><span class="fl-dot" style="--fc:${floorVar(r.floor)}">${escapeHtml(r.floor)}</span></td>
            <td>${escapeHtml(r.display_name)}</td>
            <td class="num">${fmt1(r.min_val)}${unit}</td>
            <td class="num"><strong>${fmt1(r.avg_val)}${unit}</strong></td>
            <td class="num">${fmt1(r.max_val)}${unit}</td>
            <td class="num">${r.samples}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="empty-cell">数据持续采集中，暂无该范围历史记录</td></tr>`;
}

function groupRowsByDevice(rows, ptFn) {
  // Key strictly by device_id so two same-floor same-name sensors never merge into one curve
  const byId = new Map();
  for (const r of rows) {
    const id = r.device_id || `${r.floor}·${r.display_name}`;
    if (!byId.has(id)) byId.set(id, { id, floor: r.floor, baseLabel: `${r.floor}·${r.display_name}`, pts: [] });
    byId.get(id).pts.push(ptFn(r));
  }
  const counts = new Map();
  for (const g of byId.values()) counts.set(g.baseLabel, (counts.get(g.baseLabel) || 0) + 1);
  const out = new Map();
  for (const g of byId.values()) {
    const label = counts.get(g.baseLabel) > 1 ? `${g.baseLabel} (${String(g.id).slice(-4)})` : g.baseLabel;
    out.set(label, g);
  }
  return out;
}

function renderCompareChart(data, unit) {
  if (!state.chart) return;
  const fewLines = state.historyFloor !== "全部";
  const filterFn = (r) => state.historyFloor === "全部" || r.floor === state.historyFloor;
  const toPt = (r) => {
    const [h, min] = r.recorded_at.slice(11, 16).split(":").map(Number);
    return [+(h + min / 60).toFixed(3), r.value];
  };
  const today = groupRowsByDevice((data.today || []).filter(filterFn), toPt);
  const yest = groupRowsByDevice((data.yesterday || []).filter(filterFn), toPt);
  const series = [];
  for (const [label, g] of today.entries()) {
    const c = floorColor(g.floor);
    series.push({
      name: `${label} · ${String(data.date).slice(5)}`,
      type: "line",
      smooth: 0.35,
      showSymbol: false,
      color: c,
      lineStyle: { width: 2.2, color: c },
      areaStyle: fewLines
        ? {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: c + "26" },
              { offset: 1, color: c + "00" },
            ]),
          }
        : undefined,
      emphasis: { focus: "series" },
      data: g.pts,
    });
  }
  for (const [label, g] of yest.entries()) {
    const c = floorColor(g.floor);
    series.push({
      name: `${label} · ${String(data.prev_date).slice(5)}`,
      type: "line",
      smooth: 0.35,
      showSymbol: false,
      color: c,
      lineStyle: { width: 1.3, type: [4, 4], color: c, opacity: 0.6 },
      emphasis: { focus: "series" },
      data: g.pts,
    });
  }

  const narrow = window.innerWidth <= 680;
  const base = chartBase(unit);
  state.chart.clear();
  state.chart.setOption({
    ...base,
    tooltip: {
      ...base.tooltip,
      confine: true,
      formatter: (params) => {
        if (!params.length) return "";
        const h = params[0].data[0];
        const hh = String(Math.floor(h)).padStart(2, "0");
        const mm = String(Math.round((h - Math.floor(h)) * 60)).padStart(2, "0");
        return (
          `<div style="font-family:${cssVar("--mono")};font-size:11px;opacity:.6;margin-bottom:6px">${hh}:${mm}</div>` +
          params.map((p) => `${p.marker}${p.seriesName}&nbsp;&nbsp;<b>${p.data[1]}${unit}</b>`).join("<br/>")
        );
      },
    },
    grid: { top: 18, left: narrow ? 40 : 52, right: narrow ? 18 : 16, bottom: 54 },
    xAxis: {
      type: "value",
      min: 0,
      max: 24,
      interval: narrow ? 6 : 3,
      ...xAxisStyle(),
      axisLabel: { ...xAxisStyle().axisLabel, formatter: (v) => `${String(v).padStart(2, "0")}:00` },
    },
    series,
  });
}

function renderRangeChart(rows, unit, hours = 24) {
  if (!state.chart) return;
  const filtered = rows.filter((r) => state.historyFloor === "全部" || r.floor === state.historyFloor);
  const byDev = groupRowsByDevice(filtered, (r) => [r.recorded_at.slice(0, 16).replace("T", " "), r.value]);
  const isLong = hours === 0 || hours > 24 * 45;
  const series = Array.from(byDev.entries()).map(([name, g]) => {
    const c = floorColor(g.floor);
    return {
      name,
      type: "line",
      smooth: hours > 0 && hours <= 24 * 14 ? 0.3 : false,
      sampling: "lttb",
      showSymbol: false,
      color: c,
      lineStyle: { width: isLong ? 1.2 : 1.8, color: c },
      areaStyle:
        byDev.size <= 1 || state.historyFloor !== "全部"
          ? {
              color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: c + "2e" },
                { offset: 1, color: c + "00" },
              ]),
            }
          : undefined,
      emphasis: { focus: "series" },
      data: g.pts,
    };
  });

  const useZoom = hours === 0 || hours >= 24 * 7;
  const narrow = window.innerWidth <= 680;
  const base = chartBase(unit);
  const lineS = cssVar("--line-strong"), accent = cssVar("--accent"), ink3 = cssVar("--ink-3");
  state.chart.clear();
  state.chart.setOption({
    ...base,
    tooltip: { ...base.tooltip, confine: true },
    legend: { ...base.legend, bottom: useZoom ? 40 : 0 },
    grid: { top: 18, left: narrow ? 40 : 52, right: narrow ? 18 : 16, bottom: useZoom ? 92 : 54 },
    dataZoom: useZoom
      ? [
          { type: "inside", start: 0, end: 100 },
          {
            type: "slider",
            height: 20,
            bottom: 6,
            start: 0,
            end: 100,
            borderColor: "transparent",
            backgroundColor: cssVar("--line"),
            fillerColor: accent + "22",
            dataBackground: { lineStyle: { color: lineS }, areaStyle: { color: lineS, opacity: 0.4 } },
            selectedDataBackground: { lineStyle: { color: accent }, areaStyle: { color: accent, opacity: 0.15 } },
            handleStyle: { color: cssVar("--surface"), borderColor: accent },
            moveHandleStyle: { color: accent, opacity: 0.4 },
            textStyle: { color: ink3, fontSize: 10 },
          },
        ]
      : [],
    xAxis: { type: "time", ...xAxisStyle() },
    series,
  });
}

/* ───────────── BLE flash archive ───────────── */

let __blePollTimer = null;
let __lastSyncedCount = null;

async function loadBleSyncStatus() {
  try {
    const res = await fetch("/api/ble-history/status");
    const data = await res.json();
    const sensors = data.sensors || [];
    const syncedCount = sensors.filter((s) => s.history_imported).length;
    const invalidCount = sensors.reduce((n, s) => n + (s.last_sync_result?.invalid_records || 0), 0);

    const radarBadge = document.getElementById("bleRadarBadge");
    if (data.state === "downloading" || data.state === "importing") {
      radarBadge.className = "badge badge-warn";
      radarBadge.textContent = `正在导入 · ${data.current_name || ""}`;
    } else if (data.state === "scanning") {
      radarBadge.className = "badge badge-warn";
      radarBadge.textContent = "正在扫描附近蓝牙设备";
    } else if (data.unsynced_count === 0) {
      radarBadge.className = invalidCount ? "badge badge-warn" : "badge badge-ok";
      radarBadge.textContent = invalidCount
        ? `${sensors.length} 台已收齐，跳过 ${invalidCount} 条异常记录`
        : `${sensors.length} 台已全部导齐`;
    } else {
      radarBadge.className = "badge badge-ok";
      radarBadge.textContent = `自动感应中 · 已导 ${syncedCount}/${sensors.length}`;
    }

    const subEl = document.getElementById("bleSyncSubtext");
    const statusText = data.state !== "idle" ? data.last_message : data.last_error;
    subEl.textContent = statusText
      ? stripEmoji(statusText)
      : "温湿度计可保存约 200 天的历史。将它放在一楼电脑 3 米内约 1 分钟，即可自动导入。";

    const progWrap = document.getElementById("bleProgressWrap");
    const busy = ["downloading", "importing", "scanning"].includes(data.state);
    progWrap.classList.toggle("hidden", !busy);
    if (busy) {
      const pct = data.state === "scanning" ? 8 : data.progress_pct || 0;
      document.getElementById("bleProgressTitle").textContent =
        data.state === "scanning"
          ? stripEmoji(data.last_message)
          : `${stripEmoji(data.last_message)}（${(data.progress_received || 0).toLocaleString()} / ${(data.progress_total || 0).toLocaleString()} 小时）`;
      document.getElementById("bleProgressPct").textContent = data.state === "scanning" ? "扫描中" : `${pct}%`;
      document.getElementById("bleProgressBar").style.width = `${Math.max(4, pct)}%`;
    }

    const now = Date.now();
    const windowMs = 210 * 86400000;
    const winStart = now - windowMs;
    const pctOf = (iso) => Math.max(0, Math.min(100, ((new Date(iso).getTime() - winStart) / windowMs) * 100));

    document.getElementById("bleSyncSensorsGrid").innerHTML = sensors
      .map((s) => {
        const badge = s.is_downloading_now
          ? `<span class="badge badge-warn">读取中</span>`
          : s.history_imported
          ? `<span class="badge badge-ok">已导入</span>`
          : `<span class="badge badge-warn">待靠近同步</span>`;
        const cov =
          s.first_at && s.last_at
            ? `<div class="coverage"><i style="left:${pctOf(s.first_at)}%;width:${Math.max(1, pctOf(s.last_at) - pctOf(s.first_at))}%"></i></div>
               <div class="coverage-axis"><span>${s.first_at.slice(0, 10)}</span><span>${s.last_at.slice(0, 10)}</span></div>`
            : `<div class="coverage"></div><div class="coverage-axis"><span>尚无历史</span><span></span></div>`;
        const invalid = s.last_sync_result?.invalid_records || 0;
        const warn =
          invalid ? `<div class="a-warn">有 ${invalid} 条异常记录未入库，原始数据已保留。</div>`
          : !s.history_imported && s.battery !== null && s.battery !== undefined && s.battery <= 10
            ? `<div class="a-warn">电量仅 ${s.battery}%：请先带电拿到一楼电脑旁导完数据，再更换电池。</div>`
            : !s.history_imported
            ? `<div class="a-hint">拿到一楼电脑 3 米内停留约 1 分钟，导完放回原处。</div>`
            : "";
        return `
          <div class="archive-card" style="--fc:${floorVar(s.floor)}">
            <div class="a-head">
              <span class="a-name"><span class="code">${floorCode(s.floor)}</span>${escapeHtml(s.name)}</span>
              ${badge}
            </div>
            <div class="a-days">${s.distinct_days || 0}<small>天历史 · ${(s.total_climate_rows ?? (s.total_temp_rows || 0)).toLocaleString()} 条</small></div>
            ${cov}
            <div class="a-meta"><span class="mono">${escapeHtml(s.mac)}</span><span class="${s.battery !== null && s.battery <= 10 ? "tone-err" : ""}">电量 ${s.battery ?? "—"}%</span></div>
            ${warn}
          </div>`;
      })
      .join("");

    if (__lastSyncedCount !== null && syncedCount > __lastSyncedCount) {
      showToast("新的温湿度计历史数据已自动导入");
      state.sparkAt = 0;
      await loadOverview(false);
      if (document.getElementById("tab-history").classList.contains("active")) await loadHistory();
    }
    __lastSyncedCount = syncedCount;

    clearTimeout(__blePollTimer);
    const onHistTab = document.getElementById("tab-history").classList.contains("active");
    if (data.state !== "idle") __blePollTimer = setTimeout(loadBleSyncStatus, 1500);
    else if (onHistTab && data.unsynced_count > 0) __blePollTimer = setTimeout(loadBleSyncStatus, 4000);
  } catch (_) {}
}

document.getElementById("btnBleSyncNow").addEventListener("click", async () => {
  const button = document.getElementById("btnBleSyncNow");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const res = await fetch("/api/ble-history/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force_all: false }),
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (data.busy) showToast("蓝牙同步正在进行，请稍候");
    else if (data.started) showToast("已启动蓝牙扫描，正在搜索附近的温湿度计…");
    else showToast("蓝牙扫描未启动，请稍后重试");
    await loadBleSyncStatus();
  } catch {
    showToast("蓝牙同步请求失败，请稍后重试");
  } finally {
    button.disabled = false;
  }
});

/* ───────────── diagnostics ───────────── */

async function loadDiagnostics() {
  const res = await fetch("/api/diagnostics");
  const data = await res.json();
  if (!data.configured) return;

  document.getElementById("diagRecommendations").innerHTML = (data.recommendations || [])
    .map((r) => {
      const warn = r.includes("异常") || r.includes("离线") || r.includes("未正常");
      const txt = escapeHtml(stripEmoji(r)).replace(/【(.+?)】/g, "<b>$1</b>　");
      return `<li class="rec-item ${warn ? "warn" : "ok"}"><div>${txt}</div></li>`;
    })
    .join("");

  const gws = data.gateways || [];
  document.querySelector("#gatewayTable tbody").innerHTML = gws.length
    ? gws
        .map(
          (g) => `
        <tr>
          <td><strong>${escapeHtml(g.display_name)}</strong></td>
          <td><span class="fl-dot" style="--fc:${floorVar(g.floor)}">${escapeHtml(g.floor)}</span></td>
          <td><code>${escapeHtml(g.model)}</code></td>
          <td>${g.online ? '<span class="badge badge-ok">在线</span>' : '<span class="badge badge-err">离线</span>'}</td>
          <td>${escapeHtml(g.reason)}</td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="empty-cell">未检测到内置蓝牙网关的小米设备</td></tr>`;

  const typeLabels = { climate_sensor: "温湿度计", switch: "开关 / 插座", speaker: "小爱音箱", gateway: "网关", heater: "美的电暖器", other: "其他" };
  document.querySelector("#allDevicesTable tbody").innerHTML = (data.all_devices || [])
    .map(
      (d) => `
      <tr>
        <td><strong>${escapeHtml(d.display_name)}</strong></td>
        <td>${typeLabels[d.device_type] || escapeHtml(d.device_type)}</td>
        <td><span class="fl-dot" style="--fc:${floorVar(d.floor)}">${escapeHtml(d.floor)}</span></td>
        <td>${escapeHtml(d.room || "—")}</td>
        <td><code>${escapeHtml(d.model || "—")}</code></td>
        <td>${
          d.signal_status === "healthy"
            ? '<span class="badge badge-ok">在线</span>'
            : d.signal_status === "stale"
            ? `<span class="badge badge-warn">${escapeHtml(d.signal_note)}</span>`
            : `<span class="badge badge-err">${escapeHtml(d.signal_note)}</span>`
        }</td>
        <td style="text-align:right"><button class="btn btn-ghost" style="height:28px;font-size:12px" onclick="openEditModal('${jsArg(d.device_id)}', '${jsArg(d.display_name)}', '${jsArg(d.floor)}')">改名 / 楼层</button></td>
      </tr>`
    )
    .join("");
}

/* ───────────── network ───────────── */

function routerFloor(r) {
  const f = r.floor || "";
  for (const k of FLOOR_ORDER) if (f.includes(k)) return k;
  const n = r.name || "";
  for (const k of FLOOR_ORDER) if (n.startsWith(k)) return k;
  return f || "其他";
}

function fmtBps(bps) {
  const n = Number(bps) || 0;
  if (n <= 0) return "";
  if (n < 1024) return `${n} bps`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} Kbps`;
  return `${(n / (1024 * 1024)).toFixed(2)} Mbps`;
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (!s) return "—";
  if (s < 60) return `${s} 秒`;
  const mins = Math.floor(s / 60);
  if (mins < 60) return `${mins} 分钟`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  if (hrs < 24) return remM ? `${hrs} 小时 ${remM} 分` : `${hrs} 小时`;
  const days = Math.floor(hrs / 24);
  const remH = hrs % 24;
  return remH ? `${days} 天 ${remH} 小时` : `${days} 天`;
}

function renderNetworkClients(data) {
  const clients = data.clients || [];
  const summary = data.client_summary || {};
  const counts = summary.counts || { total: clients.length, personal: 0, smart_home: 0, router: 0, other: 0 };

  const subEl = document.getElementById("netClientsSub");
  if (subEl) {
    const upStr = summary.wan_uptime_seconds ? ` · 宽带持续在线 ${fmtDuration(summary.wan_uptime_seconds)}` : "";
    subEl.textContent = `${summary.source_label || "局域网实时发现"}${upStr} · 停留此页每 60 秒自动刷新`;
  }

  const speedEl = document.getElementById("netSpeedMeta");
  if (speedEl) {
    const dn = Number(summary.total_down_bps) || 0;
    const up = Number(summary.total_up_bps) || 0;
    if (dn > 0 || up > 0) {
      speedEl.innerHTML = `<span class="sw-total-item active">↓ ${fmtBps(dn) || "0 bps"}</span><span class="sw-total-sep">·</span><span class="sw-total-item">↑ ${fmtBps(up) || "0 bps"}</span>`;
    } else {
      speedEl.innerHTML = `<span class="sw-total-item">总在线 ${counts.total} 台</span>`;
    }
  }

  const tabs = [
    { key: "all", label: `全部 (${counts.total})` },
    { key: "personal", label: `手机 / 电脑 (${counts.personal})` },
    { key: "smart_home", label: `智能家居 & 监控 (${counts.smart_home})` },
    { key: "router", label: `路由节点 (${counts.router})` },
  ];
  if (counts.other > 0) tabs.push({ key: "other", label: `其他 (${counts.other})` });

  const filterEl = document.getElementById("netClientFilter");
  if (filterEl) {
    filterEl.innerHTML = tabs
      .map((t) => `<button class="pill ${t.key === state.netClientCategory ? "active" : ""}" data-cat="${t.key}">${escapeHtml(t.label)}</button>`)
      .join("");
    filterEl.onclick = (e) => {
      const btn = e.target.closest(".pill");
      if (!btn) return;
      state.netClientCategory = btn.dataset.cat;
      renderNetworkClients(state.network || data);
    };
  }

  const visible = state.netClientCategory === "all"
    ? clients
    : clients.filter((c) => c.category === state.netClientCategory);

  const tbody = document.querySelector("#lanClientsTable tbody");
  if (!tbody) return;
  if (!visible.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">该分类暂无在线设备</td></tr>`;
    return;
  }

  tbody.innerHTML = visible
    .map((c) => {
      const badges = [];
      if (c.is_self) badges.push(`<span class="cli-tag cli-tag-self">本机</span>`);
      if (c.system && c.system !== "other") badges.push(`<span class="cli-tag">${escapeHtml(c.system.toUpperCase())}</span>`);
      if (c.ipv6) badges.push(`<span class="cli-tag">IPv6</span>`);
      const renameBtn = c.mac
        ? `<button type="button" class="cli-rename" data-mac="${escapeHtml(c.mac)}" data-alias="${escapeHtml(c.custom_alias || "")}" data-def="${escapeHtml(c.default_name || c.display_name)}" title="为该设备添加备注名">备注</button>`
        : "";

      const accessMain = c.attached_node
        ? escapeHtml(c.attached_node)
        : escapeHtml(c.access_label || "FTTR 全屋网络");
      const bandPart = c.is_wired
        ? ` · ${escapeHtml(c.access_label || "网线")}${c.link_speed_mbps ? ` (${c.link_speed_mbps}M)` : ""}`
        : c.wifi_freq
          ? ` · ${escapeHtml(c.wifi_freq)}`
          : "";
      const rssiNote =
        !c.is_wired && c.rssi !== null && c.rssi !== undefined
          ? ` <span class="mono${c.weak_signal ? " tone-err" : ""}">${c.rssi} dBm</span>`
          : "";

      const dn = Number(c.down_bps) || 0;
      const up = Number(c.up_bps) || 0;
      const hasTraffic = dn > 0 || up > 0;
      const speedHtml = hasTraffic
        ? `<div class="cli-speed active">${dn > 0 ? `<span>↓ ${fmtBps(dn)}</span>` : ""}${up > 0 ? `<span>↑ ${fmtBps(up)}</span>` : ""}</div>`
        : `<span class="cli-idle">空闲</span>`;

      return `
        <tr>
          <td>
            <div class="cli-name-row">
              <strong>${escapeHtml(c.display_name)}</strong>
              ${badges.join("")}
              ${renameBtn}
            </div>
            ${c.subtitle ? `<div class="cli-sub">${escapeHtml(c.subtitle)}</div>` : ""}
          </td>
          <td>
            <div class="cli-kind"><span class="cli-cat-dot cat-${escapeHtml(c.category)}"></span>${escapeHtml(c.kind_label || "设备")}</div>
            <div class="cli-sub">${accessMain}${bandPart}${rssiNote}</div>
          </td>
          <td class="num">${speedHtml}</td>
          <td class="num"><span class="mono">${fmtDuration(c.online_seconds)}</span></td>
          <td>
            <div class="mono">${escapeHtml(c.ip)}</div>
            <div class="cli-sub mono">${escapeHtml(c.mac || "—")}</div>
          </td>
        </tr>`;
    })
    .join("");

  tbody.onclick = async (e) => {
    const btn = e.target.closest(".cli-rename");
    if (!btn) return;
    const mac = btn.dataset.mac;
    const cur = btn.dataset.alias || "";
    const defName = btn.dataset.def || "";
    const next = window.prompt(`为设备「${defName}」(${mac}) 设置备注名（留空恢复默认名）：`, cur);
    if (next === null) return;
    try {
      const res = await fetch(`/api/network/clients/${encodeURIComponent(mac)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ alias: next }),
      });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(out.detail || "保存失败");
      showToast(out.alias ? `已备注为「${out.alias}」` : "已恢复默认名称");
      await loadNetwork();
    } catch (err) {
      showToast(err.message);
    }
  };
}

async function loadNetwork() {
  const res = await fetch("/api/network");
  const data = await res.json();
  state.network = data;
  const lat = data.latency || {};
  const summary = data.client_summary || {};
  const counts = summary.counts || {};
  const ms = (v) => (v !== null && v !== undefined ? `${v}<small>ms</small>` : null);

  const inet = document.getElementById("netInternetMs");
  inet.innerHTML = ms(lat.internet_dns_ms) || "离线";
  inet.className = `kpi-value ${lat.internet_online ? "" : "tone-err"}`;
  document.getElementById("netInternetSub").textContent = lat.internet_online ? "访问正常" : "外网连接异常";
  document.getElementById("netMasterMs").innerHTML = ms(lat.master_optical_ms) || "不可达";
  const netMasterSub = document.getElementById("netMasterSub");
  if (netMasterSub) netMasterSub.textContent = data.gateway_ip || "—";
  document.getElementById("netGatewayMs").innerHTML = ms(lat.broadband_gateway_ms) || "--";
  document.getElementById("netGatewaySub").textContent = data.gateway_ip || "—";
  document.getElementById("netModeText").textContent = data.subnet_mode || "--";
  const totalOnline = counts.total || data.lan_arp_count || 0;
  const personalCount = counts.personal || 0;
  document.getElementById("netLocalIpSub").textContent =
    personalCount > 0
      ? `本机 ${data.local_ip || "—"} · 共 ${totalOnline} 台在线（手机/电脑 ${personalCount} 台）`
      : `本机 ${data.local_ip || "—"} · 在线终端 ${totalOnline} 台`;

  const routers = data.routers || [];
  const groups = new Map();
  for (const r of routers) {
    const f = routerFloor(r);
    if (!groups.has(f)) groups.set(f, []);
    groups.get(f).push(r);
  }
  const html = sortFloors(Array.from(groups.keys()))
    .map((fl) => {
      const nodes = groups
        .get(fl)
        .map((r) => {
          const isMaster = /主光猫|主路由/.test(r.name) || r.ip === data.gateway_ip;
          const parts = String(r.name).split(" · ");
          const loc = parts.length > 1 ? parts[0] : "";
          const title = parts.length > 1 ? parts.slice(1).join(" · ") : r.name;
          const nodeClients = (r.attached_clients && r.attached_clients.length)
            ? r.attached_clients
            : (r.attached_xiaomi || []).map((x) => ({
                display_name: x.name,
                ip: x.local_ip,
                rssi: x.rssi,
                category: "smart_home",
                wifi_freq: "2.4G",
                is_wired: false,
                weak_signal: x.rssi !== null && x.rssi !== undefined && x.rssi <= -70,
              }));
          const fmtLinkMbps = (m) => (m >= 1000 ? `${(m / 1000).toFixed(m % 1000 === 0 ? 0 : 1)}G` : m ? `${m}M` : "");
          const clients = nodeClients.length
            ? nodeClients
                .map((c) => {
                  const bandLabel = c.is_wired ? "有线" : (c.wifi_freq || "无线");
                  const bandCls = c.is_wired ? "wired" : c.wifi_freq === "5G" ? "band-5g" : "band-2g";
                  const tip = [
                    c.kind_label || "",
                    c.wireless_mode || "",
                    c.link_speed_mbps ? `协商 ${c.link_speed_mbps} Mbps` : "",
                    c.ip || "",
                    c.mac || "",
                  ]
                    .filter(Boolean)
                    .join(" · ");
                  const rightMeta = c.is_wired
                    ? `<span class="rssi wired-link">网线${c.link_speed_mbps ? ` · ${fmtLinkMbps(c.link_speed_mbps)}` : ""}</span>`
                    : `<span class="rssi${c.weak_signal ? " weak" : ""}">${
                        c.rssi !== null && c.rssi !== undefined ? `${c.rssi} dBm` : "无线"
                      }${c.weak_signal ? `<em class="weak-pill">偏弱</em>` : ""}${rssiBars(c.rssi)}</span>`;
                  return `
                <div class="client${c.weak_signal ? " is-weak" : ""}" title="${escapeHtml(tip)}">
                  <span class="client-left">
                    <i class="cli-cat-dot cat-${escapeHtml(c.category || "other")}"></i>
                    <span class="client-name">${escapeHtml(c.display_name)}</span>
                    ${c.is_self ? `<span class="cli-mini-tag self">本机</span>` : ""}
                    <span class="cli-mini-tag ${bandCls}">${escapeHtml(bandLabel)}</span>
                    ${c.ip ? `<span class="ip">${escapeHtml(c.ip.replace(/^192\.168\.1\./, "."))}</span>` : ""}
                  </span>
                  ${rightMeta}
                </div>`;
                })
                .join("")
            : `<div class="node-empty">当前无终端挂载在此节点</div>`;
          return `
            <div class="node ${isMaster ? "is-master" : ""}">
              <div class="node-head">
                <div class="node-title">${escapeHtml(title)}${loc ? `<span class="node-loc">${escapeHtml(loc)}</span>` : ""}</div>
                <span class="node-head-right">
                  <span class="node-count">${nodeClients.length} 台</span>
                  ${r.online ? '<span class="badge badge-ok">在线</span>' : '<span class="badge badge-err">离线</span>'}
                </span>
              </div>
              <div class="node-sub"><span>${escapeHtml(r.mode)}</span><span class="mono">${escapeHtml(r.ip)}</span>${
                r.latency_ms !== null && r.latency_ms !== undefined ? `<span class="mono">${r.latency_ms} ms</span>` : ""
              }</div>
              <div class="node-clients">${clients}</div>
            </div>`;
        })
        .join("");
      return `
        <div class="topo-floor" style="--fc:${floorVar(fl)}">
          <div class="topo-floor-label"><span class="code">${floorCode(fl)}</span><span class="cn">${escapeHtml(fl)}</span></div>
          <div class="topo-nodes">${nodes}</div>
        </div>`;
    })
    .join("");
  document.getElementById("routerNodesGrid").innerHTML = html || `<div class="empty-state">暂无路由数据</div>`;

  renderNetworkClients(data);
}

document.getElementById("btnRefreshNet").addEventListener("click", async () => {
  showToast("正在检测全屋路由延迟…");
  await loadNetwork();
  showToast("全屋网络状态已刷新");
});

/* ───────────── cameras & NAS ───────────── */

async function loadCamerasMeta() {
  try {
    const res = await fetch("/api/cameras");
    const data = await res.json();
    const cam0 = (data.cameras || [])[0];
    const camDesc = document.getElementById("camMetaDesc");
    if (camDesc) {
      camDesc.textContent = cam0
        ? `${cam0.name} · ${cam0.resolution} · ${cam0.ip}`
        : "尚未配置海康摄像头，请点击「接入向导」填入 IP 与管理员密码";
    }
    const nas = data.storage_nas;
    const badge = document.getElementById("nasStatusBadge");
    const info = document.getElementById("nasMetaInfo");
    const barWrap = document.getElementById("nasDiskBarWrap");
    if (!nas || !badge || !info) return;
    badge.className = nas.online ? "badge badge-ok" : "badge badge-err";
    badge.textContent = nas.online ? "H90 已挂载" : "H90 未连接";
    if (nas.mounted) {
      info.innerHTML = `<span class="mono">${escapeHtml(nas.ip)}</span> · 共 <b>${nas.date_count}</b> 天 1080P 录像，直接从 H90 硬盘流式读取`;
      barWrap.classList.remove("hidden");
      document.getElementById("nasDiskText").textContent = `已用 ${nas.used_gb} GB / ${nas.total_gb} GB · 剩余 ${nas.free_gb} GB`;
      document.getElementById("nasDatesRangeText").textContent =
        nas.oldest_date && nas.latest_date ? `${nas.oldest_date} → ${nas.latest_date}` : "";
      document.getElementById("nasDiskFill").style.width = `${Math.min(100, nas.used_pct)}%`;
      await loadNasDates();
    } else {
      info.textContent = "尚未挂载海康智存 Samba 共享目录";
    }
  } catch (_) {}
}

async function loadNasDates() {
  const sel = document.getElementById("nasDateSelect");
  const res = await fetch("/api/nas/dates");
  const data = await res.json();
  const dates = data.dates || [];
  if (!dates.length) {
    sel.innerHTML = `<option value="">暂无录像日期</option>`;
    return;
  }
  const current = sel.value && dates.includes(sel.value) ? sel.value : dates[0];
  sel.innerHTML = dates.map((d) => `<option value="${escapeHtml(d)}">${escapeHtml(d)}</option>`).join("");
  sel.value = current;
  sel.onchange = () => loadNasRecordings(sel.value);
  await loadNasRecordings(current);
}

async function loadNasRecordings(dateStr) {
  const listEl = document.getElementById("nasSegmentList");
  if (!dateStr) return;
  listEl.innerHTML = `<div class="empty-state">正在读取 ${escapeHtml(dateStr)} 录像列表…</div>`;
  const res = await fetch(`/api/nas/recordings?date=${encodeURIComponent(dateStr)}`);
  const data = await res.json();
  const recs = data.recordings || [];
  if (!recs.length) {
    listEl.innerHTML = `<div class="empty-state">该日期下无录像文件</div>`;
    return;
  }
  listEl.innerHTML = recs
    .map(
      (r) => `
      <div class="nas-seg-item" data-url="${escapeHtml(r.url)}" data-label="${escapeHtml(dateStr + " " + r.label)}">
        <span class="t">${escapeHtml(r.label)}</span>
        <span class="s">${r.size_mb} MB</span>
      </div>`
    )
    .join("");

  listEl.onclick = (e) => {
    const item = e.target.closest(".nas-seg-item");
    if (!item) return;
    listEl.querySelectorAll(".nas-seg-item").forEach((el) => el.classList.toggle("active", el === item));
    const player = document.getElementById("nasVideoPlayer");
    document.getElementById("nasVideoHint").style.display = "none";
    player.src = item.dataset.url;
    player.play().catch(() => {});
    showToast(`正在回放 ${item.dataset.label}`);
  };
}

function refreshOverviewCam() {
  if (document.hidden) return;
  const img = document.getElementById("overviewCamImg");
  if (img && document.getElementById("tab-overview").classList.contains("active")) {
    const next = new Image();
    const url = `/api/cameras/cam1/snapshot?t=${Date.now()}`;
    next.onload = () => (img.src = url); // swap only when loaded → no flicker
    next.src = url;
  }
}

async function syncOverviewCamMeta() {
  try {
    const res = await fetch("/api/cameras");
    if (!res.ok) return;
    const data = await res.json();
    const cam = (data.cameras || [])[0];
    const titleEl = document.getElementById("overviewCamTitle");
    const subEl = document.getElementById("overviewCamSub");
    if (cam) {
      if (titleEl && cam.name) titleEl.textContent = cam.name;
      if (subEl) subEl.textContent = `${cam.model || "局域网摄像头"} · 每 5 秒刷新`;
    } else if (data.configured === false) {
      if (subEl) subEl.textContent = "尚未配置摄像头 · 可在向导中接入";
    }
  } catch {}
}

document.getElementById("btnFullscreenCam").addEventListener("click", () => {
  const box = document.getElementById("liveCamContainer");
  if (box.requestFullscreen) box.requestFullscreen();
});

window.addEventListener("pagehide", () => {
  if (state.camSid && document.getElementById("tab-cameras")?.classList.contains("active")) {
    navigator.sendBeacon?.(`/api/cameras/cam1/stop?sid=${encodeURIComponent(state.camSid)}`);
  }
});

/* ───────────── boot ───────────── */

const footHost = document.getElementById("footHost");
if (footHost && location.host) footHost.textContent = location.host;

loadOverview(false);
loadBleSyncStatus();
syncOverviewCamMeta();
refreshOverviewCam();
setInterval(refreshOverviewCam, 5000);
setInterval(() => {
  if (document.hidden) return;
  if (document.getElementById("tab-overview").classList.contains("active")) {
    loadOverview(false);
  }
}, 15000);
setInterval(() => {
  if (document.hidden) return;
  if (document.getElementById("tab-network").classList.contains("active")) {
    loadNetwork().catch(() => {});
  }
}, 60000);

const initialTab = location.hash.slice(1);
if (initialTab && document.getElementById(`tab-${initialTab}`) && initialTab !== "overview") {
  switchTab(initialTab);
}
window.addEventListener("hashchange", () => {
  const t = location.hash.slice(1);
  const active = document.querySelector(".tab.active")?.dataset.tab;
  if (t && t !== active && document.getElementById(`tab-${t}`)) switchTab(t);
});
