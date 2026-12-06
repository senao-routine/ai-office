# -*- coding: utf-8 -*-
"""R143-S1a-2: ボスの芯（server/office_boss.py）の表のテスト。契約の正本= docs/boss.md。

  - 枠の門 gate()（純関数）の表: 79・80・94・95・99・100・読めない・古い・週の窓の選び方（5 時間を週と読まない）
  - 常時のまとめ build_brief（純関数）: 数（あなたの番・止まった・作業中・終わった＝証拠の 3 クラス）・並び・上限・8KB 以下・
    本文の断片を持たない・文（prose）の ja／en
  - 裏で作って即返す brief()（注入した時計と同期の作り方で決定的に）: 初回は warming・30 秒は作り直さない・止め方
  - 設定と数える口（閉じた表の値だけ・自由文を受けない）・拒否の数・ファイル（0600／0700・リンクを辿らない）・ログは理由コードだけ
  - R143-S1a-3: 朝の時刻の自動算出の表（データ 0 日・4 日・14 日・早起き・遅起き・丸め・設定）・朝の通知の文（件数だけ・90 字以内）・
    tick（07:00 より前は無音・沈黙・窓の中の最初の巡回で 1 回・作り直しても 1 回・消音の Bot を数えない・夜の控えは短い印だけ・
    朝に再現を書く・最初の発話の数え直しの決まり・OFFICE_BOSS=0 と boss.enabled:false で何もしない）
一時フォルダだけを使う（本物の ~/.claude には触らない）。
"""
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
import office_boss as boss  # noqa: E402

NOW = 1_800_000_000.0
SECRET = "PRIVATE_BODY_TEXT"          # 本文の代わりの印（出力・ファイル・ログに出てはいけない）


def gauge(used, *, minutes=10080, secondary=None, status="ok", resets=NOW + 86400, mtime=NOW - 60):
    """status_board.collect_codex と同じ形の Codex の行（合成）。"""
    return {"id": "codex", "status": status, "usedPercent": used, "resetsAt": resets, "windowMinutes": minutes,
            "secondary": secondary, "sourceMtime": mtime}


class FakeHost:
    """ボスの持ち物の偽物（時計・名簿・返事待ち・枠・設定）。呼ばれた回数を数える。"""

    def __init__(self, home):
        self.clock = NOW
        self.home = Path(home)
        self.calls = {}
        self.config_raw = {}
        self.office_value = {"roster": [], "employees": [], "res": {}}
        self.finished_value = {"ok": True, "why": "", "items": []}
        self.gauge_value = None
        self.block = None                 # threading.Event: 名簿の読みを止めておく（遅い走査の代わり）
        self.threads = []                 # 名簿を読んだスレッド
        self.notes = []                   # notify の呼び出し (題, 本文, 音なし)
        self.notify_error = None          # 例外を入れると notify がそれを投げる（通知の口が落ちた朝）
        self.notify_hook = None           # notify の中で呼ぶ（鳴らす瞬間の状態を見る）
        self.office_hook = None           # 名簿の読みの中で呼ぶ（数を作っている間の別の要求）
        self.speech = {"days": {}, "files": 0, "unreadable": 0}   # session_meta("firstSpeech") の返す値
        self.replay_value = {"ok": True, "why": "", "n": 0, "eligible": 0, "reproduced": 0, "changed": 0,
                             "notHuman": 0, "unknown": 0}
        self.meta = []                    # session_meta の呼び出し (what, now, arg)
        self.human = {"ok": True, "at": None, "files": 0, "unreadable": 0}   # session_meta("humanSince")（例外を入れると投げる）
        self.replies = {}                 # R143-S2a: reply_tail の返す返事の末尾（会話の id → 文・無ければ None）
        self.tails = []                   # reply_tail の呼び出し（会話の id）

    def _count(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1

    def host(self):
        def office():
            self._count("office")
            self.threads.append(threading.get_ident())
            if self.office_hook is not None:
                self.office_hook()
            if self.block is not None:
                self.block.wait(30)
            return self.office_value

        def finished(now, employees):
            self._count("finished")
            return self.finished_value

        def write(update):
            self._count("write")
            self.config_raw = update(dict(self.config_raw))
            return dict(self.config_raw)

        def notify(title, body, quiet=False):
            self._count("notify")
            if self.notify_error is not None:
                raise self.notify_error
            if self.notify_hook is not None:
                self.notify_hook()
            self.notes.append((title, body, quiet))

        def session_meta(what, now, arg):
            self._count("meta-" + what)
            self.meta.append((what, now, arg))
            if what == "firstSpeech":
                return self.speech
            if what == "replay":
                return self.replay_value
            if what == "humanSince":
                if isinstance(self.human, Exception):
                    raise self.human
                return self.human
            raise ValueError("unknown session meta")

        def reply_tail(sid):
            self._count("reply_tail")
            self.tails.append(sid)
            value = self.replies.get(sid)
            if isinstance(value, Exception):
                raise value
            return value

        return {"now": lambda: self.clock, "lang": lambda: "ja", "home": lambda: self.home,
                "config": lambda: dict(self.config_raw), "write_boss_config": write, "office": office,
                "finished": finished, "codex_gauge": lambda now: self.gauge_value, "notify": notify,
                "session_meta": session_meta, "reply_tail": reply_tail}


def row(session, **kw):
    out = {"session": session, "vendor": "claude", "state": "waiting", "kind": "said", "age": 60,
           "approvalMin": 0, "question": False, "attention": False, "title": "", "disp": f"Demo {session[-2:]}",
           "projectId": "0123456789ab"}
    out.update(kw)
    return out


def fin_item(sid, *, ago=600, evidence=None, in_turn=False, name="Demo"):
    return {"sid": sid, "finishedAt": NOW - ago, "inRoster": False, "humanRun": True, "name": name,
            "projectId": "abcdefabcdef", "evidence": evidence, "evidenceInTurn": in_turn, "listening": False}


class _BossState(unittest.TestCase):
    def setUp(self):
        boss.detach()
        boss.invalidate()
        boss._RATE.clear()
        boss._LOGGED.clear()
        for table in (boss._DENIED, boss._DENIED_SAVED):
            for key in table:
                table[key] = 0
        tmp = tempfile.TemporaryDirectory(prefix="boss_core_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.fake = FakeHost(self.home)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("OFFICE_BOSS", None)
        os.environ.pop("OFFICE_BOSS_AI", None)
        self.addCleanup(boss.detach)

    def attach_sync(self):
        self.host = self.fake.host()
        boss.attach(self.host, spawn=lambda fn: fn())


# ── 枠の門（純関数） ─────────────────────────────────────────────────────────────

class GateTest(unittest.TestCase):
    TABLE = (
        # 使った %, 自動の回, 押したとき
        (79, ("run", ""), ("run", "")),
        (79.99, ("run", ""), ("run", "")),
        (80, ("skip", "quota-high"), ("run", "")),
        (94, ("skip", "quota-high"), ("run", "")),
        (95, ("skip", "quota-high"), ("confirm", "quota-high")),
        (99, ("skip", "quota-high"), ("confirm", "quota-high")),
        (99.999, ("skip", "quota-high"), ("confirm", "quota-high")),
        (100, ("skip", "quota-full"), ("refuse", "quota-full")),
        (130, ("skip", "quota-full"), ("refuse", "quota-full")),
    )

    def decide(self, g, now=NOW, **kw):
        auto, press = boss.gate("auto", g, now, **kw), boss.gate("press", g, now, **kw)
        return (auto["go"], auto["why"]), (press["go"], press["why"])

    def test_thresholds(self):
        for used, auto, press in self.TABLE:
            with self.subTest(used=used):
                self.assertEqual(self.decide(gauge(used)), (auto, press))

    def test_unreadable_skips_auto_and_confirms_press(self):
        cases = {
            "行が無い": None,
            "読めない状態": {**gauge(10), "status": "unavailable"},
            "週の窓が無い（5 時間だけ）": gauge(10, minutes=300),
            "値が欠け": {**gauge(10), "usedPercent": None},
            "値が NaN": gauge(float("nan")),
            "値が真偽": gauge(True),
            "窓の長さが真偽": gauge(10, minutes=True),
            "行が dict でない": ["codex"],
        }
        for label, g in cases.items():
            with self.subTest(label):
                self.assertEqual(self.decide(g), (("skip", "quota-unknown"), ("confirm", "quota-unknown")))
                self.assertIsNone(boss.gate("auto", g, NOW)["pct"])

    def test_old_value_is_a_lower_bound_and_a_past_reset_is_zero(self):
        old = dict(status="stale", mtime=NOW - 7 * 3600)
        self.assertEqual(self.decide(gauge(85, **old)), (("skip", "quota-high"), ("run", "")))
        self.assertEqual(self.decide(gauge(85, resets=NOW - 1, **old)), (("run", ""), ("run", "")))
        self.assertEqual(self.decide(gauge(100, resets=NOW - 1, **old)), (("run", ""), ("run", "")))
        self.assertEqual(boss.gate("auto", gauge(100, resets=NOW - 1, **old), NOW)["pct"], 0)
        self.assertTrue(boss.codex_week(gauge(85, **old), NOW)["old"])

    def test_week_window_is_chosen_like_the_screen(self):
        """5 時間の窓が primary の人で 5 時間を週と読まない（usageRows と同じ: 行そのもの → secondary の順に 10080 の窓）。"""
        five_hour_full = gauge(99, minutes=300, secondary={"usedPercent": 10, "resetsAt": NOW + 3600, "windowMinutes": 10080})
        self.assertEqual(self.decide(five_hour_full), (("run", ""), ("run", "")))
        self.assertEqual(boss.gate("auto", five_hour_full, NOW)["pct"], 10)
        week_first = gauge(97, secondary={"usedPercent": 1, "resetsAt": NOW + 60, "windowMinutes": 300})
        self.assertEqual(self.decide(week_first), (("skip", "quota-high"), ("confirm", "quota-high")))

    def test_credits_and_skip_line(self):
        self.assertEqual(boss.gate("press", gauge(100), NOW, allow_credits=True)["go"], "confirm")
        self.assertEqual(boss.gate("auto", gauge(100), NOW, allow_credits=True)["go"], "skip")
        self.assertEqual(boss.gate("auto", gauge(75), NOW, skip_pct=70)["go"], "skip")
        self.assertEqual(boss.gate("auto", gauge(85), NOW, skip_pct=90)["go"], "run")
        for bad in (75, 80.0, True, "80", None):
            with self.subTest(skip=bad), self.assertRaises(ValueError):
                boss.gate("auto", gauge(10), NOW, skip_pct=bad)
        with self.assertRaises(ValueError):
            boss.gate("tick", gauge(10), NOW)

    def test_display_pct_does_not_cross_the_lines_by_rounding(self):
        self.assertEqual(boss.codex_week(gauge(79.6), NOW)["pct"], 79)
        self.assertEqual(boss.codex_week(gauge(99.6), NOW)["pct"], 99)
        self.assertEqual(boss.codex_week(gauge(80.4), NOW)["pct"], 80)
        self.assertFalse(boss.codex_week(gauge(10), NOW)["stale"])
        self.assertTrue(boss.codex_week(gauge(10, mtime=NOW - 901), NOW)["stale"])


# ── 常時のまとめ（純関数） ─────────────────────────────────────────────────────────

class BuildBriefTest(unittest.TestCase):
    def materials(self, **kw):
        roster = [
            row("s-plan-01", attention=True, approvalMin=3, ask={"tool": "ExitPlanMode", "kind": "permission", "min": 3}),
            row("s-perm-02", attention=True, approvalMin=20, ask={"tool": "Bash", "kind": "permission", "min": 20},
                title="Long wait"),
            row("s-ques-03", attention=True, question=True, age=7260, ask={"tool": "AskUserQuestion", "kind": "question"}),
            row("s-stuk-04", attention=True, approvalMin=2),
            row("s-lim--05", err={"k": "limit", "ago": 300}),
            row("s-api--06", err={"k": "api", "ago": 30}),
            row("s-work-07", state="working", err={"k": "api", "ago": 5}),       # 作業中＝止まったに数えない
            row("s-idle-08"),
            row("s-err?-09", err={"k": "weird", "ago": 5}),                       # 知らない理由は数えない
        ]
        items = [fin_item("f-fail-0001", evidence={"kind": "failed", "ago": 100}, in_turn=False),
                 fin_item("f-none-0002", evidence={"kind": "committed", "ago": 4000}, in_turn=False),
                 fin_item("f-none-0003", evidence=None, in_turn=None),
                 fin_item("f-prof-0004", evidence={"kind": "tested", "ago": 50}, in_turn=True)]
        out = {"config": {}, "lang": "ja", "office": {"roster": roster, "employees": [], "res": {"sevenDay": 83, "staleSec": 30}},
               "finished": {"ok": True, "why": "", "items": items}, "gauge": gauge(42)}
        out.update(kw)
        return out

    def test_counts_lists_and_order(self):
        b = boss.build_brief(self.materials(), NOW)
        self.assertEqual((b["v"], b["ok"], b["at"], b["lang"]), (1, True, int(NOW), "ja"))
        self.assertEqual(b["schedule"], {"am": "07:00", "amFrom": "default", "days": 0, "median": None, "pm": "19:30",
                                         "amWhy": "最初の発話の記録が 0 日分（5 日に満たない）なので 07:00"})
        self.assertEqual(b["counts"], {"waiting": 4, "stopped": 2, "working": 1, "finished": 4, "failed": 1,
                                       "noProof": 2, "noProofEarlier": 1, "proof": 1, "newFinished": None})
        # 並び: 15 分を超えた許可待ち → 問い → ほか（許可待ちの分が長い順）
        self.assertEqual([w["sidHead"] for w in b["waiting"]], ["s-perm-0", "s-ques-0", "s-plan-0", "s-stuk-0"])
        self.assertEqual([w["kind"] for w in b["waiting"]], ["perm", "question", "plan", "stuck"])
        self.assertEqual([w["waitSec"] for w in b["waiting"]], [1200, 7260, 180, 120])
        self.assertEqual([(s["k"], s["agoSec"]) for s in b["stopped"]], [("api", 30), ("limit", 300)])
        fin = b["finished"]
        self.assertEqual((fin["ok"], fin["why"], fin["more"]), (True, "", 0))
        self.assertEqual([[i["sidHead"] for i in fin[k]] for k in ("failed", "noProof", "proof")],
                         [["f-fail-0"], ["f-none-0", "f-none-0"], ["f-prof-0"]])
        self.assertEqual(b["quota"], {"claude": {"pct": 83, "resetsAt": None, "stale": False},
                                      "codex": {"pct": 42, "resetsAt": int(NOW + 86400), "stale": False}})
        self.assertEqual(b["ai"], {"enabled": False, "available": False, "reason": "off", "running": False, "last": None})

    def test_prose_ja_and_en(self):
        b = boss.build_brief(self.materials(), NOW)
        self.assertEqual(b["prose"], [
            "返事を待っている人（終わった）は 4 本（このターンの証拠あり 1・なし 2〔うち前のターンにあり 1〕・失敗 1）。",
            "止まった人は 2 本（API エラー 1・利用上限 1）。",
            "あなたの番は 4 件で、いちばん長い待ちは 2時間1分です。Claude の週の枠が 83% です。重い作業は戻ってから、または Codex へ。"])
        en = boss.build_brief(self.materials(lang="en"), NOW)["prose"]
        self.assertEqual(en[0], "4 finished and waiting for your reply (proof this turn 1 · none 2 "
                                "[1 had proof in an earlier turn] · failed 1).")
        self.assertEqual(en[1], "2 stopped (API error 1 · usage limit 1).")
        self.assertTrue(en[2].startswith("4 waiting for you; the longest has waited 2h1m. Claude's weekly quota is at 83%."))
        quiet = boss.build_brief(self.materials(office={"roster": [], "employees": [], "res": {}},
                                                finished={"ok": True, "why": "", "items": []}), NOW)
        self.assertEqual(quiet["prose"], ["返事を待っている人（終わった）はいません。", "あなたの番はありません。"])

    def test_unreadable_finished_and_office_are_not_zero(self):
        for why in ("no-hook", "timeline-off", "db-busy", "error"):
            with self.subTest(why):
                b = boss.build_brief(self.materials(finished={"ok": False, "why": why, "items": []}), NOW)
                self.assertEqual((b["finished"]["ok"], b["finished"]["why"]), (False, why))
                self.assertIsNone(b["counts"]["finished"])
                self.assertTrue(b["prose"][0].startswith("終わった人は読めませんでした（"))
        b = boss.build_brief(self.materials(finished=None, office=None, gauge=None), NOW)
        self.assertEqual((b["finished"]["why"], b["counts"]["waiting"], b["counts"]["stopped"]), ("error", None, None))
        self.assertEqual(b["quota"], {"claude": None, "codex": None})
        self.assertEqual(b["prose"], ["終わった人は読めませんでした（読み取りの失敗）。"])
        odd = boss.build_brief(self.materials(finished={"ok": False, "why": "<script>", "items": []}), NOW)
        self.assertEqual(odd["finished"]["why"], "error")            # 知らない理由は固定の語へ
        capped = boss.build_brief(self.materials(finished={"ok": True, "why": "capped", "items": []}), NOW)
        self.assertEqual(capped["finished"]["why"], "capped")

    def test_evidence_classes(self):
        cases = (({"kind": "failed", "ago": 1}, True, "failed"), ({"kind": "failed", "ago": 1}, False, "failed"),
                 ({"kind": "tested", "ago": 1}, True, "proof"), ({"kind": "committed", "ago": 1}, False, "noProof"),
                 (None, None, "noProof"), (None, False, "noProof"), (None, True, "proof"))
        for evidence, in_turn, expected in cases:
            with self.subTest(evidence=evidence, in_turn=in_turn):
                self.assertEqual(boss.evidence_class({"evidence": evidence, "evidenceInTurn": in_turn}), expected)

    def test_lists_are_capped_and_the_brief_stays_small(self):
        long = "長い名前" * 20 + "‮​\x07"
        roster = [row(f"wait-{n:04d}-xxxxxxxx", attention=True, approvalMin=n + 1, title=long) for n in range(9)]
        roster += [row(f"stop-{n:04d}-xxxxxxxx", err={"k": "limit", "ago": n}, title=long) for n in range(9)]
        items = [fin_item(f"fin-{n:04d}-xxxxxxxx", evidence={"kind": k, "ago": 1}, in_turn=k == "tested", name=long)
                 for n in range(8) for k in ("failed", "committed", "tested")]
        b = boss.build_brief(self.materials(office={"roster": roster, "employees": [], "res": {"sevenDay": 99}},
                                            finished={"ok": True, "why": "", "items": items}), NOW)
        self.assertEqual((len(b["waiting"]), len(b["stopped"])), (5, 5))
        self.assertEqual([len(b["finished"][k]) for k in ("failed", "noProof", "proof")], [5, 5, 5])
        self.assertEqual(b["finished"]["more"], 9)
        self.assertEqual((b["counts"]["waiting"], b["counts"]["stopped"], b["counts"]["finished"]), (9, 9, 24))
        name = b["waiting"][0]["name"]
        self.assertEqual(len(name), boss.NAME_MAX)
        self.assertTrue(name.endswith("…"))
        self.assertFalse(any(ch in name for ch in "‮​\x07"))
        size = len(json.dumps(b, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(size, 8192, size)

    def test_no_body_or_full_ids_in_the_brief(self):
        """名簿に本文や長い id が混ざっていても、まとめは決まった鍵だけを写す（本文・パス・会話の id の全体を持たない）。"""
        sid = "8f0c2d4e-1111-4222-8333-944455556666"
        roster = [row(sid, attention=True, question=SECRET, lastSaid=SECRET, lastOrder=SECRET, cwd="/demo-home/" + SECRET,
                      feed=[SECRET], target=SECRET, ask={"tool": "Bash", "kind": "permission", "title": SECRET, "min": 1},
                      projectId=sid)]
        items = [dict(fin_item(sid), lastSaid=SECRET, cwd="/demo-home/" + SECRET)]
        b = boss.build_brief(self.materials(office={"roster": roster, "employees": [], "res": {}},
                                            finished={"ok": True, "why": "", "items": items}), NOW)
        text = json.dumps(b, ensure_ascii=False)
        for fragment in (SECRET, sid, "/demo-home/"):
            self.assertNotIn(fragment, text)
        self.assertEqual(set(b["waiting"][0]), {"name", "kind", "waitSec", "sidHead", "projectId"})
        self.assertEqual(set(b["finished"]["noProof"][0]),
                         {"name", "sidHead", "projectId", "finishedAt", "inRoster", "listening", "evidence", "evidenceInTurn"})
        self.assertEqual(b["waiting"][0]["projectId"], "")                     # 12 桁の印でなければ写さない
        self.assertEqual(set(b), {"v", "ok", "at", "lang", "counts", "waiting", "stopped", "finished", "quota",
                                  "schedule", "ai", "prose"})

    def test_ai_reason(self):
        self.assertEqual(boss.build_brief(self.materials(config={"ai": True}), NOW)["ai"]["reason"], "no-consent")
        with mock.patch.dict(os.environ, {"OFFICE_BOSS_AI": "0"}):
            ai = boss.build_brief(self.materials(config={"ai": True}), NOW)["ai"]
        self.assertEqual((ai["enabled"], ai["reason"]), (False, "env-off"))

    def test_wait_word(self):
        self.assertEqual([boss.wait_word(m) for m in (0, 0.9, 6, 59, 60, 65, 120)],
                         ["いま", "いま", "6分", "59分", "1時間", "1時間5分", "2時間"])
        self.assertEqual([boss.wait_word(m, "en") for m in (0, 6, 65)], ["now", "6m", "1h5m"])


# ── 裏で作って即返す（注入した時計と同期の作り方） ──────────────────────────────────────

class BriefCacheTest(_BossState):
    def test_first_call_warms_then_holds_thirty_seconds(self):
        self.attach_sync()
        first = boss.brief()
        self.assertEqual((first["ok"], first["why"]), (False, "warming"))
        second = boss.brief()
        self.assertTrue(second["ok"])
        self.assertEqual(self.fake.calls, {"office": 1, "finished": 1})
        self.fake.clock += 29.9
        self.assertIs(boss.brief(), second)                                     # 30 秒は作り直さない
        self.assertEqual(self.fake.calls["office"], 1)
        self.fake.clock += 0.1
        self.assertIs(boss.brief(), second)                                     # 古い値を即返し、裏で作り直す
        self.assertEqual(self.fake.calls["office"], 2)
        third = boss.brief()
        self.assertIsNot(third, second)
        self.assertEqual(third["at"], int(NOW + 30))
        self.fake.clock -= 120                                                  # 時計が戻った＝作り直す
        boss.brief()
        self.assertEqual(self.fake.calls["office"], 3)

    def test_request_thread_never_runs_the_scan(self):
        """本物のスレッド: 走査（名簿の読み）が止まっていても brief() はすぐ返る＝呼び手を待たせない。"""
        self.fake.block = threading.Event()
        self.addCleanup(self.fake.block.set)
        boss.attach(self.fake.host())
        started = time.monotonic()
        self.assertEqual(boss.brief()["why"], "warming")
        self.assertEqual(boss.brief()["why"], "warming")                       # 作りかけ＝2 本目を起こさない
        self.assertLess(time.monotonic() - started, 20.0)                      # 走査（最大 30 秒止まる）を待っていない
        self.fake.block.set()
        deadline = time.monotonic() + 30
        while not boss.brief()["ok"]:
            self.assertLess(time.monotonic(), deadline, "裏のまとめが終わらない")
            time.sleep(0.02)
        self.assertEqual(self.fake.calls["office"], 1)
        self.assertNotIn(threading.get_ident(), self.fake.threads)              # 名簿を読んだのは要求のスレッドではない

    def test_stops(self):
        self.attach_sync()
        with mock.patch.dict(os.environ, {"OFFICE_BOSS": "0"}):
            self.assertEqual(boss.brief(), {"v": 1, "ok": False, "disabled": True, "why": "env-off"})
            self.assertEqual(boss.post_event({"ev": "open", "via": "row"})[1]["disabled"], True)
            self.assertEqual(boss.post_config({"enabled": False})[1]["disabled"], True)
        self.assertEqual(self.fake.calls, {})
        self.fake.config_raw = {"enabled": False}
        self.assertEqual(boss.brief()["why"], "off")
        self.assertEqual(boss.post_event({"ev": "open", "via": "row"}), (200, boss._disabled("off")))
        code, out = boss.post_config({"enabled": True})                          # 画面から戻せる
        self.assertEqual((code, out["boss"]["enabled"]), (200, True))
        boss.detach()
        self.assertEqual(boss.brief()["why"], "detached")

    def test_failed_build_is_error_not_zero_and_retries_after_ttl(self):
        self.attach_sync()
        with mock.patch.object(boss, "build_brief", side_effect=RuntimeError(SECRET)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(boss.brief()["why"], "warming")
            self.assertEqual(boss.brief()["why"], "error")
            self.fake.clock += 1
            self.assertEqual(boss.brief()["why"], "error")                     # 失敗の後もすぐには回し直さない
        self.assertNotIn(SECRET, err.getvalue())
        self.assertIn("office_boss: brief-error RuntimeError", err.getvalue())
        self.fake.clock += boss.BRIEF_TTL
        boss.brief()
        self.assertTrue(boss.brief()["ok"])

    def test_materials_failing_one_by_one_still_build(self):
        self.attach_sync()

        def boom(*_args):
            raise OSError(SECRET)

        for key in ("office", "finished", "codex_gauge", "lang"):
            with self.subTest(key):
                host = dict(self.fake.host(), **{key: boom})
                boss.attach(host, spawn=lambda fn: fn())
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    boss.brief()
                    b = boss.brief()
                self.assertTrue(b["ok"])
                self.assertNotIn(SECRET, json.dumps(b, ensure_ascii=False) + err.getvalue())
                boss._LOGGED.clear()

    def test_invalidate_during_a_build_discards_its_result(self):
        self.attach_sync()
        boss.brief()
        held = boss.brief()
        jobs = []
        boss.attach(self.host, spawn=jobs.append)                              # 裏の仕事を溜めて手で回す
        self.fake.clock += 60
        boss.brief()
        self.assertEqual(len(jobs), 1)
        boss.invalidate()                                                       # 作りかけの間に設定が変わった
        jobs.pop()()
        self.assertEqual(boss.brief()["why"], "warming")                       # 捨てた（付け替えで前の値も無い）
        self.assertEqual(len(jobs), 1)
        jobs.pop()()
        self.assertTrue(boss.brief()["ok"])
        self.assertIsNot(held, boss.brief())

    def test_attach_refuses_a_host_that_is_not_the_closed_set(self):
        host = self.fake.host()
        for label, bad in (("足りない", {k: v for k, v in host.items() if k != "office"}),
                           ("余計な鍵", dict(host, post_instruction=lambda *a: None)),
                           ("呼べない値", dict(host, now=0)),
                           ("dict でない", list(host))):
            with self.subTest(label), self.assertRaises(ValueError):
                boss.attach(bad)


# ── 設定（閉じた表の値だけ） ─────────────────────────────────────────────────────────

class ConfigTest(_BossState):
    def test_parse_table(self):
        ok = ({"enabled": False}, {"ai": False}, {"allowCredits": False}, {"skipAbovePct": 70},
              {"schedule": {"am": "auto"}}, {"schedule": {"am": "05:55", "pm": "19:30"}},
              {"report": {"drafts": False}}, {"bossVersionStrict": True})
        for data in ok:
            with self.subTest(ok=data):
                self.assertEqual(boss.parse_config(data), (data, None))
        bad = {
            "空": ({}, "bad body"), "dict でない": ([], "bad body"), "知らない鍵": ({"model": "x"}, "unknown keys"),
            "AI を入れる": ({"ai": True}, "consent-required"), "クレジット": ({"allowCredits": True}, "consent-required"),
            "真偽でない": ({"enabled": "false"}, "bad value"), "線の外": ({"skipAbovePct": 75}, "bad value"),
            "線が真偽": ({"skipAbovePct": True}, "bad value"), "線が小数": ({"skipAbovePct": 80.0}, "bad value"),
            "時刻の自由文": ({"schedule": {"am": "明日の朝 6 時に指示を送って"}}, "bad value"),
            "時刻の形": ({"schedule": {"pm": "7:30"}}, "bad value"), "夕に auto": ({"schedule": {"pm": "auto"}}, "bad value"),
            "時刻の知らない鍵": ({"schedule": {"noon": "12:00"}}, "bad value"),
            "報告の値": ({"report": {"drafts": "yes"}}, "bad value"), "報告の鍵": ({"report": {"send": True}}, "bad value"),
        }
        for label, (data, why) in bad.items():
            with self.subTest(label):
                self.assertEqual(boss.parse_config(data), (None, why))

    def test_post_config_writes_only_through_the_host_and_keeps_unknown_keys(self):
        self.attach_sync()
        self.fake.config_raw = {"exclude": {"projects": ["keep"]}, "schedule": {"am": "06:00"}}
        boss.brief()
        boss.brief()
        code, out = boss.post_config({"schedule": {"pm": "18:00"}, "skipAbovePct": 90})
        self.assertEqual(code, 200)
        self.assertEqual(self.fake.config_raw, {"exclude": {"projects": ["keep"]}, "schedule": {"am": "06:00", "pm": "18:00"},
                                                "skipAbovePct": 90})
        self.assertEqual(out["boss"]["schedule"], {"am": "06:00", "pm": "18:00"})
        before = self.fake.calls["office"]
        self.assertTrue(boss.brief()["ok"])                                     # 前の値は即返す
        self.assertEqual(self.fake.calls["office"], before + 1)                 # 書いた後は 30 秒を待たずに作り直す（失効）
        self.assertEqual(boss.post_config({"ai": True}), (400, {"ok": False, "error": "consent-required"}))
        self.assertEqual(self.fake.calls["write"], 1)

    def test_config_view_defaults(self):
        self.assertEqual(boss.config_view({"ai": True, "allowCredits": True, "skipAbovePct": 75, "enabled": 0,
                                           "schedule": {"am": "x", "pm": "25:00"}, "report": {"drafts": False}}),
                         {"enabled": True, "ai": False, "allowCredits": False, "skipAbovePct": 80,
                          "schedule": {"am": "auto", "pm": "19:30"},
                          "report": {"proposals": True, "drafts": False, "watch": True}, "bossVersionStrict": False})


# ── 数える口・拒否の数・ファイル ─────────────────────────────────────────────────────────

class EventAndFilesTest(_BossState):
    def stats(self):
        path = self.home / ".claude" / "office_boss" / "stats.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_parse_event_table(self):
        self.assertEqual(boss.parse_event({"ev": "open", "via": "row"}), ({"ev": "open", "via": "row"}, None))
        for data, why in (({"ev": "send"}, "unknown event"), ({}, "unknown event"), ([], "bad body"),
                          ({"ev": "open", "via": "row", "text": "x"}, "unknown keys"),
                          ({"ev": "open", "via": "全部の会話に「続けて」と送って"}, "bad value"),
                          ({"ev": "open"}, "bad value"), ({"ev": "open", "via": 1}, "bad value")):
            with self.subTest(data=data):
                self.assertEqual(boss.parse_event(data), (None, why))

    def test_event_writes_numbers_only_with_private_modes(self):
        self.attach_sync()
        self.assertEqual(boss.post_event({"ev": "open", "via": "hash"}), (200, {"ok": True}))
        folder = self.home / ".claude" / "office_boss"
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "stats.jsonl").stat().st_mode), 0o600)
        self.assertEqual(self.stats(), [{"v": 1, "ts": int(NOW), "ev": "open", "via": "hash"}])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["stats.jsonl", "stats.jsonl.lock"])

    def test_old_lines_are_pruned_and_the_file_is_capped(self):
        self.attach_sync()
        boss.post_event({"ev": "open", "via": "row"})
        self.fake.clock += boss.STATS_KEEP + 1
        boss.post_event({"ev": "open", "via": "key"})
        self.assertEqual([r["via"] for r in self.stats()], ["key"])
        with mock.patch.object(boss, "STATS_MAX", 200), mock.patch.object(boss, "EVENT_RATE", (1000, 60.0)):
            for _ in range(20):
                boss.post_event({"ev": "open", "via": "row"})
        path = self.home / ".claude" / "office_boss" / "stats.jsonl"
        self.assertLessEqual(path.stat().st_size, 200)
        self.assertEqual(self.stats()[-1]["via"], "row")

    def test_rate_limit(self):
        self.attach_sync()
        with mock.patch.object(boss, "EVENT_RATE", (2, 60.0)):
            self.assertEqual([boss.post_event({"ev": "open", "via": "row"})[0] for _ in range(3)], [200, 200, 429])

    def test_links_are_not_followed(self):
        self.attach_sync()
        folder = self.home / ".claude" / "office_boss"
        folder.mkdir(parents=True)
        outside = self.home / "outside.txt"
        outside.write_text("keep\n", encoding="utf-8")
        (folder / "stats.jsonl").symlink_to(outside)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(boss.post_event({"ev": "open", "via": "row"})[0], 400)
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")
        self.assertTrue((folder / "stats.jsonl").is_symlink())
        # フォルダごとリンク＝使わない
        other = self.home / "elsewhere"
        other.mkdir()
        for leftover in folder.iterdir():
            leftover.unlink()
        folder.rmdir()
        folder.symlink_to(other, target_is_directory=True)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(boss.post_event({"ev": "open", "via": "row"})[0], 400)
        self.assertEqual(list(other.iterdir()), [])

    def test_denied_counts_are_flushed_as_numbers(self):
        self.attach_sync()
        folder = self.home / ".claude" / "office_boss"
        folder.mkdir(parents=True, mode=0o700)
        (folder / "state.json").write_text(json.dumps({"keep": 1, "strictDenied": {"boss": 2}}), encoding="utf-8")
        boss.count_denied("/api/boss/event")
        boss.count_denied("/api/other/route")
        boss.count_denied("/api/other/route")
        boss.brief()                                                            # 裏の作り直しが足す
        state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state, {"keep": 1, "strictDenied": {"boss": 3, "other": 2}, "v": 1})
        self.assertEqual(stat.S_IMODE((folder / "state.json").stat().st_mode), 0o600)
        self.fake.clock += boss.BRIEF_TTL
        boss.brief()                                                            # 新しい拒否が無ければ足さない
        self.assertEqual(json.loads((folder / "state.json").read_text(encoding="utf-8"))["strictDenied"],
                         {"boss": 3, "other": 2})

    def test_nothing_is_written_before_it_is_needed(self):
        """まとめを作るだけではファイルを作らない（数える口・拒否の数があるときだけ）。"""
        self.attach_sync()
        boss.brief()
        self.assertTrue(boss.brief()["ok"])
        self.assertFalse((self.home / ".claude").exists())


# ── R143-S1a-3: 朝夕の時刻・朝の通知・tick ─────────────────────────────────────────────

def hm(text):
    return int(text[:2]) * 60 + int(text[3:])


def days_with(minutes):
    """日ごとの最初の発話（分）の合成（2026-11-01 から順に）。"""
    return {f"2026-11-{i + 1:02d}": m for i, m in enumerate(minutes)}


def local(hour, minute, day=21):
    """2026-11-21 は土曜（月曜は 23 日）。"""
    return datetime(2026, 11, day, hour, minute)


class ScheduleTest(unittest.TestCase):
    """朝の時刻の自動算出（純関数）: 直近 14 日の最初の人の発話の中央値の 25 分前・5 分刻みに切り下げ・04:30〜09:30・
    5 日に満たなければ 07:00・設定の HH:MM が勝つ・理由は 1 行。"""

    def sched(self, minutes, config=None, lang="ja"):
        return boss.morning_schedule(config or {}, {"firstSpeech": {"at": NOW, "days": days_with(minutes)}}, lang)

    TABLE = (
        # 説明, 日ごとの最初の発話, 朝の時刻, 決め方, 中央値
        ("データ 0 日", [], "07:00", "default", None),
        ("4 日（5 日に満たない）", [hm("06:00")] * 4, "07:00", "default", None),
        ("ちょうど 5 日", [hm("06:30")] * 5, "06:05", "auto", "06:30"),
        ("14 日（中央値 06:14 → 05:49 → 05:45）", [hm("05:00")] * 3 + [hm("06:14")] * 7 + [hm("07:30")] * 4,
         "05:45", "auto", "06:14"),
        ("早起き（04:40 → 04:15 → 04:30 に丸める）", [hm("04:40")] * 14, "04:30", "auto", "04:40"),
        ("遅起き（10:30 → 10:05 → 09:30 に丸める）", [hm("10:30")] * 14, "09:30", "auto", "10:30"),
        ("丸め（06:21 → 05:56 → 05:55）", [hm("06:21")] * 9, "05:55", "auto", "06:21"),
        ("丸め（06:25 → 06:00 ちょうど）", [hm("06:25")] * 9, "06:00", "auto", "06:25"),
        ("丸め（06:29 → 06:04 → 06:00）", [hm("06:29")] * 9, "06:00", "auto", "06:29"),
        ("偶数の日数は真ん中 2 つの平均を切り下げ（06:20.5 → 06:20）",
         [hm("06:10"), hm("06:10"), hm("06:20"), hm("06:21"), hm("06:30"), hm("06:30")], "05:55", "auto", "06:20"),
    )

    def test_table(self):
        for label, minutes, am, source, median in self.TABLE:
            with self.subTest(label):
                got = self.sched(minutes)
                self.assertEqual((got["am"], got["amFrom"], got["median"], got["days"], got["pm"]),
                                 (am, source, median, len(minutes), "19:30"))

    def test_reason_lines(self):
        self.assertEqual(self.sched([hm("06:14")] * 14)["amWhy"], "最初の発話の中央値 06:14 の 25 分前（14 日）")
        self.assertEqual(self.sched([hm("04:40")] * 14)["amWhy"], "最初の発話の中央値 04:40 の 25 分前（14 日）・早すぎるので 04:30")
        self.assertEqual(self.sched([hm("10:30")] * 14)["amWhy"], "最初の発話の中央値 10:30 の 25 分前（14 日）・遅すぎるので 09:30")
        self.assertEqual(self.sched([hm("06:00")] * 4)["amWhy"], "最初の発話の記録が 4 日分（5 日に満たない）なので 07:00")
        self.assertEqual(self.sched([hm("06:14")] * 14, lang="en")["amWhy"],
                         "25 min before the median first message 06:14 (14 days)")
        self.assertEqual(self.sched([], lang="en")["amWhy"], "Only 0 day(s) of first messages (fewer than 5), so 07:00")

    def test_setting_wins_and_bad_days_are_ignored(self):
        got = self.sched([hm("06:14")] * 14, config={"schedule": {"am": "06:10", "pm": "18:00"}})
        self.assertEqual((got["am"], got["amFrom"], got["amWhy"], got["pm"]), ("06:10", "setting", "設定の時刻", "18:00"))
        bad = {"2026-11-01": 360, "bad-day": 300, "2026-11-02": 1440, "2026-11-03": True, "2026-11-04": "06:00",
               "2026-11-05": -1, "2026-11-06": 360.0}
        got = boss.morning_schedule({}, {"firstSpeech": {"days": bad}}, "ja")
        self.assertEqual((got["am"], got["amFrom"], got["days"]), ("07:00", "default", 1))
        self.assertEqual(boss.morning_schedule({}, {"firstSpeech": ["x"]}, "ja")["amFrom"], "default")


class MorningTextTest(unittest.TestCase):
    """朝の通知の文: 件数だけ（名前も本文も入れない）・90 字以内・数は build_brief の counts（prose と同じ関数）から。"""

    def test_counts_only_and_at_most_ninety_chars(self):
        big = {"finished": 999, "noProof": 999, "stopped": 999, "waiting": 999}
        for lang in ("ja", "en"):
            with self.subTest(lang):
                _title, body = boss.morning_text(lang, big)
                self.assertLessEqual(len(body), boss.MORNING_TEXT_MAX)
                self.assertEqual(body.count("999"), 4, body)
        # R143-S2a でボスの報告の画面が入った＝末尾は「『ボス』を開く」（画面の無い版へ戻すときは False にして、この行と下の文を一緒に直す）
        self.assertTrue(boss.PANEL_READY)
        self.assertEqual(boss.morning_text("ja", {"finished": 6, "noProof": 1, "stopped": 2, "waiting": 3}),
                         ("🏢 おはようございます", "おはようございます — 終わった 6 本（証拠なし 1）・止まった 2 本・あなたの番は 3 件。"
                                            "AI オフィスの『ボス』を開く"))
        self.assertEqual(boss.morning_text("en", {"finished": 6, "noProof": 1, "stopped": 2, "waiting": 3})[1],
                         "Morning — done 6 (1 unproven) · stopped 2 · your turn 3 · open Boss in AI Office")
        self.assertEqual(boss.morning_text("ja", {"finished": None, "noProof": None, "stopped": 0, "waiting": 1})[1],
                         "おはようございます — 終わった —・止まった 0 本・あなたの番は 1 件。AI オフィスの『ボス』を開く")
        with mock.patch.object(boss, "PANEL_READY", False):         # 画面の無い版の文（まだ無い画面を案内しないための切り替え）
            for lang in ("ja", "en"):
                self.assertLessEqual(len(boss.morning_text(lang, big)[1]), boss.MORNING_TEXT_MAX)
            self.assertTrue(boss.morning_text("ja", {"finished": 6, "noProof": 1, "stopped": 2, "waiting": 3})[1]
                            .endswith("あなたの番は 3 件。AI オフィスを開く"))
            self.assertTrue(boss.morning_text("en", {"finished": 6, "noProof": 1, "stopped": 2, "waiting": 3})[1]
                            .endswith("your turn 3 · open AI Office"))

    def test_numbers_come_from_the_brief_and_names_stay_out(self):
        materials = BuildBriefTest().materials()
        brief = boss.build_brief(materials, NOW)
        _title, body = boss.morning_report(materials, NOW)
        c = brief["counts"]
        self.assertEqual(body, f"おはようございます — 終わった {c['finished']} 本（証拠なし {c['noProof']}）・止まった {c['stopped']} 本・"
                               f"あなたの番は {c['waiting']} 件。AI オフィスの『ボス』を開く")
        for name in ("Long wait", "Demo", SECRET):
            self.assertNotIn(name, body)

    def test_new_finished_counts_after_the_last_report(self):
        """newFinished＝前回の報告（朝の通知の回＝state.json の lastReportAt）のあとに終わった数・報告がまだ無ければ None。"""
        items = [fin_item("f-old--0001", ago=1000), fin_item("f-new--0002", ago=100), fin_item("f-new--0003", ago=50)]
        finished = {"ok": True, "why": "", "items": items}
        b = boss.build_brief(BuildBriefTest().materials(finished=finished, state={"lastReportAt": NOW - 300}), NOW)
        self.assertEqual(b["counts"]["newFinished"], 2)
        self.assertIn("うち 2 本は前回の報告のあとに終わりました。", b["prose"][0])
        self.assertIsNone(boss.build_brief(BuildBriefTest().materials(finished=finished), NOW)["counts"]["newFinished"])


class TickTest(_BossState):
    """見回りの tick（注入した時計と同期の起こし方）。朝・夜・最初の発話の数え直し・止め方。"""

    def setUp(self):
        super().setUp()
        self.attach_sync()

    def tick(self, when, host=None):
        self.fake.clock = when.timestamp()
        return boss.tick(host or self.host, when)

    def folder(self):
        return self.home / ".claude" / "office_boss"

    def state(self):
        return json.loads((self.folder() / "state.json").read_text(encoding="utf-8"))

    def stats(self):
        path = self.folder() / "stats.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def waiting(self, quiet=False):
        r = row("s-wait-0001", attention=True, question=True, age=120, quiet=quiet,
                ask={"tool": "AskUserQuestion", "kind": "question"})
        self.fake.office_value = {"roster": [r], "employees": [r], "res": {}}

    def test_morning_before_seven_is_quiet_and_only_once(self):
        self.fake.speech = {"days": days_with([hm("06:14")] * 14), "files": 3, "unreadable": 0}   # → 05:45
        self.waiting()
        self.assertEqual(self.tick(local(5, 44)), ["first-speech"])             # 窓の前（数え直しだけ）
        self.assertEqual(self.fake.notes, [])
        self.assertEqual(self.tick(local(5, 45)), ["morning-quiet"])
        self.assertEqual(len(self.fake.notes), 1)
        title, body, quiet = self.fake.notes[0]
        self.assertTrue(quiet, "07:00 より前に音を鳴らした")
        self.assertEqual(title, "🏢 おはようございます")
        self.assertIn("あなたの番は 1 件", body)
        self.assertEqual(self.tick(local(5, 46)), [])                           # 同じ朝は 1 回
        state = self.state()
        self.assertEqual((state["slots"]["2026-11-21-am"], state["lastReportAt"]), ("quiet", int(local(5, 45).timestamp())))

    def test_morning_from_seven_rings(self):
        self.waiting()
        self.fake.config_raw = {"schedule": {"am": "06:30"}}
        self.assertEqual(self.tick(local(6, 59))[-1], "morning-quiet")
        self.assertTrue(self.fake.notes[-1][2])
        self.assertEqual(self.tick(local(7, 0, day=22))[-1], "morning-sent")   # 翌朝・Mac が 07:00 に起きた
        self.assertFalse(self.fake.notes[-1][2], "07:00 からの通知が音なし")

    def test_silence_when_there_is_nothing(self):
        self.fake.config_raw = {"schedule": {"am": "06:00"}}
        self.assertEqual(self.tick(local(6, 0))[-1], "morning-silent")          # 終わった 0・止まった 0・あなたの番 0
        self.assertEqual(self.fake.notes, [], "何も無いのに鳴らした（沈黙の決まり）")
        self.assertEqual(self.state()["slots"]["2026-11-21-am"], "silent")
        self.fake.office_value, self.fake.finished_value = None, {"ok": False, "why": "no-hook", "items": []}
        self.assertEqual(self.tick(local(6, 0, day=22))[-1], "morning-silent")  # 読めない朝も 0 と同じく鳴らさない
        self.assertEqual(self.fake.notes, [])

    def test_window_is_four_hours_and_a_sleeping_mac_catches_up(self):
        self.waiting()
        self.fake.config_raw = {"schedule": {"am": "06:00"}}
        self.assertNotIn("morning-sent", self.tick(local(5, 59)))
        self.assertEqual(self.tick(local(9, 59))[-1], "morning-sent")          # 眠っていた Mac が窓の中で起きた最初の巡回
        self.assertEqual(self.tick(local(10, 0, day=22)), [])                  # 窓の外（4 時間）＝その朝は出さない
        self.assertEqual(len(self.fake.notes), 1)

    def test_once_even_after_the_daemon_restarts(self):
        self.waiting()
        self.fake.config_raw = {"schedule": {"am": "07:00"}}
        self.assertEqual(self.tick(local(7, 10))[-1], "morning-sent")
        boss.detach()
        self.attach_sync()                                                      # 作り直し（メモリの印は消える）
        self.assertNotIn("morning-sent", self.tick(local(7, 11)))
        self.assertEqual(len(self.fake.notes), 1, "作り直した常駐が同じ朝にもう 1 回鳴らした")

    def test_a_failing_notify_is_not_retried_the_same_morning(self):
        """通知の口が落ちた朝も印を付ける＝毎分の出し直しをしない・ログは固定の理由コードだけ。"""
        self.waiting()
        self.fake.config_raw = {"schedule": {"am": "07:00"}}
        self.fake.notify_error = RuntimeError(SECRET)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.tick(local(7, 0))[-1], "morning-notify-error")
            self.fake.notify_error = None
            self.assertEqual(self.tick(local(7, 1)), [], "通知の口が落ちた朝に出し直した")
        self.assertEqual(self.fake.notes, [])
        self.assertEqual(self.state()["slots"]["2026-11-21-am"], "notify-error")
        self.assertIn("notify-error", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())

    def test_a_muted_bot_alone_does_not_ring(self):
        self.fake.config_raw = {"schedule": {"am": "07:00"}}
        self.waiting(quiet=True)
        self.assertEqual(self.tick(local(7, 0))[-1], "morning-silent", "消音の Bot の相談だけで朝の通知が鳴った")
        self.waiting(quiet=False)
        self.assertEqual(self.tick(local(7, 0, day=22))[-1], "morning-sent")
        self.assertIn("あなたの番は 1 件", self.fake.notes[-1][1])

    def test_night_marks_are_short_hashes_only(self):
        sid = "8f0c2d4e-1111-4222-8333-944455556666"
        rows = [dict(row(sid), sid8="a1b2c3d4", rosterFinished=True),
                dict(row("s-work-0002", state="working"), sid8="0f0f0f0f", rosterFinished=False),
                dict(row("s-codx-0003", vendor="codex"), sid8="11112222", rosterFinished=True),
                dict(row("s-bad--0004"), sid8=sid, rosterFinished=True)]          # 印の形でない（全体）は書かない
        self.fake.office_value = {"roster": rows, "employees": rows, "res": {}}
        self.assertIn("night-n22", self.tick(local(22, 5)))
        self.assertNotIn("night-n22", self.tick(local(22, 6)))                  # 同じ夜は 1 回
        self.assertIn("night-n02", self.tick(local(2, 10, day=22)))
        nights = [(r["ev"], r["slot"], r["n"], r["ids"]) for r in self.stats()]
        self.assertEqual(nights, [("night", "n22", 1, ["a1b2c3d4"]), ("night", "n02", 1, ["a1b2c3d4"])])
        text = "".join(p.read_text(encoding="utf-8") for p in self.folder().iterdir() if p.suffix in (".json", ".jsonl"))
        for fragment in (sid, sid[:8], "s-work-0002", "Demo", SECRET):
            self.assertNotIn(fragment, text, "夜の控えに sid の全体・頭・名前を書いた")
        self.assertEqual(stat.S_IMODE((self.folder() / "stats.jsonl").stat().st_mode), 0o600)

    def test_morning_writes_the_replay_of_last_night_once(self):
        rows = [dict(row("s-fin--0001"), sid8="a1b2c3d4", rosterFinished=True)]
        self.fake.office_value = {"roster": rows, "employees": rows, "res": {}}
        self.fake.config_raw = {"schedule": {"am": "06:00"}}
        self.tick(local(22, 5))
        self.tick(local(2, 5, day=22))
        self.fake.replay_value = {"ok": True, "why": "", "n": 1, "eligible": 1, "reproduced": 1, "changed": 0,
                                  "notHuman": 0, "unknown": 0}
        done = self.tick(local(6, 0, day=22))
        self.assertEqual(done.count("replay"), 2)
        calls = [m for m in self.fake.meta if m[0] == "replay"]
        self.assertEqual([(c[2]["at"], c[2]["ids"]) for c in calls],
                         [(int(local(22, 5).timestamp()), ["a1b2c3d4"]), (int(local(2, 5, day=22).timestamp()), ["a1b2c3d4"])])
        replays = [(r["slot"], r["eligible"], r["reproduced"], r["ratio"], r["ok"]) for r in self.stats() if r["ev"] == "replay"]
        self.assertEqual(replays, [("n22", 1, 1, 1.0, True), ("n02", 1, 1, 1.0, True)])
        self.tick(local(6, 0, day=23))                                          # 次の朝は同じ控えを数え直さない
        self.assertEqual(len([r for r in self.stats() if r["ev"] == "replay"]), 2)

    def test_stops(self):
        with mock.patch.dict(os.environ, {"OFFICE_BOSS": "0"}):
            for when in (local(7, 0), local(22, 5), local(2, 5)):
                self.assertEqual(self.tick(when), [])
        self.assertEqual((self.fake.calls, self.fake.notes), ({}, []))
        self.assertFalse((self.home / ".claude").exists(), "OFFICE_BOSS=0 なのに tick が書いた")
        self.fake.config_raw = {"enabled": False}
        self.assertEqual(self.tick(local(7, 0)), [])
        self.assertEqual(self.tick(local(7, 0), host=dict(self.host)), [])     # 付けていない持ち物
        self.assertEqual(self.fake.notes, [])

    def test_first_speech_is_recounted_weekly_in_the_background(self):
        self.fake.speech = {"days": days_with([hm("06:14")] * 20), "files": 2, "unreadable": 0}
        self.assertIn("first-speech", self.tick(local(12, 0)))                 # まだ無い＝数える（土曜）
        saved = self.state()["firstSpeech"]
        self.assertEqual((saved["at"], saved["days"]),
                         (int(local(12, 0).timestamp()), {k: v for k, v in sorted(days_with([hm("06:14")] * 20).items())[-14:]}))
        self.assertNotIn("first-speech", self.tick(local(12, 1)))
        self.assertNotIn("first-speech", self.tick(local(12, 0, day=22)))      # 日曜
        self.assertIn("first-speech", self.tick(local(0, 1, day=23)))          # 月曜の最初の巡回
        self.assertNotIn("first-speech", self.tick(local(0, 2, day=23)))
        self.assertEqual(self.fake.calls["meta-firstSpeech"], 2)
        boss.brief()
        self.assertEqual(boss.brief()["schedule"]["am"], "05:45")              # brief の schedule は数えた日ごとの分から

    def test_no_background_thread_under_office_home_without_an_injected_spawn(self):
        """OFFICE_HOME の注入（試験・dev）で起こし方を差していなければ、最初の発話の数え直しの裏のスレッドを起こさない。"""
        made = []

        class Recorder:                                                         # 起こそうとしたら数える（例外で握りつぶされない）
            def __init__(self, *a, **k):
                made.append(k.get("name"))

            def start(self):
                pass

        boss.attach(self.host)                                                  # 既定の起こし方（本物のスレッド）
        with mock.patch.dict(os.environ, {"OFFICE_HOME": str(self.home)}), \
                mock.patch.object(boss.threading, "Thread", Recorder):
            self.assertNotIn("first-speech", self.tick(local(12, 0)))
        self.assertEqual(made, [], "OFFICE_HOME の注入なのに裏のスレッドを起こした")
        self.assertNotIn("meta-firstSpeech", self.fake.calls)

    def test_failing_parts_leave_reason_codes_only(self):
        def boom(*_a, **_k):
            raise OSError(SECRET)

        host = dict(self.fake.host(), session_meta=boom)
        boss.attach(host, spawn=lambda fn: fn())
        self.fake.config_raw = {"schedule": {"am": "07:00"}}
        rows = [dict(row("s-fin--0001", attention=True, question=True), sid8="a1b2c3d4", rosterFinished=True)]
        self.fake.office_value = {"roster": rows, "employees": rows, "res": {}}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.tick(local(22, 5), host=host)
            done = self.tick(local(7, 0, day=22), host=host)
        self.assertEqual(done[-1], "morning-sent", "再現が数えられないと朝の通知が出ない")
        self.assertNotIn(SECRET, err.getvalue())
        self.assertIn("office_boss: first-speech-error OSError", err.getvalue())
        self.assertIn("office_boss: replay-unreadable OSError", err.getvalue())
        replay = [r for r in self.stats() if r["ev"] == "replay"]
        self.assertEqual([(r["ok"], r["ratio"]) for r in replay], [(False, None)])


class RingTest(_BossState):
    """関所 M1 の後（本人 2026-11-29「発話の時に 1 回鳴らす」）: 朝の通知が音なし（07:00 より前）だった日に、報告の後の最初の人の
    発話で 1 回だけ音ありで知らせ直す。開いていれば鳴らさない・音の鳴った朝と沈黙の朝と 12:00 から後は照会もしない・照会の失敗は
    理由コードだけで次の周に見直す・作り直しても同じ日は 1 回。"""

    tick = TickTest.tick
    state = TickTest.state
    stats = TickTest.stats
    folder = TickTest.folder
    waiting = TickTest.waiting

    def setUp(self):
        super().setUp()
        self.attach_sync()
        self.fake.config_raw = {"schedule": {"am": "05:30"}}
        self.waiting()

    def human_calls(self):
        return [m[2] for m in self.fake.meta if m[0] == "humanSince"]

    def quiet_morning(self, day=21):
        self.assertEqual(self.tick(local(5, 30, day=day))[-1], "morning-quiet")
        self.assertTrue(self.fake.notes[-1][2])
        return int(local(5, 30, day=day).timestamp())

    def test_rings_once_with_sound_at_the_first_speech(self):
        since = self.quiet_morning()
        self.assertEqual(self.human_calls(), [], "朝を出した周に発話を照会した")
        self.assertEqual(self.tick(local(5, 31)), [])                           # まだ話していない
        self.assertEqual(self.tick(local(5, 40)), [])
        calls = self.human_calls()
        self.assertEqual([c["since"] for c in calls], [since, since])
        self.assertEqual([c["after"] for c in calls], [since, since])           # 前の照会の 2 分前は報告より前＝報告から
        self.assertEqual(self.tick(local(5, 45)), [])
        self.assertEqual(self.human_calls()[-1]["after"], local(5, 40).timestamp() - boss.RING_OVERLAP)
        self.fake.human = {"ok": True, "at": local(5, 46).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 46)), ["ring-sent"])
        self.assertEqual(len(self.fake.notes), 2)
        title, body, quiet = self.fake.notes[-1]
        self.assertFalse(quiet, "発話を見た後の通知が音なし")
        self.assertEqual((title, body), self.fake.notes[0][:2])               # 文は朝と同じ関数（その時の数）
        self.assertEqual(self.state()["slots"]["2026-11-21-ring"], "sent")
        rings = [(r["ev"], r["res"], r["ts"]) for r in self.stats() if r["ev"] == "ring"]
        self.assertEqual(rings, [("ring", "sent", int(local(5, 46).timestamp()))])
        self.assertEqual(self.tick(local(5, 47)), [])                           # 同じ日は 1 回
        boss.detach()
        self.attach_sync()                                                      # 作り直し（メモリの印は消える）
        self.assertEqual(self.tick(local(6, 30)), [])
        self.assertEqual((len(self.fake.notes), len(self.human_calls())), (2, 4), "済んだ日にまた照会した・鳴らした")

    def test_opening_the_report_after_the_morning_stops_the_ring(self):
        self.fake.clock = local(5, 20).timestamp()
        self.assertEqual(boss.post_event({"ev": "open", "via": "row"})[0], 200)  # 報告の前に開いた分は数えない
        self.quiet_morning()
        self.fake.clock = local(5, 35).timestamp()
        self.assertEqual(boss.post_event({"ev": "open", "via": "notify"})[0], 200)
        self.fake.human = {"ok": True, "at": local(5, 36).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 36)), ["ring-opened"])
        self.assertEqual(self.tick(local(5, 37)), [])
        self.assertEqual([r["res"] for r in self.stats() if r["ev"] == "ring"], ["opened"])
        self.assertEqual((len(self.fake.notes), self.human_calls()), (1, []), "開いた後に照会した・鳴らした")

    def test_an_open_before_the_report_does_not_count(self):
        self.fake.clock = local(5, 20).timestamp()
        boss.post_event({"ev": "open", "via": "row"})
        self.quiet_morning()
        self.fake.human = {"ok": True, "at": local(5, 50).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 50)), ["ring-sent"])

    def test_no_ring_after_a_ringing_or_silent_morning_or_after_noon(self):
        self.fake.human = {"ok": True, "at": local(7, 1).timestamp(), "files": 1, "unreadable": 0}
        self.fake.config_raw = {"schedule": {"am": "07:00"}}
        self.assertEqual(self.tick(local(7, 0))[-1], "morning-sent")
        self.assertEqual(self.tick(local(7, 5)), [])                            # 音の鳴った朝
        self.fake.office_value = {"roster": [], "employees": [], "res": {}}
        self.fake.config_raw = {"schedule": {"am": "05:30"}}
        self.assertEqual(self.tick(local(5, 30, day=22))[-1], "morning-silent")
        self.assertEqual(self.tick(local(5, 35, day=22)), [])                   # 沈黙の朝
        self.waiting()
        self.quiet_morning(day=23)
        self.fake.human = {"ok": True, "at": local(11, 59, day=23).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(12, 0, day=23)), [])                   # 12:00 から後
        self.assertEqual((len(self.fake.notes), self.human_calls()), (2, []))

    def test_nothing_to_say_at_the_speech_stays_silent(self):
        self.quiet_morning()
        self.fake.office_value = {"roster": [], "employees": [], "res": {}}
        self.fake.human = {"ok": True, "at": local(6, 0).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(6, 0)), ["ring-silent"])
        self.assertEqual(len(self.fake.notes), 1, "何も無いのに鳴らした（沈黙の決まり）")
        self.assertEqual(self.tick(local(6, 1)), [])

    def test_a_failing_query_does_not_ring_and_is_retried(self):
        since = self.quiet_morning()
        self.fake.human = OSError(SECRET)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.tick(local(5, 40)), ["ring-wait"])
        self.assertIn("office_boss: ring-unreadable OSError", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())
        self.fake.human = {"ok": False}
        self.assertEqual(self.tick(local(5, 41)), ["ring-wait"])
        self.fake.human = {"ok": True, "at": local(5, 42).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 42)), ["ring-sent"])
        self.assertEqual([c["after"] for c in self.human_calls()], [since] * 3, "照会できなかった周で照会の時刻を進めた")

    def test_an_unreadable_record_keeps_the_query_position(self):
        """読めない記録があった周は照会の時刻を進めない（回復した後にその記録の発話を拾える）。"""
        since = self.quiet_morning()
        self.fake.human = {"ok": True, "at": None, "files": 3, "unreadable": 1}
        self.assertEqual(self.tick(local(5, 40)), [])
        self.assertEqual(self.tick(local(5, 50)), [])
        self.assertEqual([c["after"] for c in self.human_calls()], [since, since], "読めない周で照会の時刻を進めた")

    def test_an_open_while_counting_stops_the_ring(self):
        """照会と数の間に報告を開いた（別の要求のスレッド）なら鳴らさない。"""
        self.quiet_morning()
        self.fake.human = {"ok": True, "at": local(5, 50).timestamp(), "files": 1, "unreadable": 0}
        self.fake.office_hook = lambda: boss.post_event({"ev": "open", "via": "key"})
        self.fake.clock = local(5, 50).timestamp()
        self.assertEqual(self.tick(local(5, 50)), ["ring-opened"])
        self.assertEqual(len(self.fake.notes), 1, "開いた後に鳴らした")

    def test_the_mark_is_saved_before_ringing(self):
        """鳴らす瞬間には済みの印がファイルにある（鳴らした直後に常駐が落ちても二度鳴らさない）。"""
        self.quiet_morning()
        seen = []
        self.fake.notify_hook = lambda: seen.append(self.state()["slots"].get("2026-11-21-ring"))
        self.fake.human = {"ok": True, "at": local(5, 50).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 50)), ["ring-sent"])
        self.assertEqual(seen, ["pending"])

    def test_a_report_from_an_earlier_day_is_not_used(self):
        """今日の朝の印が音なしでも、報告の時刻が前の日の物なら照会しない（前の日の発話で鳴らさない）。"""
        self.folder().mkdir(parents=True, exist_ok=True)
        (self.folder() / "state.json").write_text(json.dumps(
            {"v": 1, "slots": {"2026-11-21-am": "quiet"}, "lastReportAt": int(local(5, 30, day=20).timestamp()),
             "firstSpeech": {"at": int(local(0, 30).timestamp()), "days": {}}}),
            encoding="utf-8")
        self.fake.human = {"ok": True, "at": local(6, 0, day=20).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(6, 0)), [])
        self.assertEqual((self.fake.notes, self.human_calls()), ([], []))

    def test_a_speech_outside_the_window_is_not_trusted(self):
        """照会の答えの時刻が報告より前・今より後なら発話と見ない（照会の取り違えで鳴らさない）。"""
        self.quiet_morning()
        for at in (local(5, 29).timestamp(), local(5, 45).timestamp()):
            self.fake.human = {"ok": True, "at": at, "files": 1, "unreadable": 0}
            self.assertEqual(self.tick(local(5, 40)), [])
        self.assertEqual(len(self.fake.notes), 1)


class NoticeTest(_BossState):
    """本人 2026-12-01「押したら開く通知に替える」: 押すとボスが開く頁（通知を許した明るい画面・brief の ?notify=1）が PAGE_FRESH 秒の
    内に取りに来ていれば、朝と鳴らし直しの知らせをその頁へ渡す（頁が引き取って出す＝押すとパネル）。NOTICE_WAIT 秒の内に引き取らなければ
    次の周に Mac の通知へ戻す。同じ知らせを頁と Mac の両方で出さない・頁が来ていなければ今まで通り Mac の通知。"""

    tick = TickTest.tick
    state = TickTest.state
    stats = TickTest.stats
    folder = TickTest.folder
    waiting = TickTest.waiting

    def setUp(self):
        super().setUp()
        self.attach_sync()
        self.fake.config_raw = {"schedule": {"am": "05:30"}}
        self.waiting()
        self.fake.clock = local(5, 0).timestamp()
        boss.brief()                                                            # まとめを作っておく（同期の起こし方）

    def page(self, hour, minute, second=0):
        self.fake.clock = local(hour, minute).timestamp() + second
        out = boss.brief(page=True)
        self.assertTrue(out["ok"])
        return out.get("notice")

    def claim(self, note_id, hour, minute, second=0):
        self.fake.clock = local(hour, minute).timestamp() + second
        return boss.claim_notice({"id": note_id})

    def notices(self):
        return [r["res"] for r in self.stats() if r["ev"] == "notice"]

    def ring(self):
        self.assertEqual(self.tick(local(5, 30))[-1], "morning-quiet")
        self.fake.human = {"ok": True, "at": local(7, 10).timestamp(), "files": 1, "unreadable": 0}

    def test_the_page_takes_the_ring_and_the_mac_stays_quiet(self):
        self.ring()
        self.assertEqual(len(self.fake.notes), 1)                               # 朝（頁が来ていない＝Mac の通知・音なし）
        self.assertIsNone(self.page(7, 9))
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.assertEqual(len(self.fake.notes), 1, "頁が来ているのに Mac の通知も出した")
        note = self.page(7, 10, 30)
        self.assertEqual(note["id"], "2026-11-21-ring")
        self.assertEqual((note["title"], note["body"], note["quiet"]), (*self.fake.notes[0][:2], False))
        self.assertEqual(set(note), {"id", "title", "body", "quiet"})
        self.assertEqual(self.claim("2026-11-21-ring", 7, 10, 40), (200, {"ok": True, "show": True}))
        self.assertEqual(self.claim("2026-11-21-ring", 7, 10, 41), (200, {"ok": True, "show": False}), "同じ知らせを 2 枚目の頁も出す")
        self.assertIsNone(self.page(7, 11))
        self.assertEqual(self.tick(local(7, 20)), [])
        self.assertEqual((len(self.fake.notes), self.notices()), (1, ["page"]), "引き取った知らせを Mac にも戻した")
        self.assertEqual(self.state()["slots"]["2026-11-21-ring"], "sent")

    def test_an_unclaimed_notice_falls_back_to_the_mac_once(self):
        self.ring()
        self.page(7, 9)
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.assertEqual(self.tick(local(7, 11)), [])                           # まだ待つ（150 秒）
        self.assertEqual(self.tick(local(7, 13)), ["notice-mac"])
        self.assertEqual(self.fake.notes[-1][2], False, "戻した通知が音なし")
        self.assertEqual(len(self.fake.notes), 2)
        self.assertEqual(self.claim("2026-11-21-ring", 7, 13, 5)[1]["show"], False, "Mac に戻した後に頁も出す")
        self.assertIsNone(self.page(7, 14))
        self.assertEqual(self.tick(local(7, 15)), [])
        self.assertEqual((len(self.fake.notes), self.notices()), (2, ["mac"]))

    def test_the_wait_ends_at_the_deadline(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        until = local(7, 10).timestamp() + boss.NOTICE_WAIT
        self.fake.clock = until - 1
        self.assertEqual(boss.claim_notice({"id": "2026-11-21-ring"})[1]["show"], True)
        self.assertEqual(self.notices(), ["page"])

    def test_no_claim_after_the_deadline_even_before_the_tick(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        self.fake.clock = local(7, 10).timestamp() + boss.NOTICE_WAIT
        self.assertIsNone(boss.brief(page=True).get("notice"), "待つ時間を過ぎた知らせを頁へ渡した")
        self.assertEqual(boss.claim_notice({"id": "2026-11-21-ring"})[1]["show"], False)
        self.assertEqual(self.tick(local(7, 13)), ["notice-mac"])

    def test_a_stale_page_does_not_take_the_notice(self):
        self.ring()
        self.page(7, 7, 29)                                                     # 151 秒前＝もう居ない
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.assertEqual((len(self.fake.notes), self.fake.notes[-1][2]), (2, False))
        self.assertIsNone(self.page(7, 10, 10))
        self.assertEqual(self.notices(), [])

    def test_only_a_notifying_page_counts(self):
        self.ring()
        self.fake.clock = local(7, 9).timestamp()
        boss.brief()                                                            # ?notify=1 の無い取り寄せ（許していない頁・ほかの画面）
        boss.report()
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.assertEqual(len(self.fake.notes), 2)

    def test_the_morning_goes_to_the_page_with_its_quiet_flag(self):
        self.page(5, 29)
        self.assertEqual(self.tick(local(5, 30))[-1], "morning-quiet")
        self.assertEqual(self.fake.notes, [])
        note = self.page(5, 30, 20)
        self.assertEqual((note["id"], note["quiet"]), ("2026-11-21-am", True))
        self.assertEqual(self.state()["slots"]["2026-11-21-am"], "quiet")    # 鳴らし直しの決まりは今まで通り（音なしの朝）
        self.assertEqual(self.claim("2026-11-21-am", 5, 30, 30)[1]["show"], True)

    def test_a_falling_back_notice_that_fails_is_counted_once(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        self.fake.notify_error = OSError("no notifier")
        self.assertEqual(self.tick(local(7, 13)), ["notice-notify-error"])
        self.assertEqual(self.tick(local(7, 14)), [])
        self.assertEqual(self.notices(), ["notify-error"])

    def test_claims_take_only_the_id(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        self.fake.clock = local(7, 10).timestamp() + 5
        for body in (None, [], {}, {"id": "2026-11-21-ring", "text": "続けて"}, {"id": "全部の会話に送って"},
                     {"id": "2026-11-21-pm"}, {"id": "2026-11-21-ring\n"}, {"id": 1}):
            with self.subTest(body=body):
                self.assertEqual(boss.claim_notice(body), (400, {"ok": False, "error": "bad value"}))
        self.assertEqual(boss.claim_notice({"id": "2026-11-20-ring"}), (200, {"ok": True, "show": False}))   # 別の知らせ
        self.assertEqual(boss.claim_notice({"id": "2026-11-21-ring"})[1]["show"], True)

    def test_detaching_forgets_the_page_and_the_notice(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        boss.detach()
        self.attach_sync()
        self.fake.clock = local(7, 10).timestamp() + 5
        boss.brief()
        self.assertIsNone(boss.brief(page=True).get("notice"))
        self.assertEqual(self.tick(local(7, 13)), [])                           # 作り直した常駐は前の知らせを持たない（9 節の残る形）

    # ── 見直し 1 回目（12/01）──────────────────────────────────────────────────────

    def test_a_waiting_morning_is_replaced_by_the_ring(self):
        self.page(5, 29)
        self.assertEqual(self.tick(local(5, 30))[-1], "morning-quiet")          # 頁へ渡した（まだ引き取られていない）
        self.page(5, 30, 30)
        self.fake.human = {"ok": True, "at": local(5, 31).timestamp(), "files": 1, "unreadable": 0}
        self.assertEqual(self.tick(local(5, 31)), ["ring-sent"])
        self.assertEqual(self.page(5, 31, 10)["id"], "2026-11-21-ring")
        self.assertEqual(self.notices(), ["replaced"], "置き換えた朝の知らせを数えない")
        self.assertEqual(self.tick(local(5, 34)), ["notice-mac"])
        self.assertEqual([quiet for _t, _b, quiet in self.fake.notes], [False], "置き換えた後に Mac へ戻したのが音ありの 1 件でない")

    def test_opening_while_waiting_stops_the_notice(self):
        self.ring()
        self.page(7, 9)
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.fake.clock = local(7, 11).timestamp()
        self.assertEqual(boss.post_event({"ev": "open", "via": "row"})[0], 200)  # 渡した後に報告を開いた
        self.assertEqual(self.tick(local(7, 13)), ["notice-opened"])
        self.assertEqual((len(self.fake.notes), self.notices()), (1, ["opened"]), "開いた後に Mac で鳴らした")

    def test_opening_before_the_page_claims_stops_the_notice(self):
        self.ring()
        self.page(7, 9)
        self.tick(local(7, 10))
        self.fake.clock = local(7, 10).timestamp() + 20
        self.assertEqual(boss.post_event({"ev": "open", "via": "key"})[0], 200)
        self.assertEqual(self.claim("2026-11-21-ring", 7, 10, 40), (200, {"ok": True, "show": False}), "開いた後に頁が出した")
        self.assertEqual(self.tick(local(7, 13)), [])
        self.assertEqual((len(self.fake.notes), self.notices()), (1, ["opened"]))

    def test_a_page_that_comes_while_counting_takes_the_notice(self):
        self.ring()
        self.page(7, 7)                                                         # 巡回の始め（07:10:00）には古い頁

        def came():                                                             # 数えている間（07:10:20）に頁が取りに来た
            self.fake.office_hook = None
            self.fake.clock = local(7, 10).timestamp() + 20
            boss.brief(page=True)
        self.fake.office_hook = came
        self.assertEqual(self.tick(local(7, 10)), ["ring-sent"])
        self.assertEqual(len(self.fake.notes), 1, "数えている間に来た頁を古いと見て Mac へ出した")
        self.fake.clock = local(7, 10).timestamp() + 20 + boss.NOTICE_WAIT - 1  # 待つ時間も渡した瞬間から
        self.assertEqual(boss.claim_notice({"id": "2026-11-21-ring"})[1]["show"], True)

    def test_a_page_is_remembered_while_warming(self):
        boss.detach()
        self.attach_sync()
        self.fake.clock = local(5, 29).timestamp()
        self.assertEqual(boss.brief(page=True)["why"], "warming")
        self.assertEqual(self.tick(local(5, 30))[-1], "morning-quiet")
        self.assertEqual(self.fake.notes, [], "まとめを作っている間に来た頁を覚えず Mac へ出した")
        self.assertEqual(self.page(5, 30, 10)["id"], "2026-11-21-am")


if __name__ == "__main__":
    unittest.main()
