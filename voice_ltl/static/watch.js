// 見守りの画面：/ws/watch の snapshot を描き、ボタンで /api/watch/* を呼ぶ。
"use strict";

const STATE_TEXT = {
  off: "止まっている",
  waiting: "待っている",
  scanning: "見回し中",
  confirming: "確かめ待ち",
  alerted: "知らせた",
};
const SESSION_TEXT = {
  idle: "空いている", done: "空いている", error: "空いている",
  thinking: "考え中", executing: "動作中", waiting: "待機中", transcribing: "書き起こし中",
};

const $ = (id) => document.getElementById(id);
let snap = null;
let notice = "";            // ボタンが断られたときの文（次の snapshot まで出す）

function clock(at) {
  return new Date(at * 1000).toLocaleTimeString("ja-JP");
}

async function post(path, body) {
  try {
    const res = await fetch(path, {
      method: "POST",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      let detail = `うまくいきませんでした（${res.status}）`;
      try { detail = (await res.json()).detail || detail; } catch (e) { /* 文字でない */ }
      notice = detail;
      render();
    } else {
      notice = "";
    }
  } catch (e) {
    notice = "サーバーにつながりません";
    render();
  }
}

function shotCard(shot) {
  const el = document.createElement("figure");
  el.className = "shot";
  const fall = shot.fallen_likelihood !== null && shot.fallen_likelihood >= 0.4;
  if (fall) el.dataset.tone = "fall";
  const img = document.createElement("img");
  img.alt = `写真 ${shot.label}`;
  img.src = `/api/watch/shot/${shot.id}`;
  const cap = document.createElement("figcaption");
  cap.className = "cap";
  const head = document.createElement("div");
  head.className = "head";
  const label = document.createElement("span");
  label.textContent = `${shot.label}　${clock(shot.at)}`;
  const value = document.createElement("span");
  value.className = "likelihood";
  head.append(label, value);
  const text = document.createElement("div");
  if (shot.error) {
    text.className = "err";
    text.textContent = shot.error;
  } else {
    value.textContent = shot.person_visible ? `見込み ${shot.fallen_likelihood.toFixed(2)}` : "人なし";
    text.textContent = shot.description;
  }
  cap.append(head, text);
  el.append(img, cap);
  return el;
}

function alertItem(a) {
  const li = document.createElement("li");
  li.className = "alert";
  const img = document.createElement("img");
  img.alt = "連絡に使った写真";
  img.src = `/api/watch/shot/${a.shot_id}`;
  const body = document.createElement("div");
  const mock = document.createElement("div");
  mock.className = "mock";
  mock.textContent = `${clock(a.at)}【ここで送信処理】家族へ連絡`;
  const desc = document.createElement("div");
  desc.textContent = `${a.description}（見込み ${a.likelihood.toFixed(2)}）`;
  body.append(mock, desc);
  li.append(img, body);
  return li;
}

let shownShots = "";
let shownAlerts = "";
let shownCameras = "";

function render() {
  if (!snap) return;
  $("state").textContent = STATE_TEXT[snap.state] || snap.state;
  $("next").textContent = snap.next_scan_in === null ? "" : `次の見回しまで ${Math.ceil(snap.next_scan_in)} 秒`;
  const message = notice || snap.message || "";
  $("message").textContent = message;
  $("message").dataset.tone = notice ? "error" : "";
  const on = snap.state !== "off";
  $("toggle").textContent = on ? "見守りを止める" : "見守りを始める";
  $("toggle").className = on ? "danger" : "primary";
  $("now").disabled = snap.state !== "waiting";
  $("ack").hidden = snap.state !== "alerted";
  $("vision").textContent = snap.vision;
  $("session").textContent = SESSION_TEXT[snap.session_status] || snap.session_status;

  // 写真と連絡は、変わったときだけ作り直す（画像を取り直さないように）
  const shotsKey = JSON.stringify(snap.shots);
  if (shotsKey !== shownShots) {
    shownShots = shotsKey;
    $("shots").replaceChildren(...snap.shots.map(shotCard));
    $("shots-empty").hidden = snap.shots.length > 0;
  }
  const alertsKey = JSON.stringify(snap.alerts);
  if (alertsKey !== shownAlerts) {
    shownAlerts = alertsKey;
    $("alerts").replaceChildren(...snap.alerts.slice().reverse().map(alertItem));
    $("alerts-empty").hidden = snap.alerts.length > 0;
  }
  $("sim-camera").hidden = !snap.camera;
  if (snap.camera) {
    const key = JSON.stringify(snap.camera.names);
    if (key !== shownCameras) {
      shownCameras = key;
      $("camera").replaceChildren(...snap.camera.names.map((n) => new Option(n, n)));
    }
    if (document.activeElement !== $("camera")) $("camera").value = snap.camera.current;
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
