// 見守りの画面：/ws/watch の snapshot を描き、ボタンで /api/watch/* を呼ぶ。
"use strict";

const STATE_TEXT = {
  off: "止まっている",
  waiting: "待っている",
  scanning: "見回し中",
  confirming: "確かめ待ち",
  alerted: "転倒を検知",
};
// motion_status：追尾のページと分け合う Go2 の空き具合（voice_ltl/follow.py の WatchMotion.status）
const MOTION_TEXT = {
  idle: "空いている", done: "空いている", error: "空いている", stopped: "空いている",
  busy: "追尾・動作中",
};

const $ = (id) => document.getElementById(id);
let snap = null;
let notice = "";            // ボタンが断られた理由（次のボタンまで出す）

function clock(at) {
  return new Date(at * 1000).toLocaleTimeString("ja-JP");
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

async function refusal(path, body) {
  try {
    const res = await fetch(path, {
      method: "POST",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (res.ok) return "";
    try {
      return (await res.json()).detail || `うまくいきませんでした（${res.status}）`;
    } catch (e) {   // JSON でない
      return `うまくいきませんでした（${res.status}）`;
    }
  } catch (e) {
    return "サーバーにつながりません";
  }
}

async function post(path, body) {
  notice = await refusal(path, body);
  render();
}

function shotCard(shot) {
  const card = el("figure", "shot");
  if (shot.fallen_likelihood !== null && shot.fallen_likelihood >= 0.4) card.dataset.tone = "fall";
  const img = el("img");
  img.alt = `写真 ${shot.label}`;
  img.src = `/api/watch/shot/${shot.id}`;
  const value = el("span", "likelihood");
  const text = el("div");
  if (shot.error) {
    text.className = "err";
    text.textContent = shot.error;
  } else {
    value.textContent = shot.person_visible ? `見込み ${shot.fallen_likelihood.toFixed(2)}` : "人なし";
    text.textContent = shot.description;
  }
  const head = el("div", "head");
  head.append(el("span", "", `${shot.label}　${clock(shot.at)}`), value);
  const cap = el("figcaption", "cap");
  cap.append(head, text);
  card.append(img, cap);
  return card;
}

function alertItem(alert) {
  const item = el("li", "alert");
  const img = el("img");
  img.alt = "連絡に使った写真";
  img.src = `/api/watch/shot/${alert.shot_id}`;
  const body = el("div");
  body.append(
    el("div", "mock", `${clock(alert.at)}　ここで家族にメールを送ります（モック）`),
    el("div", "", `${alert.description}（見込み ${alert.likelihood.toFixed(2)}）`),
  );
  item.append(img, body);
  return item;
}

// 写真の行は id ごとに中身が変わらない。新しい id の要素だけ作り、画像を取り直さない
function syncList(list, rows, keyOf, make) {
  const keys = rows.map(keyOf).join(",");
  if (list.dataset.keys === keys) return;
  const old = list.made || new Map();
  list.made = new Map(rows.map((row) => [keyOf(row), old.get(keyOf(row)) || make(row)]));
  list.replaceChildren(...list.made.values());
  list.dataset.keys = keys;
}

function render() {
  if (!snap) return;
  $("state").textContent = STATE_TEXT[snap.state] || snap.state;
  $("next").textContent = snap.next_scan_in === null ? "" : `次の見回しまで ${Math.ceil(snap.next_scan_in)} 秒`;
  $("message").textContent = notice || snap.message || "";
  $("message").dataset.tone = notice ? "error" : "";
  const on = snap.state !== "off";
  $("toggle").textContent = on ? "見守りを止める" : "見守りを始める";
  $("toggle").className = on ? "danger" : "primary";
  $("now").disabled = snap.state !== "waiting";
  $("ack").hidden = snap.state !== "alerted";
  $("vision").textContent = snap.vision;
  $("motion").textContent = MOTION_TEXT[snap.motion_status] || snap.motion_status;

  syncList($("shots"), snap.shots, (s) => s.id, shotCard);
  $("shots-empty").hidden = snap.shots.length > 0;
  syncList($("alerts"), snap.alerts.slice().reverse(), (a) => a.shot_id, alertItem);
  $("alerts-empty").hidden = snap.alerts.length > 0;

  $("sim-camera").hidden = !snap.camera;
  if (snap.camera) {
    const select = $("camera");
    const names = snap.camera.names.join(",");
    if (select.dataset.names !== names) {
      select.replaceChildren(...snap.camera.names.map((n) => new Option(n, n)));
      select.dataset.names = names;
    }
    if (document.activeElement !== select) select.value = snap.camera.current;
  }
}

function setLink(ok) {
  $("link").dataset.tone = ok ? "ok" : "off";
  $("link-text").textContent = ok ? "つながっています" : "つないでいます…";
}

function connect() {
  const ws = new WebSocket(`ws://${location.host}/ws/watch`);
  ws.onopen = () => setLink(true);
  ws.onmessage = (ev) => { snap = JSON.parse(ev.data); render(); };
  ws.onclose = () => { setLink(false); setTimeout(connect, 1000); };
}

$("toggle").addEventListener("click", () => post(snap && snap.state !== "off" ? "/api/watch/stop" : "/api/watch/start"));
$("now").addEventListener("click", () => post("/api/watch/now"));
$("ack").addEventListener("click", () => post("/api/watch/ack"));
$("camera").addEventListener("change", (ev) => post("/api/watch/camera", { name: ev.target.value }));
connect();
