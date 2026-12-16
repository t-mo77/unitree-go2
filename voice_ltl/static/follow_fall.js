// 追従のページの「倒れの確かめ」の欄：/ws/fall を描き、この機器で声を再生し、
// 返事の文・確認した・偽のカメラの絵を送る。文はすべて textContent で入れる。
"use strict";
(() => {
  const STATE_TEXT = {
    off: "止まっています（追尾していません）",
    watching: "見ています（止まったら写真を撮ります）",
    capture: "写真を AI に聞いています",
    asking: "声をかけて、返事を聞いています",
    confirming: "返事が無いので、もう一度撮っています",
    alerted: "家族に連絡しました（モック）",
  };
  // 見守りにつないでいるとき（snapshot の alert_to が "watch"）は、連絡を /watch のお知らせにしている
  const TOLD_WATCH = "見守りの画面（/watch）に知らせました";
  const KIND_TEXT = { ok: "大丈夫", help: "助けが要る", unclear: "はっきりしない" };
  const STYLE = `
    .fpane-fall { background: var(--surface); overflow-y: auto; padding: 12px 14px; display: grid; gap: 10px; align-content: start; }
    .ffall-title { font-size: 14px; font-weight: 600; margin: 0; }
    .ffall-state { font-size: 15px; font-weight: 600; }
    .ffall-state[data-tone="ask"] { color: var(--warn); }
    .ffall-state[data-tone="alert"] { color: var(--stop-text); }
    .ffall-msg, .ffall-meta, .ffall-note { font-size: 13px; color: var(--text-2); margin: 0; }
    .ffall-meta, .ffall-note { color: var(--muted); }
    .ffall-shot { display: grid; grid-template-columns: 96px 1fr; gap: 10px; align-items: start; font-size: 13px; }
    .ffall-shot img { width: 96px; aspect-ratio: 4 / 3; object-fit: cover; border-radius: 6px; background: var(--surface-2); }
    .ffall-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; font-size: 13px; }
    .ffall-alert { border: 1px solid var(--stop-ring); background: var(--stop-soft); border-radius: 8px; padding: 8px; }
    .ffall-row { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
    .ffall-row input, .ffall-row select { font: inherit; padding: 4px 8px; border-radius: 8px; border: 1px solid var(--line-strong); min-width: 0; flex: 1 1 140px; }
    .ffall-row button { font: inherit; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--line-strong); background: var(--surface-2); cursor: pointer; }
  `;
  const $ = {};
  let spokenUpTo = null;     // 開いたときに残っていた古い声は読まない
  let lastInstance = null;   // 読み上げの番号を出しているサーバー（立ち上げ直すと変わる）
  let shownShot = null;
  let shownAlerts = "";
  let shownNames = "";
  const player = new Audio();
  let livePlayback = false;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  async function post(path, body) {
    try {
      const res = await fetch(path, {
        method: "POST",
        headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined,
      });
      let data = {};
      try { data = await res.json(); } catch (e) { /* 204 など本文なし */ }
      if (!res.ok) $.note.textContent = data.detail || `うまくいきませんでした（${res.status}）`;
      return data;
    } catch (e) {
      $.note.textContent = "サーバーにつながりません";
      return {};
    }
  }

  function build(card) {
    const style = el("style");
    style.textContent = STYLE;
    document.head.append(style);
    $.state = el("div", "ffall-state", "—");
    $.msg = el("p", "ffall-msg");
    $.meta = el("p", "ffall-meta");
    $.shot = el("div", "ffall-shot");
    $.heard = el("ul", "ffall-list");
    $.alerts = el("ul", "ffall-list");
    $.ack = el("button", "", "確認した");
    $.ack.type = "button";
    $.ack.hidden = true;
    $.ack.addEventListener("click", () => post("/api/fall/ack"));
    $.reply = el("input");
    $.reply.placeholder = "返事を文で入れる（試し用）";
    const send = el("button", "", "送る");
    send.type = "button";
    send.addEventListener("click", async () => {
      const text = $.reply.value.trim();
      if (!text) return;
      const r = await post("/api/fall/reply", { text });
      if (r.message) $.note.textContent = r.message;
      $.reply.value = "";
    });
    $.camera = el("select");
    $.camera.addEventListener("change", (ev) => post("/api/fall/camera", { name: ev.target.value }));
    $.cameraRow = el("div", "ffall-row");
    $.cameraRow.append(el("span", "", "偽のカメラの絵："), $.camera);
    $.cameraRow.hidden = true;
    $.note = el("p", "ffall-note", "返事は、右上のマイクがオンのときだけ聞き取ります。");
    const testSound = el("button", "", "この機器で声かけを試す");
    testSound.type = "button";
    testSound.addEventListener("click", () => playSound("are_you_ok"));
    $.soundNote = el("p", "ffall-note");
    $.soundNote.setAttribute("role", "status");
    const replyRow = el("div", "ffall-row");
    replyRow.append($.reply, send);
    const title = el("h2", "ffall-title", "倒れの確かめ");
    title.id = "fall-title";
    $.alertsTitle = el("div", "ffall-meta", "連絡（モック）");
    card.append(title, $.state, $.msg, $.meta, $.shot, $.heard, replyRow,
                $.alertsTitle, $.alerts, $.ack, $.cameraRow, $.note,
                testSound, $.soundNote);
  }

  async function playSound(name, live = false) {
    livePlayback = live;
    $.soundNote.textContent = "";
    player.src = `/api/fall/sound/${encodeURIComponent(name)}`;
    try {
      await player.play();
    } catch (error) {
      if (error.name === "AbortError") return;
      $.soundNote.textContent = error.name === "NotAllowedError"
        ? "音声を再生するには「この機器で声かけを試す」を押してください。"
        : "声かけの音声を再生できませんでした。";
    }
  }

  function speak(items, state) {
    if (state === "off") {            // 止めたら黙る（言いかけもやめる）
      if (livePlayback) {
        livePlayback = false;
        player.pause();
      }
      if (items.length) lastInstance = items[items.length - 1].instance;
      spokenUpTo = items.reduce((m, it) => Math.max(m, it.id), spokenUpTo || 0);
      return;
    }
    const instance = items.length ? items[items.length - 1].instance : lastInstance;
    if (spokenUpTo === null) {
      spokenUpTo = items.reduce((m, it) => Math.max(m, it.id), 0);
      lastInstance = instance;
      return;
    }
    if (instance && lastInstance && instance !== lastInstance) spokenUpTo = 0;   // サーバーの立ち上げ直し
    lastInstance = instance;
    for (const it of items) {
      if (it.id <= spokenUpTo) continue;
      spokenUpTo = it.id;
      playSound(it.name, true);
    }
  }

  function render(s) {
    const toWatch = s.alert_to === "watch";
    $.state.textContent = s.state === "alerted" && toWatch ? TOLD_WATCH : (STATE_TEXT[s.state] || s.state);
    $.alertsTitle.textContent = toWatch ? "連絡" : "連絡（モック）";
    $.state.dataset.tone = s.state === "alerted" ? "alert" : (s.state === "asking" ? "ask" : "");
    $.msg.textContent = s.message || "";
    const left = s.reply_left === null ? "" : `　返事を待つ残り ${Math.ceil(s.reply_left)} 秒`;
    $.meta.textContent = `AI：${s.vision}${left}`;
    if (s.shot && s.shot.id !== shownShot) {
      shownShot = s.shot.id;
      const img = el("img");
      img.alt = "最後に AI に聞いた写真";
      img.src = `/api/fall/shot/${s.shot.id}`;
      const text = s.shot.error
        ? s.shot.error
        : `見込み ${s.shot.fallen_likelihood.toFixed(2)}「${s.shot.description}」`;
      $.shot.replaceChildren(img, el("div", "", text));
    }
    $.heard.replaceChildren(...s.heard.map(
      (h) => el("li", "", `聞いた返事：「${h.text}」→ ${KIND_TEXT[h.kind] || h.kind}（${h.reason}）`)));
    const alertsKey = JSON.stringify([s.alerts, toWatch]);
    if (alertsKey !== shownAlerts) {
      shownAlerts = alertsKey;
      $.alerts.replaceChildren(...s.alerts.slice().reverse().map((a) => el("li", "ffall-alert",
        `${new Date(a.at * 1000).toLocaleTimeString("ja-JP")} ${toWatch ? "見守りの画面に知らせました" : "ここで家族に連絡（モック）"}：${a.description}（${a.reason}）`)));
    }
    $.ack.hidden = s.state !== "alerted";
    $.cameraRow.hidden = !s.camera;
    if (s.camera) {
      const names = s.camera.names.join(",");
      if (names !== shownNames) {
        shownNames = names;
        $.camera.replaceChildren(...s.camera.names.map((n) => new Option(n, n)));
      }
      if (document.activeElement !== $.camera) $.camera.value = s.camera.current;
    }
    speak(s.say || [], s.state);
  }

  function connect() {
    const ws = new WebSocket(`ws://${location.host}/ws/fall`);
    ws.onmessage = (ev) => render(JSON.parse(ev.data));
    ws.onclose = () => setTimeout(connect, 1000);
  }

  async function start() {
    let cfg = {};
    try { cfg = await (await fetch("/api/config")).json(); } catch (e) { return; }
    const card = document.getElementById("fall-card");
    if (!cfg.fall || !card) return;
    build(card);
    card.hidden = false;
    connect();
  }

  start();
})();
