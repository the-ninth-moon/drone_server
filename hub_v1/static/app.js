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
  const map = {instance: null, marker: null, track: [], polyline: null, initialized: false};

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
    if (action === "reboot" && !confirm("确认重启飞控？仅限已上锁且已落地的实机。连接会暂时中断，之后必须重新取得控制权。")) return;
    const payload = {op: "action", drone_id: selected(), action};
    if (action === "takeoff") payload.relative_altitude_m = Number(document.querySelector("#alt").value);
    if (action === "reboot") zeroVelocity();
    send(payload); log(`发送动作：${action}`);
  }
  function updateControlAvailability(drone) {
    controlReady = Boolean(drone && drone.controller_operator_id === operatorId && drone.control_lease_active);
    velocityActive = drone?.vehicle_state?.velocity_control_active === true;
    velocityReady = drone?.vehicle_state?.velocity_control_ready === true;
    document.querySelectorAll("[data-action]").forEach(button => { button.disabled = !controlReady; });
    const start = document.querySelector('[data-action="velocity_control_start"]');
    if (start) start.disabled = !controlReady || !velocityReady || velocityActive;
    const reboot = document.querySelector('[data-action="reboot"]');
    const rebootReady = Boolean(
      controlReady && drone?.capabilities?.includes("reboot") && drone?.vehicle_state?.connected === true
      && drone?.vehicle_state?.landed === true && drone?.vehicle_state?.armed === false && drone?.vehicle_state?.in_air === false,
    );
    if (reboot) reboot.disabled = !rebootReady;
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
    updateReadonlyMap(gps, enu);
  }
  function updateReadonlyMap(gps, enu) {
    if (map.instance && gps && Number.isFinite(gps.longitude_deg) && Number.isFinite(gps.latitude_deg)) {
      const position = [gps.longitude_deg, gps.latitude_deg];
      if (!map.marker) {
        map.marker = new AMap.Marker({
          position,
          content: '<div class="drone-marker" title="无人机当前位置" aria-label="无人机当前位置">▲</div>',
          offset: new AMap.Pixel(-16, -16),
          zIndex: 120,
        });
        map.instance.add(map.marker);
        map.instance.setZoomAndCenter(17, position);
        ui.mapStatus.textContent = "高德地图：正在显示无人机当前位置与本次浏览会话轨迹。";
      }
      else map.marker.setPosition(position);
      const last = map.track.at(-1);
      if (!last || last[0] !== position[0] || last[1] !== position[1]) {
        map.track.push(position); if (map.track.length > 2000) map.track.shift();
        if (!map.polyline) { map.polyline = new AMap.Polyline({path: map.track, strokeColor: "#448aff", strokeWeight: 5}); map.instance.add(map.polyline); }
        else map.polyline.setPath(map.track);
      }
      return;
    }
    if (enu && ui.enu) {
      ui.enu.classList.add("has-position");
      ui.enu.dataset.position = `ENU 本地轨迹底图\nE ${fmt(enu.east)} m · N ${fmt(enu.north)} m · U ${fmt(enu.up)} m`;
    }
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
      ui.mapArea.replaceChildren(host);
      map.instance = new AMap.Map(host, {zoom: 16, center: [118.78, 32.04], viewMode: "2D"});
      map.instance.addControl(new AMap.ToolBar()); map.instance.addControl(new AMap.Scale()); map.initialized = true;
      ui.mapStatus.textContent = "高德地图已加载，等待 V1 GPS 位置。";
      const drone = current();
      updateReadonlyMap(drone?.telemetry?.gps, drone?.telemetry?.position_enu_m);
    } catch (_) { ui.mapStatus.textContent = "高德地图加载失败：显示 ENU 本地轨迹底图。"; log("地图服务不可用，已降级为 ENU 底图。"); }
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
  ui.drone.onchange = () => { zeroVelocity(); updateControlAvailability(current()); fillInfo(current()); };
  joystick("#joystick-left", (x, y) => { axis.yaw_clockwise_rad_s = x * limits.yaw_clockwise_rad_s; axis.up_m_s = y * limits.up_m_s; });
  joystick("#joystick-right", (x, y) => { axis.right_m_s = x * limits.right_m_s; axis.forward_m_s = y * limits.forward_m_s; });
  addEventListener("visibilitychange", () => { if (document.hidden) zeroVelocity(); }); addEventListener("beforeunload", zeroVelocity);
  renderAxis(); initializeMap(); connect();
})();
