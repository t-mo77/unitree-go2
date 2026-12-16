/* 見守りの画面の、DOM を使わない部分。ビルドなしの素の JS。
   ブラウザでは window.WatchView（watch.js より先に読む）、node（tests/js）では module.exports。

   - heroView：いまの状態（snapshot と記録）から、画面の上の大きな文と色。
   - eventView：記録の出来事 1 つを、家族向けの文とアイコンにする。
   - groupHistory：記録を日ごとに分け、新しい順に並べる。続いた「変わりなし」はまとめる。
   - ICONS：アイコン（SVG の文字列。どれも自前で描いたもの）。 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WatchView = api;
}(typeof self !== "undefined" ? self : globalThis, function () {
  "use strict";

  // サーバー（voice_ltl/watch.py）の文。中身で言い方を変えるものだけ
  const MSG_MOVED_RESCAN = "確かめる前に Go2 が動いたので、見回しからやり直します";
  const NOTIFY_FAILED = "家族への連絡に失敗しました";

  const COLORS = {
    ok: ["#2B6B57", "#DDEDE5"],
    check: ["#8A5A06", "#F7EBD3"],
    alert: ["#B42318", "#F9E2DE"],
    neutral: ["#4F5C57", "#E6ECE9"],
  };

  // 24×24 の丸の中に、線で描いた印。tone で色を変える
  function badge(tone, inner, label) {
    const [stroke, fill] = COLORS[tone] || COLORS.neutral;
    const role = label ? `role="img" aria-label="${label}"` : 'aria-hidden="true"';
    return `<svg viewBox="0 0 24 24" fill="none" stroke="${stroke}" stroke-width="1.8" stroke-linecap="round" `
      + `stroke-linejoin="round" ${role}><circle cx="12" cy="12" r="9.2" fill="${fill}"/>`
      + inner.replace(/currentFill/g, stroke) + "</svg>";
  }

  const MARKS = {
    check: '<path d="M8 12.4l2.7 2.7L16.2 9.6"/>',
    look: '<circle cx="11" cy="11" r="3.6"/><path d="M13.7 13.7l3 3"/>',
    alert: '<path d="M12 7.5v5.2"/><circle cx="12" cy="16" r="0.5" fill="currentFill"/>',
    start: '<path d="M10.2 8.6v6.8l5.4-3.4z" fill="currentFill" stroke="none"/>',
    stop: '<rect x="8.6" y="8.6" width="6.8" height="6.8" rx="1.2"/>',
    pause: '<path d="M10 8.8v6.4M14 8.8v6.4"/>',
    turn: '<path d="M16.6 12a4.6 4.6 0 1 1-1.4-3.3"/><path d="M16.7 7.4v2.5h-2.5"/>',
    seen: '<path d="M6.8 12s1.9-3.4 5.2-3.4 5.2 3.4 5.2 3.4-1.9 3.4-5.2 3.4S6.8 12 6.8 12z"/><circle cx="12" cy="12" r="1.3"/>',
  };

  function icon(tone, mark, label) {
    return badge(tone, MARKS[mark], label);
  }

  const ICONS = {
    logo: '<svg width="36" height="36" viewBox="0 0 32 32" aria-hidden="true"><rect x="3" y="3" width="26" height="26" rx="8" fill="#1F2B3A"/>'
      + '<path d="M16 8.5v15M8.5 16h15" stroke="#EEF2EF" stroke-width="2.2" stroke-linecap="round"/>'
      + '<circle cx="22.5" cy="9.5" r="2.6" fill="#8FD1B6"/></svg>',
    info: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" '
      + 'aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.6" r="0.6" fill="currentColor"/></svg>',
    dot: '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><circle class="dot" cx="5" cy="5" r="5"/></svg>',
    rotate: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
      + 'stroke-linejoin="round" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.4-5.7"/><path d="M20.2 4.2v4.3h-4.3"/></svg>',
    play: '<svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/></svg>',
    stop: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" '
      + 'aria-hidden="true"><rect x="6.5" y="6.5" width="11" height="11" rx="2"/></svg>',
    fallen: '<svg width="56" height="56" viewBox="0 0 48 48" fill="none" stroke="#FFFFFF" stroke-width="2.6" stroke-linecap="round" '
      + 'stroke-linejoin="round" role="img" aria-label="人が倒れている"><circle cx="24" cy="24" r="22" fill="rgba(255,255,255,0.14)" stroke="none"/>'
      + '<circle cx="13" cy="26" r="3.6"/><path d="M17.5 27.5h13l5 -3"/><path d="M21 27.5l3 -5 5 1"/><path d="M30.5 27.5l5 2.5"/>'
      + '<path d="M9 34h30"/></svg>',
    noCamera: '<svg width="44" height="44" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
      + 'stroke-linejoin="round" aria-hidden="true"><rect x="7" y="14" width="26" height="20" rx="4"/><path d="M33 21l8-5v16l-8-5"/>'
      + '<path d="M8 8l32 32"/></svg>',
    status: {
      ok: icon("ok", "check", "変わりなし"),
      scan: icon("ok", "turn", "見回し中"),
      check: icon("check", "look", "確かめ待ち"),
      issue: icon("neutral", "alert", "見回せなかった"),
      paused: icon("neutral", "pause", "見回しを中断"),
      off: icon("neutral", "pause", "止まっている"),
      seen: icon("ok", "seen", "確認ずみ"),
    },
  };

  const WEEK = ["日", "月", "火", "水", "木", "金", "土"];
  const pad = (n) => String(n).padStart(2, "0");

  function hm(at) {
    const d = new Date(at * 1000);
    return `${d.getHours()}:${pad(d.getMinutes())}`;
  }

  function hms(at) {
    const d = new Date(at * 1000);
    return `${d.getHours()}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function dayKey(at) {
    const d = new Date(at * 1000);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function dayLabel(at, now) {
    const d = new Date(at * 1000);
    const date = `${d.getMonth() + 1}月${d.getDate()}日（${WEEK[d.getDay()]}）`;
    if (dayKey(at) === dayKey(now)) return `きょう　${date}`;
    if (dayKey(at) === dayKey(now - 86400)) return `きのう　${date}`;
    return date;
  }

  function nextText(seconds) {
    if (seconds === null || seconds === undefined) return "";
    if (seconds < 15) return "まもなく見回します。";
    if (seconds < 60) return "次の見回しは 1 分以内です。";
    return `次の見回しは ${Math.round(seconds / 60)} 分ほどあとです。`;
  }

  function opinion(ev) {
    const shot = ev.shots && ev.shots[0];
    return shot && shot.description ? `AI の見立て：${shot.description}` : "";
  }

  // 記録の出来事 1 つ → {tone, icon, text, detail, shots}
  function eventView(ev) {
    switch (ev.kind) {
      case "start":
        return { tone: "neutral", icon: icon("neutral", "start", "開始"), text: "見守りを始めました。", detail: "", shots: [] };
      case "stop":
        return { tone: "neutral", icon: icon("neutral", "stop", "停止"), text: "見守りを止めました。", detail: "", shots: [] };
      case "clear":
        return { tone: "ok", icon: icon("ok", "check", "変わりなし"), text: "見回しました。変わった様子はありません。",
                 detail: "", shots: ev.shots || [] };
      case "suspect":
        return { tone: "check", icon: icon("check", "look", "確かめ待ち"),
                 text: "倒れているかもしれない写真がありました。少しあとで、もう一度確かめます。",
                 detail: opinion(ev), shots: (ev.shots || []).slice(0, 1) };
      case "not_fallen":
        return { tone: "ok", icon: icon("ok", "check", "確かめて問題なし"), text: "もう一度確かめました。倒れてはいませんでした。",
                 detail: opinion(ev), shots: (ev.shots || []).slice(0, 1) };
      case "alert": {
        const failed = (ev.message || "").startsWith(NOTIFY_FAILED);
        const what = ev.source === "follow" ? "歩いている途中で倒れたのを確かめ" : "倒れているのを確かめ";
        return { tone: "alert", icon: icon("alert", "alert", "お知らせ"),
                 text: failed ? `${what}ましたが、ご家族への連絡に失敗しました。`
                   : `${what}、ご家族に知らせました（試作）。`,
                 detail: opinion(ev), shots: (ev.shots || []).slice(0, 1) };
      }
      case "ack":
        return { tone: "neutral", icon: icon("ok", "seen", "確認ずみ"), text: "お知らせを見て、様子を確認しました。", detail: "", shots: [] };
      case "interrupted":
        return { tone: "neutral", icon: icon("neutral", "pause", "中断"),
                 text: ev.message === MSG_MOVED_RESCAN ? "確かめる前に Go2 が動いたので、見回しからやり直しました。"
                   : "Go2 がほかの操作をしていたので、見回しを途中でやめました。",
                 detail: "", shots: [] };
      case "error":
        return { tone: "neutral", icon: icon("neutral", "alert", "見回せなかった"), text: "見回せませんでした。",
                 detail: ev.message || "", shots: [] };
      default:
        return { tone: "neutral", icon: icon("neutral", "pause", ""), text: ev.message || ev.kind, detail: "", shots: [] };
    }
  }

  function summaryItem(run) {
    // run は新しい順。左の時刻はまとめの始め（いちばん古い）、文の時刻は終わり
    const oldest = run[run.length - 1];
    return { kind: "clear-run", at: oldest.at, until: run[0].at, count: run.length, id: `run-${oldest.id}` };
  }

  // 記録（古い順）→ 日ごとの組 [{key, label, items, rounds, alerts}]（新しい日から）。
  // items は新しい順。続いた clear は 1 つにまとめる。いちばん新しい見回しだけは、写真つきで残す。
  function groupHistory(events, now) {
    const days = [];
    let photosShown = false;
    const newest = events.slice().reverse();
    for (const ev of newest) {
      const key = dayKey(ev.at);
      let day = days[days.length - 1];
      if (!day || day.key !== key) {
        day = { key, label: dayLabel(ev.at, now), items: [], rounds: 0, alerts: 0, run: [] };
        days.push(day);
      }
      if (ev.kind === "clear" || ev.kind === "suspect") day.rounds += 1;   // 一周の終わり方はこの 2 つ
      if (ev.kind === "alert") day.alerts += 1;
      if (ev.kind === "clear") {
        day.run.push(ev);
        continue;
      }
      flush(day);
      day.items.push({ kind: "event", event: ev, photos: true });
    }
    for (const day of days) flush(day);
    return days.map(({ run, ...day }) => day);

    function flush(day) {
      const run = day.run;
      if (!run.length) return;
      let rest = run;
      if (!photosShown) {
        day.items.push({ kind: "event", event: run[0], photos: true });
        photosShown = true;
        rest = run.slice(1);
      }
      if (rest.length === 1) day.items.push({ kind: "event", event: rest[0], photos: false });
      else if (rest.length > 1) day.items.push(summaryItem(rest));
      day.run = [];
    }
  }

  function runText(item) {
    return `${hm(item.until)} までに ${item.count} 回見回しました。変わった様子はありませんでした。`;
  }

  function daySummary(day) {
    const rounds = day.rounds ? `${day.rounds} 回見回し` : "見回しはなく";
    return day.alerts ? `${rounds}、お知らせが ${day.alerts} 件ありました。` : `${rounds}、お知らせはありませんでした。`;
  }

  // 家族向けの、いまの状態 → {tone, icon, title, sub, detail, live}
  // live はカメラの輪の色（ok・check・alert・off）
  function heroView(snap, events) {
    if (!snap) return { tone: "off", icon: ICONS.status.off, title: "つないでいます…", sub: "", detail: "", live: "off" };
    const busy = snap.motion_status === "busy";
    const last = (kinds) => {
      for (let i = events.length - 1; i >= 0; i--) if (kinds.includes(events[i].kind)) return events[i];
      return null;
    };
    switch (snap.state) {
      case "off": {
        const stop = last(["stop"]);
        return { tone: "off", icon: ICONS.status.off, title: "見守りは止まっています",
                 sub: (stop ? `${hm(stop.at)} に見守りを止めました。` : "")
                   + "「見守りを始める」を押すと、Go2 が部屋を見回し始めます。",
                 detail: "", live: "off" };
      }
      case "scanning": {
        const scan = snap.scan || { taken: 0, total: 4 };
        return { tone: "ok", icon: ICONS.status.scan, title: "いま部屋を見回しています",
                 sub: `${scan.total} 方向のうち ${scan.taken} 方向を見ました。`, detail: "", live: "ok" };
      }
      case "confirming": {
        const suspect = last(["suspect"]);
        let sub;
        if (snap.confirm_in === null || snap.confirm_in === undefined) sub = "いま、もう一度撮って確かめています。";
        else if (snap.confirm_in <= 0 && busy) sub = "Go2 がほかの操作を終えたら、もう一度撮って確かめます。";
        else sub = `倒れているかもしれない写真がありました。${Math.max(1, Math.ceil(snap.confirm_in))} 秒後に、もう一度撮って確かめます。`;
        return { tone: "check", icon: ICONS.status.check, title: "念のため、もう一度確かめます",
                 sub, detail: suspect ? opinion(suspect) : "", live: "check" };
      }
      case "alerted":
        return { tone: "alert", icon: ICONS.status.issue, title: "倒れている可能性があります", sub: "", detail: "", live: "alert" };
      default: {
        // waiting：最後に何があったかで言い方を変える
        let next = nextText(snap.next_scan_in);
        if (busy && snap.next_scan_in !== null && snap.next_scan_in <= 0) {
          next = "Go2 がほかの操作をしているので、終わってから見回します。";
        }
        const ev = last(["start", "clear", "not_fallen", "error", "interrupted", "ack"]);
        if (ev && ev.kind === "error") {
          return { tone: "issue", icon: ICONS.status.issue, title: "さっきは見回せませんでした",
                   sub: `${hm(ev.at)} の見回しがうまくいきませんでした。${next}`, detail: ev.message || "", live: "ok" };
        }
        if (ev && ev.kind === "interrupted") {
          return { tone: "issue", icon: ICONS.status.paused, title: "見回しを途中でやめました",
                   sub: `Go2 がほかの操作をしていたためです。${next}`, detail: "", live: "ok" };
        }
        // いちばん新しい出来事だけで決める（知らせや止める前の「変わりなし」を、いまの様子として出さない）
        if (ev && (ev.kind === "clear" || ev.kind === "not_fallen")) {
          const sub = ev.kind === "not_fallen"
            ? `${hm(ev.at)} にもう一度確かめ、倒れてはいませんでした。${next}`
            : `${hm(ev.at)} に部屋を見回しました。${next}`;
          return { tone: "ok", icon: ICONS.status.ok, title: "変わった様子はありません", sub, detail: "", live: "ok" };
        }
        if (ev && ev.kind === "ack") {
          return { tone: "ok", icon: ICONS.status.seen, title: "ふだんの見守りに戻りました",
                   sub: `${hm(ev.at)} にお知らせを確認しました。${next}`, detail: "", live: "ok" };
        }
        return { tone: "ok", icon: ICONS.status.scan, title: "見守りを始めました", sub: next, detail: "", live: "ok" };
      }
    }
  }

  // 追従中の倒れ（follow_fall から見守りに渡されたお知らせ）の文。why は返事が無い・写真で確かめられない・「助けて」など
  function followAlarmText(alert, when) {
    const start = `${when}、一緒に歩いていた方が倒れているように見えたので、Go2 が声をかけ`;
    switch (alert.why) {
      case "no_reply":
        return `${start}ましたが、返事がありませんでした。`;
      case "no_photo":
        return `${start}ましたが、返事がありませんでした。もう一度撮った写真では確かめられませんでした。`;
      case "help":
        return `${start}たところ、「${alert.heard || ""}」と言っています。`;
      default:
        return `${when}、一緒に歩いていた方が倒れているように見えます。`;
    }
  }

  // 知らせの文（alerted のとき）
  function alarmView(snap, events) {
    const alert = snap.alerts && snap.alerts.length ? snap.alerts[snap.alerts.length - 1] : null;
    let suspect = null;
    for (let i = events.length - 1; i >= 0; i--) {
      if (events[i].kind === "suspect" && (!alert || events[i].at <= alert.at)) { suspect = events[i]; break; }
    }
    const when = alert ? hm(alert.at) : "";
    let text = "倒れているように見える写真がありました。";
    if (alert && alert.source === "follow") text = followAlarmText(alert, when);
    else if (alert && !suspect) text = `${when} に確かめたところ、倒れているように見えます。`;
    else if (alert) {
      const first = hm(suspect.at);
      text = `${first === when ? `${when} に` : `${first} と ${when} の`} 2 回、時間をあけて確かめました。`
        + "どちらの写真でも、倒れているように見えます。";
    }
    const failed = (snap.message || "").startsWith(NOTIFY_FAILED);
    return {
      text,
      shotId: alert ? alert.shot_id : null,
      caption: alert ? `${when} の写真　AI の見立て：${alert.description}` : "",
      failed: failed ? "ご家族へのメールのお知らせは送れませんでした。この画面で様子を確かめてください。" : "",
    };
  }

  return { ICONS, eventView, groupHistory, heroView, alarmView, runText, daySummary, nextText, hm, hms, dayLabel };
}));
