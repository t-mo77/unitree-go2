// 見守りの画面の文の組み立て（voice_ltl/static/watch_view.js）のテスト。ホストの node で回す：
//   node --test tests/js/
const test = require("node:test");
const assert = require("node:assert/strict");
const {
  eventView, groupHistory, heroView, alarmView, runText, daySummary, hm, dayLabel,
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
  assert.equal(runText(items[1]), "13:06 までに 2 回、様子を確かめました。変わった様子はありませんでした。");
  assert.equal(hm(items[1].at), "13:05");
  assert.equal(runText(items[4]), "9:05 までに 5 回、様子を確かめました。変わった様子はありませんでした。");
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
  assert.equal(daySummary(days[1]), "3 回様子を確かめ、お知らせが 1 件ありました。");
  assert.equal(daySummary(days[0]), "1 回様子を確かめ、お知らせはありませんでした。");
});

test("each event kind reads in plain words", () => {
  const photo = [{ id: 1, label: "確かめ", at: NOW, description: "床に人が横になっている", fallen_likelihood: 0.9 }];
  assert.equal(eventView(ev("start", NOW)).text, "部屋の見回しを始めました。");
  assert.equal(eventView(ev("stop", NOW)).text, "部屋の見回しを止めました。");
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

const F = "follow";
const fev = (kind, t, extra = {}) => ev(kind, t, { source: F, ...extra });
const photo1 = (t, description = "立っている人") => [{ id: nextId++, label: "追従中", at: t, description, fallen_likelihood: 0.1 }];
const FALL = { state: "watching", reply_left: null, refused: null, settle_s: 3, recheck_s: 20 };
// 見守りの snapshot（state は部屋の見回しのもの。いまの画面は alerted だけを見る）と、追尾の様子
const snapOf = (follow = {}, fall = {}, extra = {}) => ({
  state: "off", message: "", alerts: [], history_rev: 0,
  follow: { following: true, walking: false, waiting: false, fall: { ...FALL, ...fall }, ...follow }, ...extra,
});

test("each tracking event reads in plain words, with one photo", () => {
  assert.equal(eventView(fev("follow_start", NOW)).text, "Go2 が一緒に歩き始めました。ここから見守ります。");
  assert.equal(eventView(fev("follow_end", NOW)).text, "Go2 が一緒に歩くのをやめました。見守りもお休みします。");
  const clear = eventView(fev("clear", NOW, { shots: photo1(NOW) }));
  assert.equal(clear.tone, "ok");
  assert.equal(clear.text, "立ち止まったので確かめました。変わった様子はありません。");
  assert.equal(clear.shots.length, 1);
  assert.match(eventView(fev("clear", NOW, { held: true })).text, /声はかけませんでした/);
  const suspect = eventView(fev("suspect", NOW, { shots: photo1(NOW, "床に人が横になっている") }));
  assert.equal(suspect.tone, "check");
  assert.equal(suspect.text, "倒れているかもしれないので、Go2 が「大丈夫ですか」と声をかけました。");
  assert.equal(suspect.detail, "AI の見立て：床に人が横になっている");
  assert.equal(eventView(fev("reply", NOW, { reply: "ok", heard: "大丈夫" })).text, "「大丈夫」と返事がありました。");
  assert.match(eventView(fev("reply", NOW, { reply: "unclear", heard: "えっと" })).text, /返事かどうか分かりませんでした/);
  assert.match(eventView(fev("not_fallen", NOW)).text, /倒れてはいませんでした/);
  assert.equal(eventView(fev("walked", NOW)).text, "声をかけたあと、歩き出しました。");
  assert.equal(eventView(fev("error", NOW, { message: "カメラから写真が来ません" })).detail, "カメラから写真が来ません");
  assert.equal(eventView(fev("alert", NOW, { why: "help", heard: "助けて" })).text, "「助けて」と聞こえたので、ご家族に知らせました（試作）。");
  assert.equal(eventView(fev("alert", NOW, { why: "help", heard: "助けて", message: "家族への連絡に失敗しました（OSError）" })).text,
    "「助けて」と聞こえたので知らせようとしましたが、ご家族への連絡に失敗しました。");
  for (const kind of ["follow_start", "follow_end", "clear", "suspect", "reply", "not_fallen", "walked", "error", "alert"]) {
    assert.match(eventView(fev(kind, NOW)).icon, /^<svg /);
  }
});

test("hero: connecting, no fall check, and not following", () => {
  assert.equal(heroView(null, []).title, "つないでいます…");
  let hero = heroView(snapOf({ fall: null }), []);
  assert.equal(hero.title, "いまは見守りが使えません");
  assert.match(hero.detail, /FALL_CHECK/);
  hero = heroView(snapOf({}, { refused: "Gazebo と実機では偽の AI は使えません" }), []);
  assert.equal(hero.title, "いまは見守りが使えません");
  assert.equal(hero.detail, "Gazebo と実機では偽の AI は使えません");
  hero = heroView(snapOf({ following: false }, { state: "off" }), []);
  assert.equal(hero.title, "いまは一緒に歩いていません");
  assert.equal(hero.sub, "Go2 が追尾を始めると、自動で見守ります。");
  assert.equal(hero.live, "off");
  hero = heroView(snapOf({ following: false }, { state: "off" }), [fev("follow_start", at(16, 13, 0)), fev("follow_end", at(16, 14, 2))]);
  assert.equal(hero.sub, "14:02 に Go2 が一緒に歩くのをやめました。Go2 が追尾を始めると、自動で見守ります。");
});

test("hero: walking together, then stopped and checked", () => {
  const walk = [fev("follow_start", at(16, 14, 30))];
  let hero = heroView(snapOf({ walking: true }), walk);
  assert.equal(hero.title, "一緒に歩いています");
  assert.equal(hero.sub, "立ち止まったら、Go2 が様子を確かめます。");
  assert.equal(hero.live, "ok");
  hero = heroView(snapOf(), walk);
  assert.equal(hero.title, "立ち止まっています");
  assert.match(hero.sub, /そばに寄って向き合ったら/);
  hero = heroView(snapOf({ waiting: true }), walk);
  assert.equal(hero.sub, "まもなく、Go2 が写真を撮って様子を確かめます。");
  assert.equal(heroView(snapOf({ waiting: true }, { state: "capture" }), walk).title, "様子を確かめています");
  walk.push(fev("clear", at(16, 14, 33), { shots: photo1(at(16, 14, 33)) }));
  hero = heroView(snapOf({ waiting: true }), walk);
  assert.equal(hero.sub, "14:33 に確かめ、変わった様子はありませんでした。止まっている間は、20 秒ごとに確かめます。");
  hero = heroView(snapOf({ walking: true }), walk);
  assert.equal(hero.sub, "14:33 に確かめ、変わった様子はありませんでした。立ち止まったら、Go2 が様子を確かめます。");
});

test("hero: results from an earlier walk do not count", () => {
  const events = [fev("follow_start", at(16, 9, 0)), fev("clear", at(16, 9, 5)), fev("follow_end", at(16, 9, 9)),
    fev("follow_start", at(16, 14, 0))];
  assert.equal(heroView(snapOf({ walking: true }), events).sub, "立ち止まったら、Go2 が様子を確かめます。");
});

test("hero: asking counts down and shows the AI's view; confirming says so", () => {
  const events = [fev("follow_start", at(16, 14, 30)),
    fev("suspect", at(16, 14, 34), { shots: photo1(at(16, 14, 34), "床の近くに人が低い姿勢で写っています") })];
  let hero = heroView(snapOf({ waiting: true }, { state: "asking", reply_left: 11.2 }), events);
  assert.equal(hero.tone, "check");
  assert.equal(hero.title, "倒れているかもしれません");
  assert.equal(hero.sub, "Go2 が「大丈夫ですか」と声をかけて、返事を待っています（あと 12 秒）。");
  assert.equal(hero.detail, "AI の見立て：床の近くに人が低い姿勢で写っています");
  assert.equal(hero.live, "check");
  hero = heroView(snapOf({ waiting: true }, { state: "confirming" }), events);
  assert.equal(hero.title, "返事がないので、もう一度確かめています");
  assert.equal(hero.detail, "AI の見立て：床の近くに人が低い姿勢で写っています");
});

test("hero: a reply, walking off, trouble and a seen alert are the newest result", () => {
  const events = [fev("follow_start", at(16, 14, 30)), fev("suspect", at(16, 14, 34)),
    fev("reply", at(16, 14, 36), { reply: "ok", heard: "大丈夫です" })];
  assert.equal(heroView(snapOf({ waiting: true }), events).sub,
    "14:36 に「大丈夫です」と返事がありました。止まっている間は、20 秒ごとに確かめます。");
  events.push(fev("walked", at(16, 14, 40)));
  assert.match(heroView(snapOf({ walking: true }), events).sub, /^14:40 に声をかけたあと、歩き出しました。/);
  events.push(fev("error", at(16, 14, 41), { message: "AI に届きません" }));
  const hero = heroView(snapOf({ waiting: true }), events);
  assert.equal(hero.tone, "issue");
  assert.match(hero.sub, /^14:41 は様子を確かめられませんでした。/);
  assert.equal(hero.detail, "AI に届きません");
  events.push(fev("alert", at(16, 14, 50)), ev("ack", at(16, 14, 52)));
  assert.match(heroView(snapOf({ waiting: true }), events).sub, /^14:52 にお知らせを確認しました。/);
});

test("alarm: names both checks and the photo", () => {
  const events = [ev("suspect", at(16, 14, 34)), ev("alert", at(16, 14, 35))];
  const snap = snapOf({}, {}, {
    state: "alerted",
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
