(() => {
  "use strict";

  const axis = {forward_m_s: 0, right_m_s: 0, up_m_s: 0, yaw_clockwise_rad_s: 0};
  const limits = {forward_m_s: 3, right_m_s: 3, up_m_s: 1, yaw_clockwise_rad_s: 1.5};
  const ui = Object.fromEntries([
    ["drone", document.querySelector("#drone")], ["feedback", document.querySelector("#feedback")],
    ["log", document.querySelector("#status-log")], ["hub", document.querySelector("#hub-status")],
    ["clients", document.querySelector("#active-clients-display")], ["mapStatus", document.querySelector("#map-status")],
    ["mapArea", document.querySelector("#map-area")], ["enu", document.querySelector("#enu-map")],
  ]);
  let socket, timer, operatorId = null, controlReady = false, velocityActive = false, velocityReady = false, latestDrones = [], logLines = [];

  const SVG_NS = "http://www.w3.org/2000/svg";

  // Top-view quadcopter glyph. The nose wedge points along the icon's local +Y,
  // so rotating the element by the course angle points it along the track.
  // DRONE_GLYPH is plain SVG markup so it can be reused inside the map marker
  // (HTML) and inside the ENU mini-map (<g>) without a nested <svg>.
  const DRONE_GLYPH = [
    '<circle class="glyph-halo" cx="28" cy="28" r="22.5"/>',
    '<g class="glyph-arms">',
    '<line x1="28" y1="28" x2="14" y2="14"/><line x1="28" y1="28" x2="42" y2="14"/>',
    '<line x1="28" y1="28" x2="14" y2="42"/><line x1="28" y1="28" x2="42" y2="42"/>',
    "</g>",
    '<g class="glyph-rotors">',
    '<g transform="rotate(45 14 14)"><ellipse cx="14" cy="14" rx="7.6" ry="3.1"/></g>',
    '<g transform="rotate(-45 42 14)"><ellipse cx="42" cy="14" rx="7.6" ry="3.1"/></g>',
    '<g transform="rotate(-45 14 42)"><ellipse cx="14" cy="42" rx="7.6" ry="3.1"/></g>',
    '<g transform="rotate(45 42 42)"><ellipse cx="42" cy="42" rx="7.6" ry="3.1"/></g>',
    "</g>",
    '<path class="glyph-body" d="M28 14 L34.6 30.4 Q28 35 21.4 30.4 Z"/>',
    '<path class="glyph-nose" d="M28 9.8 L32.2 18.2 L23.8 18.2 Z"/>',
    '<circle class="glyph-hub" cx="28" cy="27" r="2.1"/>',
  ].join("");
  const DRONE_ICON = `<svg class="drone-glyph" viewBox="0 0 56 56" aria-hidden="true">${DRONE_GLYPH}</svg>`;

  const map = {
    instance: null, marker: null, markerIcon: null, markerLabel: null,
    track: [], polyline: null, initialized: false,
    enu: null, trackEnu: [],
    // Course over ground derived from position deltas: the wire contract has no
    // heading field, so this is the honest thing the map can show.
    course: {deg: 0, source: null, east: null, north: null, known: false},
    gpsRefLat: null, gpsRefLon: null,
  };

  const selected = () => ui.drone.value;
  const current = () => latestDrones.find(item => item.drone_id === selected()) || null;
  const report = text => { ui.feedback.textContent = text; };
  const log = text => {
    logLines.unshift(`[${new Date().toLocaleTimeString()}] ${text}`);
    logLines = logLines.slice(0, 60); ui.log.textContent = logLines.join("\n");
  };
  const send = (payload, quiet = false) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) { if (!quiet) report("网页与 Hub 的连接已断开。"); return false; }
    socket.send(JSON.stringify(payload)); return true;
  };
  const fmt = (value, suffix = "", digits = 2) => Number.isFinite(value) ? `${value.toFixed(digits)}${suffix}` : "--";

  function renderAxis() {
    for (const [name, value] of Object.entries(axis)) document.querySelector(`[data-axis="${name}"]`).value = value.toFixed(2);
  }
  function zeroVelocity() {
    Object.keys(axis).forEach(key => { axis[key] = 0; }); renderAxis();
    if (controlReady && velocityActive) send({op: "velocity", drone_id: selected(), ...axis}, true);
  }
  function sendAction(action) {
    if (!controlReady) { report("请先取得控制权，并等待机载 lease 就绪。"); return; }
    const payload = {op: "action", drone_id: selected(), action};
    if (action === "takeoff") payload.relative_altitude_m = Number(document.querySelector("#alt").value);
    send(payload); log(`发送动作：${action}`);
  }
  function updateControlAvailability(drone) {
    controlReady = Boolean(drone && drone.controller_operator_id === operatorId && drone.control_lease_active);
    velocityActive = drone?.vehicle_state?.velocity_control_active === true;
    velocityReady = drone?.vehicle_state?.velocity_control_ready === true;
    document.querySelectorAll("[data-action]").forEach(button => { button.disabled = !controlReady; });
    const start = document.querySelector('[data-action="velocity_control_start"]');
    if (start) start.disabled = !controlReady || !velocityReady || velocityActive;
    const velocityStatus = document.querySelector("#velocity-status");
    if (velocityActive) { velocityStatus.textContent = "速度控制已启用"; velocityStatus.className = "mode-badge mode-active"; }
    else if (velocityReady) { velocityStatus.textContent = "可进入速度控制"; velocityStatus.className = "mode-badge mode-ready"; }
    else { velocityStatus.textContent = "等待飞行状态稳定"; velocityStatus.className = "mode-badge"; }
    if (controlReady) report("控制权和机载 lease 已就绪，可以解锁或起飞。");
    else if (drone?.controller_operator_id === operatorId) report("已向机载端请求控制权，等待 lease 确认…");
  }
  function updateDeviceSelector(drones) {
    const prior = selected();
    ui.drone.replaceChildren();
    if (!drones.length) ui.drone.add(new Option("-- 等待无人机连接 --", ""));
    for (const drone of drones) ui.drone.add(new Option(`${drone.drone_id}${drone.online ? "" : "（离线）"}${drone.conflicted ? "（身份冲突）" : ""}`, drone.drone_id));
    ui.drone.value = drones.some(item => item.drone_id === prior) ? prior : (drones[0]?.drone_id || "");
  }
  function updateClients(drones) {
    ui.clients.replaceChildren();
    if (!drones.length) { ui.clients.textContent = "暂无 V1 agent 注册。"; return; }
    for (const drone of drones) {
      const row = document.createElement("div"); row.className = "drone-row";
      row.append(Object.assign(document.createElement("span"), {textContent: drone.drone_id}));
      row.append(Object.assign(document.createElement("span"), {textContent: drone.conflicted ? "身份冲突" : drone.online ? "在线" : "离线"}));
      ui.clients.append(row);
    }
  }
  function fillInfo(drone) {
    const state = drone?.vehicle_state || {}, telemetry = drone?.telemetry || {}, battery = drone?.battery || {};
    const gps = telemetry.gps, enu = telemetry.position_enu_m;
    const values = {
      status: state.status || "--", flight_mode: state.flight_mode || "--", altitude: fmt(state.relative_altitude_m, " m"),
      control: drone ? (drone.control_lease_active ? "lease 就绪" : drone.controller_operator_id ? "正在获取 lease" : "未取得") : "--",
      gps: gps ? `${fmt(gps.latitude_deg, "", 6)}, ${fmt(gps.longitude_deg, "", 6)}` : "--",
      enu: enu ? `E ${fmt(enu.east)} / N ${fmt(enu.north)} / U ${fmt(enu.up)} m` : "--",
      battery: battery.remaining_percent != null ? `${fmt(battery.remaining_percent, "%", 0)}${battery.voltage_v != null ? ` · ${fmt(battery.voltage_v, " V")}` : ""}` : fmt(battery.voltage_v, " V"),
      online: drone?.online ? "在线" : "离线",
    };
    for (const [key, value] of Object.entries(values)) { const element = document.querySelector(`[data-info="${key}"]`); if (element) element.textContent = value; }
    updateReadonlyMap(gps, enu, state, telemetry);
  }

  // --- map -----------------------------------------------------------------

  const compass = degrees => (degrees % 360 + 360) % 360;
  function lerpAngle(from, to, factor) {
    const delta = ((to - from + 540) % 360) - 180;
    return compass(from + delta * factor);
  }
  function headingText(degrees, known) {
    return known ? `${compass(degrees).toFixed(0).padStart(3, "0")}°` : "--";
  }
  // Course over ground is the fallback for agents that do not report
  // ``telemetry.heading_deg``: only a real displacement rotates the icon, so
  // GPS noise while hovering cannot spin it.
  function updateCourse(source, east, north) {
    const course = map.course;
    if (course.source !== source || !Number.isFinite(course.east) || !Number.isFinite(course.north)) {
      Object.assign(course, {source, east, north});
      return course.deg;
    }
    const deltaEast = east - course.east;
    const deltaNorth = north - course.north;
    if (Math.hypot(deltaEast, deltaNorth) < 0.15) return course.deg;
    const target = compass(Math.atan2(deltaEast, deltaNorth) * 180 / Math.PI);
    course.deg = lerpAngle(course.deg, target, 0.6);
    course.known = true;
    course.east = east; course.north = north;
    return course.deg;
  }
  function gpsToMetres(gps) {
    if (!Number.isFinite(gps.latitude_deg) || !Number.isFinite(gps.longitude_deg)) return null;
    if (!Number.isFinite(map.gpsRefLat)) { map.gpsRefLat = gps.latitude_deg; map.gpsRefLon = gps.longitude_deg; }
    const north = (gps.latitude_deg - map.gpsRefLat) * 111320;
    const east = (gps.longitude_deg - map.gpsRefLon) * 111320 * Math.cos(map.gpsRefLat * Math.PI / 180);
    return {east, north};
  }
  function buildMarker() {
    const node = document.createElement("div"); node.className = "drone-marker";
    const icon = document.createElement("div"); icon.className = "drone-marker-icon"; icon.innerHTML = DRONE_ICON;
    const label = document.createElement("div"); label.className = "drone-marker-label";
    node.append(icon, label);
    map.markerIcon = icon; map.markerLabel = label;
    return node;
  }
  function updateAmapMarker(position, courseDeg, altitudeText) {
    if (!map.marker) {
      map.marker = new AMap.Marker({
        position, content: buildMarker(), offset: new AMap.Pixel(-28, -28), zIndex: 120,
        title: "无人机位置（图标朝向为航迹向）",
      });
      map.instance.add(map.marker);
      map.instance.setZoomAndCenter(17, position);
      ui.mapStatus.textContent = "高德地图：只读位置与本次会话轨迹。";
    } else map.marker.setPosition(position);
    if (map.markerIcon) map.markerIcon.style.transform = `rotate(${compass(courseDeg)}deg)`;
    if (map.markerLabel) {
      map.markerLabel.textContent = altitudeText;
      map.markerLabel.hidden = !altitudeText;
    }
    const last = map.track.at(-1);
    if (!last || last[0] !== position[0] || last[1] !== position[1]) {
      map.track.push(position); if (map.track.length > 2000) map.track.shift();
      if (!map.polyline) {
        map.polyline = new AMap.Polyline({path: map.track, strokeColor: "#448aff", strokeWeight: 5, strokeOpacity: 0.85});
        map.instance.add(map.polyline);
      } else map.polyline.setPath(map.track);
    }
  }

  // Local ENU mini-map used when no Amap key is configured (or the map fails).
  const ENU_VIEW = {width: 480, height: 360, minSpan: 24, maxSpan: 4000};
  const GRID_STEPS = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000];
  function svgElement(name, attributes) {
    const node = document.createElementNS(SVG_NS, name);
    for (const [key, value] of Object.entries(attributes || {})) node.setAttribute(key, value);
    return node;
  }
  function ensureEnuStage() {
    if (map.enu) return map.enu;
    ui.enu.replaceChildren();
    const {width, height} = ENU_VIEW;
    const svg = svgElement("svg", {class: "enu-stage", viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: "xMidYMid slice"});
    const grid = svgElement("g", {class: "enu-grid"});
    const origin = svgElement("g", {class: "enu-origin"});
    const track = svgElement("polyline", {class: "enu-track", points: ""});
    const drone = svgElement("g", {class: "enu-drone"});
    const glyph = svgElement("g", {class: "enu-drone-glyph", transform: "translate(-28 -28)"});
    glyph.innerHTML = DRONE_GLYPH;
    drone.append(glyph);
    svg.append(grid, origin, track, drone);
    const hud = document.createElement("div"); hud.className = "enu-hud";
    const scale = document.createElement("div"); scale.className = "enu-scale";
    ui.enu.append(svg, hud, scale);
    map.enu = {svg, grid, origin, track, drone, hud, scale};
    return map.enu;
  }
  function renderEnuView(enu, courseDeg, altitudeText) {
    const east = Number(enu.east), north = Number(enu.north);
    if (!Number.isFinite(east) || !Number.isFinite(north)) return;
    const stage = ensureEnuStage();
    const {width: W, height: H} = ENU_VIEW;

    const last = map.trackEnu.at(-1);
    if (!last || Math.hypot(last.east - east, last.north - north) > 0.03) {
      map.trackEnu.push({east, north});
      if (map.trackEnu.length > 800) map.trackEnu.shift();
    }

    let span = ENU_VIEW.minSpan;
    for (const point of map.trackEnu) span = Math.max(span, Math.abs(point.east - east) * 2.1, Math.abs(point.north - north) * 2.1);
    span = Math.min(span, ENU_VIEW.maxSpan);
    const pixelsPerMetre = Math.min(W, H) / span;
    const step = GRID_STEPS.find(candidate => span / candidate <= 6) || GRID_STEPS.at(-1);

    const eastMin = east - (W / 2) / pixelsPerMetre, eastMax = east + (W / 2) / pixelsPerMetre;
    const northMin = north - (H / 2) / pixelsPerMetre, northMax = north + (H / 2) / pixelsPerMetre;
    const gridMarkup = [];
    for (let value = Math.ceil(eastMin / step) * step; value <= eastMax; value += step) {
      const x = (W / 2 + (value - east) * pixelsPerMetre).toFixed(1);
      gridMarkup.push(`<line x1="${x}" y1="0" x2="${x}" y2="${H}"/>`);
    }
    for (let value = Math.ceil(northMin / step) * step; value <= northMax; value += step) {
      const y = (H / 2 - (value - north) * pixelsPerMetre).toFixed(1);
      gridMarkup.push(`<line x1="0" y1="${y}" x2="${W}" y2="${y}"/>`);
    }
    stage.grid.innerHTML = gridMarkup.join("");

    const homeX = W / 2 + (0 - east) * pixelsPerMetre;
    const homeY = H / 2 - (0 - north) * pixelsPerMetre;
    const homeVisible = homeX > -40 && homeX < W + 40 && homeY > -20 && homeY < H + 20;
    stage.origin.innerHTML = homeVisible
      ? `<path d="M${homeX} ${homeY - 6} V${homeY + 6} M${homeX - 6} ${homeY} H${homeX + 6}"/>`
        + `<text x="${homeX + 9}" y="${homeY + 4}">HOME</text>`
      : "";

    stage.track.setAttribute("points", map.trackEnu.map(point => (
      `${(W / 2 + (point.east - east) * pixelsPerMetre).toFixed(1)},`
      + `${(H / 2 - (point.north - north) * pixelsPerMetre).toFixed(1)}`
    )).join(" "));

    stage.drone.setAttribute("transform", `translate(${W / 2} ${H / 2}) rotate(${compass(courseDeg)}) scale(1.05)`);
    stage.hud.textContent = `E ${east.toFixed(1)} · N ${north.toFixed(1)} · U ${Number(enu.up || 0).toFixed(1)} m`
      + `${altitudeText ? ` · 高度 ${altitudeText}` : ""} · 网格 ${step} m`;
    stage.hud.title = "ENU 本地坐标（东/北/上），原点为本次 agent session 的定位参考";
    const barWidth = Math.max(24, step * pixelsPerMetre);
    stage.scale.innerHTML = `<span class="enu-scale-bar" style="width:${barWidth.toFixed(0)}px"></span><span>${step} m</span>`;
  }

  function updateReadonlyMap(gps, enu, state, telemetry) {
    const altitudeText = Number.isFinite(state?.relative_altitude_m) ? `${state.relative_altitude_m.toFixed(1)} m` : "";
    const gpsReady = Boolean(gps && Number.isFinite(gps.latitude_deg) && Number.isFinite(gps.longitude_deg));
    const enuReady = Boolean(enu && Number.isFinite(enu.east) && Number.isFinite(enu.north));

    let courseDeg = map.course.deg;
    if (enuReady) courseDeg = updateCourse("enu", enu.east, enu.north);
    else if (gpsReady) {
      const metres = gpsToMetres(gps);
      if (metres) courseDeg = updateCourse("gps", metres.east, metres.north);
    }
    // A vehicle that reports a heading gets its real nose direction; otherwise
    // the icon shows the course over ground and says so.
    const reported = telemetry?.heading_deg;
    const hasHeading = Number.isFinite(reported);
    const headingDeg = hasHeading ? reported : courseDeg;
    const label = hasHeading
      ? `航向 ${headingText(headingDeg, true)}`
      : `航迹向 ${headingText(headingDeg, map.course.known)}`;

    if (map.instance && gpsReady) {
      updateAmapMarker([gps.longitude_deg, gps.latitude_deg], headingDeg, altitudeText);
      ui.enu.classList.add("enu-hidden");
      ui.mapStatus.textContent = `高德地图：只读位置与本次会话轨迹 · ${label}`;
      return;
    }
    if (enuReady) {
      renderEnuView(enu, headingDeg, altitudeText);
      ui.enu.classList.remove("enu-hidden");
      ui.mapStatus.textContent = `ENU 本地轨迹底图（东/北）· ${label}`;
      return;
    }
    if (!map.initialized) ui.mapStatus.textContent = "等待位置遥测…";
  }

  function loadAmap(key) {
    return new Promise((resolve, reject) => {
      const script = document.createElement("script"); script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key)}&plugin=AMap.ToolBar,AMap.Scale`;
      script.onload = resolve; script.onerror = reject; document.head.append(script);
    });
  }
  async function initializeMap() {
    try {
      const config = await fetch("/api/v1/config").then(response => response.json());
      if (!config.map?.amap_key) { ui.mapStatus.textContent = "未配置高德 Key：显示 ENU 本地轨迹底图。"; return; }
      await loadAmap(config.map.amap_key);
      const host = document.createElement("div"); host.id = "amap-map"; host.style.cssText = "width:100%;height:100%";
      ui.mapArea.append(host);
      map.instance = new AMap.Map(host, {zoom: 16, center: [118.78, 32.04], viewMode: "2D"});
      map.instance.addControl(new AMap.ToolBar()); map.instance.addControl(new AMap.Scale()); map.initialized = true;
      ui.enu.classList.add("enu-hidden");
      ui.mapStatus.textContent = "高德地图已加载，等待 V1 GPS 位置。";
      const drone = current();
      updateReadonlyMap(drone?.telemetry?.gps, drone?.telemetry?.position_enu_m, drone?.vehicle_state, drone?.telemetry);
    } catch (_) { ui.mapStatus.textContent = "高德地图加载失败：显示 ENU 本地轨迹底图。"; log("地图服务不可用，已降级为 ENU 底图。"); }
  }
  function resetMapTrack() {
    map.track = []; map.trackEnu = [];
    map.course = {deg: 0, source: null, east: null, north: null, known: false};
    if (map.polyline) map.polyline.setPath([]);
  }
  function handleSnapshot(drones) {
    latestDrones = drones; updateDeviceSelector(drones); updateClients(drones);
    const drone = current(); updateControlAvailability(drone); fillInfo(drone);
  }
  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}/ws/v1`);
    socket.onopen = () => { ui.hub.className = "status-indicator online"; ui.hub.textContent = "Hub 在线"; log("V1 Hub WebSocket 已连接。"); timer = setInterval(() => { if (controlReady && velocityActive && Object.values(axis).some(Boolean)) send({op: "velocity", drone_id: selected(), ...axis}, true); }, 100); };
    socket.onclose = () => { clearInterval(timer); controlReady = false; ui.hub.className = "status-indicator offline"; ui.hub.textContent = "连接断开"; report("连接断开，控制权已释放。速度已归零。"); log("V1 Hub WebSocket 已断开，正在重连。"); setTimeout(connect, 1000); };
    socket.onmessage = event => {
      const data = JSON.parse(event.data);
      if (data.type === "operator_session") operatorId = data.operator_id;
      else if (data.type === "snapshot") handleSnapshot(data.drones);
      else if (data.type === "pending") { report(`${data.op} 已送往机载端，等待结果（序号 ${data.sequence}）。`); log(`${data.op} 等待机载端确认。`); }
      else if (data.type === "accepted") { report(`${data.op} 已接受。`); }
      else if (data.type === "error") { report(`命令被拒绝：${data.code}`); log(`命令被拒绝：${data.code}`); }
    };
  }
  function joystick(id, assign) {
    const base = document.querySelector(id), stick = base.querySelector(".joystick-stick"); let pointer = null;
    const move = event => {
      if (event.pointerId !== pointer) return; const rect = base.getBoundingClientRect(), radius = rect.width / 2;
      const x = Math.max(-1, Math.min(1, (event.clientX - rect.left - radius) / radius));
      const y = Math.max(-1, Math.min(1, (rect.top + radius - event.clientY) / radius));
      stick.style.transform = `translate(calc(-50% + ${x * radius}px), calc(-50% + ${-y * radius}px))`; assign(x, y); renderAxis();
    };
    const end = event => { if (pointer !== null && (!event || event.pointerId === pointer)) { pointer = null; base.classList.remove("active"); stick.style.transform = "translate(-50%, -50%)"; assign(0, 0); renderAxis(); zeroVelocity(); } };
    base.addEventListener("pointerdown", event => { if (!controlReady) { report("请先取得控制权并等待机载 lease 就绪。"); return; } if (!velocityActive) { report(velocityReady ? "请先点击“进入速度控制”。" : "请等待无人机离地并保持稳定，再进入速度控制。"); return; } pointer = event.pointerId; base.setPointerCapture(pointer); base.classList.add("active"); move(event); });
    base.addEventListener("pointermove", move); base.addEventListener("pointerup", end); base.addEventListener("pointercancel", end);
  }
  document.querySelector("#acquire").onclick = () => { if (selected()) send({op: "acquire", drone_id: selected()}); else report("请先等待无人机注册。"); };
  document.querySelector("#release").onclick = () => { zeroVelocity(); if (selected()) send({op: "release", drone_id: selected()}); };
  document.querySelectorAll("[data-action]").forEach(button => { button.onclick = () => sendAction(button.dataset.action); button.disabled = true; });
  ui.drone.onchange = () => { zeroVelocity(); resetMapTrack(); updateControlAvailability(current()); fillInfo(current()); };
  joystick("#joystick-left", (x, y) => { axis.yaw_clockwise_rad_s = x * limits.yaw_clockwise_rad_s; axis.up_m_s = y * limits.up_m_s; });
  joystick("#joystick-right", (x, y) => { axis.right_m_s = x * limits.right_m_s; axis.forward_m_s = y * limits.forward_m_s; });
  addEventListener("visibilitychange", () => { if (document.hidden) zeroVelocity(); }); addEventListener("beforeunload", zeroVelocity);
  renderAxis(); initializeMap(); connect();
})();
