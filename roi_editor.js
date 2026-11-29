"use strict";

const el = id => document.getElementById(id);
const canvas = el("canvas");
const ctx = canvas.getContext("2d");
let width = 1, height = 1, duration = 1, fps = 24;
let boxes = [], selected = -1, mode = "draw", frame = null, drag = null;
let ranges = [];
let rangeUnit = "time";
let previewTime = 0, previewRequest = null, previewSerial = 0, scrubTimer = null;
let fileName = "subtitles.roi.json";

function roiFileName(name) {
  if (/\.roi\.json$/i.test(name)) return name;
  return name.replace(/\.json$/i, "") + ".roi.json";
}

function status(message, kind = "") {
  el("status").textContent = message;
  el("status").className = "status " + kind;
}
function clamp(value, min, max) { return Math.max(min, Math.min(max, value)); }
function lastFrameTime() { return Math.max(0, duration - 1 / fps); }
function totalFrames() { return Math.max(1, Math.ceil(duration * fps - 1e-6)); }
function currentFrame() { return Math.round(previewTime * fps); }
function formatTime(value) {
  const totalMillis = Math.round(value * 1000);
  const hours = Math.floor(totalMillis / 3600000);
  const minutes = Math.floor(totalMillis / 60000) % 60;
  const seconds = Math.floor(totalMillis / 1000) % 60;
  const millis = totalMillis % 1000;
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}.${String(millis).padStart(3, "0")}`;
}
function formatFrame(value) { return formatTime(value / fps); }
function parseTime(value) {
  const parts = value.trim().split(":");
  if (parts.length < 1 || parts.length > 3 || parts.some(part => part === "")) throw Error("Enter seconds or HH:MM:SS");
  const numbers = parts.map(Number);
  if (numbers.some(number => !Number.isFinite(number) || number < 0)) throw Error("Enter a valid timestamp");
  return numbers.reduce((total, number) => total * 60 + number, 0);
}
function setTime(value) {
  previewTime = clamp(Math.round(value * fps) / fps, 0, lastFrameTime());
  el("timeline").value = String(previewTime);
  el("time").value = formatTime(previewTime);
  el("currentTime").textContent = formatTime(previewTime);
  el("frameNumber").value = String(currentFrame());
  el("frameInfo").textContent = `${width} × ${height} · ${fps.toFixed(3)} fps · frame ${currentFrame()} / ${totalFrames() - 1}`;
}
function point(event) {
  const rect = canvas.getBoundingClientRect();
  return [Math.round(clamp((event.clientX - rect.left) * width / rect.width, 0, width)),
          Math.round(clamp((event.clientY - rect.top) * height / rect.height, 0, height))];
}
function hit(x, y) {
  for (let i = boxes.length - 1; i >= 0; i--) {
    const b = boxes[i];
    if (x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3]) return i;
  }
  return -1;
}
function render() {
  ctx.clearRect(0, 0, width, height);
  if (frame) ctx.drawImage(frame, 0, 0, width, height);
  else { ctx.fillStyle = "#070b12"; ctx.fillRect(0, 0, width, height); }
  const line = Math.max(2, width / 700);
  boxes.forEach((b, i) => {
    ctx.fillStyle = i === selected ? "rgba(55,182,161,.22)" : "rgba(88,153,238,.17)";
    ctx.strokeStyle = i === selected ? "#50e2cc" : "#84b9ff";
    ctx.lineWidth = line;
    ctx.fillRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
    ctx.strokeRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
    ctx.fillStyle = "#07101c";
    ctx.fillRect(b[0], b[1], Math.max(36, width / 40), Math.max(22, height / 36));
    ctx.fillStyle = "#fff";
    ctx.font = `bold ${Math.max(16, width / 90)}px system-ui`;
    ctx.fillText(String(i + 1), b[0] + 7, b[1] + Math.max(17, height / 43));
  });
}
function renderList() {
  const root = el("boxes");
  root.replaceChildren();
  boxes.forEach((box, i) => {
    const row = document.createElement("div");
    row.className = "box" + (i === selected ? " selected" : "");
    const head = document.createElement("div");
    head.className = "box-head";
    const title = document.createElement("strong");
    title.textContent = `Box ${i + 1}`;
    const remove = document.createElement("button");
    remove.textContent = "Remove";
    remove.className = "danger";
    remove.onclick = event => {
      event.stopPropagation();
      boxes.splice(i, 1); selected = -1; renderList(); render();
    };
    head.append(title, remove);
    row.append(head);
    const coords = document.createElement("div");
    coords.className = "coords";
    ["x0", "y0", "x1", "y1"].forEach((name, j) => {
      const label = document.createElement("label");
      label.textContent = name;
      const input = document.createElement("input");
      input.type = "number"; input.min = "0";
      input.max = String(j % 2 ? height : width);
      input.value = String(box[j]);
      input.onclick = event => event.stopPropagation();
      input.onchange = () => {
        const value = Number(input.value);
        if (Number.isInteger(value)) { box[j] = value; render(); }
        else input.value = String(box[j]);
      };
      label.append(input); coords.append(label);
    });
    row.append(coords);
    row.onclick = () => { selected = i; renderList(); render(); };
    root.append(row);
  });
  if (!boxes.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No boxes yet. Drag on the preview to add one.";
    root.append(empty);
  }
}
function setMode(value) {
  mode = value;
  el("draw").classList.toggle("active", value === "draw");
  el("select").classList.toggle("active", value === "select");
  canvas.style.cursor = value === "draw" ? "crosshair" : "move";
}
function validateBoxes(value) {
  if (!Array.isArray(value) || !value.length) throw Error("Add at least one ROI box");
  for (const box of value) {
    if (!Array.isArray(box) || box.length !== 4 || box.some(n => !Number.isInteger(n)) ||
        !(0 <= box[0] && box[0] < box[2] && box[2] <= width &&
          0 <= box[1] && box[1] < box[3] && box[3] <= height)) {
      throw Error(`Invalid box ${JSON.stringify(box)} for ${width} × ${height} frame`);
    }
  }
  for (let i = 0; i < value.length; i++) {
    for (let j = i + 1; j < value.length; j++) {
      const a = value[i], b = value[j];
      if (Math.max(a[0], b[0]) < Math.min(a[2], b[2]) &&
          Math.max(a[1], b[1]) < Math.min(a[3], b[3])) {
        throw Error(`Boxes ${i + 1} and ${j + 1} overlap`);
      }
    }
  }
  return value;
}

function validateRanges(value) {
  if (!Array.isArray(value)) throw Error("Timeline ranges must be an array");
  const checked = value.map(item => {
    if (!item || !["skip", "allow"].includes(item.kind) ||
        !Number.isInteger(item.start) || !Number.isInteger(item.end) ||
        !(0 <= item.start && item.start < item.end && item.end <= totalFrames())) {
      throw Error(`Invalid timeline range ${JSON.stringify(item)}`);
    }
    return {...item};
  }).sort((a, b) => a.start - b.start);
  for (let i = 1; i < checked.length; i++) {
    if (checked[i].start < checked[i - 1].end) throw Error("Timeline ranges cannot overlap");
  }
  return checked;
}

function rangeBoundary(value, unit = rangeUnit) {
  if (unit === "time") return Math.round(parseTime(value) * fps);
  if (!/^\d+$/.test(value.trim())) throw Error("Enter a nonnegative frame number");
  return Number(value);
}
function displayBoundary(value) {
  return rangeUnit === "time" ? formatFrame(value) : String(value);
}
function loadRangePairs(data, key, kind) {
  const pairs = data[key] ?? [];
  if (!Array.isArray(pairs)) throw Error(`${key} must be an array`);
  return pairs.map(pair => {
    if (!Array.isArray(pair) || pair.length !== 2) throw Error(`Invalid ${key} range`);
    return {kind, start: pair[0], end: pair[1]};
  });
}

function renderRanges() {
  const list = el("ranges"), track = el("timelineRanges");
  list.replaceChildren(); track.replaceChildren();
  if (!ranges.length) {
    const empty = document.createElement("p");
    empty.className = "muted"; empty.textContent = "No timeline exceptions.";
    list.append(empty);
  }
  ranges.forEach((range, index) => {
    const bar = document.createElement("div");
    bar.className = "range-bar " + range.kind;
    bar.style.left = `${100 * range.start / totalFrames()}%`;
    bar.style.width = `${100 * (range.end - range.start) / totalFrames()}%`;
    bar.title = `${range.kind === "skip" ? "Skip" : "Allow mismatch"}: ${formatFrame(range.start)}–${formatFrame(range.end)}`;
    bar.onclick = () => seek(range.start / fps);
    track.append(bar);

    const row = document.createElement("div");
    row.className = "range-row " + range.kind;
    const head = document.createElement("div"); head.className = "range-head";
    const title = document.createElement("strong");
    title.textContent = range.kind === "skip" ? "Skip" : "Allow mismatch";
    const remove = document.createElement("button");
    remove.className = "danger"; remove.textContent = "Remove";
    remove.onclick = event => { event.stopPropagation(); ranges.splice(index, 1); renderRanges(); };
    head.append(title, remove);
    const times = document.createElement("div");
    times.className = "muted";
    times.textContent = `${formatFrame(range.start)} → ${formatFrame(range.end)}`;
    row.append(head, times); row.onclick = () => seek(range.start / fps);
    list.append(row);
  });
}

canvas.addEventListener("pointerdown", event => {
  const [x, y] = point(event);
  if (mode === "draw") {
    boxes.push([x, y, x, y]); selected = boxes.length - 1;
    drag = {kind: "draw", x, y};
  } else {
    selected = hit(x, y);
    drag = selected < 0 ? null : {kind: "move", x, y, box: [...boxes[selected]]};
  }
  canvas.setPointerCapture(event.pointerId);
  renderList(); render();
});
canvas.addEventListener("pointermove", event => {
  if (!drag) return;
  const [x, y] = point(event);
  if (drag.kind === "draw") {
    boxes[selected] = [Math.min(x, drag.x), Math.min(y, drag.y),
                       Math.max(x, drag.x), Math.max(y, drag.y)];
  } else {
    const b = drag.box;
    const dx = clamp(x - drag.x, -b[0], width - b[2]);
    const dy = clamp(y - drag.y, -b[1], height - b[3]);
    boxes[selected] = [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy];
  }
  render();
});
function endDrag() {
  if (drag?.kind === "draw" && selected >= 0) {
    const b = boxes[selected];
    if (b[2] - b[0] < 3 || b[3] - b[1] < 3) { boxes.splice(selected, 1); selected = -1; }
  }
  drag = null; renderList(); render();
}
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", endDrag);
el("draw").onclick = () => setMode("draw");
el("select").onclick = () => setMode("select");
el("delete").onclick = () => {
  if (selected >= 0) { boxes.splice(selected, 1); selected = -1; renderList(); render(); }
};
document.addEventListener("keydown", event => {
  if ((event.key === "Delete" || event.key === "Backspace") && selected >= 0 &&
      event.target.tagName !== "INPUT") {
    boxes.splice(selected, 1); selected = -1; renderList(); render();
  }
});

async function loadFrame() {
  const serial = ++previewSerial;
  if (previewRequest) previewRequest.abort();
  const controller = new AbortController();
  previewRequest = controller;
  status("Loading frame…");
  try {
    const response = await fetch("/api/frame?time=" + encodeURIComponent(previewTime),
                                 {signal: controller.signal});
    if (!response.ok) throw Error((await response.json()).error);
    const blob = await response.blob();
    const bitmap = await createImageBitmap(blob);
    if (serial !== previewSerial) { bitmap.close(); return; }
    if (frame) frame.close();
    frame = bitmap; render(); status("Frame loaded");
  } catch (error) {
    if (error.name !== "AbortError" && serial === previewSerial) status(String(error), "error");
  }
}
function seek(value, debounce = false) {
  setTime(value);
  clearTimeout(scrubTimer);
  if (debounce) scrubTimer = setTimeout(loadFrame, 180);
  else loadFrame();
}
el("timeline").addEventListener("input", event => seek(Number(event.target.value), true));
el("timeline").addEventListener("change", event => seek(Number(event.target.value)));
el("load").onclick = () => {
  try { seek(parseTime(el("time").value)); }
  catch (error) { status(String(error), "error"); }
};
el("time").addEventListener("keydown", event => { if (event.key === "Enter") el("load").click(); });
el("previous").onclick = () => seek(previewTime - 1 / fps);
el("next").onclick = () => seek(previewTime + 1 / fps);
for (const [id, seconds] of [["previous10", -10], ["previous5", -5], ["previous1s", -1],
                             ["next1s", 1], ["next5", 5], ["next10", 10]]) {
  el(id).onclick = () => seek(previewTime + seconds);
}
el("goFrame").onclick = () => {
  const raw = el("frameNumber").value.trim();
  const value = Number(raw);
  if (!raw || !Number.isInteger(value) || value < 0 || value >= totalFrames()) {
    status(`Enter a frame from 0 to ${totalFrames() - 1}`, "error");
    return;
  }
  seek(value / fps);
};
el("frameNumber").addEventListener("keydown", event => {
  if (event.key === "Enter") el("goFrame").click();
});

el("startHere").onclick = () => { el("rangeStart").value = displayBoundary(currentFrame()); };
el("endHere").onclick = () => { el("rangeEnd").value = displayBoundary(currentFrame() + 1); };
el("rangeUnit").onchange = () => {
  const nextUnit = el("rangeUnit").value;
  for (const id of ["rangeStart", "rangeEnd"]) {
    const input = el(id);
    if (input.value.trim()) {
      try {
        const frame = rangeBoundary(input.value, rangeUnit);
        input.value = nextUnit === "time" ? formatFrame(frame) : String(frame);
      } catch { input.value = ""; }
    }
  }
  rangeUnit = nextUnit;
  const placeholder = rangeUnit === "time" ? "HH:MM:SS" : "Frame number";
  el("rangeStart").placeholder = placeholder;
  el("rangeEnd").placeholder = placeholder;
};
el("addRange").onclick = () => {
  try {
    const range = {kind: el("rangeKind").value,
                   start: rangeBoundary(el("rangeStart").value),
                   end: rangeBoundary(el("rangeEnd").value)};
    ranges = validateRanges([...ranges, range]);
    renderRanges(); status("Timeline range added", "good");
  } catch (error) { status(String(error), "error"); }
};

el("open").onclick = () => el("fileInput").click();
el("fileInput").onchange = async event => {
  const file = event.target.files?.[0];
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    if (!data || typeof data !== "object") throw Error("Expected a JSON object");
    const loaded = validateBoxes(data.rois);
    const loadedRanges = validateRanges([
      ...loadRangePairs(data, "skip_frames", "skip"),
      ...loadRangePairs(data, "allow_mismatch_frames", "allow")]);
    boxes = loaded.map(box => [...box]);
    ranges = loadedRanges;
    selected = -1; fileName = roiFileName(file.name);
    el("fileName").textContent = "Opened: " + file.name;
    renderList(); renderRanges(); render(); status("ROI file opened", "good");
  } catch (error) { status(String(error), "error"); }
  event.target.value = "";
};
el("save").onclick = async () => {
  try {
    validateBoxes(boxes);
    const validRanges = validateRanges(ranges);
    const content = JSON.stringify({
      rois: boxes,
      skip_frames: validRanges.filter(range => range.kind === "skip").map(range => [range.start, range.end]),
      allow_mismatch_frames: validRanges.filter(range => range.kind === "allow").map(range => [range.start, range.end])
    }, null, 2) + "\n";
    if (window.showSaveFilePicker) {
      const handle = await window.showSaveFilePicker({
        suggestedName: fileName,
        types: [{description: "ROI JSON", accept: {"application/json": [".roi.json"]}}]
      });
      const writable = await handle.createWritable();
      await writable.write(content);
      await writable.close();
      fileName = handle.name;
      el("fileName").textContent = "Saved: " + fileName;
      status("ROI file saved", "good");
    } else {
      const url = URL.createObjectURL(new Blob([content], {type: "application/json"}));
      const link = document.createElement("a");
      link.href = url; link.download = fileName;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      status("ROI JSON sent to browser downloads", "good");
    }
  } catch (error) {
    if (error.name !== "AbortError") status(String(error), "error");
  }
};

fetch("/api/state").then(response => response.json()).then(data => {
  if (data.error) throw Error(data.error);
  width = data.width; height = data.height;
  duration = data.duration; fps = data.fps;
  canvas.width = width; canvas.height = height;
  el("timeline").max = String(lastFrameTime());
  el("timeline").step = String(1 / fps);
  el("frameNumber").max = String(totalFrames() - 1);
  el("totalTime").textContent = formatTime(duration);
  el("videoName").textContent = data.video;
  setTime(0); renderList(); renderRanges(); render(); loadFrame();
}).catch(error => status(String(error), "error"));
