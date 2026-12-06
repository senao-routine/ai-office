#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R50-P7d: デスクトップ通知（❗エッジ検出）と日報ビルダーの単体テスト。
R143-S1a-3: 朝の通知はボスの tick（_watch_once の最後・独立の try/except）＝BossWatchTest。音なしの通知（notify_mac の quiet）。"""
import ast
import contextlib
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import office_server as office  # noqa: E402


class TestSecretaryNudges(unittest.TestCase):
    """R125: 秘書の芽＝エラーで止まった人と ❗ の待たせすぎだけを、段ごとに 1 回知らせる（沈黙が既定）。"""

    def emp(self, sid="s1", **kw):
        return {"session": sid, "disp": "制作本部", **kw}

    def test_first_tick_only_remembers(self):
        """起動直後の 1 回は今の状態を覚えるだけ（再起動のたびに古い止まりや待ちで鳴らさない）。"""
        mem, out = office.secretary_nudges(None, [self.emp(err={"k": "limit", "ago": 5}),
                                                  self.emp("s2", approvalMin=30)])
        self.assertEqual(out, [])
        self.assertEqual(mem, {"s1": {"err": "limit"}, "s2": {"wait": 15}})
        _, out2 = office.secretary_nudges(mem, [self.emp(err={"k": "limit", "ago": 65}), self.emp("s2", approvalMin=31)])
        self.assertEqual(out2, [], "覚えた状態で鳴らした")

    def test_fresh_error_once_and_stale_error_never(self):
        mem, _ = office.secretary_nudges(None, [self.emp()])
        mem, out = office.secretary_nudges(mem, [self.emp(title="LINE返事", err={"k": "ctx", "ago": 30})])
        self.assertEqual(len(out), 1)
        self.assertIn("LINE返事", out[0][0])
        mem, out = office.secretary_nudges(mem, [self.emp(title="LINE返事", err={"k": "ctx", "ago": 90})])
        self.assertEqual(out, [], "同じ止まりで 2 度鳴らした")
        mem, _ = office.secretary_nudges(mem, [self.emp()])                      # 続きが動いた＝記憶を消す
        mem, out = office.secretary_nudges(mem, [self.emp(err={"k": "api", "ago": 20})])
        self.assertEqual(len(out), 1, "また止まったのに鳴らない")
        mem2, _ = office.secretary_nudges(None, [self.emp("s9")])
        _, out = office.secretary_nudges(mem2, [self.emp("s9", err={"k": "limit", "ago": office.NUDGE_ERR_FRESH_SEC + 1})])
        self.assertEqual(out, [], "古い止まりを「いま止まった」と言った")

    def test_wait_stages_15_and_60_once_each(self):
        mem, _ = office.secretary_nudges(None, [self.emp()])
        mem, out = office.secretary_nudges(mem, [self.emp(question="どっち？", age=14 * 60)])
        self.assertEqual(out, [], "15 分前に鳴らした")
        mem, out = office.secretary_nudges(mem, [self.emp(question="どっち？", age=15 * 60)])
        self.assertEqual(len(out), 1)
        self.assertIn("15", out[0][0])
        self.assertEqual(out[0][1], "どっち？")
        mem, out = office.secretary_nudges(mem, [self.emp(question="どっち？", age=40 * 60)])
        self.assertEqual(out, [], "同じ段で 2 度鳴らした")
        mem, out = office.secretary_nudges(mem, [self.emp(ask={"tool": "Bash", "kind": "permission", "min": 61})])
        self.assertEqual(len(out), 1, "60 分の段で鳴らない")
        self.assertIn("Bash", out[0][1])
        mem, out = office.secretary_nudges(mem, [self.emp()])                    # 答えた＝記憶を消す
        self.assertEqual(mem, {})
        mem, out = office.secretary_nudges(mem, [self.emp(approvalMin=16)])
        self.assertEqual(len(out), 1, "次の要求の 15 分で鳴らない")

    def test_name_order_and_gone_sessions_and_external(self):
        mem, _ = office.secretary_nudges(None, [self.emp("a"), self.emp("b")])
        mem, out = office.secretary_nudges(mem, [self.emp("a", aiTitle="請求書の住所の直し", approvalMin=20),
                                                 self.emp("x", external=True, approvalMin=99)])
        self.assertEqual(len(out), 1)
        self.assertIn("請求書の住所の直し", out[0][0])
        self.assertEqual(set(mem), {"a"}, "居なくなった人の記憶が残った")


class TestAttentionDiff(unittest.TestCase):
    def test_new_attention_is_reported_once(self):
        roster = [
            {"projectId": "p1", "disp": "ブログ編集部", "question": "どっち？"},
            {"projectId": "p2", "disp": "制作本部", "approvalMin": 3},
            {"projectId": "p3", "disp": "平常運転", "approvalMin": 0},
        ]
        new, ids = office.attention_diff(set(), roster)
        # R53.2: 通知本文に質問プレビューを載せるため dict で返す
        self.assertEqual(sorted(i["disp"] for i in new), ["ブログ編集部", "制作本部"])
        by = {i["disp"]: i for i in new}
        self.assertEqual(by["ブログ編集部"]["question"], "どっち？")
        self.assertEqual(by["制作本部"]["approvalMin"], 3)
        self.assertEqual(ids, {"p1", "p2"})
        # 2回目は同じ集合＝新規なし（連打しない）
        new2, ids2 = office.attention_diff(ids, roster)
        self.assertEqual(new2, [])
        self.assertEqual(ids2, ids)

    def test_resolved_then_reappears_fires_again(self):
        r1 = [{"projectId": "p1", "disp": "A", "question": "q"}]
        _, ids = office.attention_diff(set(), r1)
        _, ids = office.attention_diff(ids, [])          # 解消
        new, _ = office.attention_diff(ids, r1)          # 再発
        self.assertEqual([i["disp"] for i in new], ["A"])

    def test_empty_roster_is_safe(self):
        new, ids = office.attention_diff(None, None)
        self.assertEqual((new, ids), ([], set()))


class TestDailyReport(unittest.TestCase):
    def test_report_contains_real_numbers_only(self):
        office_json = {
            "roster": [
                {"disp": "A", "work": {"counts": {"completed": 5}}},
                {"disp": "B", "work": None},
            ],
            "history": [{"text": "x"}, {"text": "y"}],
            "tasks": {"completed": 7, "inProgress": 1, "pending": 0},
        }
        title, body, md = office.build_daily_report(office_json, "2026-07-30")
        self.assertIn("完了7件", body)
        self.assertIn("2プロジェクト", body)
        self.assertIn("- 完了タスク: 7", md)
        self.assertIn("- 最多完了: A (5件)", md)
        self.assertIn("2026-07-30", md)

    def test_report_without_work_counts(self):
        title, body, md = office.build_daily_report(
            {"roster": [], "history": [], "tasks": {}}, "2026-01-01")
        self.assertIn("完了0件", body)
        self.assertNotIn("最多完了", md)


class TestAttnTrack(unittest.TestCase):
    """R54: ❗滞在時間トラッキング（純関数）と日報への反映。"""

    def test_track_and_resolve_durations(self):
        r_attn = [{"projectId": "p1", "disp": "A", "question": "q"},
                  {"projectId": "p2", "disp": "B", "approvalMin": 2}]
        seen, resolved = office._attn_track({}, r_attn, 1000.0)
        self.assertEqual((seen, resolved), ({"p1": 1000.0, "p2": 1000.0}, []))
        # 継続中は初見時刻を保つ・p2だけ解消→待たせ秒が出る
        seen, resolved = office._attn_track(
            seen, [{"projectId": "p1", "disp": "A", "question": "q"}], 1300.0)
        self.assertEqual(seen, {"p1": 1000.0})
        self.assertEqual(resolved, [300.0])
        # 全解消
        seen, resolved = office._attn_track(seen, [], 1600.0)
        self.assertEqual((seen, resolved), ({}, [600.0]))
        # 空入力で落ちない
        self.assertEqual(office._attn_track(None, None, 1.0), ({}, []))

    def test_report_includes_answered_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig = office.DAILY_DIR
            office.DAILY_DIR = Path(tmp)
            try:
                office._append_daily_stats([120.0, 240.0], "2026-08-01")
                office._append_daily_stats([60.0], "2026-08-01")   # 追記で積む
                _t, body, md = office.build_daily_report(
                    {"roster": [], "history": [], "tasks": {}}, "2026-08-01")
                self.assertIn("- 答えた❗: 3 件（平均待たせ 2分）", md)
                self.assertIn("❗応答3件", body)
                # stats が無い日は行自体を出さない（嘘のメトリクス禁止）
                _t2, body2, md2 = office.build_daily_report(
                    {"roster": [], "history": [], "tasks": {}}, "2026-08-02")
                self.assertNotIn("答えた❗", md2)
            finally:
                office.DAILY_DIR = orig


class TestNotifyFake(unittest.TestCase):
    def test_fake_notify_appends_to_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "notify.log"
            # 終わったら元の値へ戻す（消すと、import の時に同じ変数を置いた別のテスト＝test_hire の入社通知の設定まで消え、
            # このテストの後に回る並びで test_hire が落ちた）
            with patch.dict(os.environ, {"OFFICE_FAKE_NOTIFY": str(marker)}):
                office.notify_mac("タイトル", "本文です")
                office.notify_mac("二通目", "x")
            lines = marker.read_text(encoding="utf-8").strip().split("\n")
            self.assertEqual(len(lines), 2)
            self.assertIn("タイトル\t本文です", lines[0])


class _FixedToday(date):
    """時間軸の「今日」を試験の日に固定する（today() だけを差し替える・ほかは date のまま）。"""
    @classmethod
    def today(cls):
        return cls(2026, 9, 7)


class TestNotificationV2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.enterContext(patch.object(office, "_HOME", self.home))
        self.enterContext(patch.object(office, "DAILY_DIR", self.home / "daily"))
        self.enterContext(patch.dict(os.environ, {"OFFICE_TIMELINE": "1"}))
        self.lang = self.enterContext(patch.object(office, "office_lang", return_value="ja"))
        self.now = datetime(2026, 9, 7, 8, 30).timestamp()
        self.seen = datetime(2026, 9, 6, 18).timestamp()
        self.timeline = office.office_timeline
        # 時間軸は「今日から 90 日より古い行」を受け取らない・捨てる（server/office_timeline.py の hook・_prune）。この組は 2026-09 の
        # 固定の日付で書く＝本物の今日で数えると、2026-12-06（91 日目）から行が捨てられて試験だけが落ちる（時限の赤）。
        # 時間軸の「今日」をこの組の日（2026-09-07）に固定する。
        self.enterContext(patch.object(self.timeline, "date", _FixedToday))
        self.timeline.mark_seen(self.home, self.seen)
        self.db = self.timeline._connect(self.home / self.timeline.DB_FILE)
        self.addCleanup(self.db.close)
        self.roster = [{"projectId": "p1", "disp": "works 6号", "approvalMin": 420,
                        "ask": {"kind": "permission", "tool": "Bash", "ts": self.now - 420 * 60},
                        "question": "PRIVATE_QUESTION"}]

    def event(self, ev, ts, **extra):
        self.timeline._event(self.db, {"sid": "session-a", "ts": ts, "ev": ev, **extra})
        self.db.commit()
        self.timeline._READ_CACHE.clear()

    # R143-S1a-3: 08:30 の朝のまとめ（build_morning_report＝tasksDone と /api/seen の since）の表は撤去した。朝の通知の表は
    # tests/test_boss_core.py（ScheduleTest・MorningTextTest・TickTest）と下の BossWatchTest（_watch_once を通した 1 往復）。

    def test_auto_permission_request_is_not_a_confirmed_wait(self):
        """自動で通った許可（PermissionRequest の直後に道具が走る）は「確かめた待ち」の span にしない（時間軸の決まり・朝の通知とは別）。"""
        writer = self.timeline._Timeline(self.home)
        ts = self.seen + 60
        for index, (ev, offset) in enumerate([
                ("PermissionRequest", 0), ("PreToolUse", 0.2), ("PostToolUse", 0.3)]):
            writer.hook(self.db, {"v": 1, "sid": "session-a", "ev": ev,
                                  "ts": ts + offset, "tool": "Bash"}, str(index))
        writer.states(self.db, [{"sid": "session-a", "vendor": "claude",
                                "state": "working", "attention": False}], ts + 1)
        self.db.commit()
        self.assertEqual(self.db.execute("SELECT label FROM spans WHERE kind='ask'").fetchall(),
                         [("attention",)])

    def test_daily_golden_ja_en_and_level_omission(self):
        today = {"available": True, "totals": {"asksAnswered": 12, "medianWaitSec": 360,
                                               "tasksDone": 5, "activeMin": 180}}
        yesterday = {"available": True, "totals": {"asksAnswered": 2, "medianWaitSec": 4500}}
        snapshot = {"roster": [dict(self.roster[0], projectId=f"p{i}") if i < 2
                                else {"projectId": f"p{i}"} for i in range(9)],
                    "generatedAt": self.now, "growth": {"office": {"level": 8}}}
        with patch.object(office, "_notification_digest", side_effect=lambda day: (
                today if day == "2026-09-07" else yesterday)), \
                patch.object(self.timeline, "growth_json", return_value={"office": {"level": 7}}):
            self.assertEqual(office.build_daily_report(snapshot, "2026-09-07")[1],
                             "🏢 今日のオフィス — ❗12件に答えた（中央値 6分・昨日 75分）"
                             " · ✅5件 · 稼働 9 · Lv.7→8 · 止まったまま帰る子: 2体")
            self.lang.return_value = "en"
            self.assertEqual(office.build_daily_report(snapshot, "2026-09-07")[1],
                             "🏢 Today's office — Answered ❗12 (median 6 min; yesterday 75 min)"
                             " · ✅5 completed · Active 9 · Lv.7→8 · Still waiting at closing: 2")
            snapshot.update(roster=[], growth={"office": {"level": 7}})
            body = office.build_daily_report(snapshot, "2026-09-07")[1]
            self.assertNotIn("Lv.", body)
            self.assertNotIn("Still waiting", body)

    def test_no_yesterday_median_when_unobserved(self):
        digest = {"available": True, "totals": {"asksAnswered": 0, "tasksDone": 0}}
        with patch.object(office, "_notification_digest", side_effect=[digest, None]), \
                patch.object(self.timeline, "growth_json", side_effect=OSError):
            body = office.build_daily_report({}, "2026-09-07")[1]
        self.assertNotIn("昨日", body)
        self.assertNotIn("Lv.", body)
        self.assertNotIn("止まったまま", body)

    def test_level_change_uses_cumulative_history_not_daily_xp(self):
        for index in range(9):
            self.event("TaskCompleted", self.seen + index, task=f"previous-{index}")
        for index in range(2):
            self.event("TaskCompleted", self.now - 60 + index, task=f"today-{index}")
        with patch.object(office.time, "time", return_value=self.now):
            body = office.build_daily_report({"generatedAt": self.now}, "2026-09-07")[1]
        self.assertIn("✅2件", body)
        self.assertIn("Lv.0→1", body)   # 90 historical XP + 20 today, not daily level 0.

    def test_native_notification_keeps_full_english_digest(self):
        body = "🏢 Today's office — " + "x" * 150
        # R142-S1-0 見直し 2 回目: 通知は osascript の終了コードを見る（0 以外なら固定の文でもう 1 回）＝差し替えも成功（0）を返す
        with patch.dict(os.environ, {"OFFICE_FAKE_NOTIFY": ""}), \
                patch.object(office.subprocess, "run", return_value=subprocess.CompletedProcess(["osascript"], 0)) as run:
            office.notify_mac("title", body)
        self.assertEqual(run.call_count, 1)
        self.assertIn(body, run.call_args.args[0][2])
        self.assertIn('sound name "Glass"', run.call_args.args[0][2])

    def test_quiet_notification_has_no_sound(self):
        """notify_mac(…, quiet=True)＝音なし（R142-S1-0 ①b と R143-S1a-3 が共有する 1 つの引数）: 本物は sound を付けない・
        偽の通知の行は末尾に「<TAB>quiet」（音ありの行の形は今までどおり）。"""
        with patch.dict(os.environ, {"OFFICE_FAKE_NOTIFY": ""}), \
                patch.object(office.subprocess, "run", return_value=subprocess.CompletedProcess(["osascript"], 0)) as run:
            office.notify_mac("🏢 おはようございます", "本文", quiet=True)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("sound name", run.call_args.args[0][2])
        marker = self.home / "notify.log"
        with patch.dict(os.environ, {"OFFICE_FAKE_NOTIFY": str(marker)}):
            office.notify_mac("題", "音なし", quiet=True)
            office.notify_mac("題", "音あり")
        self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["題\t音なし\tquiet", "題\t音あり"])

    def test_push_golden_permission_question_approval_and_privacy(self):
        source = (Path(__file__).resolve().parents[1] / "relay/src/worker.js").read_text()
        targets = source[source.index("function pushTargets("):source.index("// R5_PUSH_TARGETS_END")]
        push = source[source.index("async function sendAttnPushes("):source.index("// P7: /status push")]
        script = targets + "\n" + push + "\n" + r'''
const assert = require('node:assert/strict');
const sent = [];
async function sendWebPush(sub, payload) { sent.push(payload); return 201; }
(async () => {
  for (const [kind, expected] of [['permission', 'Bash の許可'], ['question', '質問'], ['approval', '承認']]) {
    const entry = { projectId: 'p1', disp: 'works 6号', ask: { kind, tool: 'Bash', title: 'PRIVATE_TITLE' },
      approvalMin: 3, question: 'PRIVATE_QUESTION' };
    const room = { getStatus: async () => ({ json: JSON.stringify({ roster: [entry] }) }) };
    await sendAttnPushes(room, { VAPID_JWK: '{}' }, ['p1'], { p1: { disp: entry.disp, dept: 'works' } },
      [{ k: 'push:test', v: '{}' }], 'https://example.test');
    // R116-S0（意図した変更・本人 2026-10-09「ごちゃごちゃしすぎている」）: 本文は「<名前> · <何を>（<いつから>）」＝絵文字と「を待っています」を外した
    assert.equal(sent.at(-1).body, `works 6号 · ${expected}（3分）`);
    assert.equal(sent.at(-1).title, 'AI Office');
    assert(!JSON.stringify(sent).includes('PRIVATE_'));
  }
  const before = sent.length;
  await sendAttnPushes({}, { VAPID_JWK: '{}' }, ['p2'], { p2: { disp: 'hidden', dept: 'other' } },
    [{ k: 'push:test', v: JSON.stringify({ depts: ['works'] }) }], 'https://example.test');
  assert.equal(sent.length, before);
})().catch(e => { console.error(e); process.exitCode = 1; });
'''
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def push_body(self, entry):
        source = (Path(__file__).resolve().parents[1] / "relay/src/worker.js").read_text()
        targets = source[source.index("function pushTargets("):source.index("// R5_PUSH_TARGETS_END")]
        push = source[source.index("async function sendAttnPushes("):source.index("// P7: /status push")]
        script = targets + "\n" + push + r'''
async function sendWebPush(sub, payload) { console.log(JSON.stringify(payload)); return 201; }
const entry = JSON.parse(process.argv[1]);
const room = { getStatus: async () => ({ json: JSON.stringify({ roster: [entry] }) }) };
sendAttnPushes(room, { VAPID_JWK: '{}' }, ['p1'], { p1: { disp: 'Demo', dept: 'demo' } },
  [{ k: 'push:test', v: '{}' }], 'https://example.test').catch(() => process.exitCode = 1);
'''
        result = subprocess.run(["node", "-e", script, json.dumps(dict(entry, projectId="p1"))],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("PRIVATE_", result.stdout)
        return json.loads(result.stdout)["body"]

    def test_push_says_why_a_session_stopped(self):
        """R102-4: API エラー・利用上限・会話の長さで止まったセッション（err）は「〜で止まっています」。本文は載せない。
        聞かれている事実（ask・質問）の方が強い。"""
        for k, word in (("limit", "利用上限"), ("ctx", "会話の長さの上限"), ("api", "API エラー")):
            self.assertEqual(self.push_body({"state": "waiting", "err": {"k": k, "ago": 30}, "approvalMin": 0}),
                             f"Demo · {word}で止まっています")      # R116-S0: 絵文字を外した（意図した変更）
        self.assertEqual(self.push_body({"state": "waiting", "err": {"k": "api", "ago": 30},
                                         "question": "PRIVATE_Q", "approvalMin": 0}),
                         "Demo · 質問（いま）")      # R116-S0: 0 分は「いま」（「（0分）」を外した・意図した変更）

    def test_no_push_while_someone_is_at_the_mac_and_badge_count(self):
        """R102-5: Mac の前に人がいる（macActive=1）間はスマホを鳴らさない。鳴らすときは n＝あなた待ちの件数（バッジ）。"""
        source = (Path(__file__).resolve().parents[1] / "relay/src/worker.js").read_text()
        targets = source[source.index("function pushTargets("):source.index("// R5_PUSH_TARGETS_END")]
        push = source[source.index("async function sendAttnPushes("):source.index("// P7: /status push")]
        script = targets + "\n" + push + "\n" + (
            "const sent = [];"
            "async function sendWebPush(sub, payload) { sent.push(payload); return 201; }"
            "const entry = { projectId: 'p1', disp: 'Demo', state: 'waiting', approvalMin: 2, ask: { kind: 'permission', tool: 'Bash' } };"
            "const nowMap = { p1: { disp: 'Demo', dept: 'demo' }, p2: { disp: 'B', dept: 'demo' } };"
            "(async () => {"
            "  for (const active of [1, 0, undefined]) {"
            "    const office = { roster: [entry] }; if (active !== undefined) office.macActive = active;"
            "    const room = { getStatus: async () => ({ json: JSON.stringify(office) }) };"
            "    await sendAttnPushes(room, { VAPID_JWK: '{}' }, ['p1'], nowMap, [{ k: 'push:t', v: '{}' }], 'https://x.test');"
            "  }"
            "  console.log(JSON.stringify(sent.map(p => p.n)));"
            "})();")
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [2, 2])      # macActive=1 は 0 通・0 と未設定は 1 通ずつ（n＝2 件）

    def test_attention_set_includes_stopped_sessions_but_not_working_ones(self):
        source = (Path(__file__).resolve().parents[1] / "relay/src/worker.js").read_text()
        fn = source[source.index("function attnDept("):source.index("// 新規❗遷移分")]
        script = fn + "\n" + (
            "const out = computeAttnNow({ roster: ["
            "{ projectId: 'a', disp: 'A', state: 'waiting', err: { k: 'limit', ago: 3 } },"
            "{ projectId: 'b', disp: 'B', state: 'working', err: { k: 'api', ago: 3 } },"
            "{ projectId: 'c', disp: 'C', state: 'waiting', err: { k: 'api', ago: 3 }, minions: 2 },"
            "{ projectId: 'd', disp: 'D', state: 'waiting' }] });"
            "console.log(JSON.stringify(Object.keys(out).sort()));")
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        # minions（15 分以内に更新されたサブエージェントの数・終わった子も数える）では隠さない（別モデルレビュー）
        self.assertEqual(json.loads(result.stdout), ["a", "c"])

    def test_inferred_stuck_counts_for_badge_but_never_rings(self):
        """B1: 掲示（ask）も質問も止まった理由も無く approvalMin だけ＝推測の「止まっている?」（PWA の stuck）は鳴らさない
        （長く走る道具でも立つ推測を「承認を待っています」と呼んでいた）。件数 n（バッジ）には数える。後で掲示が付けば鍵が変わる＝鳴る。"""
        source = (Path(__file__).resolve().parents[1] / "relay/src/worker.js").read_text()
        fn = source[source.index("function attnDept("):source.index("// 新規❗遷移分")]
        targets = source[source.index("function pushTargets("):source.index("// R5_PUSH_TARGETS_END")]
        push = source[source.index("async function sendAttnPushes("):source.index("// P7: /status push")]
        script = fn + "\n" + targets + "\n" + push + "\n" + (
            "const sent = [];"
            "async function sendWebPush(sub, payload) { sent.push(payload); return 201; }"
            "const stuck = { projectId: 'p1', disp: 'Demo', state: 'waiting', approvalMin: 3 };"
            "const asked = { ...stuck, ask: { kind: 'permission', tool: 'Bash', min: 2 } };"
            "const busy = { projectId: 'p2', disp: 'B', state: 'waiting', question: 'Q', ask: { kind: 'question', tool: 'AskUserQuestion', min: 7 } };"
            "(async () => {"
            "  const out = []; let prev = {};"
            "  for (const roster of [[stuck, busy], [asked, busy]]) {"
            "    const now = computeAttnNow({ roster, setup: { approvalWired: WIRED } }), newly = Object.keys(now).filter(k => !(k in prev)); prev = now;"
            "    const room = { getStatus: async () => ({ json: JSON.stringify({ roster }) }) };"
            "    const n0 = sent.length;"
            "    await sendAttnPushes(room, { VAPID_JWK: '{}' }, newly, now, [{ k: 'push:t', v: '{}' }], 'https://x.test');"
            "    out.push({ keys: Object.keys(now).sort(), bodies: sent.slice(n0).map(p => p.body), n: sent.slice(n0).map(p => p.n) });"
            "  }"
            "  console.log(JSON.stringify(out));"
            "})();")
        result = subprocess.run(["node", "-e", "const WIRED = true;" + script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = json.loads(result.stdout)
        # 承認フックが未配線の Mac では、推測が本物の許可ダイアログの唯一の信号＝従来どおり鳴らす（別モデルレビュー）
        unwired = subprocess.run(["node", "-e", "const WIRED = false;" + script], capture_output=True, text=True, timeout=10)
        self.assertEqual(unwired.returncode, 0, unwired.stderr)
        u_first, _u = json.loads(unwired.stdout)
        self.assertEqual(u_first["keys"], ["p1", "p2"])
        self.assertTrue(u_first["bodies"] and "Demo" in u_first["bodies"][0], u_first)   # 推測の人も鳴る（まとめて 1 通）
        self.assertEqual(first["keys"], ["p1#stuck", "p2"])                      # 推測は別の鍵
        self.assertEqual(first["bodies"], ["B · 質問（7分）"])      # 鳴るのは質問だけ・分は ask.min（R116-S0 の形）
        self.assertEqual(first["n"], [2])                                        # バッジには stuck も数える
        self.assertEqual(second["keys"], ["p1", "p2"])                           # 掲示が付けば鍵が変わる＝新しい遷移
        self.assertEqual(second["bodies"], ["Demo · Bash の許可（2分）"])

    def test_push_legacy_question_without_ask_is_classified_as_question(self):
        self.assertEqual(self.push_body({"question": "PRIVATE_QUESTION", "approvalMin": 0}),
                         "Demo · 質問（いま）")      # R116-S0: 0 分は「いま」（「（0分）」を外した・意図した変更）

    def test_push_question_minutes_through_parser_grouping_and_redaction(self):
        import relay_agent
        path = self.home / "session-question.jsonl"
        path.write_text(json.dumps({"type": "assistant", "cwd": "/demo", "message": {
            "role": "assistant", "content": [{"type": "tool_use", "id": "question-1",
                "name": "AskUserQuestion", "input": {"questions": [{"question": "PRIVATE_QUESTION"}]}}]
        }}) + "\n")
        os.utime(path, (self.now - 7 * 60, self.now - 7 * 60))
        for ask in (None, {"kind": "question", "tool": "AskUserQuestion", "title": "PRIVATE_TITLE",
                           "options": [], "ts": self.now - 7 * 60}):
            with self.subTest(hooked=bool(ask)), patch.object(office, "pending_approval", return_value=ask):
                questioner = office.parse_session(path, self.now)
                self.assertEqual(questioner["approvalMin"], 0)
                self.assertTrue(questioner["question"])
                entries = [questioner, {"session": "peer", "cwd": "/demo", "state": "working", "age": 1}]
                project = office.group_by_project(entries)[0]
                for entry in (questioner, project):
                    relay_agent._redact_entry_for_relay(entry)
                    self.assertEqual(self.push_body(entry), "Demo · 質問（7分）")

    def test_push_exit_plan_mode_is_plan_approval_not_question(self):
        """R99-P4 第 E 波: 計画の承認（ExitPlanMode）はフックが kind=question で掲示する。Worker が kind だけ見て
        『質問を待っています』と呼ぶと、PWA の 4 面（ドック・シート・リスト・ログ＝『計画の承認』）と食い違い、
        通知から『答えれば進む』と読める（中継の回答は deny＝計画の差し戻しにしかならない・不変条件 7）。
        入力は中継へ出る形（_redact_entry_for_relay の後＝ask は tool と kind だけ）。分は質問と同じく age から。"""
        import relay_agent
        entry = {"session": "plan-1", "disp": "Demo", "state": "waiting", "age": 5 * 60,
                 "question": "PRIVATE_QUESTION",
                 "ask": {"kind": "question", "tool": "ExitPlanMode", "title": "PRIVATE_TITLE"}}
        relay_agent._redact_entry_for_relay(entry)
        self.assertEqual(entry["ask"], {"tool": "ExitPlanMode", "kind": "question", "remote": 0})   # R100-1b: remote（0/1）
        self.assertEqual(self.push_body(entry), "Demo · 計画の承認（5分）")
        # 同じ kind=question でも AskUserQuestion は『質問』のまま（ExitPlanMode の分岐が広すぎない）
        entry = dict(entry, ask={"kind": "question", "tool": "AskUserQuestion"})
        self.assertEqual(self.push_body(entry), "Demo · 質問（5分）")


class BossWatchTest(unittest.TestCase):
    """R143-S1a-3: ボスの tick は _watch_once の最後・独立の try/except（例外で見回りを止めない・前の知らせと日報を巻き込まない）・
    日報の冒頭にボスの文・_watch_once を通した朝の通知（07:00 より前は音なし・1 回・OFFICE_BOSS=0 で出ない）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="boss_watch_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.notify = self.home / "notify.log"
        self.enterContext(patch.object(office, "_HOME", self.home))
        self.enterContext(patch.object(office, "DAILY_DIR", self.home / "daily"))
        self.enterContext(patch.object(office, "office_lang", return_value="ja"))
        (self.home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"OFFICE_HOME": str(self.home), "OFFICE_FAKE_NOTIFY": str(self.notify),
                                                  "OFFICE_CONFIG": str(self.home / "office_config.json"),
                                                  "OFFICE_TIMELINE": "1", "OFFICE_NUDGES": "0"}))
        os.environ.pop("OFFICE_BOSS", None)
        office.office_boss.detach()
        self.addCleanup(office.office_boss.detach)

    def notes(self):
        return self.notify.read_text(encoding="utf-8").splitlines() if self.notify.exists() else []

    def test_tick_is_the_last_statement_and_isolated(self):
        """AST: _watch_once の最後の文は、ボスの tick を呼ぶ try（except Exception）＝前に置く・try を外す変異はここで赤。"""
        body = ast.parse(inspect.getsource(office._watch_once)).body[0].body
        last = body[-1]
        self.assertIsInstance(last, ast.Try, "_watch_once の最後が try でない（tick が最後でない・独立の try/except でない）")
        calls = [n for st in last.body for n in ast.walk(st)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "tick"]
        self.assertEqual(len(calls), 1, "最後の try の中に tick が無い")
        self.assertTrue(any(isinstance(h.type, ast.Name) and h.type.id == "Exception" for h in last.handlers))
        others = [n for st in body[:-1] for n in ast.walk(st) if isinstance(n, ast.Attribute) and n.attr == "tick"]
        self.assertEqual(others, [], "tick を最後の try より前でも呼んでいる")

    def test_tick_failure_does_not_stop_the_watch(self):
        """tick が例外を出しても _watch_once は止まらない・同じ周の日報は出る・ログは固定の理由と例外の種類だけ。"""
        secret = "PRIVATE_BODY_TEXT"
        with patch.object(office, "office_json", return_value={"roster": [], "employees": []}), \
                patch.object(office.office_boss, "tick", side_effect=RuntimeError(secret)), \
                patch.object(office.office_boss, "daily_prose", return_value=[]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            office._watch_once(office._watch_state(), now_local=datetime(2026, 11, 21, 18, 30))
        self.assertTrue((self.home / "daily" / "2026-11-21.md").exists(), "tick の例外で日報が飛んだ")
        self.assertEqual(len(self.notes()), 1)
        self.assertIn("boss-tick RuntimeError", err.getvalue())
        self.assertNotIn(secret, err.getvalue())

    def test_tick_runs_after_the_other_notifications(self):
        """順: ❗ の知らせ・日報の後に tick（ボスの例外が前の知らせを巻き込まない形）。"""
        order = []
        roster = [{"projectId": "p1", "disp": "制作", "question": "どっち？"}]
        with patch.object(office, "office_json", return_value={"roster": roster, "employees": []}), \
                patch.object(office, "notify_mac", side_effect=lambda *a, **k: order.append(a[0])), \
                patch.object(office.office_boss, "daily_prose", return_value=[]), \
                patch.object(office.office_boss, "tick", side_effect=lambda *a: order.append("tick")):
            office._watch_once(office._watch_state(), now_local=datetime(2026, 11, 21, 18, 30))
        self.assertEqual(order, ["❗ 制作", "🏢 今日のAIオフィス", "tick"])

    def test_daily_report_starts_with_the_boss_prose(self):
        with patch.object(office, "office_json", return_value={"roster": [], "employees": []}), \
                patch.object(office.office_boss, "daily_prose", return_value=["文の 1。", "文の 2。"]), \
                patch.object(office.office_boss, "tick", return_value=[]):
            office._watch_once(office._watch_state(), now_local=datetime(2026, 11, 21, 18, 30))
        md = (self.home / "daily" / "2026-11-21.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(md[:5], ["# AIオフィス日報 2026-11-21", "", "文の 1。", "文の 2。", ""])

    def test_morning_through_watch_once(self):
        """_watch_once を通した朝: 設定の 05:30・05:40 の周で件数だけの通知（音なし）を 1 回・次の周は出ない・
        OFFICE_BOSS=0 の朝は出ない。名前・問いの文は通知に載らない。"""
        (self.home / "office_config.json").write_text(json.dumps({"projects": {}, "boss": {"schedule": {"am": "05:30"}}}),
                                                       encoding="utf-8")
        row = {"projectId": "p1", "session": "sess-boss-watch-1", "vendor": "claude", "disp": "PRIVATE_NAME",
               "state": "waiting", "question": "PRIVATE_QUESTION", "attention": True, "age": 120}
        st = office._watch_state()
        st["prev"] = {"p1"}                                  # 前からの ❗＝新しい ❗ の知らせは出ない（朝の通知だけを見る）
        with patch.object(office, "office_json", return_value={"roster": [row], "employees": [row]}):
            office._watch_once(st, now_local=datetime(2026, 11, 21, 5, 40))
            office._watch_once(st, now_local=datetime(2026, 11, 21, 5, 41))
            with patch.dict(os.environ, {"OFFICE_BOSS": "0"}):
                office._watch_once(st, now_local=datetime(2026, 11, 22, 5, 40))
        notes = self.notes()
        self.assertEqual(notes, ["🏢 おはようございます\tおはようございます — 終わった —・止まった 0 本・あなたの番は 1 件。"
                                 "AI オフィスの『ボス』を開く\tquiet"])
        self.assertNotIn("PRIVATE_", "".join(notes))


if __name__ == "__main__":
    unittest.main()
