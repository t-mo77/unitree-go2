// 見守りの画面（家族向け）＝追尾の見た目：/ws/watch の snapshot（follow に追尾と倒れの確かめの様子）・
// /api/watch/history の記録・/api/watch/live の映像（追尾のカメラ）を描く。見守りは追尾が始まると自動で動くので、
// 始める・止めるボタンは無い（押すのは知らせの「様子を確認しました」だけ）。文の組み立ては watch_view.js（window.WatchView）。
"use strict";

const V = window.WatchView;
const $ = (id) => document.getElementById(id);
// いまの様子：追尾のページ（follow.js の startCamera）と同じく、カメラのいちばん新しいコマを 0.2 秒ごとに引いて
// 差し替える（実機の Go2 も 0.2 秒ごとに 1 コマを返す：voice_ltl/camera.py の VideoHubCamera）
const LIVE_PERIOD_MS = 200;
const LIVE_STALE_S = 15;       // これより古い写真は「止まっています」と出す

// 開発用の表示：倒れの確かめの状態（voice_ltl/follow_fall.py）
const FALL_TEXT = {
  off: "追尾していない", watching: "見守り中", capture: "撮って確かめ中", asking: "声をかけて返事待ち",
  confirming: "撮り直して確かめ中", alerted: "知らせた",
};

function followDevText(follow) {
  if (!follow) return "—";
  const parts = [follow.following ? (follow.walking ? "歩いている" : follow.waiting ? "止まって向き合っている" : "止まっている")
    : "していない"];
  if (follow.fall) parts.push(follow.fall.refused ? "確かめは使えない" : `確かめ：${FALL_TEXT[follow.fall.state] || follow.fall.state}`);
  else parts.push("確かめは切ってある");
  return parts.join("・");
}

// 追尾のページの上に重ねて開いたとき（follow.js の openWatch）。「Go2 の操作画面」へ移ると追尾のページを離れ、
// 追尾が止まってしまうので、代わりに「追尾に戻る」で重ねた画面を閉じてもらう（postMessage）
const EMBEDDED = window.parent !== window && new URLSearchParams(location.search).has("embed");
let sentTitle = "";

let snap = null;
let events = [];            // 記録（古い順）
let historyRev = -1;
let historyLoading = false;
let notice = "";            // ボタン・絵の切り替えが断られた理由（下に重ねて、しばらく出す）
let noticeTimer = null;
const NOTICE_MS = 8000;
const thumbs = new Map();   // 写真の id → <a><img></a>（描き直しても取り直さない）

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function setHTML(el, html) {
  if (el.dataset.html !== html) {
    el.innerHTML = html;
    el.dataset.html = html;
  }
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

// ---------------- ボタン ----------------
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
    return "見守りの PC につながりません。少し待ってから、もう一度押してください。";
  }
}

async function post(path, body) {
  notice = await refusal(path, body);
  clearTimeout(noticeTimer);
  if (notice) noticeTimer = setTimeout(() => { notice = ""; render(); }, NOTICE_MS);
  render();
}

// ---------------- 記録 ----------------
function thumb(shot, alt) {
  let a = thumbs.get(shot.id);
  if (!a) {
    a = el("a", "thumb");
    a.href = `/api/watch/shot/${shot.id}`;
    a.target = "_blank";
    a.rel = "noopener";
    const img = el("img");
    img.alt = alt;
    img.loading = "lazy";
    img.src = a.href;
    img.addEventListener("error", () => { a.hidden = true; });   // 古くて消えた写真
    a.append(img);
    thumbs.set(shot.id, a);
  }
  return a;
}

function eventItem(item) {
  const li = el("li", "event");
  let time;
  let view;
  if (item.kind === "clear-run") {
    view = { tone: "ok", icon: V.eventView({ kind: "clear" }).icon, text: V.runText(item), detail: "", shots: [] };
    time = item.at;
  } else {
    view = V.eventView(item.event);
    time = item.event.at;
    if (!item.photos) view.shots = [];
  }
  li.dataset.tone = view.tone;
  const icon = el("span", "event-icon");
  icon.innerHTML = view.icon;
  const body = el("div", "event-body");
  body.append(el("span", "event-text", view.text));
  if (view.detail) body.append(el("span", "event-detail", view.detail));
  if (view.shots.length) {
    const row = el("div", "thumbs");
    row.dataset.count = String(view.shots.length);
    row.append(...view.shots.map((s) => thumb(s, `${V.hm(s.at)} の写真（${s.label}）`)));
    body.append(row);
  }
  li.append(el("span", "event-time time", V.hm(time)), icon, body);
  return li;
}

function renderHistory() {
  const now = Date.now() / 1000;
  const days = V.groupHistory(events, now);
  const box = $("log-days");
  const today = V.dayLabel(now, now);
  const open = new Set([...box.querySelectorAll("details.day[open]")].map((d) => d.dataset.key));
  const nodes = days.map((day, i) => {
    const list = el("ol", "events");
    list.append(...day.items.map(eventItem));
    if (i === 0 && day.label === today) {
      const sec = el("section", "day");
      sec.append(el("h3", "day-title", day.label), list);
      return sec;
    }
    const det = el("details", "day");
    det.dataset.key = day.key;
    det.open = open.has(day.key);
    const sum = el("summary");
    sum.append(el("span", "day-title", day.label), document.createTextNode(`　${V.daySummary(day)}`));
    det.append(sum, list);
    return det;
  });
  box.replaceChildren(...nodes);
  $("log-empty").hidden = events.length > 0;
  // 消えた写真の要素は捨てる
  const shown = new Set(events.flatMap((e) => (e.shots || []).map((s) => s.id)));
  for (const id of thumbs.keys()) if (!shown.has(id)) thumbs.delete(id);
}

// snapshot の history_rev が変わったら引く。失敗したら、次の snapshot（0.5 秒後）でまた引く
async function loadHistory() {
  if (historyLoading) return;
  historyLoading = true;
  try {
    const res = await fetch("/api/watch/history", { cache: "no-store" });
    if (res.ok) {
      const body = await res.json();
      events = body.events;
      historyRev = body.rev;
      renderHistory();
      render();
    }
  } catch (e) {
    // つながらなければ、次の snapshot でまた引く
  } finally {
    historyLoading = false;
  }
}

// ---------------- いまの様子（カメラ） ----------------
let liveURL = null;

function showLive(at, age) {
  $("live-img").hidden = false;
  $("live-empty").hidden = true;
  $("live-chip").dataset.on = "true";
  const stamp = $("live-time");
  stamp.hidden = false;
  const stale = age > LIVE_STALE_S;
  stamp.dataset.stale = String(stale);
  setText(stamp, stale ? `${V.hms(at)}（映像が止まっています）` : V.hms(at));
}

function showNoLive(text) {
  $("live-img").hidden = true;
  $("live-time").hidden = true;
  $("live-chip").dataset.on = "false";
  $("live-empty").hidden = false;
  setText($("live-empty-text"), text);
}

async function pollLive() {
  if (!document.hidden) {
    try {
      const res = await fetch("/api/watch/live", { cache: "no-store", signal: AbortSignal.timeout(2000) });
      if (res.status === 200) {
        const age = parseFloat(res.headers.get("X-Frame-Age") || "0") || 0;
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const img = $("live-img");
        const old = liveURL;
        img.onload = () => { if (old) URL.revokeObjectURL(old); };
        img.src = url;
        liveURL = url;
        showLive(Date.now() / 1000 - age, age);
      } else {
        showNoLive("カメラの映像が届いていません。Go2 のカメラがつながるのを待っています。");
      }
    } catch (e) {
      showNoLive("見守りの PC につながりません。");
    }
  }
  setTimeout(pollLive, LIVE_PERIOD_MS);
}

// ---------------- 描く ----------------
function render() {
  const hero = V.heroView(snap, events);
  const alerted = !!snap && snap.state === "alerted";
  document.title = alerted ? "【お知らせ】倒れている可能性があります — 見守り" : "見守り — いまの様子";
  if (EMBEDDED && sentTitle !== document.title) {
    sentTitle = document.title;
    window.parent.postMessage({ type: "watch:title", title: document.title }, location.origin);
  }

  // 上の大きな文（知らせのときは赤い枠に替える）
  $("app").dataset.alerted = String(alerted);
  $("alarm").hidden = !alerted;
  $("status").hidden = alerted;
  if (alerted) {
    const a = V.alarmView(snap, events);
    setText($("alarm-text"), a.text);
    setText($("alarm-caption"), a.caption);
    const src = a.shotId !== null ? `/api/watch/shot/${a.shotId}` : "";
    const img = $("alarm-img");
    if (img.dataset.src !== src) {
      img.dataset.src = src;
      img.hidden = !src;
      if (src) {
        img.src = src;
        $("alarm-link").href = src;
      }
    }
    $("alarm-fail").hidden = !a.failed;
    setText($("alarm-fail"), a.failed);
  } else {
    $("status").dataset.tone = hero.tone;
    setHTML($("status-icon"), hero.icon);
    setText($("status-title"), hero.title);
    setText($("status-sub"), hero.sub);
    $("status-detail").hidden = !hero.detail;
    setText($("status-detail"), hero.detail);
  }
  $("live").dataset.tone = hero.live;

  $("notice").hidden = !notice;
  setText($("notice"), notice);

  // 開発用
  if (snap) {
    setText($("vision"), snap.vision);
    setText($("follow-dev"), followDevText(snap.follow));
    const fall = snap.follow && snap.follow.fall;
    if (fall) {
      setText($("about-settle"), String(Math.round(fall.settle_s)));
      setText($("about-recheck"), String(Math.round(fall.recheck_s)));
    }
    setText($("dev-message"), snap.message ? `いまの知らせ：${snap.message}` : "");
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
}

function setLink(ok) {
  $("link").dataset.ok = String(ok);
  setText($("link-text"), ok ? "つながっています" : "つないでいます…");
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${scheme}://${location.host}/ws/watch`);
  ws.onopen = () => setLink(true);
  ws.onmessage = (ev) => {
    snap = JSON.parse(ev.data);
    if (snap.history_rev !== historyRev) loadHistory();
    render();
  };
  ws.onclose = () => { setLink(false); setTimeout(connect, 1000); };
}

// 時刻の「きょう」「きのう」は日付が変わったら付け直す
setInterval(() => { if (events.length) renderHistory(); }, 60 * 1000);

$("logo").innerHTML = V.ICONS.logo;
$("alarm-icon").innerHTML = V.ICONS.fallen;
$("live-empty-icon").innerHTML = V.ICONS.noCamera;
$("about-icon").innerHTML = V.ICONS.info;
$("about-open").addEventListener("click", () => $("about").showModal());

function backToFollow(event) {
  event.preventDefault();
  if ($("about").open) $("about").close();
  window.parent.postMessage({ type: "watch:close" }, location.origin);
}

if (EMBEDDED) {
  document.documentElement.dataset.embed = "true";
  const op = $("op-link");
  op.classList.add("about-btn");
  op.innerHTML = `${V.ICONS.back}<span>追尾に戻る</span>`;
  $("about-follow").textContent = "追尾の画面に戻る";
  for (const a of [op, $("about-follow")]) a.addEventListener("click", backToFollow);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("about").open) backToFollow(event);   // 説明の窓が開いていれば、その窓を閉じるだけ
  });
}
document.querySelectorAll(".dot-slot").forEach((slot) => { slot.innerHTML = V.ICONS.dot; });

$("ack").addEventListener("click", () => post("/api/watch/ack"));
$("camera").addEventListener("change", (ev) => post("/api/watch/camera", { name: ev.target.value }));
render();
connect();
pollLive();
