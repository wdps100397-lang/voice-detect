"use strict";

const el = id => document.getElementById(id);
const value = id => el(id).value;
const set = (id, val) => { el(id).value = val ?? ""; };
const text = (id, str) => { el(id).textContent = str; };
const labels = ["A", "B", "C", "D"];
const axes = ["x", "y", "z"];
const speakerKeys = ["database", "device", "mode", "duration", "countdown", "gain", "threshold", "margin"];
const arrayKeys = ["count", "mode", "rate", "duration", "countdown", "cal_start", "cal_end",
  "test_start", "test_end", "extrapolation", "expected", "live_method"];
let token, job, source, direction, drag, selectedId, rosterDatabase;
let page = "speaker";
let appendTarget = null;
let revision = 0;
let saveTimer;
let dirty = false;
let initialized = false;
let busy = false;
let samples = [];
let tracks = [null, null, null, null];
let robotFrame = null;
let clockJumpSamples = 0;
let coordinateMode = "robot_base_mm";
let geometryDrafts = {};
let availableDevices = [];
let arrayPreset = null;
let levelReference = null;
let micPairing = null;
let liveActive = false;
let rosTopics = {};

async function api(path, data, file) {
  const options = {};
  if (data !== undefined || file) {
    options.method = "POST";
    options.headers = { "X-Workbench-Token": token, "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
    if (path === "settings" || path === "stop") options.keepalive = true;
    if (file) {
      options.headers["Content-Type"] = "application/octet-stream";
      options.headers["X-File-Name"] = encodeURIComponent(file.name);
      options.body = file;
    }
  }
  const response = await fetch("/api/" + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "無法完成操作");
  return result;
}

function status(message, { error = false, progress = null, stop = false } = {}) {
  el("status").hidden = false;
  el("status").classList.toggle("error", error);
  text("status-message", message);
  el("progress").hidden = progress === null;
  if (progress !== null) el("progress").value = progress;
  el("stop").hidden = !stop;
}

function setBusy(next) {
  busy = next;
  document.querySelectorAll("[data-action]").forEach(control => { control.disabled = next; });
}

async function action(run) {
  if (busy) return;
  setBusy(true);
  try {
    await run();
  } catch (error) {
    status(error.message, { error: true });
  } finally {
    setBusy(false);
  }
}

function click(id, run) {
  el(id).addEventListener("click", () => action(run));
}

function tab(nextPage) {
  page = nextPage;
  el("speaker").hidden = page !== "speaker";
  el("array").hidden = page !== "array";
  el("ros").hidden = page !== "ros";
  const labels = {
    speaker: ["聲紋辨識", "註冊講者、修改 ID，或用一段新錄音驗證辨識結果。"],
    array: ["聲源定位", "邊收音邊看方向，或載入多軌錄音分析。"],
    ros: ["ROS 2", "啟動 node，或用假資料與錄音測試工作區和 topic。"],
  };
  text("title", labels[page][0]);
  text("description", labels[page][1]);
  document.querySelectorAll("[data-page]").forEach(button => {
    const active = button.dataset.page === page;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  redraw();
}

function settings() {
  const speaker = Object.fromEntries(speakerKeys.map(key => [key, value("s-" + key)]));
  const array = Object.fromEntries(arrayKeys.map(key => [key, value("a-" + key)]));
  array.devices = labels.map(label => value("mic-" + label));
  array.device_endpoints = labels.map(label => {
    const select = el("mic-" + label);
    return select.selectedOptions[0]?.dataset.endpoint || select.dataset.endpoint || "";
  });
  return { speaker, array: { ...array, ...geometryFields() } };
}

function geometryFields() {
  return {
    coordinate_mode: coordinateMode,
    measured: el("a-measured").checked,
    positions: labels.map(label => axes.map(axis => value(axis + "-" + label))),
    array_origin: axes.map(axis => value("a-origin-" + axis)),
    calibration_source: axes.map(axis => value("a-source-" + axis)),
    robot_frame: robotFrame,
    clock_jump_samples: clockJumpSamples,
    level_reference_dbfs: levelReference,
    distances: labels.map(label => value("distance-" + label))
  };
}

function saveDevice(id) {
  const selected = el(id).selectedOptions[0];
  return selected?.value ? selected.textContent : el(id).dataset.unavailable || "";
}

function devicePreferences() {
  const current = settings();
  current.speaker.device = saveDevice("s-device");
  current.array.devices = labels.map(label => saveDevice("mic-" + label));
  return current;
}

function settingsChanged(immediate = false) {
  if (!initialized) return;
  dirty = true;
  text("save-state", "正在儲存設定");
  clearTimeout(saveTimer);
  if (immediate) persistSettings();
  else saveTimer = setTimeout(persistSettings, 180);
}

async function persistSettings() {
  if (!dirty) return true;
  clearTimeout(saveTimer);
  dirty = false;
  const saved = devicePreferences();
  saved.speaker.name = value("enroll-id");
  saved.speaker.append_id = appendTarget?.id || "";
  saved.speaker.append_database = appendTarget?.database || "";
  saved.array.geometry_drafts = geometryDrafts;
  const current = revision = Math.max(Date.now(), revision + 1);
  try {
    await api("settings", { ...saved, page, revision: current });
    if (current === revision && !dirty) text("save-state", "設定已儲存");
    return true;
  } catch {
    if (current === revision) {
      dirty = true;
      text("save-state", "儲存失敗，請重試");
    }
    return false;
  }
}

function applySettings(speaker, array) {
  speakerKeys.filter(key => key !== "device").forEach(key => set("s-" + key, speaker[key]));
  arrayKeys.forEach(key => set("a-" + key, array[key]));
  set("enroll-id", speaker.name);
  geometryDrafts = array.geometry_drafts || {};
  applyGeometry(array);
  countChanged();
  liveHint();
}

function applyGeometry({ coordinate_mode, measured, positions, array_origin, calibration_source, robot_frame, distances,
  clock_jump_samples, level_reference_dbfs }) {
  coordinateMode = coordinate_mode === "array_m" ? "array_m" : "robot_base_mm";
  set("a-coordinate-mode", coordinateMode);
  const robotBase = coordinateMode === "robot_base_mm";
  const unit = robotBase ? "mm" : "m";
  text("a-coordinate-note", robotBase
    ? "在 TMflow 選 RobotBase 和已校正的量測 TCP。原點、收音孔和喇叭都填同一組 RobotBase 座標。"
    : "X 朝右、Y 朝前、Z 朝上。原點、收音孔和喇叭都從同一個量測基準填寫。");
  axes.forEach((axis, i) => {
    const label = axis.toUpperCase() + "（" + unit + "）";
    text("a-axis-" + axis, label);
    text("a-origin-label-" + axis, "原點 " + label);
    text("a-source-label-" + axis, "校準喇叭 " + label);
    set("a-origin-" + axis, array_origin?.[i]);
    set("a-source-" + axis, calibration_source?.[i]);
  });
  labels.forEach((label, i) => {
    const point = positions?.[i];
    axes.forEach((axis, index) => {
      set(axis + "-" + label, !robotBase && index === 2 && point?.length === 2 ? 0 : point?.[index]);
    });
    set("distance-" + label, distances?.[i]);
  });
  el("a-measured").checked = measured === true;
  robotFrame = robotBase ? null : robot_frame ?? null;
  clockJumpSamples = clock_jump_samples ?? 0;
  levelReference = level_reference_dbfs ?? null;
  showRelativePositions();
}

function createMicRows() {
  for (const label of labels) {
    const row = el("mics").insertRow();
    row.id = "mic-row-" + label;
    cell(row, label);
    const select = document.createElement("select");
    select.id = "mic-" + label;
    select.setAttribute("aria-label", label + " 麥克風");
    row.insertCell().append(select);
    for (const [key, type] of [["x", "X 座標"], ["y", "Y 座標"], ["z", "Z 座標"], ["distance", "校準聲程"]]) {
      const input = document.createElement("input");
      input.type = "number";
      input.step = key === "distance" ? "0.001" : "any";
      input.id = key + "-" + label;
      input.setAttribute("aria-label", label + " " + type);
      row.insertCell().append(input);
    }
  }
}

function countChanged() {
  el("mic-row-D").hidden = value("a-count") !== "4";
  showRelativePositions();
  renderTracks();
}

function showRelativePositions() {
  const origin = axes.map(axis => el("a-origin-" + axis).valueAsNumber);
  const preview = el("a-relative-preview");
  const rows = labels.slice(0, Number(value("a-count"))).flatMap(label => {
    const point = axes.map(axis => el(axis + "-" + label).valueAsNumber);
    if (!point.every(Number.isFinite) || !origin.every(Number.isFinite)) return [];
    const [x, y, z] = point.map((coordinate, index) => coordinate - origin[index]);
    const local = coordinateMode === "robot_base_mm" ? [-y / 1000, x / 1000, z / 1000] : [x, y, z];
    const row = document.createElement("li");
    row.textContent = label + "　[" + local.map(coordinate => Number(coordinate.toFixed(4))).join(", ") + "]";
    return [row];
  });
  preview.hidden = rows.length === 0;
  el("a-relative-positions").replaceChildren(...rows);
}

function showDevices(devices, previous, refresh) {
  availableDevices = devices;
  const resolve = saved => devices.find(device => String(device.index) === String(saved)
    || device.index + " · " + device.name === String(saved));
  const setSelect = (id, selected, saved, endpoint = "") => {
    const select = el(id);
    select.replaceChildren(new Option("選擇麥克風", ""));
    devices.forEach(device => {
      const option = new Option(device.index + " · " + device.name, device.index);
      option.dataset.endpoint = device.endpoint_id || "";
      select.add(option);
    });
    select.value = selected?.index ?? "";
    select.dataset.unavailable = !selected && saved ? String(saved) : "";
    select.dataset.endpoint = selected?.endpoint_id || endpoint;
  };
  const preferredSpeaker = previous.speaker.device;
  const speaker = preferredSpeaker ? resolve(preferredSpeaker) : devices.find(device => /usb/i.test(device.name));
  setSelect("s-device", speaker, preferredSpeaker);
  labels.forEach((label, i) => {
    const endpoint = previous.array.device_endpoints?.[i];
    const saved = !refresh || endpoint ? previous.array.devices?.[i] : "";
    const selected = endpoint ? devices.find(device => device.endpoint_id === endpoint) : resolve(saved);
    setSelect("mic-" + label, selected, saved, endpoint);
  });
  text("device-count", devices.length + " 個 WASAPI 輸入");
}

async function refreshDevices(refresh, preferred) {
  const previous = preferred || devicePreferences();
  try {
    const devices = await api("devices", { refresh });
    showDevices(devices, previous, refresh);
    return devices.length;
  } catch (error) {
    el("s-device").dataset.unavailable = previous.speaker.device || "";
    labels.forEach((label, i) => { el("mic-" + label).dataset.unavailable = previous.array.devices?.[i] || ""; });
    text("device-count", "無法讀取麥克風");
    throw error;
  }
}

async function runJob(name, form, onUpdate) {
  const started = await api("start", { action: name, settings: form });
  job = started.id;
  try {
    for (;;) {
      const state = await api("status", { id: job });
      status(state.message, { progress: state.progress, stop: state.can_stop && !onUpdate, error: state.status === "error" });
      onUpdate?.(state);
      if (state.status === "done") return state.result;
      if (state.status === "error") throw new Error(state.message);
      if (state.status === "stopped") return null;
      await new Promise(resolve => setTimeout(resolve, state.can_stop ? 180 : 250));
    }
  } finally {
    job = null;
    el("stop").hidden = true;
  }
}

function fit(canvas) {
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return null;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  return { context, width, height };
}

function setSource(item, needsReview = false) {
  source = item;
  el("playback").src = item.url;
  el("playback").hidden = false;
  text("source-info", item.name + " · " + item.duration.toFixed(2)
    + " 秒 · 拖曳波形選取發話區間" + (needsReview ? " · 請檢查錄音品質" : ""));
  set("s-start", "0");
  set("s-end", "");
  drawWave();
}

function drawWave() {
  const canvas = fit(el("waveform"));
  if (!canvas) return;
  const { context: ctx, width, height } = canvas;
  ctx.strokeStyle = "#8ca99c";
  ctx.beginPath();
  ctx.moveTo(0, height / 2);
  ctx.lineTo(width, height / 2);
  ctx.stroke();
  if (!source) return;
  const start = Math.max(0, Math.min(source.duration, Number(value("s-start"))));
  const end = Math.max(0, Math.min(source.duration, Number(value("s-end") || source.duration)));
  ctx.fillStyle = "#b6dacb";
  if (end > start) ctx.fillRect(start / source.duration * width, 0,
    (end - start) / source.duration * width, height);
  const max = Math.max(.001, ...source.peaks);
  ctx.strokeStyle = "#17664e";
  ctx.beginPath();
  source.peaks.forEach((peak, index) => {
    const x = (index + .5) / source.peaks.length * width;
    const amplitude = peak / max * (height / 2 - 3);
    ctx.moveTo(x, height / 2 - amplitude);
    ctx.lineTo(x, height / 2 + amplitude);
  });
  ctx.stroke();
}

function drawCompass() {
  const canvas = fit(el("compass"));
  if (!canvas) return;
  const { context: ctx, width, height } = canvas;
  const x = width / 2, y = height / 2, r = Math.max(15, Math.min(height / 2 - 34, width / 2 - 53));
  ctx.strokeStyle = "#b4cbc1";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  ctx.stroke();
  ctx.setLineDash([3, 4]);
  ctx.beginPath();
  ctx.moveTo(x - r, y);
  ctx.lineTo(x + r, y);
  ctx.moveTo(x, y - r);
  ctx.lineTo(x, y + r);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = "13px Segoe UI, Microsoft JhengHei, sans-serif";
  ctx.fillStyle = "#476259";
  ctx.fillText("前 0°", x, y - r - 15);
  ctx.fillText("後 180°", x, y + r + 16);
  ctx.fillText("左 +90°", x - r - 27, y);
  ctx.fillText("右 −90°", x + r + 27, y);
  ctx.fillStyle = "#125c48";
  ctx.beginPath();
  ctx.arc(x, y, 3, 0, Math.PI * 2);
  ctx.fill();
  if (direction == null) return;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(-direction * Math.PI / 180);
  ctx.strokeStyle = "#125c48";
  ctx.lineWidth = 4;
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(0, -r + 7);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(0, -r);
  ctx.lineTo(-7, -r + 16);
  ctx.lineTo(7, -r + 16);
  ctx.fill();
  ctx.restore();
}

function redraw() {
  drawWave();
  drawCompass();
}

function clip() {
  if (!source) throw new Error("請先錄音或匯入 WAV");
  return { id: source.id, start: value("s-start"), end: value("s-end"), gain: value("s-gain") };
}

function cell(row, content) {
  const td = row.insertCell();
  td.textContent = content;
  return td;
}

function showEnrollment() {
  const appending = appendTarget !== null;
  text("enrollment-title", appending ? "替講者補錄聲紋" : "註冊新講者");
  text("enrollment-note", appending
    ? "講者 " + appendTarget.id + "，錄一段新的語音並加入樣本後，即可更新原有聲紋。"
    : "先加入至少兩段不同的錄音。要替既有講者補錄，請在名單按「補樣本」。");
  text("enroll", appending ? "更新聲紋樣本" : "註冊聲紋");
  el("enroll-name").hidden = appending;
  el("cancel-append").hidden = !appending;
}

function rosterButton(label, description, handler) {
  const button = document.createElement("button");
  button.textContent = label;
  button.setAttribute("aria-label", description);
  button.dataset.action = "";
  button.disabled = busy;
  button.addEventListener("click", () => {
    if (rosterDatabase !== value("s-database")) {
      status("資料庫路徑已變更，請先載入名單", { error: true });
      return;
    }
    handler();
  });
  return button;
}

function showRoster(data) {
  rosterDatabase = data.database;
  if (appendTarget && (appendTarget.database !== rosterDatabase ||
      !data.speakers.some(speaker => speaker.id === appendTarget.id))) {
    appendTarget = null;
  }
  showEnrollment();
  const body = el("roster");
  body.replaceChildren();
  if (!data.speakers.length) {
    const td = cell(body.insertRow(), data.exists ? "目前沒有註冊講者" : "找不到資料庫，可建立空白資料庫");
    td.colSpan = 3;
  }
  for (const speaker of data.speakers) {
    const row = body.insertRow();
    cell(row, speaker.id);
    cell(row, speaker.recordings ?? "—");
    const operations = document.createElement("div");
    operations.className = "speaker-actions";
    const append = rosterButton("補樣本", "替 " + speaker.id + " 補樣本", () => {
      appendTarget = { id: speaker.id, database: rosterDatabase };
      showEnrollment();
      settingsChanged(true);
      el("enrollment").scrollIntoView({ block: "nearest" });
    });
    const rename = rosterButton("修改 ID", "修改 " + speaker.id + " 的 ID", () => {
      selectedId = speaker.id;
      text("old-id", "目前 ID · " + speaker.id);
      set("new-id", speaker.id);
      el("rename-dialog").showModal();
      el("new-id").select();
    });
    operations.append(append, rename);
    row.insertCell().append(operations);
  }
}

function showSamples() {
  const list = el("samples");
  list.replaceChildren();
  samples.forEach((sample, index) => {
    const row = document.createElement("li");
    const label = document.createElement("span");
    label.textContent = sample.name + " · " + sample.start + "～" + (sample.end || "檔尾")
      + " 秒 · " + sample.gain + " dB";
    const remove = document.createElement("button");
    remove.textContent = "移除";
    remove.dataset.action = "";
    remove.disabled = busy;
    remove.addEventListener("click", () => {
      samples.splice(index, 1);
      showSamples();
    });
    row.append(label, remove);
    list.append(row);
  });
}

function renderTracks() {
  const list = el("track-list");
  list.replaceChildren();
  labels.slice(0, Number(value("a-count"))).forEach((label, i) => {
    const item = tracks[i];
    const row = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = label + " · " + (item?.name || "尚未載入");
    row.append(name);
    if (item) {
      const link = document.createElement("a");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = "聽 " + label + " 軌";
      row.append(link);
    }
    list.append(row);
  });
}

createMicRows();
document.querySelectorAll("[data-page]").forEach(button => button.addEventListener("click", () => {
  tab(button.dataset.page);
  settingsChanged(true);
}));
const deviceInputs = new Set(["s-device", ...labels.map(label => "mic-" + label)]);
const coordinateInputs = new Set([...axes.map(axis => "a-origin-" + axis),
  ...labels.flatMap(label => axes.map(axis => axis + "-" + label))]);
const settingInputs = new Set([...speakerKeys.map(key => "s-" + key), ...arrayKeys.map(key => "a-" + key),
  "enroll-id", "a-measured", ...deviceInputs, ...coordinateInputs,
  ...axes.map(axis => "a-source-" + axis),
  ...labels.map(label => "distance-" + label)]);
for (const eventName of ["input", "change"]) {
  document.addEventListener(eventName, event => {
    const id = event.target.id;
    if (!settingInputs.has(id)) return;
    if (deviceInputs.has(id)) delete event.target.dataset.unavailable;
    if (id.startsWith("mic-")) {
      delete event.target.dataset.endpoint;
      levelReference = null;
    }
    if (coordinateInputs.has(id)) showRelativePositions();
    settingsChanged(eventName === "change");
  });
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) persistSettings();
});
window.addEventListener("pagehide", () => {
  if (job && liveActive) api("stop", { id: job }).catch(() => {});
  persistSettings();
});
new ResizeObserver(redraw).observe(el("speaker").parentElement);
new ResizeObserver(drawWave).observe(el("waveform").parentElement);
el("a-count").addEventListener("change", countChanged);
el("a-live_method").addEventListener("change", liveHint);
el("a-coordinate-mode").addEventListener("change", () => {
  const mode = value("a-coordinate-mode");
  geometryDrafts[coordinateMode] = geometryFields();
  applyGeometry({ ...geometryDrafts[mode], coordinate_mode: mode });
  settingsChanged(true);
});
["s-start", "s-end"].forEach(id => el(id).addEventListener("input", drawWave));

const wave = el("waveform");
function pointerTime(event) {
  const rect = wave.getBoundingClientRect();
  return Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)) * source.duration;
}
wave.addEventListener("pointerdown", event => {
  if (!source || event.button !== 0) return;
  drag = pointerTime(event);
  wave.setPointerCapture(event.pointerId);
});
function selectRange(event) {
  if (drag === undefined) return;
  const second = pointerTime(event);
  if (Math.abs(second - drag) >= .05) {
    set("s-start", Math.min(drag, second).toFixed(2));
    const end = Math.max(drag, second);
    set("s-end", end >= source.duration - .005 ? "" : end.toFixed(2));
    drawWave();
  }
}
wave.addEventListener("pointermove", selectRange);
wave.addEventListener("pointerup", event => { selectRange(event); drag = undefined; });
wave.addEventListener("pointercancel", () => { drag = undefined; });

click("save", () => settingsChanged(true));
click("refresh", async () => {
  const saved = devicePreferences();
  const count = await refreshDevices(true, saved);
  const connected = labels.slice(0, Number(value("a-count"))).every(label => value("mic-" + label));
  if (!saved.array.device_endpoints.slice(0, Number(value("a-count"))).every(Boolean)) levelReference = null;
  settingsChanged(true);
  status("找到 " + count + " 個 WASAPI 輸入。" + (connected ? "已找回配對的麥克風。" : "請接回麥克風，或使用配對功能。"));
});

const micPairDialog = el("mic-pair-dialog");

function endpointsIn(devices) {
  return new Set(devices.map(device => device.endpoint_id).filter(Boolean));
}

function renderMicPairing() {
  const { paired, count, phase, devices } = micPairing;
  const label = labels[paired.length];
  const instructions = {
    prepare: "確認 A～" + labels[count - 1] + " 都插好了，再開始逐支配對。",
    unplug: "只拔掉實體 " + label + " 的 USB 插頭，其他麥克風保持插著。",
    plug: "把剛拔掉的 " + label + " 插到你要使用的 USB 孔，其他麥克風保持原樣。",
    save: "已配對 " + paired.length + " 支麥克風。儲存時會一併套用逐支同點校準。",
  };
  const buttons = { prepare: "開始配對", unplug: "已拔掉，檢查", plug: "已插回，檢查", save: "儲存配對" };
  text("mic-pair-instruction", instructions[phase]);
  text("mic-pair-next", buttons[phase]);
  const list = el("mic-pair-results");
  list.hidden = paired.length === 0;
  list.replaceChildren(...paired.map((endpoint, index) => {
    const row = document.createElement("li");
    const device = devices.find(candidate => candidate.endpoint_id === endpoint);
    row.textContent = labels[index] + "　" + (device ? device.index + " · " + device.name : "已配對，等待插回");
    return row;
  }));
}

click("pair-microphones", async () => {
  if (!await persistSettings()) throw new Error("請先儲存目前設定，再開始配對。");
  micPairing = { phase: "prepare", count: Number(value("a-count")), paired: [],
    previous: devicePreferences(), previousReference: levelReference, devices: availableDevices };
  el("mic-pair-error").hidden = true;
  renderMicPairing();
  micPairDialog.showModal();
});

el("mic-pair-cancel").addEventListener("click", () => micPairDialog.close());
micPairDialog.addEventListener("cancel", event => {
  if (busy) event.preventDefault();
});
micPairDialog.addEventListener("close", () => {
  if (micPairing?.scanned && !micPairing.saved) showDevices(micPairing.devices, micPairing.previous, true);
  micPairing = null;
});

async function advanceMicPairing() {
  const pair = micPairing;
  pair.devices = await api("devices", { refresh: true });
  pair.scanned = true;
  const current = endpointsIn(pair.devices);
  if (pair.phase === "prepare") {
    if (current.size < pair.count) throw new Error("可辨識的輸入不足，請先接好所有要配對的麥克風。");
    pair.baseline = current;
    pair.phase = "unplug";
    return;
  }
  if (pair.phase === "save") {
    if (pair.paired.some(endpoint => !current.has(endpoint))) throw new Error("有已配對的麥克風離線，請插回再儲存。");
    const { previous, paired } = pair;
    const sameMapping = paired.every((endpoint, i) => endpoint === previous.array.device_endpoints[i]);
    const reference = arrayPreset?.level_reference_dbfs;
    const calibrated = Array.isArray(reference) && reference.length >= pair.count && reference.every(Number.isFinite);
    const endpoints = labels.map((_, i) => paired[i] || previous.array.device_endpoints[i]);
    showDevices(pair.devices, { ...previous, array: { ...previous.array, device_endpoints: endpoints } }, true);
    levelReference = calibrated ? reference.slice() : (sameMapping ? pair.previousReference : null);
    dirty = true;
    if (!await persistSettings()) {
      showDevices(pair.devices, previous, true);
      levelReference = pair.previousReference;
      dirty = false;
      throw new Error("配對已完成，但儲存失敗，請再按一次儲存。");
    }
    pair.saved = true;
    micPairDialog.close();
    status("已儲存 " + pair.count + " 支麥克風的配對。" +
      (calibrated ? "已套用逐支同點校準。" : "目前沒有可套用的逐支校準。"));
    return;
  }
  const before = pair.phase === "unplug" ? pair.baseline : pair.unplugged;
  const removed = [...before].filter(endpoint => !current.has(endpoint));
  const added = [...current].filter(endpoint => !before.has(endpoint));
  if (pair.phase === "unplug") {
    if (removed.length !== 1 || added.length) throw new Error("請只拔掉這一步指定的一支麥克風，再按檢查。");
    if (pair.paired.includes(removed[0])) throw new Error("這支已配對。請插回，再拔掉這一步指定的麥克風。");
    pair.unplugged = current;
    pair.phase = "plug";
  } else {
    if (added.length !== 1 || removed.length) throw new Error("請只插回剛才那支麥克風，再按檢查。");
    pair.paired.push(added[0]);
    pair.baseline = current;
    pair.phase = pair.paired.length === pair.count ? "save" : "unplug";
  }
}

el("mic-pair-form").addEventListener("submit", event => {
  event.preventDefault();
  action(async () => {
    const error = el("mic-pair-error");
    error.hidden = true;
    el("mic-pair-next").disabled = true;
    el("mic-pair-cancel").disabled = true;
    try {
      await advanceMicPairing();
      if (micPairDialog.open) renderMicPairing();
    } catch (problem) {
      error.textContent = problem.message;
      error.hidden = false;
    } finally {
      el("mic-pair-next").disabled = false;
      el("mic-pair-cancel").disabled = false;
    }
  });
});

async function stopJob() {
  if (!job) return;
  try {
    await api("stop", { id: job });
  } catch (error) {
    status(error.message, { error: true });
  }
}
el("stop").addEventListener("click", stopJob);
el("live-stop").addEventListener("click", stopJob);
el("ros-stop").addEventListener("click", stopJob);

function updateRosFields() {
  const mode = value("ros-mode");
  const publish = mode === "live" || el("ros-publish").checked;
  const hints = {
    mock: "模擬從左側 B 移到右側 A，確認停頓時沿用上一筆，並在辨識到新講者後更新。",
    wav: "讀取含清楚人聲的 A.wav 至 C.wav 或 D.wav。請先在聲源定位頁核對軌數與孔位。",
    live: "由 WSL 啟動 ROS 2。麥克風與定位方式沿用聲源定位頁，聲紋資料庫、相似度門檻與最低分差沿用聲紋辨識頁。",
  };
  el("ros-folder-row").hidden = mode !== "wav";
  el("ros-publish-row").hidden = mode === "live";
  el("ros-domain-row").hidden = !publish;
  el("ros-speaker-row").hidden = mode !== "live";
  text("ros-mode-hint", hints[mode]);
  text("ros-start", mode === "live" ? "啟動 node" : publish ? "開始發布測試" : "開始預覽");
}

el("ros-mode").addEventListener("change", () => {
  const live = value("ros-mode") === "live";
  if (live || value("ros-domain") === "0") set("ros-domain", live ? 0 : 42);
  if (value("ros-mode") === "wav" && !value("ros-folder")) set("ros-folder", value("track-folder"));
  updateRosFields();
});
el("ros-publish").addEventListener("change", updateRosFields);

function renderRosPayload() {
  const payload = rosTopics[value("ros-topic")];
  text("ros-payload", payload ? JSON.stringify(payload, null, 2) : "等待第一筆資料");
}

el("ros-topic").addEventListener("change", renderRosPayload);

function renderRos(state) {
  rosTopics = state.ros_topics;
  renderRosPayload();
  const area = rosTopics["/project_a/speaker/identity"]?.location;
  const microphone = rosTopics["/project_a/speaker/recognition"]?.microphone;
  el("ros-speaker-mic").hidden = !microphone;
  text("ros-speaker-mic", microphone ? "聲紋收音來源 · " + microphone : "");
  const names = { B: "B 工作區 · 左半邊", A: "A 工作區 · 右半邊" };
  text("ros-area", names[area] ?? (area === "none" || area === "" ? "工作區未確認" : "等待第一筆資料"));
  el("ros-history").replaceChildren(...state.ros_history.slice().reverse().map(row => {
    const item = document.createElement("tr");
    const at = new Date(row.timestamp * 1000).toLocaleTimeString("zh-TW",
      { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, fractionalSecondDigits: 1 });
    for (const cell of [at, row.angle == null ? "—" : signed(row.angle), row.location || "—", row.status]) {
      item.insertCell().textContent = cell;
    }
    return item;
  }));
}

click("ros-start", async () => {
  const mode = value("ros-mode");
  const { array, speaker } = settings();
  const publishTest = el("ros-publish").checked;
  array.devices = array.devices.map(index => index === "" ? null : Number(index));
  if (mode === "live") el("playback").pause();
  text("ros-output-mode", mode === "live" || publishTest ? "ROS 2 發布模式" : "本機預覽 · 無需 ROS 2 或麥克風");
  renderRos({ ros_topics: {}, ros_history: [] });
  liveActive = true;
  el("ros-stop").hidden = false;
  try {
    await runJob("ros-session", { mode, array, folder: value("ros-folder"),
      domain: value("ros-domain"), publish_test: publishTest,
      database: speaker.database, threshold: speaker.threshold, margin: speaker.margin,
      speaker_enabled: el("ros-speaker").checked }, renderRos);
  } finally {
    liveActive = false;
    el("ros-stop").hidden = true;
  }
});

function recordingParams(options) {
  return { ...options, device: options.device === "" ? null : Number(options.device) };
}

click("s-record", async () => {
  el("playback").pause();
  const result = await runJob("record-speaker", recordingParams(settings().speaker));
  if (!result) return;
  setSource(result.files[0], result.summary.needs_review);
  status("錄音完成，可播放、註冊或辨識。");
});
el("s-import").addEventListener("change", event => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  action(async () => {
    status("正在讀取音檔");
    setSource(await api("import-speaker", undefined, file));
    status("已載入 " + file.name);
  });
});
click("add-sample", () => {
  const part = { ...clip(), name: source.name };
  if (samples.some(sample => sample.id === part.id)) throw new Error("這份錄音已加入，請另錄一段");
  samples.push(part);
  showSamples();
  status("已加入第 " + samples.length + " 段樣本");
});
click("enroll", async () => {
  const target = appendTarget;
  const database = value("s-database");
  if (target && target.database !== database) throw new Error("資料庫路徑已變更，請先載入名單");
  const name = target?.id || value("enroll-id").trim();
  if (!name) throw new Error("請填入新的講者 ID");
  const result = await runJob(target ? "append" : "enroll", { database, name, samples });
  set("s-database", result.database);
  showRoster(result);
  samples = [];
  showSamples();
  if (!target) set("enroll-id", "");
  settingsChanged(true);
  const count = result.speakers.find(speaker => speaker.id === name)?.recordings;
  status(target ? name + " 已更新，共 " + count + " 段樣本" : "已註冊 " + name);
});
click("cancel-append", () => {
  appendTarget = null;
  showEnrollment();
  settingsChanged(true);
});
click("identify", async () => {
  const data = { ...settings().speaker, clip: clip() };
  const { result, output, threshold, margin } = await runJob("identify", data);
  const labels = { unknown: "未知講者", unusable_audio: "語音不足或音檔不可用", insufficient_speech: "語音不足" };
  text("recognition", result.status === "recognized" ? result.user_id : labels[result.status] || result.status);
  const reason = result.required_speech_seconds != null && result.detected_speech_seconds != null
    ? "偵測到 " + result.detected_speech_seconds + " 秒有效語音，至少需要 " + result.required_speech_seconds + " 秒。"
    : result.reason;
  text("recognition-note", reason || "本次門檻 " + threshold.toFixed(2) + " · 最低分差 " + margin.toFixed(2));
  const scores = el("scores");
  scores.replaceChildren();
  for (const [id, score] of Object.entries(result.scores || {}).sort((a, b) => b[1] - a[1])) {
    const row = document.createElement("div");
    row.className = "score";
    const name = document.createElement("span");
    name.textContent = id;
    const number = document.createElement("b");
    number.textContent = score.toFixed(3);
    row.append(name, number);
    scores.append(row);
  }
  const link = el("speaker-download");
  link.href = output.url;
  link.hidden = false;
  status("辨識完成 · " + output.path);
});

async function loadRoster(verify) {
  const result = await api("roster", { database: value("s-database"), verify });
  set("s-database", result.database);
  showRoster(result);
}
click("load-database", async () => {
  await loadRoster(true);
  settingsChanged(true);
  status("已載入聲紋資料庫");
});
click("create-database", async () => {
  const result = await runJob("create", { database: value("s-database") });
  set("s-database", result.database);
  showRoster(result);
  settingsChanged(true);
  status("已建立空白聲紋資料庫");
});
el("rename-cancel").addEventListener("click", () => el("rename-dialog").close());
el("rename-form").addEventListener("submit", event => {
  event.preventDefault();
  const updated = value("new-id").trim();
  const current = selectedId;
  el("rename-dialog").close();
  if (current === updated) return;
  action(async () => {
    const result = await runJob("rename", { database: rosterDatabase, current, updated });
    if (appendTarget?.id === current && appendTarget.database === rosterDatabase) appendTarget.id = updated;
    showRoster(result);
    settingsChanged(true);
    status("已將 " + current + " 改為 " + updated);
  });
});

el("a-geometry").addEventListener("change", event => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  action(async () => {
    const data = JSON.parse(await file.text());
    const robotBase = "robot_base_positions_mm" in data;
    const mode = robotBase ? "robot_base_mm" : "array_m";
    const positions = robotBase ? data.robot_base_positions_mm : data.positions_m;
    const origin = robotBase ? data.robot_base_array_origin_mm : data.array_origin_m;
    const dimensions = robotBase ? [3] : [2, 3];
    if (!Array.isArray(positions) || ![3, 4].includes(positions.length) || positions.some(point =>
      !Array.isArray(point) || !dimensions.includes(point.length)
      || point.some(coordinate => coordinate !== null && !Number.isFinite(coordinate)))) {
      throw new Error("座標 JSON 需要依 A～D 排序的三或四組座標");
    }
    if (origin != null && (!Array.isArray(origin) || origin.length !== 3 || !origin.every(Number.isFinite))) {
      throw new Error("座標 JSON 的原點需為三個有限的 X、Y、Z 數值");
    }
    const threeMeasured = data.geometry_measured === true && positions[3]?.every(coordinate => coordinate === null);
    set("a-count", threeMeasured ? 3 : positions.length);
    geometryDrafts[coordinateMode] = geometryFields();
    applyGeometry({
      coordinate_mode: mode,
      measured: data.geometry_measured,
      positions,
      array_origin: origin,
      calibration_source: robotBase ? data.robot_base_calibration_source_mm : data.calibration_source_m,
      robot_frame: data.robot_frame,
      clock_jump_samples: data.clock_jump_samples,
      level_reference_dbfs: data.level_reference_dbfs,
      distances: geometryDrafts[mode]?.distances
    });
    set("a-extrapolation", data.max_extrapolation_seconds ?? 30);
    countChanged();
    settingsChanged(true);
    status("已匯入 " + file.name);
  });
});
function liveHint() {
  const hints = {
    tdoa: "先固定校準聲源並播放寬頻測試音，校準完成後再移動聲源。",
    level: "播放測試音或說話，方位約每 0.5 秒更新。",
    speech_level: "先安靜一兩秒，再開口說話。程式從人聲片段扣除估計的背景音量。",
  };
  text("live-hint", hints[value("a-live_method")]);
}

click("load-array-preset", () => {
  const selected = arrayPreset.device_names.map(name => availableDevices.filter(device => device.name === name));
  if (selected.some(matches => matches.length !== 1)) {
    throw new Error("找不到目前四支 MI-305 的個別輸入。請重新讀取裝置並確認 A～D。");
  }
  geometryDrafts[coordinateMode] = geometryFields();
  set("a-count", arrayPreset.count);
  set("a-rate", arrayPreset.rate);
  set("a-mode", arrayPreset.mode);
  labels.forEach((label, i) => {
    const id = "mic-" + label;
    set(id, selected[i][0].index);
    delete el(id).dataset.unavailable;
  });
  applyGeometry(arrayPreset);
  countChanged();
  settingsChanged(true);
  status("已載入目前四支 MI-305 的孔位與裝置順序");
});

function renderLive(state, method) {
  const result = state.live_direction;
  direction = state.status === "running" && result?.status === "ok" ? result.azimuth_deg : null;
  drawCompass();
  if (state.status !== "running") {
    text("angle", state.status === "error" ? "無法啟動定位" : "已停止");
    text("direction-note", state.message);
    return;
  }
  if (!result) {
    const waiting = method === "speech_level" ? "等待人聲" : "等待聲音";
    text("angle", state.live_phase === "calibrating" ? "校準中" : waiting);
    text("direction-note", state.message);
    return;
  }
  const names = { front: "前方", left: "左側", rear: "後方", right: "右側" };
  const prefix = result.zone in names ? names[result.zone] + " · " : "";
  const unavailable = { ambiguous: "方向不明", no_signal: method === "speech_level" ? "等待人聲" : "等待聲音",
    error: "暫無工作區" };
  const workAreas = { A: "A 工作區 · 左側", B: "B 工作區 · 前方", C: "C 工作區 · 右側" };
  const waiting = direction == null ? unavailable[result.status] ?? "暫無工作區" : "等待確認工作區";
  text("angle", workAreas[result.work_area] ?? waiting);
  const methods = { level: "音量粗估", speech_level: "人聲音量粗估", tdoa: "時間差" };
  const details = [direction == null ? methods[method] : methods[method] + " · " + prefix + signed(direction)];
  if (result.detected_speech_seconds > 0) {
    details.push("有效人聲 " + result.detected_speech_seconds.toFixed(2) + " 秒");
  }
  if (result.level_dbfs) {
    details.push(result.level_dbfs.map((level, i) => labels[i] + " " + level.toFixed(1)).join(" · ") + " dBFS");
  }
  if (result.reason) details.push(result.reason);
  text("direction-note", details.join("\n"));
}

click("live-start", async () => {
  const options = settings().array;
  options.devices = options.devices.map(index => index === "" ? null : Number(index));
  el("playback").pause();
  el("direction-downloads").hidden = true;
  liveActive = true;
  el("live-stop").hidden = false;
  renderLive({ status: "running", message: "正在開啟即時收音" }, options.live_method);
  try {
    await runJob("live-direction", options, state => renderLive(state, options.live_method));
  } catch (error) {
    renderLive({ status: "error", message: error.message }, options.live_method);
    throw error;
  } finally {
    liveActive = false;
    el("live-stop").hidden = true;
  }
});

click("a-record", async () => {
  el("playback").pause();
  const options = settings().array;
  options.devices = options.devices.map(index => index === "" ? null : Number(index));
  const result = await runJob("record-array", options);
  if (!result) return;
  set("track-folder", result.folder);
  tracks = result.files;
  renderTracks();
  status(result.summary.needs_review ? "多軌錄音完成，請先單獨播放各軌確認品質。" : "多軌錄音完成，可進行定位。");
});
click("load-tracks", async () => {
  tracks = await api("tracks", { folder: value("track-folder"), count: value("a-count") });
  renderTracks();
  status("已載入 " + tracks.length + " 軌錄音");
});
el("import-tracks").addEventListener("change", event => {
  const files = Array.from(event.target.files);
  event.target.value = "";
  if (!files.length) return;
  action(async () => {
    const count = Number(value("a-count"));
    const ordered = labels.slice(0, count).map(label =>
      files.filter(file => file.name.toLowerCase() === label.toLowerCase() + ".wav"));
    if (ordered.some(group => group.length !== 1)) {
      throw new Error("請各選一個 A.wav～" + labels[count - 1] + ".wav");
    }
    const loaded = [];
    for (const [index, [file]] of ordered.entries()) {
      status("正在載入 " + file.name, { progress: index / count });
      loaded.push(await api("import-track", undefined, file));
    }
    tracks = loaded;
    set("track-folder", "");
    renderTracks();
    status("已載入 " + count + " 軌錄音");
  });
});

function signed(angle) {
  const formatted = Number(angle.toFixed(2));
  return (formatted > 0 ? "+" : "") + formatted + "°";
}
click("direction", async () => {
  const options = settings().array;
  const count = Number(options.count);
  const selected = labels.slice(0, count).map((_, index) => tracks[index]?.id);
  if (selected.some(id => !id)) throw new Error("請先多軌錄音、載入資料夾或選取各軌 WAV");
  const data = await runJob("direction", { ...options, tracks: selected });
  const { result, clock } = data;
  direction = result.azimuth_deg;
  drawCompass();
  text("angle", direction != null ? signed(direction)
    : result.status === "error" ? "錄音同步檢查失敗"
    : result.status === "ambiguous" ? "方向不明確" : "沒有可用訊號");
  const details = [];
  if (result.reason) details.push(result.reason);
  if (result.absolute_error_deg != null) {
    details.push("真值 " + signed(result.expected_azimuth_deg) + " · 誤差 " + result.absolute_error_deg.toFixed(2) + "°");
  }
  if (result.elevation_deg != null) {
    details.push("仰角 " + signed(result.elevation_deg));
  } else if (result.absolute_elevation_deg != null) {
    details.push("仰角大小 " + result.absolute_elevation_deg.toFixed(1) + "°");
  }
  if (result.robot_yaw_deg != null) details.push("手臂底座方位 " + signed(result.robot_yaw_deg));
  if (result.peak_margin != null) details.push("峰值分差 " + result.peak_margin.toFixed(3) + " · 音窗 " + result.windows + " 個");
  details.push("校準殘差 P95（ms） " + clock.channels.slice(1).map((channel, index) =>
    labels[index + 1] + " " + (channel.residual_p95_seconds * 1000).toFixed(3)).join(" · "));
  text("direction-note", details.join("\n"));
  el("direction-download").href = data.output.url;
  el("clock-download").href = data.calibration.url;
  el("direction-downloads").hidden = false;
  status((result.status === "error" ? "請重新錄音 · " : "定位完成 · ") + data.folder,
    { error: result.status === "error" });
});

async function init() {
  setBusy(true);
  try {
    const defaults = await api("bootstrap");
    token = defaults.token;
    revision = defaults.revision;
    arrayPreset = defaults.array_preset;
    el("load-array-preset").hidden = !arrayPreset;
    applySettings(defaults.speaker, defaults.array);
    if (defaults.speaker.append_id && defaults.speaker.append_database) {
      appendTarget = { id: defaults.speaker.append_id, database: defaults.speaker.append_database };
    }
    const requestedPage = new URLSearchParams(window.location.search).get("page");
    tab(["speaker", "array", "ros"].includes(requestedPage) ? requestedPage : defaults.page);
    const results = await Promise.allSettled([loadRoster(false), refreshDevices(false, defaults)]);
    for (const result of results) {
      if (result.status === "rejected") status(result.reason.message, { error: true });
    }
    initialized = true;
  } catch (error) {
    status(error.message, { error: true });
  } finally {
    setBusy(false);
  }
}

init();
