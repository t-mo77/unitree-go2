// 見守りの画面の文の組み立て（voice_ltl/static/watch_view.js）のテスト。ホストの node で回す：
//   node --test tests/js/
const test = require("node:test");
const assert = require("node:assert/strict");
const {
  eventView, groupHistory, heroView, alarmView, runText, daySummary, nextText, hm, dayLabel,
} = require("../../voice_ltl/static/watch_view.js");

const at = (d, h, m, s = 0) => new Date(2026, 11, d, h, m, s).getTime() / 1000;   // 12 月 d 日（ローカル時刻）
const NOW = at(16, 14, 40);
let nextId = 1;
const shots = (t, n = 4) => Array.from({ length: n }, (_, i) => ({
  id: nextId++, label: `${i + 1}/${n}`, at: t, fallen_likelihood: 0, description: "誰もいない部屋",
}));
const ev = (kind, t, extra = {}) => ({ id: nextId++, kind, at: t, message: "", shots: [], ...extra });

test("clock and day labels", () => {
  assert.equal(hm(at(16, 9, 5)), "9:05");
  assert.equal(dayLabel(at(16, 9, 0), NOW), "きょう　12月16日（水）");
  assert.equal(dayLabel(at(15, 23, 0), NOW), "きのう　12月15日（火）");
  assert.equal(dayLabel(at(13, 8, 0), NOW), "12月13日（日）");
});

test("next scan wording stays coarse", () => {
  assert.equal(nextText(null), "");
  assert.equal(nextText(3), "まもなく見回します。");
  assert.equal(nextText(42), "次の見回しは 1 分以内です。");
  assert.equal(nextText(61), "次の見回しは 1 分ほどあとです。");
  assert.equal(nextText(300), "次の見回しは 5 分ほどあとです。");
});

test("quiet rounds collapse, and only the newest keeps its photos", () => {
  const events = [ev("start", at(16, 9, 0))];
  for (let m = 1; m <= 5; m++) events.push(ev("clear", at(16, 9, m), { shots: shots(at(16, 9, m)) }));
  events.push(ev("suspect", at(16, 13, 2), { shots: shots(at(16, 13, 2), 1) }));
  events.push(ev("not_fallen", at(16, 13, 3), { shots: shots(at(16, 13, 3), 1) }));
  for (let m = 5; m <= 7; m++) events.push(ev("clear", at(16, 13, m), { shots: shots(at(16, 13, m)) }));

  const days = groupHistory(events, NOW);
  assert.equal(days.length, 1);
  const items = days[0].items;
  assert.deepEqual(items.map((i) => (i.kind === "event" ? i.event.kind : i.kind)),
    ["clear", "clear-run", "not_fallen", "suspect", "clear-run", "start"]);
  assert.equal(items[0].event.at, at(16, 13, 7));
  assert.equal(items[0].photos, true);
  assert.equal(runText(items[1]), "13:06 までに 2 回見回しました。変わった様子はありませんでした。");
  assert.equal(hm(items[1].at), "13:05");
  assert.equal(runText(items[4]), "9:05 までに 5 回見回しました。変わった様子はありませんでした。");
  assert.equal(days[0].rounds, 9);    // clear 8 回と、確かめに回った 1 回
});

test("one quiet round left after the newest is not called a run", () => {
  const events = [
    ev("clear", at(16, 9, 1), { shots: shots(at(16, 9, 1)) }),
    ev("clear", at(16, 9, 2), { shots: shots(at(16, 9, 2)) }),
  ];
  const items = groupHistory(events, NOW)[0].items;
  assert.deepEqual(items.map((i) => [i.kind, i.photos]), [["event", true], ["event", false]]);
});

test("a single older quiet round is shown without photos", () => {
  const events = [
    ev("clear", at(16, 9, 1), { shots: shots(at(16, 9, 1)) }),
    ev("error", at(16, 9, 2), { message: "カメラから写真が来ません" }),
    ev("clear", at(16, 9, 3), { shots: shots(at(16, 9, 3)) }),
  ];
  const items = groupHistory(events, NOW)[0].items;
  assert.deepEqual(items.map((i) => [i.event.kind, i.photos]), [["clear", true], ["error", true], ["clear", false]]);
});

test("days are split, newest first, with a summary", () => {
  const events = [
    ev("clear", at(15, 10, 0), { shots: shots(at(15, 10, 0)) }),
    ev("clear", at(15, 10, 1), { shots: shots(at(15, 10, 1)) }),
    ev("suspect", at(15, 11, 0)),
    ev("alert", at(15, 11, 1)),
    ev("ack", at(15, 11, 5)),
    ev("clear", at(16, 8, 0), { shots: shots(at(16, 8, 0)) }),
  ];
  const days = groupHistory(events, NOW);
  assert.deepEqual(days.map((d) => d.label), ["きょう　12月16日（水）", "きのう　12月15日（火）"]);
  assert.equal(days[0].items[0].photos, true);
  assert.equal(days[1].items.at(-1).kind, "clear-run");   // 写真つきはきょうの 1 つだけ
  assert.equal(daySummary(days[1]), "3 回見回し、お知らせが 1 件ありました。");
  assert.equal(daySummary(days[0]), "1 回見回し、お知らせはありませんでした。");
});

test("each event kind reads in plain words", () => {
  const photo = [{ id: 1, label: "確かめ", at: NOW, description: "床に人が横になっている", fallen_likelihood: 0.9 }];
  assert.equal(eventView(ev("start", NOW)).text, "見守りを始めました。");
  assert.equal(eventView(ev("stop", NOW)).text, "見守りを止めました。");
  const suspect = eventView(ev("suspect", NOW, { shots: photo }));
  assert.equal(suspect.tone, "check");
  assert.equal(suspect.detail, "AI の見立て：床に人が横になっている");
  const alert = eventView(ev("alert", NOW, { shots: photo, message: "転倒を確認し、メール通知のモックを記録しました" }));
  assert.equal(alert.tone, "alert");
  assert.match(alert.text, /ご家族に知らせました/);
  assert.match(eventView(ev("alert", NOW, { message: "家族への連絡に失敗しました（OSError）" })).text, /失敗しました/);
  assert.equal(eventView(ev("error", NOW, { message: "AI に届きません" })).detail, "AI に届きません");
  assert.match(eventView(ev("interrupted", NOW, { message: "人の操作（追尾・立つ・座るなど）を優先しました" })).text,
    /ほかの操作/);
  assert.match(eventView(ev("interrupted", NOW, { message: "確かめる前に Go2 が動いたので、見回しからやり直します" })).text,
    /やり直しました/);
  for (const kind of ["start", "stop", "clear", "suspect", "not_fallen", "alert", "ack", "interrupted", "error"]) {
    assert.match(eventView(ev(kind, NOW)).icon, /^<svg /);
  }
});

const snapOf = (state, extra = {}) => ({
  state, next_scan_in: null, confirm_in: null, scan: null, message: "", alerts: [], motion_status: "idle",
  history_rev: 0, ...extra,
});

test("hero: off, starting, quiet, scanning", () => {
  assert.equal(heroView(null, []).title, "つないでいます…");
  let hero = heroView(snapOf("off"), []);
  assert.equal(hero.title, "見守りは止まっています");
  assert.equal(hero.live, "off");
  const started = [ev("start", at(16, 14, 30))];
  assert.equal(heroView(snapOf("waiting", { next_scan_in: 0 }), started).title, "見守りを始めました");
  const quiet = [...started, ev("clear", at(16, 14, 32))];
  hero = heroView(snapOf("waiting", { next_scan_in: 58 }), quiet);
  assert.equal(hero.title, "変わった様子はありません");
  assert.equal(hero.sub, "14:32 に部屋を見回しました。次の見回しは 1 分以内です。");
  assert.equal(hero.live, "ok");
  hero = heroView(snapOf("scanning", { scan: { taken: 2, total: 4 } }), quiet);
  assert.equal(hero.sub, "4 方向のうち 2 方向を見ました。");
});

test("hero: a clear from before a restart does not count", () => {
  const events = [ev("clear", at(16, 9, 0)), ev("stop", at(16, 9, 5)), ev("start", at(16, 14, 0))];
  assert.equal(heroView(snapOf("waiting", { next_scan_in: 10 }), events).title, "見守りを始めました");
});

test("hero: after an alert is seen, an older quiet round is not shown as now", () => {
  const events = [ev("clear", at(16, 14, 30)), ev("suspect", at(16, 14, 34)), ev("alert", at(16, 14, 35)),
    ev("ack", at(16, 14, 50))];
  const hero = heroView(snapOf("waiting", { next_scan_in: 40 }), events);
  assert.equal(hero.title, "ふだんの見守りに戻りました");
  assert.equal(hero.sub, "14:50 にお知らせを確認しました。次の見回しは 1 分以内です。");
});

test("hero: trouble and interruptions say so plainly", () => {
  const events = [ev("start", at(16, 14, 0)), ev("error", at(16, 14, 1), { message: "カメラから写真が来ません" })];
  let hero = heroView(snapOf("waiting", { next_scan_in: 59 }), events);
  assert.equal(hero.title, "さっきは見回せませんでした");
  assert.equal(hero.detail, "カメラから写真が来ません");
  events.push(ev("interrupted", at(16, 14, 3)));
  hero = heroView(snapOf("waiting", { next_scan_in: 0, motion_status: "busy" }), events);
  assert.equal(hero.title, "見回しを途中でやめました");
  assert.match(hero.sub, /終わってから見回します/);
});

test("hero: confirming counts down and shows the AI's view", () => {
  const events = [ev("suspect", at(16, 14, 34), {
    shots: [{ id: 9, label: "2/4", at: at(16, 14, 34), description: "床の近くに人が低い姿勢で写っています" }],
  })];
  let hero = heroView(snapOf("confirming", { confirm_in: 27.2 }), events);
  assert.equal(hero.tone, "check");
  assert.match(hero.sub, /28 秒後に/);
  assert.equal(hero.detail, "AI の見立て：床の近くに人が低い姿勢で写っています");
  hero = heroView(snapOf("confirming", { confirm_in: null }), events);
  assert.equal(hero.sub, "いま、もう一度撮って確かめています。");
});

test("alarm: names both checks and the photo", () => {
  const events = [ev("suspect", at(16, 14, 34)), ev("alert", at(16, 14, 35))];
  const snap = snapOf("alerted", {
    alerts: [{ at: at(16, 14, 35), description: "居間の床に人が横たわっています", likelihood: 0.9, shot_id: 42 }],
    message: "転倒を確認し、メール通知のモックを記録しました",
  });
  const a = alarmView(snap, events);
  assert.equal(a.text, "14:34 と 14:35 の 2 回、時間をあけて確かめました。どちらの写真でも、倒れているように見えます。");
  const sameMinute = [ev("suspect", at(16, 14, 35, 2)), ev("alert", at(16, 14, 35, 40))];
  const late = { ...snap, alerts: [{ ...snap.alerts[0], at: at(16, 14, 35, 40) }] };
  assert.match(alarmView(late, sameMinute).text, /^14:35 に 2 回、時間をあけて/);
  assert.equal(a.shotId, 42);
  assert.equal(a.caption, "14:35 の写真　AI の見立て：居間の床に人が横たわっています");
  assert.equal(a.failed, "");
  assert.match(alarmView({ ...snap, message: "家族への連絡に失敗しました（OSError）" }, events).failed, /送れませんでした/);
  assert.equal(heroView(snap, events).live, "alert");
});

test("alarm text for a fall seen while walking together", () => {
  const t = at(16, 14, 5);
  const snap = (why, heard = null) => ({ state: "alerted", message: "", alerts: [
    { at: t, description: "床に横になっている人", likelihood: 0.8, shot_id: 7, source: "follow", why, heard }] });
  const start = "14:05、一緒に歩いていた方が倒れているように見えたので、Go2 が声をかけ";
  assert.equal(alarmView(snap("no_reply"), []).text, `${start}ましたが、返事がありませんでした。`);
  assert.equal(alarmView(snap("help", "助けて"), []).text, `${start}たところ、「助けて」と言っています。`);
  assert.match(alarmView(snap("no_photo"), []).text, /写真では確かめられませんでした。$/);
  assert.equal(alarmView(snap("other"), []).text, "14:05、一緒に歩いていた方が倒れているように見えます。");
  const a = alarmView(snap("no_reply"), []);
  assert.equal(a.shotId, 7);
  assert.equal(a.caption, "14:05 の写真　AI の見立て：床に横になっている人");
});

test("a fall seen while walking is its own line in the history", () => {
  assert.equal(eventView(ev("alert", at(16, 14, 5), { source: "follow" })).text,
    "歩いている途中で倒れたのを確かめ、ご家族に知らせました（試作）。");
  assert.equal(eventView(ev("alert", at(16, 14, 5))).text, "倒れているのを確かめ、ご家族に知らせました（試作）。");
});
