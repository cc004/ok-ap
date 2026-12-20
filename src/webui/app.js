"use strict";

const $ = id => document.getElementById(id);
const viewer = $("viewer"), confirmBox = $("confirm");
const words = {};
const t = key => words[key] || key;
const states = {idle:"空闲", running:"运行中", paused:"已暂停", locked:"等待本机处理", review:"等待确认"};
const devices = {cloud:"云游戏已连接", cloud_offline:"云游戏未连接", native:"游戏窗口", offline:"未连接设备"};
const phases = {login:"等待云游戏登录", queue:"云游戏排队中", error:"云游戏连接异常", ended:"串流已结束",
  lobby:"云游戏大厅", start:"云游戏大厅", resume:"云游戏大厅", unknown:"串流状态未知"};
const storageKey = "ok-ap.webui";
let token = sessionStorage.getItem(storageKey);
let current, timer, toastTimer, pending, generation = 0, frameTime = "", logKey = "", historyKey = null;
let busy = false, online = false;
const images = new Map();

function clock(time) {
  return new Date(time).toLocaleTimeString([], {hour12:false});
}

function date(name) {
  return name.slice(10,12) + "/" + name.slice(12,14) + " " + name.slice(15,17) + ":" +
    name.slice(17,19) + ":" + name.slice(19,21);
}

function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").hidden = true, 4000);
}

function clearFrame() {
  if ($("frame").src) URL.revokeObjectURL($("frame").src);
  $("frame").removeAttribute("src");
  $("frame").hidden = $("stamp").hidden = $("enlarge").disabled = true;
  $("noFrame").hidden = false;
  frameTime = "";
}

function signOut(message = "") {
  generation++;
  clearTimeout(timer);
  token = current = pending = null;
  sessionStorage.removeItem(storageKey);
  confirmBox.close();
  viewer.close();
  $("panel").hidden = $("review").hidden = $("toast").hidden = true;
  $("entry").hidden = false;
  $("error").textContent = message;
  clearFrame();
  for (const url of images.values()) URL.revokeObjectURL(url);
  images.clear();
  $("viewer").querySelector("img").removeAttribute("src");
  $("latest").querySelector("img").removeAttribute("src");
  $("lines").replaceChildren();
  $("history").replaceChildren();
  historyKey = null;
  logKey = "";
  online = busy = false;
}

async function request(path, body, headers = {}) {
  const auth = token;
  if (auth) headers.Authorization = "Bearer " + auth;
  const options = {headers, signal:AbortSignal.timeout(8000), redirect:"error"};
  if (body) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const res = await fetch("/api/" + path, options);
  if (auth && auth === token && res.status === 401) signOut(t("登录已过期，请重新登录。"));
  return res;
}

$("login").onsubmit = async event => {
  event.preventDefault();
  const button = $("login").querySelector("button");
  button.disabled = true;
  $("error").textContent = "";
  try {
    const res = await request("login", {password:$("password").value});
    $("password").value = "";
    if (!res.ok) {
      $("error").textContent = t(res.status === 429 ? "尝试次数过多，请稍后重试。" : "无法登录，请检查密码。");
      return;
    }
    token = (await res.json()).token;
    sessionStorage.setItem(storageKey, token);
    refresh();
  } catch {
    $("error").textContent = t("无法连接远程面板");
  } finally {
    button.disabled = false;
  }
};
$("logout").onclick = () => {
  request("logout", {}).catch(() => {});
  signOut();
};

function view(url, title) {
  if (!url) return;
  viewer.querySelector("img").src = url;
  viewer.querySelector("strong").textContent = title;
  viewer.showModal();
}
$("enlarge").onclick = () => view($("frame").src, t("游戏画面") + "  " + clock(+frameTime));
viewer.querySelector("button").onclick = () => viewer.close();
viewer.onclose = () => {
  const image = viewer.querySelector("img");
  if (image.dataset.full) URL.revokeObjectURL(image.dataset.full);
  delete image.dataset.full;
  image.removeAttribute("src");
};

async function original(name) {
  const image = viewer.querySelector("img");
  const thumb = images.get(name);
  if (!thumb) return;
  view(thumb, date(name));
  try {
    const res = await request("history/" + encodeURIComponent(name));
    if (!res.ok) return;
    const blob = await res.blob();
    if (viewer.open && image.src === thumb) image.src = image.dataset.full = URL.createObjectURL(blob);
  } catch {
    if (viewer.open) toast(t("无法连接远程面板"));
  }
}

function renderLogs() {
  const warning = $("filter").getAttribute("aria-pressed") === "true";
  const logs = current.logs.filter(([,level]) => !warning || level !== "INFO").reverse();
  const key = JSON.stringify(logs);
  if (logKey === key) return;
  logKey = key;
  $("noLogs").hidden = logs.length > 0;
  $("lines").replaceChildren(...logs.map(([stamp, level, message]) => {
    const row = document.createElement("li");
    row.className = level;
    for (const [tag, text] of [["time",clock(stamp)], ["b",level], ["p",message]]) {
      const node = document.createElement(tag);
      node.textContent = text;
      row.append(node);
    }
    return row;
  }));
}
$("filter").onclick = () => {
  $("filter").setAttribute("aria-pressed", $("filter").getAttribute("aria-pressed") !== "true");
  renderLogs();
};

function loadHistory(s) {
  const key = [s.alert, ...s.history].join("|");
  if (historyKey === key) return;
  historyKey = key;
  $("latest").hidden = true;
  $("latest").querySelector("img").removeAttribute("src");
  for (const [name, url] of images) {
    if (!s.history.includes(name)) {
      URL.revokeObjectURL(url);
      images.delete(name);
    }
  }
  $("count").textContent = s.history.length + " / 12";
  $("empty").hidden = s.history.length > 0;
  $("history").replaceChildren(...s.history.map(name => {
    const card = document.createElement("button"), img = new Image(), label = document.createElement("span");
    label.textContent = date(name);
    card.append(img, label);
    card.onclick = () => original(name);
    const show = url => {
      img.src = url;
      if (name === s.alert) {
        $("latest").hidden = false;
        $("latest").querySelector("img").src = url;
        $("latest").onclick = card.onclick;
      }
    };
    if (images.has(name)) show(images.get(name));
    else request("thumb/" + encodeURIComponent(name)).then(async res => {
      if (!res.ok) throw new Error();
      const blob = await res.blob();
      if (!card.isConnected) return;
      const url = URL.createObjectURL(blob);
      images.set(name, url);
      show(url);
    }).catch(() => { if (card.isConnected) historyKey = null; });
    return card;
  }));
}

async function preview(s, id) {
  const res = await request("frame", null, {"X-Frame-Time": frameTime});
  if (id !== generation) return;
  if (res.status === 204) return clearFrame();
  if (res.status !== 304) {
    if (!res.ok) throw new Error();
    const blob = await res.blob();
    if (id !== generation) return;
    clearFrame();
    frameTime = res.headers.get("X-Frame-Time");
    $("frame").src = URL.createObjectURL(blob);
    $("frame").hidden = $("stamp").hidden = $("enlarge").disabled = false;
    $("noFrame").hidden = true;
  }
  const stale = s.now - +frameTime > 5000 || s.state !== "running";
  $("stamp").classList.toggle("stale", stale);
  $("stamp").textContent = t(stale ? "最近画面" : "取帧") + "  " + clock(+frameTime);
}

function controls() {
  const disabled = busy || !online;
  $("toggle").disabled = $("caught").disabled = $("false_alarm").disabled = disabled;
  $("connection").classList.toggle("offline", !online);
  $("connection").textContent = t(online ? "已连接" : "连接中断");
}

function render(s) {
  $("entry").hidden = true;
  $("panel").hidden = false;
  $("clock").textContent = clock(s.now);
  $("state").className = "dot " + s.state;
  $("state").textContent = t(states[s.state]);
  $("device").textContent = t(phases[s.phase] || devices[s.device]);
  $("task").textContent = s.member || s.route ? s.task : "";
  $("name").textContent = s.member || s.route || s.task || t("当前没有运行中的任务");
  $("cycle").textContent = s.cycle ? t("队列轮次") + " " + s.cycle : "";
  $("section").textContent = s.section;
  $("point").textContent = s.point ? t("路线进度") + " " + s.point : "";
  $("review").hidden = s.state !== "review";
  const paused = s.state === "paused";
  $("toggle").hidden = !paused && s.state !== "running";
  $("toggle").classList.toggle("primary", paused);
  $("toggle").querySelector("use").setAttribute("href", paused ? "#resume" : "#pause");
  $("toggle").querySelector("span").textContent = t(paused ? "继续任务" : "暂停任务");
  $("toggle").onclick = () => act(paused ? "resume" : "pause", s.revision);
  if (pending && pending.revision !== s.revision) confirmBox.close("cancel");
  renderLogs();
  loadHistory(s);
  controls();
}

async function refresh() {
  clearTimeout(timer);
  if (!token) return;
  const id = ++generation;
  try {
    const res = await request("status");
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (id !== generation) return;
    current = data;
    online = true;
    render(current);
    await preview(current, id);
  } catch {
    if (id !== generation) return;
    online = false;
    clearFrame();
    controls();
    if (!current) $("error").textContent = t("无法连接远程面板");
  } finally {
    if (token && id === generation) timer = setTimeout(refresh, document.hidden ? 10000 : 2000);
  }
}

async function act(action, revision) {
  if (busy || !online || !token) return;
  busy = true;
  controls();
  try {
    const res = await request("action", {action, revision});
    if (res.status === 409) toast(t("任务状态已变化，请重新确认。"));
    else if (!res.ok && token) toast(t("操作未确认，请检查任务状态。"));
  } catch {
    toast(t("操作未确认，请检查任务状态。"));
  } finally {
    busy = false;
    refresh();
  }
}

for (const action of ["false_alarm", "caught"]) {
  $(action).onclick = () => {
    pending = {action, revision:current.revision};
    $("reason").textContent = t("请先在游戏中处理。确认后重新执行当前路线。");
    confirmBox.querySelector(".primary").textContent = $(action).textContent;
    confirmBox.returnValue = "cancel";
    confirmBox.showModal();
  };
}
confirmBox.onclose = () => {
  if (confirmBox.returnValue === "ok" && pending) act(pending.action, pending.revision);
  pending = null;
};
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

fetch("/labels").then(r => r.json()).then(labels => {
  Object.assign(words, labels);
  for (const el of document.querySelectorAll("[data-t]")) el.textContent = t(el.textContent);
  for (const el of document.querySelectorAll("[data-label]")) el.setAttribute("aria-label", t(el.dataset.label));
  document.title = "ok-ap · " + t("远程面板");
}).catch(() => {}).finally(refresh);
