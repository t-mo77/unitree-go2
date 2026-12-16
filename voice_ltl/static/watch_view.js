/* 見守りの画面の、DOM を使わない部分。ビルドなしの素の JS。
   ブラウザでは window.WatchView（watch.js より先に読む）、node（tests/js）では module.exports。

   見守り＝追尾の見た目：Go2 が人について歩いている間、立ち止まるたびに倒れの確かめ（voice_ltl/follow_fall.py）が
   写真を撮って確かめる。その様子を家族向けに出す。

   - heroView：いまの状態（snapshot の follow と記録）から、画面の上の大きな文と色。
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
  const SOURCE_FOLLOW = "follow";   // 追尾中の倒れの確かめから来た出来事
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
    walk: '<circle cx="12.9" cy="7.2" r="1.25"/><path d="M12.5 9.3l-0.9 3.8M11.6 13.1l-2 3.5M11.6 13.1l2.3 3.3'
      + 'M12.3 10.4l-2.4 1.5M12.3 10.4l2.4 1.4"/>',
    stand: '<circle cx="12" cy="7.2" r="1.25"/><path d="M12 9.3v3.9M12 13.2l-1.5 3.4M12 13.2l1.5 3.4M12 10.4l-2.2 1.6'
      + 'M12 10.4l2.2 1.6"/>',
    voice: '<path d="M8.2 8.4h7.6a1.1 1.1 0 0 1 1.1 1.1v4.3a1.1 1.1 0 0 1-1.1 1.1h-4l-2.5 2.1v-2.1H8.2a1.1 1.1 0 0 1-1.1-1.1V9.5'
      + 'a1.1 1.1 0 0 1 1.1-1.1z"/>',
  };

  function icon(tone, mark, label) {
    return badge(tone, MARKS[mark], label);
  }

  const ICONS = {
    logo: '<svg width="36" height="36" viewBox="0 0 32 32" aria-hidden="true"><rect x="3" y="3" width="26" height="26" rx="8" fill="#1F2B3A"/>'
      + '<path d="M16 8.5v15M8.5 16h15" stroke="#EEF2EF" stroke-width="2.2" stroke-linecap="round"/>'
      + '<circle cx="22.5" cy="9.5" r="2.6" fill="#8FD1B6"/></svg>',
    back: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
      + 'stroke-linejoin="round" aria-hidden="true"><path d="M14.5 6L8.5 12l6 6"/></svg>',
    info: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" '
      + 'aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.6" r="0.6" fill="currentColor"/></svg>',
    dot: '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><circle class="dot" cx="5" cy="5" r="5"/></svg>',
    fallen: '<svg width="56" height="56" viewBox="0 0 48 48" fill="none" stroke="#FFFFFF" stroke-width="2.6" stroke-linecap="round" '
      + 'stroke-linejoin="round" role="img" aria-label="人が倒れている"><circle cx="24" cy="24" r="22" fill="rgba(255,255,255,0.14)" stroke="none"/>'
      + '<circle cx="13" cy="26" r="3.6"/><path d="M17.5 27.5h13l5 -3"/><path d="M21 27.5l3 -5 5 1"/><path d="M30.5 27.5l5 2.5"/>'
      + '<path d="M9 34h30"/></svg>',
    noCamera: '<svg width="44" height="44" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
      + 'stroke-linejoin="round" aria-hidden="true"><rect x="7" y="14" width="26" height="20" rx="4"/><path d="M33 21l8-5v16l-8-5"/>'
      + '<path d="M8 8l32 32"/></svg>',
    status: {
      walk: icon("ok", "walk", "一緒に歩いている"),
      stand: icon("ok", "stand", "立ち止まっている"),
      looking: icon("ok", "look", "確かめ中"),
      asking: icon("check", "voice", "声をかけている"),
      check: icon("check", "look", "もう一度確かめ中"),
      issue: icon("neutral", "alert", "使えない"),
      off: icon("neutral", "pause", "追尾していない"),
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

  function opinion(ev) {
    const shot = ev.shots && ev.shots[0];
    return shot && shot.description ? `AI の見立て：${shot.description}` : "";
  }

  const view = (tone, mark, label, text, detail = "", shots = []) => ({ tone, icon: icon(tone, mark, label), text, detail, shots });

  // 追尾中の倒れの確かめから来た出来事（source が follow）
  function followEventView(ev) {
    const one = (ev.shots || []).slice(0, 1);
    switch (ev.kind) {
      case "follow_start":
        return view("neutral", "start", "追尾を始めた", "Go2 が一緒に歩き始めました。ここから見守ります。");
      case "follow_end":
        return view("neutral", "stop", "追尾を終えた", "Go2 が一緒に歩くのをやめました。見守りもお休みします。");
      case "clear":
        return view("ok", "check", "変わりなし", ev.held
          ? "立ち止まったので確かめました。少し前に「大丈夫」と返事があったので、声はかけませんでした。"
          : "立ち止まったので確かめました。変わった様子はありません。", "", one);
      case "suspect":
        return view("check", "voice", "声をかけた",
          "倒れているかもしれないので、Go2 が「大丈夫ですか」と声をかけました。", opinion(ev), one);
      case "reply":
        return ev.reply === "ok"
          ? view("ok", "voice", "返事があった", `「${ev.heard || ""}」と返事がありました。`)
          : view("neutral", "voice", "聞き取れなかった", `「${ev.heard || ""}」と聞こえましたが、返事かどうか分かりませんでした。`);
      case "not_fallen":
        return view("ok", "check", "確かめて問題なし", "返事はありませんでしたが、もう一度撮ると倒れてはいませんでした。",
          opinion(ev), one);
      case "walked":
        return view("ok", "walk", "歩き出した", "声をかけたあと、歩き出しました。");
      case "error":
        return view("neutral", "alert", "確かめられなかった", "様子を確かめられませんでした。", ev.message || "", one);
      default:
        return null;
    }
  }

  // 記録の出来事 1 つ → {tone, icon, text, detail, shots}
  function eventView(ev) {
    if (ev.source === SOURCE_FOLLOW) {
      const v = followEventView(ev);
      if (v) return v;
    }
    switch (ev.kind) {
      // 部屋の見回し（いまの画面からは始めない。前の記録や API で始めたときのため）
      case "start":
        return view("neutral", "start", "開始", "部屋の見回しを始めました。");
      case "stop":
        return view("neutral", "stop", "停止", "部屋の見回しを止めました。");
      case "clear":
        return view("ok", "check", "変わりなし", "部屋を見回しました。変わった様子はありません。", "", ev.shots || []);
      case "suspect":
        return view("check", "look", "確かめ待ち", "倒れているかもしれない写真がありました。少しあとで、もう一度確かめます。",
          opinion(ev), (ev.shots || []).slice(0, 1));
      case "not_fallen":
        return view("ok", "check", "確かめて問題なし", "もう一度確かめました。倒れてはいませんでした。",
          opinion(ev), (ev.shots || []).slice(0, 1));
      case "alert": {
        const failed = (ev.message || "").startsWith(NOTIFY_FAILED);
        let text;
        if (ev.source === SOURCE_FOLLOW && ev.why === "help" && ev.heard) {
          text = failed ? `「${ev.heard}」と聞こえたので知らせようとしましたが、ご家族への連絡に失敗しました。`
            : `「${ev.heard}」と聞こえたので、ご家族に知らせました（試作）。`;
        } else {
          const what = ev.source === SOURCE_FOLLOW ? "歩いている途中で倒れたのを確かめ" : "倒れているのを確かめ";
          text = failed ? `${what}ましたが、ご家族への連絡に失敗しました。` : `${what}、ご家族に知らせました（試作）。`;
        }
        return view("alert", "alert", "お知らせ", text, opinion(ev), (ev.shots || []).slice(0, 1));
      }
      case "ack":
        return { ...view("neutral", "seen", "確認ずみ", "お知らせを見て、様子を確認しました。"), icon: icon("ok", "seen", "確認ずみ") };
      case "interrupted":
        return view("neutral", "pause", "中断", ev.message === MSG_MOVED_RESCAN
          ? "確かめる前に Go2 が動いたので、見回しからやり直しました。"
          : "Go2 がほかの操作をしていたので、見回しを途中でやめました。");
      case "error":
        return view("neutral", "alert", "確かめられなかった", "様子を確かめられませんでした。", ev.message || "");
      default:
        return view("neutral", "pause", "", ev.message || ev.kind);
    }
  }

  function summaryItem(run) {
    // run は新しい順。左の時刻はまとめの始め（いちばん古い）、文の時刻は終わり
    const oldest = run[run.length - 1];
    return { kind: "clear-run", at: oldest.at, until: run[0].at, count: run.length, id: `run-${oldest.id}` };
  }

  // 記録（古い順）→ 日ごとの組 [{key, label, items, rounds, alerts}]（新しい日から）。
  // items は新しい順。続いた clear は 1 つにまとめる。いちばん新しい「変わりなし」だけは、写真つきで残す。
  // rounds は確かめた回数（1 回の確かめは clear か suspect で終わる）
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
      if (ev.kind === "clear" || ev.kind === "suspect") day.rounds += 1;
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
    return `${hm(item.until)} までに ${item.count} 回、様子を確かめました。変わった様子はありませんでした。`;
  }

  function daySummary(day) {
    const rounds = day.rounds ? `${day.rounds} 回様子を確かめ` : "確かめることはなく";
    return day.alerts ? `${rounds}、お知らせが ${day.alerts} 件ありました。` : `${rounds}、お知らせはありませんでした。`;
  }

  // いまの追尾（最後の follow_start から）の出来事。追尾の記録が無ければ空
  function thisWalk(events) {
    for (let i = events.length - 1; i >= 0; i--) {
      if (events[i].kind === "follow_start" && events[i].source === SOURCE_FOLLOW) return events.slice(i + 1);
    }
    return [];
  }

  function newest(events, test) {
    for (let i = events.length - 1; i >= 0; i--) if (test(events[i])) return events[i];
    return null;
  }

  // いまの追尾で、最後に確かめた結果の一文（無ければ ""）。いちばん新しいものだけで決める
  function lastResult(walk) {
    const ev = newest(walk, (e) => e.kind === "ack" || (e.source === SOURCE_FOLLOW
      && ["clear", "not_fallen", "error", "walked"].includes(e.kind)) || (e.kind === "reply" && e.reply === "ok"));
    if (!ev) return { text: "", detail: "", trouble: false };
    const t = hm(ev.at);
    switch (ev.kind) {
      case "clear": return { text: `${t} に確かめ、変わった様子はありませんでした。`, detail: "", trouble: false };
      case "not_fallen": return { text: `${t} にもう一度確かめ、倒れてはいませんでした。`, detail: "", trouble: false };
      case "reply": return { text: `${t} に「${ev.heard || ""}」と返事がありました。`, detail: "", trouble: false };
      case "walked": return { text: `${t} に声をかけたあと、歩き出しました。`, detail: "", trouble: false };
      case "ack": return { text: `${t} にお知らせを確認しました。`, detail: "", trouble: false };
      default: return { text: `${t} は様子を確かめられませんでした。`, detail: ev.message || "", trouble: true };
    }
  }

  const ALERT_HERO = { tone: "alert", icon: ICONS.status.issue, title: "倒れている可能性があります", sub: "", detail: "", live: "alert" };

  // 家族向けの、いまの状態 → {tone, icon, title, sub, detail, live}
  // snap.follow：{following, walking, waiting, fall: {state, reply_left, refused, settle_s, recheck_s} か null}
  // live はカメラの輪の色（ok・check・alert・off）
  function heroView(snap, events) {
    if (!snap) return { tone: "off", icon: ICONS.status.off, title: "つないでいます…", sub: "", detail: "", live: "off" };
    if (snap.state === "alerted") return ALERT_HERO;
    const follow = snap.follow || { following: false, walking: false, waiting: false, fall: null };
    const fall = follow.fall;
    const live = follow.following ? "ok" : "off";
    if (!fall || fall.refused) {
      return { tone: "issue", icon: ICONS.status.issue, title: "いまは見守りが使えません",
               sub: "Go2 の PC の設定で、倒れの確かめが止まっています。追尾だけで動いています。",
               detail: fall ? fall.refused : "倒れの確かめが切られています（env.txt の FALL_CHECK）。", live };
    }
    if (!follow.following) {
      const end = newest(events, (e) => e.kind === "follow_end" && e.source === SOURCE_FOLLOW);
      return { tone: "off", icon: ICONS.status.off, title: "いまは一緒に歩いていません",
               sub: (end ? `${hm(end.at)} に Go2 が一緒に歩くのをやめました。` : "")
                 + "Go2 が追尾を始めると、自動で見守ります。",
               detail: "", live: "off" };
    }
    const walk = thisWalk(events);
    const suspect = newest(walk, (e) => e.kind === "suspect" && e.source === SOURCE_FOLLOW);
    switch (fall.state) {
      case "alerted":
        return ALERT_HERO;
      case "asking": {
        const left = fall.reply_left;
        const wait = left === null || left === undefined ? "" : `（あと ${Math.max(1, Math.ceil(left))} 秒）`;
        return { tone: "check", icon: ICONS.status.asking, title: "倒れているかもしれません",
                 sub: `Go2 が「大丈夫ですか」と声をかけて、返事を待っています${wait}。`,
                 detail: suspect ? opinion(suspect) : "", live: "check" };
      }
      case "confirming":
        return { tone: "check", icon: ICONS.status.check, title: "返事がないので、もう一度確かめています",
                 sub: "Go2 がもう一度写真を撮り、倒れていないかを確かめています。",
                 detail: suspect ? opinion(suspect) : "", live: "check" };
      case "capture":
        return { tone: "ok", icon: ICONS.status.looking, title: "様子を確かめています",
                 sub: "立ち止まったので、Go2 が写真を撮って確かめています。", detail: "", live: "ok" };
      default: {
        // watching（追尾が始まった直後の off も）：歩いているか、立ち止まっているか
        const last = lastResult(walk);
        const tone = last.trouble ? "issue" : "ok";
        if (follow.walking) {
          return { tone, icon: ICONS.status.walk, title: "一緒に歩いています",
                   sub: `${last.text}立ち止まったら、Go2 が様子を確かめます。`, detail: last.detail, live: "ok" };
        }
        let sub;
        if (!follow.waiting) sub = `${last.text}Go2 がそばに寄って向き合ったら、様子を確かめます。`;
        else if (last.text) sub = `${last.text}止まっている間は、${Math.round(fall.recheck_s)} 秒ごとに確かめます。`;
        else sub = "まもなく、Go2 が写真を撮って様子を確かめます。";
        return { tone, icon: ICONS.status.stand, title: "立ち止まっています", sub, detail: last.detail, live: "ok" };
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

  return { ICONS, eventView, groupHistory, heroView, alarmView, runText, daySummary, hm, hms, dayLabel };
}));
