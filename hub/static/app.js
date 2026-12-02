(() => {
  "use strict";

  // Axis names are the wire names from contract §5.9: FRD body velocity in m/s
  // and yaw rate in deg/s. No rad/s anywhere on the wire.
  const axis = {forward_m_s: 0, right_m_s: 0, up_m_s: 0, yaw_rate_deg_s: 0};
  const limits = {max_forward_m_s: 3, max_right_m_s: 3, max_up_m_s: 1, max_yaw_rate_deg_s: 90};
  const ui = Object.fromEntries([
    ["drone", document.querySelector("#drone")], ["feedback", document.querySelector("#feedback")],
    ["log", document.querySelector("#status-log")], ["hub", document.querySelector("#hub-status")],
    ["clients", document.querySelector("#active-clients-display")], ["mapStatus", document.querySelector("#map-status")],
    ["mapArea", document.querySelector("#map-area")], ["enu", document.querySelector("#enu-map")],
    ["taskPhase", document.querySelector("#task-phase")], ["taskProgress", document.querySelector("#task-progress")],
  ]);
  let socket, timer, operatorId = null, controlReady = false, velocityActive = false,
      velocityReady = false, latestDrones = [], logLines = [], seenEvents = new Set(),
      seenResults = new Set();

  const SVG_NS = "http://www.w3.org/2000/svg";

  // Top-view quadcopter glyph. The nose wedge points along the icon's local +Y,
  // so rotating the element by the heading points it north-up correctly.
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
    // Course over ground is only a fallback: v2 makes heading_deg mandatory,
    // so the nose direction is normally the reported one.
    course: {deg: 0, source: null, east: null, north: null, known: false},
    gpsRefLat: null, gpsRefLon: null,
    goal: null,
  };

  const selected = () => ui.drone.value;
  const current = () => latestDrones.find(item => item.drone_id === selected()) || null;
  const report = text => { ui.feedback.textContent = text; };
  const log = text => {
    logLines.unshift(`[${new Date().toLocaleTimeString()}] ${text}`);
    logLines = logLines.slice(0, 80); ui.log.textContent = logLines.join("\n");
  };
  const send = (payload, quiet = false) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      if (!quiet) report("网页与 Hub 的连接已断开。");
      return false;
    }
    socket.send(JSON.stringify(payload)); return true;
  };
  const fmt = (value, suffix = "", digits = 2) => Number.isFinite(value) ? `${value.toFixed(digits)}${suffix}` : "--";

  const factsOf = drone => drone?.state?.facts || {};
  const poseOf = drone?.state?.pose || {};
  const batteryOf = drone?.state?.battery || {};
  const gpsOf = drone?.state?.gps || null;

  // --- commands ------------------------------------------------------------

  function renderAxis() {
    for (const [name, value] of Object.entries(axis)) {
      const node = document.querySelector(`[data-axis="${name}"]`);
      if (node) node.value = value.toFixed(2);
    }
  }
  function zeroVelocity() {
    Object.keys(axis).forEach(key => { axis[key] = 0; }); renderAxis();
    if (controlReady && velocityActive) send({op: "velocity", drone_id: selected(), ...axis}, true);
  }
  function sendCommand(action, params = {}) {
    if (!controlReady) { report("请先取得控制权，并等待机载 lease 就绪。"); return; }
    send({op: "command", drone_id: selected(), action, params});
    log(`发送命令：${action}${Object.keys(params).length ? " " + JSON.stringify(params) : ""}`);
  }
  function sendAction(button) {
    const action = button.dataset.action;
    if (action === "velocity") {
      sendCommand("velocity", {op: button.dataset.velocityOp});
    } else if (action === "takeoff") {
      sendCommand("takeoff", {relative_altitude_m: Number(document.querySelector("#alt").value)});
    } else {
      sendCommand(action);
    }
  }
  function sendGoto() {
    const params = {
      position: {
        frame: "enu",
        east_m: Number(document.querySelector("#goto-east").value),
        north_m: Number(document.querySelector("#goto-north").value),
        up_m: Number(document.querySelector("#goto-up").value),
      },
      speed_m_s: Number(document.querySelector("#goto-speed").value),
    };
    sendCommand("goto", params);
  }

  // --- availability --------------------------------------------------------

  function updateControlAvailability(drone) {
    const capabilities = drone?.capabilities || {};
    controlReady = Boolean(drone && drone.operator_id === operatorId && drone.lease_active);
    velocityActive = factsOf(drone).control?.active === true;
    velocityReady = factsOf(drone).control?.ready === true;
    const velocity = capabilities.velocity || {};
    limits.max_forward_m_s = velocity.max_forward_m_s ?? 3;
    limits.max_right_m_s = velocity.max_right_m_s ?? 3;
    limits.max_up_m_s = velocity.max_up_m_s ?? 1;
    limits.max_yaw_rate_deg_s = velocity.max_yaw_rate_deg_s ?? 90;

    document.querySelectorAll("[data-action]").forEach(button => {
      const action = button.dataset.action;
      let enabled = controlReady && Boolean(capabilities[action]) && !drone?.stale?.facts;
      if (action === "velocity") {
        const start = button.dataset.velocityOp === "start";
        enabled = enabled && (start ? (velocityReady && !velocityActive) : velocityActive);
      }
      button.disabled = !enabled;
    });
    const gotoButton = document.querySelector("#goto-run");
    if (gotoButton) gotoButton.disabled = !(controlReady && capabilities.goto && !drone?.stale?.facts);
    const abortButton = document.querySelector("#abort");
    if (abortButton) abortButton.disabled = !(controlReady && capabilities.abort);

    const velocityStatus = document.querySelector("#velocity-status");
    if (velocityActive) { velocityStatus.textContent = "速度控制已启用"; velocityStatus.className = "mode-badge mode-active"; }
    else if (velocityReady) { velocityStatus.textContent = "可进入速度控制"; velocityStatus.className = "mode-badge mode-ready"; }
    else { velocityStatus.textContent = "等待飞行状态稳定"; velocityStatus.className = "mode-badge"; }

    if (controlReady) report("控制权和机载 lease 已就绪。");
    else if (drone?.operator_id === operatorId) report("已请求控制权，等待机载端确认…");
    else if (drone && !drone.online) report("无人机离线。");
    else if (drone?.operator_id) report("控制权在别处。");
  }

  function updateDeviceSelector(drones) {
    const prior = selected();
    ui.drone.replaceChildren();
    if (!drones.length) ui.drone.add(new Option("-- 等待无人机连接 --", ""));
    for (const drone of drones) {
      const suffix = `${drone.online ? "" : "（离线）"}${drone.conflicted ? "（身份冲突）" : ""}`;
      ui.drone.add(new Option(`${drone.drone_id}${suffix}`, drone.drone_id));
    }
    ui.drone.value = drones.some(item => item.drone_id === prior) ? prior : (drones[0]?.drone_id || "");
  }

  function updateClients(drones) {
    ui.clients.replaceChildren();
    if (!drones.length) { ui.clients.textContent = "暂无 agent 注册。"; return; }
    for (const drone of drones) {
      const row = document.createElement("div"); row.className = "drone-row";
      row.append(Object.assign(document.createElement("span"), {textContent: drone.drone_id}));
      const status = drone.conflicted ? "身份冲突"
        : !drone.online ? "离线"
        : drone.stale?.facts ? "状态过期" : "在线";
      row.append(Object.assign(document.createElement("span"), {textContent: status}));
      ui.clients.append(row);
    }
  }

  // v2.1: prefer the four-state flight_phase; fall back to the v2.0 booleans
  // so a not-yet-upgraded agent still renders correctly.
  const PHASE_TEXT = {ground: "地面", taking_off: "起飞中", airborne: "空中", landing: "降落中"};
  function flightPhaseText(facts) {
    const phase = facts.flight_phase;
    if (typeof phase === "string" && PHASE_TEXT[phase]) return PHASE_TEXT[phase];
    return "";
  }
  function statusText(facts) {
    if (facts.connected === false) return "未连接";
    const phase = flightPhaseText(facts);
    if (phase === "ground") return facts.armed ? "已解锁" : "待机";
    if (phase) return phase;
    return facts.in_air ? "飞行中" : facts.armed ? "已解锁" : "待机";
  }

  function fillInfo(drone) {
    const facts = factsOf(drone), pose = poseOf(drone), battery = batteryOf(drone), gps = gpsOf(drone);
    const enu = pose.position_enu_m;
    const fix = gps ? `fix ${gps.fix_type ?? "?"} · ${gps.satellites ?? "?"} 星` : "--";
    const values = {
      status: statusText(facts),
      phase: flightPhaseText(facts) || (drone && !drone.stale?.facts ? "未上报" : "--"),
      flight_mode: facts.mode || "--",
      altitude: drone?.stale?.facts ? "过期" : fmt(facts.relative_altitude_m, " m"),
      control: drone ? (drone.lease_active ? "lease 就绪" : drone.operator_id ? "正在获取 lease" : "未取得") : "--",
      fix,
      gps: gps ? `${fmt(gps.latitude_deg, "", 6)}, ${fmt(gps.longitude_deg, "", 6)}` : "--",
      enu: enu ? `E ${fmt(enu.east)} / N ${fmt(enu.north)} / U ${fmt(enu.up)} m` : "--",
      battery: battery.remaining_percent != null
        ? `${fmt(battery.remaining_percent, "%", 0)}${battery.voltage_v != null ? ` · ${fmt(battery.voltage_v, " V")}` : ""}`
        : fmt(battery.voltage_v, " V"),
      online: drone?.online ? "在线" : "离线",
    };
    for (const [key, value] of Object.entries(values)) {
      const element = document.querySelector(`[data-info="${key}"]`);
      if (element) element.textContent = value;
    }
    updateReadonlyMap(drone, gps, enu, facts, pose);
  }

  function updateTaskPanel(drone) {
    const task = drone?.task;
    if (!task || drone.task_stale) {
      ui.taskPhase.textContent = task && drone.task_stale ? "进度未知" : "空闲";
      ui.taskPhase.className = "mode-badge";
      ui.taskProgress.style.width = "0%";
      return;
    }
    const percent = Number(task.percent) || 0;
    ui.taskPhase.textContent = `${task.action} · ${task.phase} · ${percent.toFixed(0)}%`;
    ui.taskPhase.className = "mode-badge mode-active";
    ui.taskProgress.style.width = `${Math.min(100, percent)}%`;
  }

  function updateStreams(drone) {
    if (!drone) return;
    for (const event of drone.events || []) {
      const key = `${drone.drone_id}:${event.id}`;
      if (seenEvents.has(key)) continue;
      seenEvents.add(key);
      log(`事件 ${event.code}${event.severity && event.severity !== "info" ? `（${event.severity}）` : ""}`);
    }
    for (const result of drone.results || []) {
      const key = `${drone.drone_id}:${result.id}:${result.at_ms}`;
      if (seenResults.has(key)) continue;
      seenResults.add(key);
      if (result.status !== "success" && result.status !== "already_satisfied") {
        log(`结果 ${result.action || result.id} → ${result.status} / ${result.code}：${result.message || ""}`);
      }
    }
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
  function updateCourse(source, east, north) {
    const course = map.course;
    if (course.source !== source || !Number.isFinite(course.east) || !Number.isFinite(course.north)) {
      Object.assign(course, {source, east, north});
      return course.deg;
    }
    const deltaEast = east - course.east, deltaNorth = north - course.north;
    if (Math.hypot(deltaEast, deltaNorth) < 0.15) return course.deg;
    const target = compass(Math.atan2(deltaEast, deltaNorth) * 180 / Math.PI);
    course.deg = lerpAngle(course.deg, target, 0.6);
    course.known = true;
    course.east = east; course.north = north;
    return course.deg;
  }
  function gpsToMetres(gps) {
    if (!Number.isFinite(gps.latitude_deg) || !Number.isFinite(gps.longitude_deg)) return null;
    if (!Number.isFinite(map.gpsRefLat)) {
      map.gpsRefLat = gps.latitude_deg; map.gpsRefLon = gps.longitude_deg;
    }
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
  function updateAmapMarker(position, headingDeg, altitudeText) {
    if (!map.marker) {
      map.marker = new AMap.Marker({
        position, content: buildMarker(), offset: new AMap.Pixel(-28, -28), zIndex: 120,
        title: "无人机位置（图标朝向为机头航向）",
      });
      map.instance.add(map.marker);
      map.instance.setZoomAndCenter(17, position);
      ui.mapStatus.textContent = "高德地图：只读位置与本次会话轨迹。";
    } else map.marker.setPosition(position);
    if (map.markerIcon) map.markerIcon.style.transform = `rotate(${compass(headingDeg)}deg)`;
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
    const goalLine = svgElement("line", {class: "enu-goal-line", x1: 0, y1: 0, x2: 0, y2: 0});
    const goal = svgElement("g", {class: "enu-goal"});
    const track = svgElement("polyline", {class: "enu-track", points: ""});
    const drone = svgElement("g", {class: "enu-drone"});
    const glyph = svgElement("g", {class: "enu-drone-glyph", transform: "translate(-28 -28)"});
    glyph.innerHTML = DRONE_GLYPH;
    drone.append(glyph);
    svg.append(grid, origin, track, goalLine, goal, drone);
    const hud = document.createElement("div"); hud.className = "enu-hud";
    const scale = document.createElement("div"); scale.className = "enu-scale";
    ui.enu.append(svg, hud, scale);
    map.enu = {svg, grid, origin, track, drone, hud, scale, goal, goalLine};
    return map.enu;
  }
  function renderEnuView(enu, headingDeg, altitudeText) {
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
    if (map.goal) span = Math.max(span, Math.abs(map.goal.east - east) * 2.2, Math.abs(map.goal.north - north) * 2.2);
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

    if (map.goal) {
      const gx = W / 2 + (map.goal.east - east) * pixelsPerMetre;
      const gy = H / 2 - (map.goal.north - north) * pixelsPerMetre;
      stage.goal.innerHTML = `<circle cx="${gx}" cy="${gy}" r="7"/>`
        + `<text x="${gx + 11}" y="${gy + 4}">GOTO</text>`;
      stage.goalLine.setAttribute("x1", W / 2); stage.goalLine.setAttribute("y1", H / 2);
      stage.goalLine.setAttribute("x2", gx.toFixed(1)); stage.goalLine.setAttribute("y2", gy.toFixed(1));
    } else {
      stage.goal.innerHTML = "";
      stage.goalLine.setAttribute("x2", W / 2); stage.goalLine.setAttribute("y2", H / 2);
    }

    stage.drone.setAttribute("transform", `translate(${W / 2} ${H / 2}) rotate(${compass(headingDeg)}) scale(1.05)`);
    stage.hud.textContent = `E ${east.toFixed(1)} · N ${north.toFixed(1)} · U ${Number(enu.up || 0).toFixed(1)} m`
      + `${altitudeText ? ` · 高度 ${altitudeText}` : ""} · 网格 ${step} m`;
    stage.hud.title = "ENU 本地坐标（东/北/上），原点为起飞点";
    const barWidth = Math.max(24, step * pixelsPerMetre);
    stage.scale.innerHTML = `<span class="enu-scale-bar" style="width:${barWidth.toFixed(0)}px"></span><span>${step} m</span>`;
  }

  function updateReadonlyMap(drone, gps, enu, facts, pose) {
    const altitudeText = Number.isFinite(facts.relative_altitude_m) ? `${facts.relative_altitude_m.toFixed(1)} m` : "";
    const gpsReady = Boolean(gps && Number.isFinite(gps.latitude_deg) && Number.isFinite(gps.longitude_deg));
    const enuReady = Boolean(enu && Number.isFinite(enu.east) && Number.isFinite(enu.north));

    map.goal = null;
    if (drone?.task && drone.taskTarget) {
      const position = drone.taskTarget.position || {};
      if (position.frame === "enu") map.goal = {east: Number(position.east_m), north: Number(position.north_m)};
    }

    let courseDeg = map.course.deg;
    if (enuReady) courseDeg = updateCourse("enu", enu.east, enu.north);
    else if (gpsReady) {
      const metres = gpsToMetres(gps);
      if (metres) courseDeg = updateCourse("gps", metres.east, metres.north);
    }
    const reported = pose.heading_deg;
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
    if (!map.initialized) {
      ui.mapStatus.textContent = drone?.state?.facts?.connected === false
        ? "无人机未连接飞控，没有位置。"
        : "等待位置遥测…";
    }
  }

  function loadAmap(key) {
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key)}&plugin=AMap.ToolBar,AMap.Scale`;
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
      ui.mapStatus.textContent = "高德地图已加载，等待 GPS 位置。";
    } catch (_) {
      ui.mapStatus.textContent = "高德地图加载失败：显示 ENU 本地轨迹底图。";
      log("地图服务不可用，已降级为 ENU 底图。");
    }
  }
  function resetMapTrack() {
    map.track = []; map.trackEnu = [];
    map.course = {deg: 0, source: null, east: null, north: null, known: false};
    if (map.polyline) map.polyline.setPath([]);
  }

  // --- wiring --------------------------------------------------------------

  function handleSnapshot(drones) {
    latestDrones = drones;
    updateDeviceSelector(drones); updateClients(drones);
    const drone = current();
    updateControlAvailability(drone); fillInfo(drone); updateTaskPanel(drone); updateStreams(drone);
  }

  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}/ws/v1`);
    socket.onopen = () => {
      ui.hub.className = "status-indicator online"; ui.hub.textContent = "Hub 在线";
      log("Hub WebSocket 已连接。");
      timer = setInterval(() => {
        if (controlReady && velocityActive && Object.values(axis).some(Boolean)) {
          send({op: "velocity", drone_id: selected(), ...axis}, true);
        }
      }, 100);
    };
    socket.onclose = () => {
      clearInterval(timer); controlReady = false;
      ui.hub.className = "status-indicator offline"; ui.hub.textContent = "连接断开";
      report("连接断开，控制权已释放，速度已归零。");
      log("Hub WebSocket 已断开，正在重连。");
      setTimeout(connect, 1000);
    };
    socket.onmessage = event => {
      const data = JSON.parse(event.data);
      if (data.type === "operator_session") operatorId = data.operator_id;
      else if (data.type === "snapshot") handleSnapshot(data.drones);
      else if (data.type === "pending") {
        report(`${data.action || data.op} 已送往机载端，等待结果（${data.id}）。`);
        log(`${data.op} ${data.id} 等待机载端确认。`);
      } else if (data.type === "accepted") report(`${data.op} 已接受。`);
      else if (data.type === "error") {
        report(`命令被拒绝：${data.code}`);
        log(`命令被拒绝：${data.code}`);
      }
    };
  }

  function joystick(id, assign) {
    const base = document.querySelector(id), stick = base.querySelector(".joystick-stick");
    let pointer = null;
    const move = event => {
      if (event.pointerId !== pointer) return;
      const rect = base.getBoundingClientRect(), radius = rect.width / 2;
      const x = Math.max(-1, Math.min(1, (event.clientX - rect.left - radius) / radius));
      const y = Math.max(-1, Math.min(1, (rect.top + radius - event.clientY) / radius));
      stick.style.transform = `translate(calc(-50% + ${x * radius}px), calc(-50% + ${-y * radius}px))`;
      assign(x, y); renderAxis();
    };
    const end = event => {
      if (pointer !== null && (!event || event.pointerId === pointer)) {
        pointer = null; base.classList.remove("active");
        stick.style.transform = "translate(-50%, -50%)";
        assign(0, 0); renderAxis(); zeroVelocity();
      }
    };
    base.addEventListener("pointerdown", event => {
      if (!controlReady) { report("请先取得控制权并等待机载 lease 就绪。"); return; }
      if (!velocityActive) { report(velocityReady ? "请先点击“进入速度控制”。" : "请等待无人机离地并保持稳定，再进入速度控制。"); return; }
      pointer = event.pointerId; base.setPointerCapture(pointer);
      base.classList.add("active"); move(event);
    });
    base.addEventListener("pointermove", move);
    base.addEventListener("pointerup", end);
    base.addEventListener("pointercancel", end);
  }

  document.querySelector("#acquire").onclick = () => {
    if (selected()) send({op: "acquire", drone_id: selected()});
    else report("请先等待无人机注册。");
  };
  document.querySelector("#release").onclick = () => {
    zeroVelocity();
    if (selected()) send({op: "release", drone_id: selected()});
  };
  document.querySelectorAll("[data-action]").forEach(button => {
    button.onclick = () => sendAction(button);
    button.disabled = true;
  });
  document.querySelector("#goto-run").onclick = sendGoto;
  document.querySelector("#abort").onclick = () => sendCommand("abort");
  ui.drone.onchange = () => {
    zeroVelocity(); resetMapTrack();
    const drone = current();
    updateControlAvailability(drone); fillInfo(drone); updateTaskPanel(drone);
  };
  joystick("#joystick-left", (x, y) => {
    axis.yaw_rate_deg_s = x * limits.max_yaw_rate_deg_s;
    axis.up_m_s = y * limits.max_up_m_s;
  });
  joystick("#joystick-right", (x, y) => {
    axis.right_m_s = x * limits.max_right_m_s;
    axis.forward_m_s = y * limits.max_forward_m_s;
  });
  addEventListener("visibilitychange", () => { if (document.hidden) zeroVelocity(); });
  addEventListener("beforeunload", zeroVelocity);
  renderAxis(); initializeMap(); connect();
})();
