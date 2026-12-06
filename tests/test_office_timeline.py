"""Timeline persistence, restart recovery, retention and fail-soft wiring."""
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from statistics import median
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "server" / filename)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(ROOT / "server"), *sys.path]):
        spec.loader.exec_module(module)
    return module


class OfficeTimelineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_timeline_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = patch.dict(os.environ, {"OFFICE_HOME": str(self.home), "OFFICE_TIMELINE": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.events = load_module("events_timeline_test", "office_events.py")
        self.timeline = self.load_timeline()
        self.addCleanup(lambda: self.timeline.stop())
        self.addCleanup(lambda: self.events.stop())
        self.directory = self.home / self.events.EVENTS_DIR
        self.directory.mkdir(parents=True)
        self.path = self.home / self.timeline.DB_FILE
        self.now = time.time()

    def load_timeline(self):
        with patch.dict(sys.modules, {"office_events": self.events}):
            timeline = load_module("timeline_test", "office_timeline.py")
        timeline.BATCH_SECONDS = 0.02
        return timeline

    def employee(self, **values):
        return dict({"session": "session-a", "vendor": "claude", "cwd": "/demo/project",
                     "projectId": "project-a", "disp": "Demo", "state": "working"}, **values)

    def hook(self, ev="PostToolUse", ts=None, **values):
        return dict({"v": 1, "ts": self.now if ts is None else ts,
                     "sid": "session-a", "ev": ev, "cwdh": "123456789abc",
                     "tool": "", "tgt": "", "kind": "", "nt": "", "sub": "",
                     "task": "", "ok": True}, **values)

    def append(self, *rows, day=None):
        path = self.directory / f"{(day or date.today()).isoformat()}.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")
        self.events._poll(self.home)

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(sql, args).fetchall()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return
            except sqlite3.Error:
                pass
            time.sleep(0.01)
        self.fail("writer did not reach expected state")

    def test_schema_private_wal_single_writer_and_one_second_batches(self):
        self.timeline.BATCH_SECONDS = 1.0
        self.timeline.start(self.home)
        writer = self.timeline._WRITER
        self.timeline.start(self.home)
        self.assertIs(writer, self.timeline._WRITER)
        self.assertTrue(writer.thread.daemon)
        self.assertEqual(writer.thread.name, "office-timeline")
        self.timeline.record_states([self.employee()], self.now)
        time.sleep(0.05)
        self.assertFalse(self.path.exists())
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM sessions")[0][0] == 1)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.query("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.query("SELECT v FROM meta WHERE k='version'"), [("1",)])
        self.assertEqual([r[1] for r in self.query("PRAGMA table_info(events)")],
                         ["id", "ts", "day", "sid", "vendor", "ev", "tool", "tgt", "kind",
                          "nt", "sub", "task", "ok", "seq"])
        for suffix in ("-wal", "-shm"):
            self.assertEqual(stat.S_IMODE(Path(str(self.path) + suffix).stat().st_mode), 0o600)

    def test_hook_rows_task_spans_git_counts_and_private_fields(self):
        self.timeline.start(self.home)
        self.append(self.hook("TaskCreated", task="task-1", tsub="PRIVATE_SUBJECT"),
                    self.hook("TaskCreated", ts=self.now + 1, task="task-2"),
                    self.hook("PreToolUse", ts=self.now + 2, tool="Bash", kind="git:commit"),
                    self.hook(ts=self.now + 3, tool="Bash", kind="git:commit",
                              body="PRIVATE_BODY", cwd="/PRIVATE_PATH"),
                    self.hook("PostToolUseFailure", ts=self.now + 4, kind="git:push", ok=False),
                    self.hook(ts=self.now + 5, kind="git:push"),
                    self.hook("TaskCompleted", ts=self.now + 6, task="task-1"))
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL"), [(7,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE ev='hire'"), [(1,)])
        self.assertEqual(self.query("SELECT label,start,end FROM spans WHERE kind='task' ORDER BY label"),
                         [("task-1", self.now, self.now + 6), ("task-2", self.now + 1, None)])
        stats = json.loads(self.query("SELECT json FROM daily")[0][0])
        self.assertEqual(stats["git:commit"], 1)
        self.assertEqual(stats["git:push"], 1)
        self.assertEqual(stats["taskCompleted"], 1)
        with closing(sqlite3.connect(self.path)) as db:
            dumped = "\n".join(db.iterdump())
        for private in ("PRIVATE_SUBJECT", "PRIVATE_BODY", "PRIVATE_PATH", "tsub"):
            self.assertNotIn(private, dumped)

    def test_evidence_for_last_24h_committed_tested_failed_and_cache(self):
        """R98: 台帳の証拠列。セッションごとの**最後の**証拠（committed/tested/failed）だけ・24h 窓・
        PreToolUse は数えない・記録の無い sid はキーごと無し・5 秒キャッシュ・壊れていても空 dict。"""
        t = self.timeline
        self.append(self.hook(ts=self.now - 3 * 86400, sid="old", tool="Bash", kind="git:commit"),
                    self.hook("PreToolUse", ts=self.now - 100, sid="pre", tool="Bash", kind="git:commit"),
                    self.hook(ts=self.now - 90, sid="a", tool="Bash", kind="test"),
                    self.hook(ts=self.now - 60, sid="a", tool="Bash", kind="git:commit"),
                    self.hook(ts=self.now - 50, sid="b", tool="Bash", kind="git:commit"),
                    self.hook("PostToolUseFailure", ts=self.now - 40, sid="b", tool="Bash", kind="test", ok=False),
                    self.hook(ts=self.now - 30, sid="c", tool="Bash", kind="test"),
                    self.hook(ts=self.now - 20, sid="d", tool="Bash", kind=""))
        t.start(self.home)
        # hook 行は seq を持つ（sid ごとの合成 hire 行は seq 無し＝数えない）
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL")[0][0] == 8)
        out = t.evidence_for(self.home, ["a", "b", "c", "d", "old", "pre", "nobody"], self.now)
        self.assertEqual({k: v["kind"] for k, v in out.items()}, {"a": "committed", "b": "failed", "c": "tested"})
        self.assertEqual(out["a"]["ago"], 60)
        self.assertEqual(set(out["a"]), {"kind", "ago"})          # 本文・tool 名・パスは持たない
        # 5 秒キャッシュ: 新しい行が来ても TTL 内は前の答え・TTL を過ぎたら更新
        self.append(self.hook(ts=self.now - 5, sid="c", tool="Bash", kind="git:commit"))
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL")[0][0] == 9)
        self.assertEqual(t.evidence_for(self.home, ["c"], self.now + 1)["c"]["kind"], "tested")
        self.assertEqual(t.evidence_for(self.home, ["c"], self.now + 6)["c"]["kind"], "committed")
        # 読めない DB でも落ちない
        self.assertEqual(t.evidence_for(self.home / "missing", ["a"], self.now + 20), {})

    def test_state_spans_codex_turn_diff_disappearance_and_reappearance(self):
        self.timeline.start(self.home)
        a = self.employee()
        cx = self.employee(session="cx-demo", vendor="codex")
        for offset, employees in [(0, [a, cx]), (1, [a, cx]),
                                  (2, [dict(a, state="waiting"), dict(cx, state="waiting")]),
                                  (3, []), (4, [a])]:
            self.timeline.record_states(employees, self.now + offset)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans WHERE kind='state'"), [(5,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans WHERE kind='state' AND end IS NULL"), [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans WHERE end <= start"), [(0,)])
        self.assertEqual(self.query("SELECT start,end FROM spans WHERE kind='turn'"), [(self.now, self.now + 2)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE ev='turnCompleted'"), [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE ev='hire'"), [(2,)])
        self.assertEqual(self.query("SELECT cwdh,projectId,name FROM sessions WHERE sid='session-a'"),
                         [(hashlib.sha1(b"/demo/project").hexdigest()[:12], "project-a", "Demo")])

    def test_equal_and_out_of_order_scans_do_not_create_invalid_spans(self):
        self.timeline.start(self.home)
        for offset, state in [(0, "working"), (0, "waiting"), (2, "working"), (1, "resting")]:
            self.timeline.record_states([self.employee(state=state)], self.now + offset)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT label FROM spans WHERE kind='state' AND end IS NULL"), [("working",)])
        self.assertEqual(self.query("SELECT label FROM spans WHERE kind='state' ORDER BY start"),
                         [("working",), ("waiting",), ("working",)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans WHERE end <= start"), [(0,)])
        spans = self.query("SELECT start,end FROM spans WHERE kind='state' ORDER BY start")
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))

    def test_restart_resumes_seq_without_duplicate_hooks_or_states(self):
        first = self.hook("TaskCreated", task="task-1")
        self.timeline.start(self.home)
        self.append(first)
        self.timeline.record_states([self.employee()], self.now)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT v FROM meta WHERE k='last_seq'"), [("1",)])
        self.append(self.hook("TaskCompleted", ts=self.now + 1, task="task-1"))
        self.timeline.start(self.home)
        self.timeline.record_states([self.employee()], self.now + 2)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT seq FROM events WHERE seq IS NOT NULL ORDER BY seq"), [(1,), (2,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans WHERE kind='state'"), [(1,)])
        self.assertEqual(self.query("SELECT end FROM spans WHERE kind='task'"), [(self.now + 1,)])

    def test_full_process_restart_replays_with_reset_seq_and_changed_day_window(self):
        yesterday = date.today() - timedelta(days=1)
        self.timeline.start(self.home)
        self.append(self.hook(ts=self.now - 86400), day=yesterday)
        self.append(self.hook("TaskCreated", ts=self.now + 1, task="task-1"))
        self.timeline.stop()
        # A new D6 process starts at seq=0 and no longer reads the old window.
        self.events = load_module("events_timeline_restart", "office_events.py")
        with patch.object(self.events, "_today", return_value=date.today() + timedelta(days=1)):
            self.events._poll(self.home)
        self.assertEqual(self.events.seq(), 1)
        self.timeline = self.load_timeline()
        self.timeline.start(self.home)
        self.append(self.hook("TaskCompleted", ts=self.now + 2, task="task-1"))
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*),COUNT(DISTINCT seq) FROM events WHERE seq IS NOT NULL"), [(3, 3)])
        self.assertEqual(self.query("SELECT seq FROM events WHERE ev='TaskCompleted'"), [(3,)])
        self.assertEqual(self.query("SELECT end FROM spans WHERE kind='task'"), [(self.now + 2,)])

    def test_file_cursor_recovers_1200_hooks_before_and_after_start(self):
        # The first 500 queue entries and last 500 ring entries miss the middle.
        subscriber = self.events.subscribe()
        self.addCleanup(lambda: self.events.unsubscribe(subscriber))
        self.append(*(self.hook(ts=self.now + n / 1000) for n in range(1200)))
        self.assertEqual(subscriber.qsize(), self.events.RING)
        self.assertEqual(len(self.events.recent(limit=2000)), self.events.RING)
        with patch.object(self.events, "recent", side_effect=AssertionError("ring is not durable")), \
                patch.object(self.events, "subscribe", side_effect=AssertionError("no internal SSE slot")):
            self.timeline.start(self.home)
            self.timeline.stop()
        self.assertEqual(self.query("SELECT seq FROM events WHERE seq IS NOT NULL ORDER BY seq"),
                         [(n,) for n in range(1, 1201)])
        self.assertEqual(self.query("SELECT v FROM meta WHERE k='last_seq'"), [("1200",)])
        cursor = json.loads(self.query("SELECT v FROM meta WHERE k=?", ("cursor:" + date.today().isoformat(),))[0][0])
        path = self.directory / f"{date.today().isoformat()}.jsonl"
        self.assertEqual(cursor["offset"], path.stat().st_size)
        self.assertEqual(cursor["line"], 1200)
        self.timeline.start(self.home)
        self.append(*(self.hook(ts=self.now + n / 1000) for n in range(1200, 2400)))
        self.timeline.stop()
        self.assertEqual(self.query("SELECT seq FROM events WHERE seq IS NOT NULL ORDER BY seq"),
                         [(n,) for n in range(1, 2401)])

    def test_identical_hook_lines_are_distinct_but_replay_is_not(self):
        self.append(*([self.hook()] * 1200))
        self.timeline.start(self.home)
        self.timeline.stop()
        self.timeline = self.load_timeline()
        self.timeline.start(self.home)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*),MIN(seq),MAX(seq) FROM events WHERE seq IS NOT NULL"),
                         [(1200, 1, 1200)])

    def test_cursor_preserves_partial_lines_and_resumes_after_replacement(self):
        path = self.directory / f"{date.today().isoformat()}.jsonl"
        first = self.hook(ts=self.now)
        second = self.hook(ts=self.now + 1)
        path.write_text(json.dumps(first) + "\n" + json.dumps(second), encoding="utf-8")
        self.timeline.start(self.home)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT seq FROM events WHERE seq IS NOT NULL"), [(1,)])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n")
        self.timeline.start(self.home)
        self.timeline.stop()
        replacement = path.with_suffix(".replacement")
        replacement.write_text(json.dumps(first) + "\n" + json.dumps(second) + "\n"
                               + json.dumps(self.hook(ts=self.now + 2)) + "\n", encoding="utf-8")
        replacement.replace(path)
        self.timeline.start(self.home)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT seq FROM events WHERE seq IS NOT NULL ORDER BY seq"), [(1,), (2,), (3,)])

    def test_timeline_leaves_all_eight_sse_subscriptions_available(self):
        self.timeline.start(self.home)
        subscribers = [self.events.subscribe() for _ in range(8)]
        for subscriber in subscribers:
            self.addCleanup(lambda q=subscriber: self.events.unsubscribe(q))
        self.assertTrue(all(q is not None for q in subscribers))
        self.assertIsNone(self.events.subscribe())
        self.append(self.hook())
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL"), [(1,)])

    def test_ask_open_close_resolution_waited_seconds_and_missing_roster(self):
        self.timeline.start(self.home)
        self.append(self.hook("PermissionRequest"))
        self.timeline.record_states([self.employee(question="PRIVATE_QUESTION")], self.now + 1)
        self.timeline.record_states([], self.now + 10)
        self.timeline.record_ask_resolved("project-a", "", 9, self.now + 10)
        self.timeline.record_ask_resolved("project-a", "", 9, self.now + 10)
        self.timeline.stop()
        self.assertEqual(self.query("SELECT start,end FROM spans WHERE kind='ask'"), [(self.now, self.now + 10)])
        stats = json.loads(self.query("SELECT json FROM daily")[0][0])
        self.assertEqual(stats["askResolved"], 1)
        self.assertEqual(stats["waitedSec"], 9)

    def test_prune_boundaries_startup_and_day_rollover(self):
        self.timeline.start(self.home)
        self.timeline.stop()
        today = date.today()
        with closing(sqlite3.connect(self.path)) as db, db:
            for table, days in (("events", 90), ("spans", 180), ("daily", 400)):
                for age in (days, days + 1):
                    day = (today - timedelta(days=age)).isoformat()
                    if table == "daily":
                        db.execute("INSERT INTO daily VALUES (?,'{}',0)", (day,))
                    else:
                        db.execute(f"INSERT INTO {table}(day) VALUES (?)", (day,))
        self.timeline.start(self.home)
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events") == [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM spans"), [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM daily"), [(1,)])
        with patch.object(self.timeline, "date") as clock:
            clock.today.return_value = today + timedelta(days=1)
            self.wait_for(lambda: self.query("SELECT COUNT(*) FROM daily") == [(0,)])
            self.assertEqual(self.query("SELECT COUNT(*) FROM events"), [(0,)])
            self.assertEqual(self.query("SELECT COUNT(*) FROM spans"), [(0,)])
            self.timeline.stop()

    def test_zero_byte_and_corrupt_database_recreated(self):
        for contents in (b"", b"not a SQLite database"):
            with self.subTest(contents=contents):
                self.path.write_bytes(contents)
                self.path.chmod(0o644)
                self.timeline.start(self.home)
                self.timeline.record_states([self.employee()], self.now)
                self.timeline.stop()
                self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])
                self.assertEqual(self.query("SELECT COUNT(*) FROM sessions"), [(1,)])
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_disabled_or_missing_events_directory_does_not_create_database(self):
        with patch.dict(os.environ, {"OFFICE_TIMELINE": "0"}):
            self.timeline.start(self.home)
            self.timeline.record_states([self.employee()], self.now)
            self.timeline.record_ask_resolved("project-a", "session-a", 1, self.now)
        self.assertIsNone(self.timeline._WRITER)
        self.assertFalse(self.path.exists())
        missing = self.home / "missing"
        self.timeline.start(missing)
        self.assertFalse(missing.exists())
        self.assertTrue(self.timeline._WRITER.thread.is_alive())
        self.timeline.stop()
        self.assertFalse(missing.exists())

    def test_writer_waits_without_writing_then_starts_when_events_appear(self):
        missing = self.home / "late"
        self.timeline.start(missing)
        writer = self.timeline._WRITER
        self.timeline.record_states([self.employee()], self.now)
        time.sleep(0.06)
        self.assertFalse(missing.exists())
        self.assertIsNone(writer.last_error)
        directory = missing / self.events.EVENTS_DIR
        directory.mkdir(parents=True)
        (directory / f"{date.today().isoformat()}.jsonl").write_text(json.dumps(self.hook()) + "\n", encoding="utf-8")
        self.path = missing / self.timeline.DB_FILE
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL") == [(1,)])
        self.assertIs(writer, self.timeline._WRITER)
        self.assertEqual(self.query("SELECT label FROM spans WHERE kind='state'"), [("working",)])

    def test_connection_failure_bounds_queue_and_keeps_latest_state(self):
        with patch.object(self.timeline, "_connect", side_effect=OSError("offline")):
            self.timeline.start(self.home)
            self.wait_for(lambda: self.timeline._WRITER.last_error == "OSError")
            writer = self.timeline._WRITER
            for n in range(1000):
                self.timeline.record_states([self.employee(state="working")], self.now + n)
            self.assertLessEqual(writer.commands.qsize(), self.timeline.MAX_COMMANDS)
            for n in range(1000, self.timeline.MAX_COMMANDS * 3):
                self.timeline.record_states([self.employee(state="waiting")], self.now + n)
            self.assertLessEqual(writer.commands.qsize(), self.timeline.MAX_COMMANDS)
            self.assertFalse(self.path.exists())
        self.wait_for(lambda: self.query("SELECT lastSeen FROM sessions") == [(self.now + self.timeline.MAX_COMMANDS * 3 - 1,)])
        self.assertEqual(self.query("SELECT label FROM spans WHERE kind='state' AND end IS NULL"), [("waiting",)])

    def test_overflow_recovery_does_not_count_missing_wait_as_active_xp(self):
        writer = self.timeline._Timeline(self.home)
        base = self.now - 7000
        row = {"sid": "session-a", "vendor": "codex", "cwdh": "project-hash",
               "projectId": "session-avatar-id", "name": "Demo", "state": "working", "attention": False}
        with closing(self.timeline._connect(self.path)) as db:
            writer.batch(db, [("states", ([row], base))])
            writer.commands.put_nowait(("states", ([dict(row, state="waiting")], base + 1)))
            failed = writer.commands.drain()
            with patch.object(writer, "file_hooks", side_effect=sqlite3.OperationalError("offline")):
                with self.assertRaises(sqlite3.OperationalError):
                    writer.batch(db, failed)
            writer.commands.restore(failed)
            # Overflow more than once, including a working -> waiting -> working
            # interval that the former latest-only compaction silently extended.
            for n in range(2, 6002):
                writer.commands.put_nowait(("states", ([dict(row, state="waiting")], base + n)))
            writer.commands.put_nowait(("states", ([row], base + 6002)))
            self.assertLessEqual(writer.commands.qsize(), self.timeline.MAX_COMMANDS)
            writer.batch(db, writer.commands.drain())
        facts = self.timeline._snapshot(self.home, self.now)[1]
        active = sum(f.get("activeMin", 0) for f in facts)
        self.assertAlmostEqual(active, 1 / 60)
        self.assertEqual(sum(f["ev"] == "turnCompleted" for f in facts), 1)
        growth = self.timeline.growth_from_events(facts)
        self.assertAlmostEqual(growth["office"]["breakdown"]["activeMin"]["xp"], 1 / 300)

    def test_overflow_keeps_answer_session_metadata_with_or_without_hooks(self):
        for hooked in (False, True):
            with self.subTest(hooked=hooked), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                writer = self.timeline._Timeline(home)
                writer.directory.mkdir(parents=True)
                base = self.now - 4000
                other = {"sid": "other", "vendor": "claude", "projectId": "other-project",
                         "state": "working", "attention": False}
                row = dict(other, sid="departed", projectId="session-avatar-id",
                           cwdh="project-hash", name="Demo", state="waiting", attention=True)
                writer.commands.put_nowait(("states", ([other], base)))
                writer.commands.put_nowait(("states", ([other, row], base + 1)))
                writer.commands.put_nowait(("resolved", ("session-avatar-id", "departed", 60, base + 61)))
                for n in range(62, 3062):
                    writer.commands.put_nowait(("states", ([other], base + n)))
                self.assertLessEqual(writer.commands.qsize(), self.timeline.MAX_COMMANDS)
                with closing(self.timeline._connect(writer.path)) as db:
                    if hooked:
                        writer.hook(db, self.hook("SessionEnd", ts=base + 62,
                                                 sid="departed", cwdh="project-hash"), "1")
                        db.commit()
                    writer.batch(db, writer.commands.drain())
                    self.assertEqual(db.execute("SELECT projectId FROM sessions WHERE sid='departed'").fetchone(),
                                     ("session-avatar-id",))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM spans WHERE sid='departed' AND end IS NULL").fetchone(), (0,))
                facts = self.timeline._snapshot(home, self.now)[1]
                answers = [f for f in facts if f["ev"] == "askResolved"]
                self.assertEqual([(f["sid"], f["projectId"], f["waitedSec"]) for f in answers],
                                 [("departed", "session-avatar-id", 60)])

    def test_locked_database_bounds_retries_and_recovers_all_file_events(self):
        self.timeline.start(self.home)
        self.timeline.stop()
        with closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            self.timeline.start(self.home)
            self.wait_for(lambda: self.timeline._WRITER.last_error == "OperationalError")
            for n in range(self.timeline.MAX_COMMANDS * 2):
                self.timeline.record_states([self.employee()], self.now + n)
            self.append(*(self.hook(ts=self.now + n / 1000) for n in range(1200)))
            self.assertLessEqual(self.timeline._WRITER.commands.qsize(), self.timeline.MAX_COMMANDS)
            blocker.rollback()
        self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL") == [(1200,)])
        self.assertEqual(self.query("SELECT MIN(seq),MAX(seq),COUNT(DISTINCT seq) FROM events WHERE seq IS NOT NULL"), [(1, 1200, 1200)])

    def test_writer_exception_rolls_back_and_retries_without_losing_batch(self):
        entered = threading.Event()
        original = self.timeline._Timeline.file_hooks
        attempts = [True]

        def fail_after_writes(writer, db):
            original(writer, db)
            if attempts:
                attempts.pop()
                entered.set()
                raise sqlite3.OperationalError("simulated writer failure")

        with patch.object(self.timeline._Timeline, "file_hooks", fail_after_writes):
            self.timeline.start(self.home)
            self.append(self.hook())
            self.assertTrue(entered.wait(2))
            self.wait_for(lambda: self.query("SELECT COUNT(*) FROM events WHERE seq IS NOT NULL") == [(1,)])
        self.timeline.stop()
        self.assertEqual(self.query("SELECT COUNT(*) FROM events WHERE ev='hire'"), [(1,)])
        self.assertEqual(self.query("SELECT v FROM meta WHERE k='last_seq'"), [("1",)])

    def test_writer_failure_does_not_break_office_json_and_wiring_is_local(self):
        office = load_module("office_timeline_server", "office_server.py")
        with patch.dict(sys.modules, {"office_timeline": self.timeline}), \
                patch.object(office, "office_events", self.events), \
                patch.object(self.timeline, "_connect", side_effect=OSError("unavailable")):
            self.timeline.start(self.home)
            self.wait_for(lambda: self.timeline._WRITER.last_error == "OSError")
            data = office.office_json()
            self.assertIsInstance(data["employees"], list)
            self.assertNotIn("timeline", data)
            self.assertFalse(self.path.exists())
            self.timeline.stop()
        with patch.dict(sys.modules, {"office_timeline": self.timeline}), \
                patch.object(self.timeline, "record_states", side_effect=RuntimeError("queue failed")):
            self.assertIsInstance(office.scan_office(), dict)

    def test_server_calls_record_states_and_ask_resolved(self):
        office = load_module("office_timeline_wiring", "office_server.py")
        recorder = Mock()
        with patch.dict(sys.modules, {"office_timeline": recorder}), \
                patch.object(office.source_codex, "codex_employees", return_value=([], {})):
            office.scan_office()
            recorder.record_states.assert_called_once()
            seen, resolved = office._attn_track({"project-a": self.now},
                [{"projectId": "project-a", "session": "session-a"}], self.now + 8)
            self.assertEqual((seen, resolved), ({}, [8]))
            recorder.record_ask_resolved.assert_called_once_with("project-a", "", 8, self.now + 8)

    def test_project_ask_resolution_belongs_to_original_session_after_lead_changes(self):
        office = load_module("office_timeline_ask_owner", "office_server.py")
        a = self.employee(question="private", age=0)
        b = self.employee(session="session-b", state="waiting", age=1)
        self.timeline.start(self.home)
        with patch.dict(sys.modules, {"office_timeline": self.timeline}):
            roster = office.group_by_project([a, b], mode="project")
            pid = roster[0]["projectId"]
            self.assertEqual(roster[0]["session"], a["session"])
            self.timeline.record_states([dict(a, projectId=pid), dict(b, projectId=pid)], self.now)
            seen, resolved = office._attn_track({}, roster, self.now)
            self.assertEqual(resolved, [])
            # Keep the first owner even if another session asks in the same project.
            waiting = office.group_by_project([dict(a, question="", age=3), dict(b, question="private")], mode="project")
            seen, _ = office._attn_track(seen, waiting, self.now + 5)
            self.assertEqual(seen[pid]["session"], a["session"])
            a = dict(a, question="", age=3)
            roster = office.group_by_project([a, b], mode="project")
            self.assertEqual(roster[0]["session"], b["session"])
            self.timeline.record_states([dict(a, projectId=pid), dict(b, projectId=pid)], self.now + 10)
            seen, resolved = office._attn_track(seen, roster, self.now + 10)
        self.timeline.stop()
        self.assertEqual((seen, resolved), ({}, [10]))
        self.assertEqual(self.query("SELECT sid,start,end FROM spans WHERE kind='ask'"),
                         [(a["session"], self.now, self.now + 10)])
        self.assertEqual(self.query("SELECT s.sid,a.waitedSec FROM answers a JOIN spans s ON s.id=a.spanId"),
                         [(a["session"], 10)])
        digest = self.timeline.digest_json(self.home, since=0, now=self.now + 11)
        self.assertEqual(digest["totals"]["asksAnswered"], 1)

    def test_dump_and_disabled_main_skip_timeline_start(self):
        office = load_module("office_timeline_main", "office_server.py")
        with patch.object(sys, "argv", ["office_server.py", "--dump"]), \
                patch.object(office, "scan_office", return_value={}), \
                patch("builtins.print"), patch.object(office.importlib, "import_module") as importer:
            office.main()
            importer.assert_not_called()
        with patch.object(sys, "argv", ["office_server.py"]), \
                patch.dict(os.environ, {"OFFICE_TIMELINE": "0", "OFFICE_EVENTS": "0"}), \
                patch.object(office, "_install_ts_logging"), patch.object(office, "_OfficeHTTPServer"), \
                patch.object(office, "start_watcher"), patch("builtins.print"), \
                patch.object(office.importlib, "import_module") as importer:
            office.main()
            importer.assert_not_called()

    def golden(self):
        base = datetime.combine(date.today(), datetime.min.time()).timestamp() + 3600
        self.timeline.start(self.home)
        self.append(self.hook("SessionStart", ts=base),
                    *(self.hook("TaskCompleted", ts=base + n, task=f"task-{n}") for n in range(1, 10)),
                    self.hook(ts=base + 400, tool="Bash", kind="git:commit"),
                    self.hook("PreToolUse", ts=base + 401, tool="Bash", kind="git:commit"),
                    self.hook("PostToolUseFailure", ts=base + 402, tool="Bash", kind="git:commit", ok=False),
                    self.hook("PermissionRequest", ts=base + 600))
        a = self.employee()
        cx = self.employee(session="cx-demo", vendor="codex")
        self.timeline.record_states([a, cx], base)
        self.timeline.record_states([a, dict(cx, state="waiting")], base + 300)
        self.timeline.record_states([dict(a, state="waiting", question="private")], base + 600)
        self.timeline.record_states([], base + 900)
        self.timeline.record_ask_resolved("project-a", "session-a", 300, base + 900)
        self.timeline.record_ask_resolved("project-a", "session-a", 300, base + 900)
        self.timeline.stop()
        return base

    def test_digest_counts_passed_test_runs_without_changing_xp(self):
        """R147: 「今日の 1 枚」のテスト緑＝ランナーの要約が合格だった回だけ（失敗・Failure・Pre は数えない）。XP の材料には入れない。"""
        base = self.golden()
        plain = self.timeline.digest_json(self.home, since=0, now=base + 901)
        self.timeline.start(self.home)
        self.append(self.hook(ts=base + 410, tool="Bash", kind="test"),
                    self.hook(ts=base + 411, tool="Bash", kind="test"),
                    self.hook(ts=base + 412, tool="Bash", kind="test", ok=False),
                    self.hook("PostToolUseFailure", ts=base + 413, tool="Bash", kind="test", ok=False),
                    self.hook("PreToolUse", ts=base + 414, tool="Bash", kind="test"))
        self.timeline.stop()
        with self.timeline._READ_LOCK:
            self.timeline._READ_CACHE.clear()
        digest = self.timeline.digest_json(self.home, since=0, now=base + 902)
        self.assertEqual(digest["totals"]["testsPassed"], 2)
        self.assertEqual({s["sid"]: s["testsPassed"] for s in digest["sessions"]},
                         {"session-a": 2, "cx-demo": 0})
        self.assertEqual(digest["totals"]["xp"], plain["totals"]["xp"])
        self.assertEqual(digest["totals"]["commits"], plain["totals"]["commits"])
        self.assertNotIn("testsPassed", digest["growth"]["office"]["breakdown"])
        self.assertNotIn("testsPassed", self.timeline._RATES)

    def test_digest_golden_observed_tasks_commits_minutes_xp_level(self):
        base = self.golden()
        before = self.path.read_bytes()
        digest = self.timeline.digest_json(self.home, since=0, now=base + 901)
        self.assertTrue(digest["available"])
        totals = digest["totals"]
        self.assertEqual({key: totals[key] for key in (
            "activeMin", "waitingMin", "tasksDone", "commits", "asksAnswered", "hires", "xp", "level")},
            {"activeMin": 15, "waitingMin": 10, "tasksDone": 9, "commits": 1,
             "asksAnswered": 1, "hires": 2, "xp": 114, "level": 1})
        self.assertEqual(totals["tools"], {"Bash": 1})
        self.assertEqual(totals["testsPassed"], 0)
        self.assertEqual((totals["avgWaitSec"], totals["medianWaitSec"]), (300, 300))
        self.assertEqual([s["activeMin"] for s in digest["sessions"]], [5, 10])
        growth = self.timeline.growth_json(self.home, now=base + 901)
        self.assertEqual(growth["office"]["xp"], 114)
        self.assertEqual(growth["office"]["nextAt"], 400)
        self.assertEqual(growth["byProject"]["project-a"]["level"], 1)
        self.assertEqual(sum(v["xp"] for v in growth["office"]["breakdown"].values()), 114)
        self.assertEqual(before, self.path.read_bytes())
        self.assertNotIn("private", json.dumps(digest))

    def test_growth_zero_boundaries_tokens_fast_answers_and_purity(self):
        growth = self.timeline.growth_from_events
        zero = growth([])["office"]
        self.assertEqual((zero["xp"], zero["level"], zero["nextAt"]), (0, 0, 100))
        self.assertEqual(set(zero["breakdown"]), {"tasksDone", "commits", "asksAnswered", "fastAnswers",
                                                "activeMin", "hires", "turnsCompleted"})
        self.assertTrue(all(part == {"count": 0, "xp": 0} for part in zero["breakdown"].values()))
        self.assertEqual(growth([])["streak15"], 0)
        for xp, level in ((99, 0), (100, 1), (400, 2)):
            rows = [{"ev": "active", "activeMin": xp * 5, "projectId": "p1"}]
            self.assertEqual((growth(rows)["office"]["xp"], growth(rows)["office"]["level"]), (xp, level))
        rows = [{"sid": "s1", "ev": "askResolved", "waitedSec": waited, "projectId": "p1"}
                for waited in (0, 300, 301)]
        original = json.dumps(rows)
        with patch.object(self.timeline.time, "time", side_effect=AssertionError("clock used")), \
                patch.object(self.timeline, "_reader", side_effect=AssertionError("I/O used")):
            result = growth(rows)
            self.assertEqual(result["office"]["xp"], 8)
            self.assertEqual(result, growth([dict(row, tokens=10**12, tokens_used=10**15) for row in rows]))
        self.assertEqual(original, json.dumps(rows))
        self.assertEqual(result["office"]["breakdown"]["fastAnswers"]["count"], 2)

    def test_growth_project_sum_and_no_path_output(self):
        rows = [{"ev": "TaskCompleted", "sid": "a", "task": "one", "projectId": "p1"},
                {"ev": "hire", "sid": "b", "projectId": "p2"},
                {"ev": "hire", "sid": "c", "projectId": "/private/path"}]
        result = self.timeline.growth_from_events(rows + [rows[0]])
        self.assertEqual(result["office"]["xp"], 20)
        self.assertEqual(sum(p["xp"] for p in result["byProject"].values()), 20)
        self.assertNotIn("/private/path", json.dumps(result))

    def test_streak_median_boundary_empty_days_and_today(self):
        rows = [{"ev": "askResolved", "waitedSec": waited, "day": day}
                for day, waited in (("2026-09-01", 901), ("2026-09-03", 100),
                                    ("2026-09-03", 200), ("2026-09-03", 2000))]
        self.assertEqual(self.timeline.growth_from_events(rows, "2026-09-05")["streak15"], 4)
        rows.append({"ev": "askResolved", "waitedSec": 900, "day": "2026-09-05"})
        self.assertEqual(self.timeline.growth_from_events(rows, "2026-09-05")["streak15"], 0)

    def test_unanswered_closed_spans_do_not_receive_answer_xp(self):
        self.timeline.start(self.home)
        self.timeline.record_states([self.employee(question="private")], self.now)
        self.timeline.record_states([], self.now + 300)
        self.timeline.stop()
        digest = self.timeline.digest_json(self.home, since=0, now=self.now + 301)
        self.assertEqual(digest["totals"]["asksAnswered"], 0)

    def test_digest_since_seen_default_clips_spans_and_cache_expires(self):
        base = self.golden()
        self.timeline.mark_seen(self.home, base + 450)
        digest = self.timeline.digest_json(self.home, now=base + 901)
        self.assertEqual(digest["since"], base + 450)
        self.assertEqual((digest["totals"]["activeMin"], digest["totals"]["xp"]), (2.5, 3.5))
        full = self.timeline.digest_json(self.home, since=0, now=base + 901)
        full["sessions"].clear()
        with closing(sqlite3.connect(self.path)) as db, db:
            self.timeline._event(db, {"ts": base + 902, "ev": "TaskCompleted", "sid": "session-a", "task": "new"})
        cached = self.timeline.digest_json(self.home, since=0, now=base + 959)
        fresh = self.timeline.digest_json(self.home, since=0, now=base + 961)
        self.assertEqual(len(cached["sessions"]), 2)
        self.assertEqual((cached["totals"]["tasksDone"], fresh["totals"]["tasksDone"]), (9, 10))

    def test_day_boundary_and_open_span_only_until_last_observation(self):
        midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
        self.timeline.start(self.home)
        self.timeline.record_states([self.employee()], midnight - 300)
        self.timeline.record_states([self.employee()], midnight + 300)
        self.timeline.stop()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.assertEqual(self.timeline.digest_json(self.home, day=yesterday, since=0,
                         now=midnight + 3600)["totals"]["activeMin"], 5)
        self.assertEqual(self.timeline.digest_json(self.home, since=0,
                         now=midnight + 3600)["totals"]["activeMin"], 5)

    def test_timeline_since_sid_limit_and_missing_disabled_database(self):
        empty = self.timeline.digest_json(self.home, since=0, now=self.now)
        self.assertFalse(empty["available"])
        self.assertEqual(empty["totals"]["xp"], 0)
        self.assertFalse(self.path.exists())
        base = self.golden()
        result = self.timeline.timeline_json(self.home, since=base + 399, sid="session-a", limit=2)
        self.assertEqual([row["ts"] for row in result["events"]], [base + 402, base + 600])
        with patch.dict(os.environ, {"OFFICE_TIMELINE": "0"}):
            self.assertFalse(self.timeline.digest_json(self.home, since=0)["available"])
            self.assertEqual(self.timeline.timeline_json(self.home)["events"], [])

    def request(self, office, method, path, headers=None, peer="127.0.0.1"):
        handler = office.Handler.__new__(office.Handler)
        handler.path = path
        handler.headers = {"Host": "127.0.0.1", **(headers or {})}
        handler.client_address = (peer, 12345)
        handler.rfile = io.BytesIO(b"")
        handler._send = Mock()
        getattr(handler, "do_" + method)()
        code, body, _ = handler._send.call_args.args
        return code, json.loads(body)

    def test_api_auth_validation_seen_rmw_and_server_time(self):
        office = load_module("office_timeline_api", "office_server.py")
        local = {"X-Office-Local": "1"}
        for method, path in (("GET", "/api/digest"), ("GET", "/api/timeline"), ("POST", "/api/seen")):
            self.assertEqual(self.request(office, method, path)[0], 403)
            self.assertEqual(self.request(office, method, path, {**local, "Origin": "https://example.invalid"})[0], 403)
            self.assertEqual(self.request(office, method, path, {**local, "Host": "example.invalid"})[0], 403)
            self.assertEqual(self.request(office, method, path, local, peer="192.0.2.1")[0], 403)
            self.assertEqual(self.request(office, method, path, local)[0], 200)
        for path in ("/api/timeline?limit=0", "/api/timeline?limit=501", "/api/timeline?sid=../a",
                     "/api/digest?day=2026-02-30", "/api/digest?since=nan", "/api/digest?since=-1",
                     "/api/digest?since=1&since=2", "/api/timeline?since=", "/api/timeline?since=inf"):
            self.assertEqual(self.request(office, "GET", path, local)[0], 400, path)
        path = self.home / self.timeline.SEEN_FILE
        path.write_text(json.dumps({"seenAt": 1, "other": {"preserved": True}}))
        with patch.object(office.time, "time", return_value=self.now):
            code, response = self.request(office, "POST", "/api/seen", local)
        self.assertEqual((code, response["seenAt"]), (200, self.now))
        self.timeline.mark_seen(self.home, self.now - 10)
        self.assertEqual(json.loads(path.read_text()), {"seenAt": self.now, "other": {"preserved": True}})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_seen_parallel_rmw_keeps_latest_timestamp(self):
        threads = [threading.Thread(target=self.timeline.mark_seen, args=(self.home, self.now + i))
                   for i in range(10)]
        for thread in reversed(threads):
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.timeline._read_seen(self.home)["seenAt"], self.now + 9)

    def test_daily_report_prefers_digest_median_and_office_exposes_growth(self):
        base = self.golden()
        office = load_module("office_timeline_report", "office_server.py")
        digest = self.timeline.digest_json(self.home, since=0, now=base + 901)
        with patch.object(office.office_timeline, "digest_json", return_value=digest), \
                patch.object(office, "_HOME", self.home):
            _title, body, md = office.build_daily_report({"tasks": {}, "roster": []}, date.today().isoformat())
        self.assertIn("❗1件に答えた", body)   # D13 通知本文 v2
        self.assertIn("待たせ中央値 5分", md)
        growth = self.timeline.growth_json(self.home, now=base + 901)
        with patch.object(office.office_timeline, "growth_json", return_value=growth):
            exposed = office.office_json()["growth"]
        # R123-C: 全体のレベル・連続日数はそのまま、byProject はいま居る人の分だけ（ここでは誰も居ない）
        self.assertEqual({k: v for k, v in exposed.items() if k not in ("byProject", "maxSeen")},
                         {k: v for k, v in growth.items() if k not in ("byProject", "maxSeen")})
        self.assertEqual(exposed["byProject"], {})

    def test_office_json_growth_keeps_only_present_projects(self):
        """R123-C: byProject は timeline の全件ではなく、名簿に居るプロジェクトの分だけ（使うほど太らない）。
        growth_json のキャッシュの dict は書き換えない。"""
        office = load_module("office_timeline_present", "office_server.py")
        cached = {"byProject": {"p-here": {"xp": 10, "level": 0}, "p-gone": {"xp": 990, "level": 3},
                                "s-here": {"xp": 5, "level": 0}},
                  "office": {"xp": 1005, "level": 3, "nextAt": 1600}, "streak15": 2}
        roster = [{"projectId": "p-here", "session": "s-x", "sessions": []}]
        employees = [{"session": "s-here"}]
        out = office.present_growth(cached, roster, employees)
        self.assertEqual(sorted(out["byProject"]), ["p-here", "s-here"])
        self.assertEqual(out["office"], cached["office"])
        self.assertEqual(out["streak15"], 2)
        self.assertEqual(sorted(cached["byProject"]), ["p-gone", "p-here", "s-here"], "キャッシュの dict を書き換えた")
        self.assertEqual(office.present_growth({"office": {}}, [], [])["byProject"], {})

    # ---- R115: 読み手は必要な行だけを読む（全行を読んだ R115 前と同じ結果） ----

    def legacy_read(self, now):
        """R115 前の `_snapshot`（全行 → facts・キャッシュ無し）の写し。新しい読み手の正解。"""
        t = self.timeline
        with closing(t._reader(self.home)) as db:
            sessions = {row["sid"]: dict(row) for row in db.execute("SELECT * FROM sessions")}
            events = [dict(row) for row in db.execute("SELECT * FROM events ORDER BY ts,id")]
            spans = [dict(row) for row in db.execute("SELECT * FROM spans")]
            answers = {row["spanId"]: dict(row) for row in db.execute("SELECT * FROM answers")}
            resolved = {row["k"] for row in db.execute("SELECT k FROM meta WHERE k LIKE 'resolved:%'")}
        facts = [dict(e, projectId=t._project(sessions.get(e["sid"], {}).get("projectId"))) for e in events]
        answered = {(s["sid"], s["start"]) for s in spans if s["id"] in answers}
        last = {(s["sid"], s["start"]): s["id"] for s in spans if s["kind"] == "ask"}
        for s in spans:
            if s["sid"] not in sessions or s["start"] is None:
                continue
            session = sessions[s["sid"]]
            base = {"sid": s["sid"], "vendor": session["vendor"], "projectId": t._project(session["projectId"])}
            if s["kind"] == "state":
                start = s["start"]
                end = min(now, s["end"] if s["end"] is not None else session["lastSeen"])
                while start < end:
                    day = datetime.fromtimestamp(start).date()
                    stop = min(end, datetime.combine(day + timedelta(days=1), datetime.min.time()).timestamp())
                    working = s["label"] == "working"
                    facts.append(dict(base, ev="active" if working else "state", state=s["label"], start=start,
                                      ts=stop, day=day.isoformat(), activeMin=(stop - start) / 60 if working else 0))
                    start = stop
            elif s["kind"] == "ask":
                answer = answers.get(s["id"])
                key = "resolved:" + hashlib.sha256(json.dumps([s["sid"], s["start"]]).encode()).hexdigest()
                if (answer is None and s["end"] is not None and (s["sid"], s["start"]) not in answered
                        and last.get((s["sid"], s["start"])) == s["id"] and key in resolved):
                    answer = {"ts": s["end"], "waitedSec": s["end"] - s["start"]}
                if answer is not None:
                    facts.append(dict(base, ev="askResolved", ts=answer["ts"], day=t._day(answer["ts"]),
                                      waitedSec=answer["waitedSec"]))
        return sessions, facts

    def legacy_growth(self, now):
        facts = [row for row in self.legacy_read(now)[1] if row["ts"] <= now]
        return self.timeline.growth_from_events(facts, self.timeline._day(now))

    def legacy_digest(self, day, since, now):
        t = self.timeline
        parsed = date.fromisoformat(day)
        start = max(since, datetime.combine(parsed, datetime.min.time()).timestamp())
        end = min(now, datetime.combine(parsed + timedelta(days=1), datetime.min.time()).timestamp())
        metadata, all_facts = self.legacy_read(now)
        facts = []
        for row in all_facts:
            if row["ev"] in ("active", "state"):
                left, right = max(start, row["start"]), min(end, row["ts"])
                if left < right:
                    facts.append(dict(row, start=left, ts=right,
                                      activeMin=(right - left) / 60 if row["ev"] == "active" else 0))
            elif start <= row["ts"] < end:
                facts.append(row)
        growth = t.growth_from_events(facts, day)
        growth["streak15"] = t._streak([row for row in all_facts if row["ts"] <= end], parsed)

        def metrics(rows):
            counts, tools, waits = t._measure(rows)
            return {**{key: round(value, 9) for key, value in counts.items()}, "tools": tools,
                    "testsPassed": sum(1 for r in rows if r.get("ev") == "PostToolUse"
                                       and r.get("kind") == "test" and r.get("ok")),
                    "waitingMin": round(sum((r["ts"] - r["start"]) / 60 for r in rows
                                            if r.get("state") == "waiting"), 9),
                    "avgWaitSec": sum(waits) / len(waits) if waits else 0,
                    "medianWaitSec": median(waits) if waits else 0}

        sessions = [{"sid": sid, "vendor": metadata.get(sid, {}).get("vendor", ""),
                     "name": metadata.get(sid, {}).get("name", ""),
                     "projectId": t._project(metadata.get(sid, {}).get("projectId")),
                     **metrics([r for r in facts if r["sid"] == sid])}
                    for sid in sorted({r["sid"] for r in facts})]
        totals = metrics(facts)
        totals.update(xp=growth["office"]["xp"], level=growth["office"]["level"])
        return {"day": day, "since": since, "sessions": sessions, "totals": totals, "hires": totals["hires"],
                "streak15": growth["streak15"], "growth": growth,
                "available": any(r.get("day") == day for r in all_facts)}

    def edge_case_database(self):
        """同じ project の 2 セッション（作業が日を跨いで交互）・待つだけの project・Codex の turn・
        掃除で hire だけ消えた古いセッション・sessions に無い sid・不正な projectId・未来の event・
        answers の無い旧い解消キー・数えない PostToolUse を 1 つの DB に揃える。"""
        t = self.timeline
        midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
        d1, d2 = midnight - 86400, midnight - 2 * 86400
        writer = t._Timeline(self.home)

        def row(sid, state, project, vendor="claude", attention=False):
            return {"sid": sid, "vendor": vendor, "cwdh": "c" + sid, "projectId": project, "name": "N" + sid,
                    "state": state, "attention": attention}

        a = lambda state, **kw: row("a1", state, "shared", **kw)
        b = lambda state, **kw: row("a2", state, "shared", **kw)
        w = lambda state: row("w", state, "waitonly")
        cx = lambda state: row("cx", state, "cxp", "codex")
        bad = lambda state: row("bad", state, "/private/path")
        asked = d1 + 10 * 3600
        with closing(t._connect(self.path)) as db:
            writer.batch(db, [
                ("states", ([a("working"), b("waiting"), w("waiting"), cx("working"), bad("working")], d2 + 22 * 3600)),
                ("states", ([a("working"), b("working"), w("resting"), cx("waiting"), bad("waiting")], d1 + 3600)),
                ("states", ([a("waiting", attention=True), b("working", attention=True), w("waiting"),
                             cx("working")], asked)),
                ("states", ([a("waiting"), b("working"), w("waiting"), cx("working")], asked + 400)),
                ("resolved", ("shared", "a1", 400, asked + 400)),
                ("resolved", ("shared", "a2", 1000, asked + 400)),
                ("states", ([a("working"), b("waiting"), w("resting"), cx("working")], midnight + 7200)),
            ])
            hooks = [("a1", "TaskCompleted", d1 + 7200, {"task": "t1"}), ("a1", "TaskCompleted", d1 + 7300, {"task": "t1"}),
                     ("a1", "TaskCompleted", d1 + 7400, {}), ("a1", "TaskCompleted", d1 + 7500, {"task": "t2", "ok": False}),
                     ("a2", "PostToolUse", d1 + 8000, {"tool": "Bash", "kind": "git:commit"}),
                     ("a2", "PostToolUse", d1 + 8100, {"tool": "Bash", "kind": "git:commit", "ok": False}),
                     ("a2", "PostToolUseFailure", d1 + 8200, {"tool": "Bash", "kind": "git:commit", "ok": False}),
                     ("a2", "PostToolUse", d1 + 8300, {"tool": "Bash", "kind": "git:push"}),
                     ("a2", "PostToolUse", midnight + 600, {"tool": "Bash", "kind": "test"}),
                     ("a2", "PostToolUse", midnight + 700, {"tool": "Read"}),
                     ("a2", "PreToolUse", midnight + 800, {"tool": "Bash", "kind": "git:commit"}),
                     ("old", "PreToolUse", d1 + 9000, {"tool": "Read"}),
                     ("a1", "TaskCompleted", midnight + 4 * 3600, {"task": "future"})]
            with db:
                for n, (sid, ev, ts, extra) in enumerate(hooks):
                    writer.hook(db, self.hook(ev, ts=ts, sid=sid, **extra), f"edge:{n}")
                db.execute("DELETE FROM events WHERE ev='hire' AND sid IN ('old','w')")
                db.execute("DELETE FROM answers WHERE spanId IN (SELECT id FROM spans WHERE sid='a2' AND kind='ask')")
                t._event(db, {"sid": "ghost", "ts": d1 + 5 * 3600, "ev": "TaskCompleted", "task": "g"})
                t._event(db, {"sid": "ghost2", "ts": d1 + 6 * 3600, "ev": "PreToolUse"})
                # 別の UTC オフセットで書かれた行: 保存した day（昨日）と時計の日付（今日 00:30）が違う
                t._event(db, {"sid": "a1", "ts": midnight + 1800, "ev": "TaskCompleted", "task": "tz"})
                db.execute("UPDATE events SET day=? WHERE task='tz'", (t._day(d1),))
        return midnight, d1

    def test_readers_equal_reading_every_row_on_edge_cases(self):
        """R115: 必要な行だけ読む growth_json／digest_json が、全行を読んでいた R115 前の結果と JSON（型まで）で一致する。"""
        t = self.timeline
        midnight, d1 = self.edge_case_database()
        now = midnight + 3 * 3600
        for at in (now, d1 + 12 * 3600, midnight - 0.000001):
            with self.subTest(growth_at=at):
                t._READ_CACHE.clear()
                self.assertEqual(json.dumps(t.growth_json(self.home, at), sort_keys=True),
                                 json.dumps(self.legacy_growth(at), sort_keys=True))
        for day in [(date.today() - timedelta(days=n)).isoformat() for n in range(4)]:
            for since in (0.0, d1 + 9 * 3600):
                with self.subTest(day=day, since=since):
                    t._READ_CACHE.clear()
                    self.assertEqual(json.dumps(t.digest_json(self.home, day=day, since=since, now=now), sort_keys=True),
                                     json.dumps(self.legacy_digest(day, since, now), sort_keys=True))
        # 一致が偶然でない＝端の形が実際に結果へ出ている
        t._READ_CACHE.clear()
        growth = t.growth_json(self.home, now)["byProject"]
        self.assertEqual(growth["waitonly"]["xp"], 0)                       # 待つだけ（hire も無い）でも残る
        self.assertEqual(growth["123456789abc"]["xp"], 0)                   # hire の消えた古いセッション
        self.assertEqual(growth["unknown"]["breakdown"]["tasksDone"]["count"], 1)   # sessions に無い sid
        self.assertEqual(growth["cxp"]["breakdown"]["turnsCompleted"]["count"], 1)
        self.assertEqual(growth["shared"]["breakdown"]["asksAnswered"]["count"], 2)  # answers の無い旧いキーも
        self.assertEqual(growth["shared"]["breakdown"]["commits"]["count"], 1)

    def bare_home(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_timeline_r115_")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / self.timeline.DB_FILE).parent.mkdir(parents=True)
        db = self.timeline._connect(home / self.timeline.DB_FILE)
        self.addCleanup(db.close)
        return home, db

    def test_streak_counts_from_a_day_seen_only_in_events_spans_or_answers(self):
        """streak の「最初に観測した日」は、数えない event だけ／待つだけの span だけ／回答だけの日でも同じに立つ。"""
        t = self.timeline
        midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
        first = midnight - 2 * 86400 + 3600          # 2 日前 01:00 が唯一の活動
        now = midnight + 3600
        session = "INSERT INTO sessions VALUES ('s','claude','c','p1','N',?,?)"
        cases = {
            "event": [("INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok) "
                       "VALUES (?,?,'s','claude','PreToolUse','Read','','','','','',1)", (first, t._day(first)))],
            "span": [(session, (first, first + 600)),
                     ("INSERT INTO spans(sid,kind,label,start,end,day) VALUES ('s','state','waiting',?,?,?)",
                      (first, first + 600, t._day(first)))],
            "answer": [(session, (first - 60, first)),
                       ("INSERT INTO spans(id,sid,kind,label,start,end,day) VALUES (7,'s','ask','attention',?,?,?)",
                        (first - 60, first, t._day(first - 60))),
                       ("INSERT INTO answers VALUES (7,?,60)", (first,))],
            "slow answer": [(session, (first - 1000, first)),
                            ("INSERT INTO spans(id,sid,kind,label,start,end,day) VALUES (7,'s','ask','attention',?,?,?)",
                             (first - 1000, first, t._day(first - 1000))),
                            ("INSERT INTO answers VALUES (7,?,1000)", (first,))],
        }
        expected = {"event": 3, "span": 3, "answer": 3, "slow answer": 2}   # 遅い回答の日（中央値 ≥15 分）で切れる
        for name, statements in cases.items():
            with self.subTest(only=name):
                home, db = self.bare_home()
                with db:
                    for sql, args in statements:
                        db.execute(sql, args)
                with closing(t._reader(home)) as reader:
                    self.assertEqual(reader.execute("SELECT COUNT(*) FROM events WHERE ev IN "
                                                    "('hire','TaskCompleted','turnCompleted')").fetchone()[0], 0)
                self.assertEqual(t.growth_json(home, now)["streak15"], expected[name])
                self.assertEqual(t.digest_json(home, since=0, now=now)["streak15"], expected[name])
                # 1 日前のダイジェストは「その日まで」の streak（今日は数えない）
                yesterday = (date.today() - timedelta(days=1)).isoformat()
                self.assertEqual(t.digest_json(home, day=yesterday, since=0, now=now)["streak15"],
                                 expected[name] - 1)

    def test_xp_reads_only_successful_git_commit_post_tool_use_rows(self):
        """XP に読む PostToolUse は git:commit だけ（他の kind・失敗・PreToolUse は読まない）＝全行を読んだ結果と同じ。"""
        t = self.timeline
        writer = t._Timeline(self.home)
        base = datetime.combine(date.today(), datetime.min.time()).timestamp() + 3600
        now = base + 600
        rows = [("PostToolUse", {"kind": "git:commit"}), ("PostToolUse", {"kind": "git:commit", "ok": False}),
                ("PostToolUseFailure", {"kind": "git:commit", "ok": False}), ("PreToolUse", {"kind": "git:commit"}),
                ("PostToolUse", {"kind": "git:push"}), ("PostToolUse", {"kind": "test"}),
                ("PostToolUse", {"kind": "", "tool": "Read"})]
        with closing(t._connect(self.path)) as db, db:
            for n, (ev, extra) in enumerate(rows):
                writer.hook(db, self.hook(ev, ts=base + n, **dict({"tool": "Bash"}, **extra)), f"x:{n}")
        facts = t._snapshot(self.home, now)[1]
        self.assertEqual(sorted((f["ev"], f["kind"]) for f in facts if f["ev"] != "hire"),
                         [("PostToolUse", "git:commit"), ("PostToolUse", "git:commit")])
        growth = t.growth_json(self.home, now)
        self.assertEqual(growth["byProject"]["123456789abc"]["breakdown"]["commits"]["count"], 1)
        self.assertEqual(json.dumps(growth, sort_keys=True), json.dumps(self.legacy_growth(now), sort_keys=True))
        digest = t.digest_json(self.home, since=0, now=now)
        self.assertEqual(digest["totals"]["commits"], 1)
        self.assertEqual(digest["totals"]["tools"], {"Bash": 3, "Read": 1})   # ダイジェストは数えない行も読む

    def test_event_sid_without_session_row_counts_for_unknown_project(self):
        """sessions に行の無い sid の event は projectId 'unknown'（数えない行だけでも byProject に残る）。"""
        t = self.timeline
        base = datetime.combine(date.today(), datetime.min.time()).timestamp() + 3600
        now = base + 600
        with closing(t._connect(self.path)) as db, db:
            t._event(db, {"sid": "ghost2", "ts": base, "ev": "PreToolUse"})
        growth = t.growth_json(self.home, now)
        self.assertEqual(list(growth["byProject"]), ["unknown"])
        self.assertEqual(growth["byProject"]["unknown"]["xp"], 0)
        with closing(t._connect(self.path)) as db, db:
            t._event(db, {"sid": "ghost", "ts": base + 10, "ev": "TaskCompleted", "task": "g"})
        t._READ_CACHE.clear()
        self.assertEqual(t.growth_json(self.home, now)["byProject"]["unknown"]["xp"], 10)
        digest = t.digest_json(self.home, since=0, now=now)
        self.assertEqual([(s["sid"], s["projectId"], s["vendor"], s["name"]) for s in digest["sessions"]],
                         [("ghost", "unknown", "", ""), ("ghost2", "unknown", "", "")])
        self.assertEqual(list(digest["growth"]["byProject"]), ["unknown"])

    def test_digest_available_from_an_event_a_reaching_span_or_an_answer(self):
        """available は「その日の event」「その日に掛かる state の span」「その日の回答」のどれか 1 つで立つ。"""
        t = self.timeline
        midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
        d1 = midnight - 86400
        now = midnight + 3600
        session = "INSERT INTO sessions VALUES ('s','claude','c','p1','N',?,?)"
        cases = {
            "event": [("INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok) "
                       "VALUES (?,?,'s','claude','PreToolUse','Read','','','','','',1)", (d1 + 43200, t._day(d1 + 43200)))],
            # 2 日前 23:30 に始まり昨日 00:30 に終わる span＝昨日に掛かる
            "span": [(session, (d1 - 1800, d1 + 1800)),
                     ("INSERT INTO spans(sid,kind,label,start,end,day) VALUES ('s','state','working',?,?,?)",
                      (d1 - 1800, d1 + 1800, t._day(d1 - 1800)))],
            # 待ちは 2 日前に始まり、回答は昨日＝回答の日だけが立つ
            "answer": [(session, (d1 - 600, d1 + 300)),
                       ("INSERT INTO spans(id,sid,kind,label,start,end,day) VALUES (7,'s','ask','attention',?,?,?)",
                        (d1 - 600, d1 + 300, t._day(d1 - 600))),
                       ("INSERT INTO answers VALUES (7,?,900)", (d1 + 300,))],
        }
        days = {n: (date.today() - timedelta(days=n)).isoformat() for n in range(4)}
        expected = {"event": {1}, "span": {1, 2}, "answer": {1}}
        for name, statements in cases.items():
            with self.subTest(only=name):
                home, db = self.bare_home()
                with db:
                    for sql, args in statements:
                        db.execute(sql, args)
                self.assertEqual({n for n, day in days.items()
                                  if t.digest_json(home, day=day, since=0, now=now)["available"]}, expected[name])

    def test_cached_results_show_a_stored_row_once_now_reaches_its_time(self):
        """R115 反証: 結果の 60 秒キャッシュでも、DB に既にある「その時の now より後の ts」の行は、now が追い越した次の
        呼び出しで数える（R115 前＝生の行をキャッシュして呼び出しごとに ts<=now で絞った、と同じ）。数える event・回答・
        解消キーだけの回答・数えない event・window の終わりちょうどの行・events_kind_ts の無い DB。来る行が無い間はキャッシュ。"""
        t = self.timeline
        today = date.today().isoformat()
        T = datetime.combine(date.fromisoformat(today), datetime.min.time()).timestamp() + 12 * 3600

        def database(statements=(), rows=(), indexed=True):
            for suffix in ("", "-wal", "-shm"):
                Path(str(self.path) + suffix).unlink(missing_ok=True)
            t._READ_CACHE.clear()
            with closing(t._connect(self.path)) as db, db:
                if not indexed:
                    db.execute("DROP INDEX events_kind_ts")
                db.execute("INSERT INTO sessions VALUES ('s','claude','c','p1','N',?,?)", (T - 600, T - 600))
                for sql, args in statements:
                    db.execute(sql, args)
                for row in rows:
                    t._event(db, dict(row, sid="s"))

        def same(results, legacy):
            self.assertEqual([json.dumps(result, sort_keys=True) for result, _ in results],
                             [json.dumps(legacy(now), sort_keys=True) for _, now in results])

        ask = ("INSERT INTO spans(id,sid,kind,label,start,end,day) VALUES (7,'s','ask','attention',?,?,?)",
               (T - 100, T + 10, t._day(T - 100)))
        resolved = "resolved:" + hashlib.sha256(json.dumps(["s", T - 100]).encode()).hexdigest()
        cases = {
            "task": ((), [{"ts": T + 10, "ev": "TaskCompleted", "task": "later"}], "tasksDone"),
            "answer": ((ask, ("INSERT INTO answers VALUES (7,?,110)", (T + 10,))), (), "asksAnswered"),
            "resolved key": ((ask, ("INSERT INTO meta VALUES (?,?)", (resolved, today))), (), "asksAnswered"),
            "uncounted": ((), [{"ts": T + 10, "ev": "PostToolUse", "tool": "Read"}], None),
        }
        for name, (statements, rows, key) in cases.items():
            for indexed in (True, False):
                with self.subTest(row=name, events_kind_ts=indexed):
                    database(statements, rows, indexed)
                    growth, digest = [], []
                    for now in (T, T + 10.5):     # 同じ日のキー・TTL の内側で now だけ進める
                        growth.append((t.growth_json(self.home, now), now))
                        digest.append((t.digest_json(self.home, since=0, now=now), now))
                    same(growth, self.legacy_growth)
                    same(digest, lambda now: self.legacy_digest(today, 0.0, now))
                    if key:
                        self.assertEqual([g["office"]["breakdown"][key]["count"] for g, _ in growth], [0, 1])
                        self.assertEqual([d["totals"][key] for d, _ in digest], [0, 1])
                    else:
                        self.assertEqual([(list(g["byProject"]), g["streak15"]) for g, _ in growth],
                                         [([], 0), (["p1"], 1)])
                        self.assertEqual([d["totals"]["tools"] for d, _ in digest], [{}, {"Read": 1}])
        with self.subTest(row="at the window end"):
            # growth は ts<=now で数え、digest の window [start, now) は now を過ぎた次から数える
            database(rows=[{"ts": T, "ev": "TaskCompleted", "task": "edge"}])
            self.assertEqual(t.growth_json(self.home, T)["office"]["breakdown"]["tasksDone"]["count"], 1)
            digest = [(t.digest_json(self.home, since=0, now=now), now) for now in (T, T + 1)]
            same(digest, lambda now: self.legacy_digest(today, 0.0, now))
            self.assertEqual([d["totals"]["tasksDone"] for d, _ in digest], [0, 1])
        with self.subTest(row="none comes due"):
            # 読んだ後に書いた行は、来る行が無ければ TTL まで見えない（R115 前のスナップショットと同じ＝キャッシュは生きている）
            database(rows=[{"ts": T - 10, "ev": "TaskCompleted", "task": "one"}])
            self.assertEqual(t.growth_json(self.home, T)["office"]["breakdown"]["tasksDone"]["count"], 1)
            self.assertEqual(t.digest_json(self.home, since=0, now=T)["totals"]["tasksDone"], 1)
            with closing(sqlite3.connect(self.path)) as db, db:
                t._event(db, {"sid": "s", "ts": T - 5, "ev": "TaskCompleted", "task": "two"})
            self.assertEqual(t.growth_json(self.home, T + 30)["office"]["breakdown"]["tasksDone"]["count"], 1)
            self.assertEqual(t.digest_json(self.home, since=0, now=T + 30)["totals"]["tasksDone"], 1)
            self.assertEqual(t.growth_json(self.home, T + 60)["office"]["breakdown"]["tasksDone"]["count"], 2)


def _uuid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


class _CountingCursor:
    """取り出した行と SQL を数える（finished_json の「決定的な量」の検査用）。"""

    def __init__(self, cursor, log):
        self._cursor, self._log, self._entry = cursor, log, None

    @property
    def row_factory(self):
        return self._cursor.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._cursor.row_factory = value

    def execute(self, sql, args=()):
        self._entry = [sql, 0]
        self._log.append(self._entry)
        self._cursor.execute(sql, args)
        return self

    def __iter__(self):
        for row in self._cursor:
            self._entry[1] += 1
            yield row

    def fetchone(self):
        row = self._cursor.fetchone()
        self._entry[1] += row is not None
        return row

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._entry[1] += len(rows)
        return rows


class _CountingDB:
    def __init__(self, db, log):
        self._db, self._log = db, log

    def cursor(self):
        return _CountingCursor(self._db.cursor(), self._log)

    def execute(self, sql, args=()):
        return self.cursor().execute(sql, args)

    def close(self):
        self._db.close()


class FinishedJsonTest(unittest.TestCase):
    """R143-S1a-1: 返事待ち（finished）の正本 `office_timeline.finished_json`。小さな合成 DB と合成の会話ファイルだけ。

    拾う形（旧い規則で落ちる形を含む）／入らない形／名簿が正／ok=false の理由／決定的な量（SQL の本数・取り出す行の上限・
    索引なしの表の走査が無い）／読むだけ（本文を取り出さない・何も書かない）。変異 3 通り（idle_prompt を決め手に戻す・
    humanRun を外す・QUIET_SEC を 0 に）はどれもこの表のどこかが赤になる。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_finished_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"OFFICE_HOME": str(self.home), "OFFICE_TIMELINE": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.events = load_module("events_finished_test", "office_events.py")
        with patch.dict(sys.modules, {"office_events": self.events}):
            self.t = load_module("timeline_finished_test", "office_timeline.py")
        (self.home / self.events.EVENTS_DIR).mkdir(parents=True)
        self.path = self.home / self.t.DB_FILE
        self.projects = self.home / ".claude" / "projects" / "-demo-project"
        self.now = datetime.combine(date.today(), datetime.min.time()).timestamp() + 12 * 3600
        self.rows, self.sessions = [], []

    # ---- 合成のデータ ----

    def add(self, sid, *events, vendor="claude", name="", project="p-demo", human=True, entry="cli", transcript=True):
        """events: (now から何秒前, ev[, nt[, kind]])。会話ファイルは人の印（origin.kind=human）つき／無人（-p）。"""
        for item in events:
            ago, ev = item[0], item[1]
            nt = item[2] if len(item) > 2 else ""
            kind = item[3] if len(item) > 3 else ""
            ts = self.now - ago
            self.rows.append((ts, self.t._day(ts), sid, vendor, ev, "Bash" if kind else "", "", kind, nt, "", "",
                              int(ev != "PostToolUseFailure")))
        first = min((self.now - item[0] for item in events), default=self.now)
        self.sessions.append((sid, vendor, "c" + sid[-6:], project, name, first, self.now))
        if transcript:
            self.transcript(sid, human=human, entry=entry)

    def transcript(self, sid, human=True, entry="cli", decoy=True):
        self.projects.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "summary", "summary": "s"}]
        if decoy:   # 本文の中の "origin" と入れ子の origin は印ではない
            lines += [{"type": "assistant", "message": {"content": [
                          {"type": "text", "text": '{"origin":{"kind":"human"}}'}]}},
                      {"type": "assistant", "message": {"content": [
                          {"type": "tool_use", "name": "Write", "input": {"origin": {"kind": "human"}}}]}}]
        if human:
            lines.append({"type": "user", "origin": {"kind": "human"}, "promptSource": "typed", "entrypoint": entry,
                          "cwd": "/demo/project", "message": {"role": "user", "content": "PRIVATE_PROMPT"}})
        else:
            lines += [{"type": "user", "entrypoint": entry, "cwd": "/demo/project",
                       "message": {"role": "user", "content": "PRIVATE_PROMPT"}},
                      {"type": "user", "origin": {"kind": "task-notification"}, "entrypoint": entry,
                       "message": {"role": "user", "content": "PRIVATE_PROMPT"}}]
        (self.projects / f"{sid}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines),
                                                   encoding="utf-8")

    def build(self):
        with closing(self.t._connect(self.path)) as db, db:
            db.executemany("""INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", self.rows)
            db.executemany("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?)", self.sessions)
        self.rows, self.sessions = [], []

    def finished(self, **kw):
        self.t._EVIDENCE_CACHE.clear()
        return self.t.finished_json(self.home, self.now, **kw)

    # ---- 規則の表 ----

    CASES = {
        # 拾う（旧い規則＝最後が idle_prompt で直前が Stop、では落ちる形を含む）
        "cli・idle_prompt が 2 回": (True, [(4000, "UserPromptSubmit"), (3950, "PreToolUse"),
                                    (3940, "PostToolUse", "", "git:commit"), (3900, "Stop"),
                                    (3840, "Notification", "idle_prompt"), (2000, "Notification", "idle_prompt")], {}),
        "sdk-cli・idle_prompt が出ない": (True, [(8000, "UserPromptSubmit"), (7990, "PostToolUse"), (7900, "Stop")],
                                   {"entry": "sdk-cli"}),
        "Stop の後の長い静けさ（名簿の窓の外）": (True, [(20 * 3600, "UserPromptSubmit"), (20 * 3600 - 100, "Stop")], {}),
        "Stop の後に遅れた SubagentStop": (True, [(5000, "UserPromptSubmit"), (4900, "Stop"), (4800, "SubagentStop")], {}),
        "Stop の 120 秒後・idle_prompt は静けさに数えない": (True, [(200, "UserPromptSubmit"), (120, "Stop"),
                                                      (30, "Notification", "idle_prompt")], {}),
        "Stop→idle_prompt（旧い規則でも拾う）": (True, [(700, "UserPromptSubmit"), (600, "Stop"),
                                          (540, "Notification", "idle_prompt")], {}),
        # 入らない
        "無人の -p（人の印が無い）": (False, [(3000, "UserPromptSubmit"), (2900, "Stop")],
                              {"human": False, "entry": "sdk-cli"}),
        "Stop の後に道具": (False, [(3000, "Stop"), (2900, "PostToolUse")], {}),
        "最後が SessionEnd（閉じた会話）": (False, [(3000, "Stop"), (2950, "SessionEnd")], {}),
        "会話ファイルが無い（humanRun が決まらない）": (False, [(3000, "Stop")], {"transcript": False}),
        "Stop から 30 秒（静けさが足りない）": (False, [(100, "UserPromptSubmit"), (30, "Stop")], {}),
        "Stop の後 90 秒以内に中立の事象": (False, [(300, "Stop"), (30, "SubagentStop")], {}),
        "最後が StopFailure（止まった）": (False, [(3000, "Stop"), (2000, "UserPromptSubmit"), (1900, "StopFailure")], {}),
        "Stop が窓（36 時間）の外": (False, [(40 * 3600, "Stop")], {}),
        "Stop の後に許可の通知": (False, [(3000, "Stop"), (2950, "Notification", "permission_prompt")], {}),
        "Stop が now より後": (False, [(-100, "Stop")], {}),
    }

    def build_cases(self):
        sids = {}
        for n, (label, (_, events, kw)) in enumerate(self.CASES.items()):
            sids[label] = _uuid(n)
            self.add(sids[label], *events, **kw)
        # Codex の行（台帳の vendor が codex・会話ファイルなし）と、本文の中にだけ "origin" がある会話
        self.add("cx-demo", (3000, "Stop"), vendor="codex", transcript=False)
        self.add(_uuid(90), (3000, "Stop"), transcript=False)
        self.projects.mkdir(parents=True, exist_ok=True)
        (self.projects / f"{_uuid(90)}.jsonl").write_text(
            json.dumps({"type": "assistant", "message": {"content": [
                {"type": "text", "text": '"origin":{"kind":"human"}'}]}}) + "\n", encoding="utf-8")
        self.build()
        return sids

    def test_rule_table_picks_and_excludes(self):
        sids = self.build_cases()
        result = self.finished()
        self.assertEqual((result["ok"], result["why"]), (True, ""))
        got = {item["sid"] for item in result["items"]}
        for label, (expected, _, _) in self.CASES.items():
            with self.subTest(label):
                self.assertEqual(sids[label] in got, expected)
        self.assertNotIn("cx-demo", got)
        self.assertNotIn(_uuid(90), got)
        self.assertEqual(len(got), sum(expected for expected, _, _ in self.CASES.values()))
        # 形: 新しい順・finishedAt は最後の Stop・名簿の外・人・名前は台帳→無ければフォルダの末尾名
        items = result["items"]
        self.assertEqual([item["finishedAt"] for item in items],
                         sorted((item["finishedAt"] for item in items), reverse=True))
        first = next(item for item in items if item["sid"] == sids["cli・idle_prompt が 2 回"])
        self.assertEqual(set(first), {"sid", "finishedAt", "inRoster", "humanRun", "name", "projectId", "folderIds",
                                      "evidence", "evidenceInTurn", "listening"})
        self.assertEqual((first["finishedAt"], first["inRoster"], first["humanRun"], first["name"], first["projectId"]),
                         (self.now - 3900, False, True, "project", "p-demo"))
        # R143-S2a: フォルダの印の全部＝会話ファイルの最初の人の行と末尾の行の cwd（record_states の cwdh と同じ式）
        self.assertEqual(first["folderIds"], [self.t.folder_id("/demo/project")])
        self.assertEqual(self.t.folder_id("/demo/project"), hashlib.sha1(b"/demo/project").hexdigest()[:12])
        self.assertEqual(self.t.folder_id(""), "")
        self.assertEqual((first["evidence"], first["evidenceInTurn"]), ({"kind": "committed", "ago": 3940}, True))
        self.assertFalse(first["listening"])
        sdk = next(item for item in items if item["sid"] == sids["sdk-cli・idle_prompt が出ない"])
        self.assertEqual((sdk["evidence"], sdk["evidenceInTurn"]), (None, False))

    # ---- 最後のターンの中の証拠（R143-S1a-2・evidenceInTurn） ----

    TURN_CASES = {
        # 名前: (事象, 24 時間の証拠の種類, ターンの中の証拠)
        "このターンにテスト": ([(900, "UserPromptSubmit"), (800, "PostToolUse", "", "test"), (700, "Stop")],
                        "tested", True),
        "前のターンにだけ commit（人が打ち直した）": (
            [(2000, "UserPromptSubmit"), (1900, "PostToolUse", "", "git:commit"), (1800, "Stop"),
             (900, "UserPromptSubmit"), (800, "PostToolUse"), (700, "Stop")], "committed", False),
        "受信待機の配達で続けたターン（UserPromptSubmit が無い）": (
            [(2000, "UserPromptSubmit"), (1900, "PostToolUse", "", "test"), (1800, "Stop"),
             (900, "PreToolUse"), (850, "PostToolUse"), (700, "Stop")], "tested", False),
        "途中で止めて打ち直した（前の Stop が無い）": (
            [(2000, "UserPromptSubmit"), (1900, "PostToolUse", "", "test"),
             (900, "UserPromptSubmit"), (800, "PostToolUse"), (700, "Stop")], "tested", False),
        "このターンのテストが失敗": ([(900, "UserPromptSubmit"), (800, "PostToolUseFailure", "", "test"), (700, "Stop")],
                            "failed", True),
        "ターンの頭が 24 時間より前・証拠は窓の中": (
            [(30 * 3600, "UserPromptSubmit"), (10 * 3600, "PostToolUse", "", "git:commit"), (9 * 3600, "Stop")],
            "committed", True),
        "証拠が 24 時間より前（ターンの中でも数えない）": (
            [(30 * 3600, "UserPromptSubmit"), (25 * 3600, "PostToolUse", "", "test"), (20 * 3600, "Stop")], None, False),
        "テストの PreToolUse は証拠ではない": ([(900, "UserPromptSubmit"), (800, "PreToolUse", "", "test"), (700, "Stop")],
                                   None, False),
    }

    def test_evidence_in_turn_table(self):
        sids = {}
        for n, (label, (events, _, _)) in enumerate(self.TURN_CASES.items()):
            sids[label] = _uuid(100 + n)
            self.add(sids[label], *events)
        self.build()
        items = {item["sid"]: item for item in self.finished()["items"]}
        for label, (_, kind, in_turn) in self.TURN_CASES.items():
            with self.subTest(label):
                item = items[sids[label]]
                self.assertEqual(((item["evidence"] or {}).get("kind"), item["evidenceInTurn"]), (kind, in_turn))

    def test_evidence_in_turn_after_the_stop_counts_for_people_in_the_roster(self):
        """名簿が正の人（Stop の後にサブエージェントの道具）: Stop の後のテストもこのターンの中。"""
        sid = _uuid(1)
        self.add(sid, (2000, "UserPromptSubmit"), (1900, "Stop"), (1800, "PostToolUse", "", "test"))
        self.build()
        roster = [{"session": sid, "vendor": "claude", "state": "resting", "kind": "said", "age": 600}]
        item = self.finished(employees=roster)["items"][0]
        self.assertEqual((item["inRoster"], item["evidence"]["kind"], item["evidenceInTurn"]), (True, "tested", True))

    def test_evidence_in_turn_unreadable_is_none_not_false(self):
        self.add(_uuid(1), (900, "UserPromptSubmit"), (800, "PostToolUse", "", "test"), (700, "Stop"))
        self.build()
        with patch.object(self.t, "_fin_turn", side_effect=sqlite3.OperationalError("database is locked")):
            item = self.finished()["items"][0]
        self.assertIsNone(item["evidenceInTurn"])
        self.assertEqual(item["evidence"]["kind"], "tested")        # 24 時間の証拠（行の札）はそのまま

    def test_old_rules_are_kept_for_comparison_only(self):
        """boss_stats が並べる旧い 2 つの規則（旧＝最後が idle_prompt で直前が Stop／畳んだ）。返事待ちの判定には使わない。"""
        sids = self.build_cases()
        with closing(self.t._reader(self.home)) as db:
            records, capped = self.t._finished_scan(db, self.now, 36 * 3600.0)
        self.assertFalse(capped)
        flags = lambda label: tuple(records[sids[label]][k] for k in ("old", "folded", "verdict"))
        self.assertEqual(flags("cli・idle_prompt が 2 回"), (False, True, "finished"))
        self.assertEqual(flags("sdk-cli・idle_prompt が出ない"), (False, False, "finished"))
        self.assertEqual(flags("Stop→idle_prompt（旧い規則でも拾う）"), (True, True, "finished"))
        self.assertEqual(flags("Stop から 30 秒（静けさが足りない）"), (False, False, "quiet"))
        self.assertEqual(flags("最後が SessionEnd（閉じた会話）"), (False, False, "ended"))
        self.assertEqual(flags("最後が StopFailure（止まった）"), (False, False, "stopped"))
        self.assertEqual(flags("Stop の後に道具"), (False, False, "active"))
        self.assertNotIn(sids["Stop が窓（36 時間）の外"], records)
        self.assertNotIn(sids["Stop が now より後"], records)

    def test_listening_heartbeat_and_name_from_the_ledger(self):
        sid, other = _uuid(1), _uuid(2)
        self.add(sid, (600, "Stop"), name="Named")
        self.add(other, (600, "Stop"))
        self.build()
        inbox = self.home / ".claude" / "office_inbox"
        inbox.mkdir(parents=True)
        for who, age in ((sid, 10), (other, 31)):
            pidfile = inbox / f".{who}.pid"
            pidfile.write_text("1", encoding="utf-8")
            os.utime(pidfile, (self.now - age, self.now - age))
        items = {item["sid"]: item for item in self.finished()["items"]}
        self.assertEqual((items[sid]["listening"], items[sid]["name"]), (True, "Named"))
        self.assertFalse(items[other]["listening"])

    def test_roster_state_is_authoritative_for_people_in_the_roster(self):
        working, subagent, asking, closed, quiet = (_uuid(n) for n in range(1, 6))
        self.add(working, (3000, "Stop"))
        self.add(subagent, (2000, "UserPromptSubmit"), (1900, "Stop"), (1800, "PostToolUse"))
        self.add(asking, (3000, "Stop"))
        self.add(closed, (3000, "Stop"), (2900, "SessionEnd"))
        self.transcript(quiet)                              # 名簿だけに居て、窓の中に事象が無い人
        self.build()
        done = {"vendor": "claude", "state": "resting", "kind": "said", "question": "", "approvalMin": 0,
                "title": "", "disp": "Demo 1", "age": 600, "listening": True}
        roster = [dict(done, session=working, state="working"),
                  dict(done, session=subagent),
                  dict(done, session=asking, state="waiting", ask={"tool": "Bash"}, approvalMin=1),
                  dict(done, session=closed),
                  dict(done, session=quiet, title="Renamed"),
                  {"session": "cx-demo", "vendor": "codex", "state": "resting", "kind": "said"}]
        plain = {item["sid"] for item in self.finished()["items"]}
        self.assertEqual(plain, {working, asking})              # 名簿なし＝タイムラインだけ
        items = {item["sid"]: item for item in self.finished(employees=roster)["items"]}
        self.assertEqual(set(items), {subagent, quiet})
        self.assertEqual((items[subagent]["finishedAt"], items[subagent]["inRoster"], items[subagent]["name"],
                          items[subagent]["listening"]), (self.now - 1900, True, "Demo 1", True))
        self.assertEqual((items[quiet]["finishedAt"], items[quiet]["name"]), (self.now - 600, "Renamed"))

    def test_not_ok_reasons_are_distinct_from_empty(self):
        self.add(_uuid(1), (600, "Stop"))
        self.build()
        self.assertTrue(self.finished()["ok"])
        with patch.dict(os.environ, {"OFFICE_TIMELINE": "0"}):
            self.assertEqual(self.finished(), {"ok": False, "why": "timeline-off", "items": []})
        with patch.object(self.t, "_reader", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.finished(), {"ok": False, "why": "db-busy", "items": []})
        with patch.object(self.t, "_reader", side_effect=sqlite3.DatabaseError("file is not a database")):
            self.assertEqual(self.finished()["why"], "error")
        bare = Path(tempfile.mkdtemp(prefix="office_finished_bare_"))
        self.addCleanup(lambda: shutil.rmtree(bare, ignore_errors=True))
        self.assertEqual(self.t.finished_json(bare, self.now), {"ok": False, "why": "no-hook", "items": []})
        # hook の置き場はあるが DB が無い: mode=ro は何も作らない（「?mode=ro」という名前の 0 バイトの迷子も作らない）
        (bare / self.events.EVENTS_DIR).mkdir(parents=True)
        before = sorted(p.name for p in (bare / ".claude").iterdir())
        self.assertEqual(self.t.finished_json(bare, self.now), {"ok": False, "why": "error", "items": []})
        self.assertEqual(sorted(p.name for p in (bare / ".claude").iterdir()), before)
        self.assertEqual(before, ["office_events"])
        with self.assertRaises(ValueError):
            self.t.finished_json(self.home, self.now, 0)

    def test_reads_only_marks_not_text_and_writes_nothing(self):
        sids = self.build_cases()

        def files():
            # SQLite の WAL の付き物（-wal・-shm）は読み手も作る（既存の読み手と同じ）＝それ以外の名前が増えないこと
            return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*")
                          if not p.name.endswith(("-wal", "-shm")))

        db_file = (self.path.stat().st_mtime_ns, self.path.read_bytes())
        listing = files()
        self.t._MARKS.clear()
        result = self.finished()
        self.assertTrue(result["items"])
        dumped = json.dumps(result, ensure_ascii=False) + repr(self.t._MARKS)
        self.assertNotIn("PRIVATE_PROMPT", dumped)
        self.assertEqual(files(), listing)
        self.assertEqual((self.path.stat().st_mtime_ns, self.path.read_bytes()), db_file)
        # 印はメモリに覚える: 2 回目は会話ファイルを開かない。人でない印はファイルが変われば読み直す
        with patch.object(self.t, "_read_marks", side_effect=AssertionError("re-read")):
            self.assertEqual(self.finished(), result)
        unattended = self.projects / f"{sids['無人の -p（人の印が無い）']}.jsonl"
        with unattended.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "user", "origin": {"kind": "human"}, "entrypoint": "sdk-cli"}) + "\n")
        self.assertIn(sids["無人の -p（人の印が無い）"], {item["sid"] for item in self.finished()["items"]})

    # ---- 決定的な量 ----

    def big_database(self, sessions=40, per=500):
        """2 万行余り: 窓の中の 40 本（各 500 行・最後に Stop）＋窓の外の古い行＋Codex の hire。"""
        for n in range(sessions):
            sid = _uuid(n)
            events = [(30 * 3600 - k * 200, "PostToolUse" if k % 2 else "PreToolUse",
                       "", "test" if k % 97 == 0 else "") for k in range(per - 2)]
            events += [(1000 + n * 10, "Stop"), (940 + n * 10, "Notification", "idle_prompt")]
            self.add(sid, *events, entry="sdk-cli" if n % 3 == 0 else "cli")
        for n in range(200):
            self.add(_uuid(500 + n), (3 * 86400 + n, "Stop"), (3 * 86400 + n - 1, "PostToolUse"), transcript=False)
            self.add(f"cx-{n:04d}", (n * 60, "hire"), vendor="codex", transcript=False)
        self.build()
        total = self.query("SELECT COUNT(*) FROM events")[0][0]
        self.assertGreaterEqual(total, 20000)
        return total

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(sql, args).fetchall()

    def counted(self, **kw):
        log, original = [], self.t._reader
        with patch.object(self.t, "_reader", lambda home: _CountingDB(original(home), log)):
            result = self.finished(**kw)
        return result, log

    def test_query_plans_never_scan_a_table(self):
        self.big_database()
        lo = self.now - 36 * 3600
        days = (self.t._near(date.fromisoformat(self.t._day(lo)), -2),
                self.t._near(date.fromisoformat(self.t._day(self.now)), 2))
        plans = {}
        with closing(self.t._reader(self.home)) as db:
            for name, sql, args in (("candidates", self.t._FIN_CANDIDATES, (*days, lo, self.now, 301)),
                                    ("walk", self.t._FIN_WALK, (_uuid(1), lo, self.now, 64)),
                                    ("session", self.t._FIN_SESSION, (_uuid(1),)),
                                    ("turn", self.t._FIN_TURN, (_uuid(1), self.now - 86400, self.now, self.now - 1000))):
                plans[name] = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, args)]
        for name, plan in plans.items():
            with self.subTest(name):
                self.assertFalse([line for line in plan if re.search(r"\bSCAN (TABLE )?(events|sessions)\b", line)],
                                 plan)
        self.assertTrue(any("events_day_sid" in line for line in plans["candidates"]), plans["candidates"])
        for name in ("walk", "turn"):
            self.assertTrue(any("events_sid_ts" in line for line in plans[name]), plans[name])
            self.assertFalse(any("TEMP B-TREE" in line for line in plans[name]), plans[name])

    def test_statement_count_and_rows_fetched_are_bounded(self):
        total = self.big_database()
        result, log = self.counted()
        self.assertEqual(len(result["items"]), 40)
        selects = [entry for entry in log if entry[0].lstrip().upper().startswith("SELECT")]
        walks = [entry for entry in selects if entry[0] == self.t._FIN_WALK]
        turns = [entry for entry in selects if entry[0] == self.t._FIN_TURN]
        candidates = [entry for entry in selects if entry[0] == self.t._FIN_CANDIDATES]
        # 1 段目 1 本＋sid ごとに 1 本＋人ごとにターンの証拠 1 本（R143-S1a-2）＋証拠 1 本（evidence_for）。台帳の行は 1 段目の結合で取る
        self.assertEqual((len(candidates), len(walks), len(turns), len(selects)), (1, 40, 40, 82))
        self.assertEqual(candidates[0][1], 40)
        self.assertTrue(all(rows <= self.t.FIN_WALK_MAX for _, rows in walks))
        self.assertLessEqual(sum(rows for _, rows in walks), 40 * 2)       # Stop の後の idle_prompt 1 行で止まる
        self.assertTrue(all(rows <= 1 for _, rows in turns))               # ターンの証拠は当たった 1 行だけ
        self.assertTrue(all(item["evidenceInTurn"] is True for item in result["items"]))   # 窓の中のテストの記録
        fetched = sum(rows for _, rows in selects)
        self.assertLess(fetched, total // 50, fetched)
        # 名簿の返事待ちで窓の中に Stop が無い人は、台帳の行を 1 本ずつ引く（sid ごとに＋1）
        roster = [{"session": _uuid(700), "vendor": "claude", "state": "resting", "kind": "said", "age": 60}]
        self.transcript(_uuid(700))
        _, log = self.counted(employees=roster)
        selects = [entry for entry in log if entry[0].lstrip().upper().startswith("SELECT")]
        self.assertEqual(sum(entry[0] == self.t._FIN_SESSION for entry in selects), 1)
        self.assertEqual(len(selects), 1 + 1 + 41 + 41 + 1)

    def test_candidate_and_walk_limits(self):
        self.big_database()
        with patch.object(self.t, "FIN_CAND_MAX", 5):
            result, log = self.counted()
        self.assertEqual((result["ok"], result["why"], len(result["items"])), (True, "capped", 5))
        self.assertEqual(sum(entry[0] == self.t._FIN_WALK for entry in log), 5)
        # 新しい Stop から 5 本（sid ごとに 10 秒ずつ古い）
        self.assertEqual([item["sid"] for item in result["items"]], [_uuid(n) for n in range(5)])
        # 1 本から取り出す行の上限: 決め手に届く前に上限なら「決まらない」＝入れない（安全側）
        sid = _uuid(800)
        self.add(sid, (3000, "Stop"), *[(2900 - k, "SubagentStop") for k in range(5)])
        self.build()
        with patch.object(self.t, "FIN_WALK_MAX", 3):
            result, log = self.counted()
        self.assertNotIn(sid, {item["sid"] for item in result["items"]})
        self.assertTrue(all(rows <= 3 for sql, rows in log if sql == self.t._FIN_WALK))
        with closing(self.t._reader(self.home)) as db, patch.object(self.t, "FIN_WALK_MAX", 3):
            self.assertEqual(self.t._fin_walk(db, sid, self.now - 36 * 3600, self.now)["verdict"], "undetermined")

    # ---- tools/boss_stats.py --finished-check（読むだけ・終了コードで答える） ----

    def stats(self, home, *extra):
        env = dict(os.environ, OFFICE_HOME=str(home), HOME=str(home))
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "boss_stats.py"), "--finished-check", "--json",
                               "--now", str(self.now), *extra], env=env, capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout, done.stderr

    def test_boss_stats_answers_with_exit_codes_and_prints_no_ids(self):
        self.build_cases()
        rc, out, err = self.stats(self.home, "--no-roster")
        self.assertEqual(rc, 0, err)
        report = json.loads(out)
        self.assertEqual((report["id"], report["go"], report["today"]["result"]), ("R143-A1", None, "進む"))
        self.assertEqual(report["rulesNow"]["new"]["all"], 6)
        # 旧＝[idle, Stop] の 2 本／畳んだ＝それに idle_prompt が 2 回の 1 本を足す（sdk-cli と静かな Stop は旧い規則では 0）
        self.assertEqual((report["rulesNow"]["old"]["all"], report["rulesNow"]["folded"]["all"]), (2, 3))
        self.assertEqual(report["rulesNow"]["new"]["sdk-cli"], 1)
        self.assertEqual(report["funnel"]["notHuman"], 2)          # 無人の -p・本文にだけ "origin" がある会話
        self.assertNotIn("00000000-0000-4000", out)
        self.assertNotIn("PRIVATE_PROMPT", out)
        # データ不足: hook の記録の置き場が無い
        bare = Path(tempfile.mkdtemp(prefix="office_finished_stats_"))
        self.addCleanup(lambda: shutil.rmtree(bare, ignore_errors=True))
        rc, out, _ = self.stats(bare, "--no-roster")
        self.assertEqual((rc, json.loads(out)["today"]["result"]), (2, "データ不足"))
        # 名簿が取れない（名簿を読む指定のまま・誰も待っていないポート）＝データ不足
        rc, out, _ = self.stats(self.home, "--port", "9")
        self.assertEqual(rc, 2)
        self.assertIn("名簿が取れない", json.loads(out)["today"]["result"])

    def test_boss_stats_reads_the_roster_with_get_only_and_stops_on_a_sdk_cli_miss(self):
        missed, fine = _uuid(1), _uuid(2)
        # sdk-cli の人: 名簿は返事待ち（最後が返事）なのに、タイムラインは Stop の後に道具＝規則が拾わない
        self.add(missed, (2000, "UserPromptSubmit"), (1900, "Stop"), (1800, "PostToolUse"), entry="sdk-cli")
        self.add(fine, (2000, "UserPromptSubmit"), (1900, "Stop"))
        self.build()
        roster = [{"session": sid, "vendor": "claude", "state": "resting", "kind": "said", "age": 1800,
                   "disp": "PRIVATE_NAME"} for sid in (missed, fine)]
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(("GET", self.path, self.headers.get("X-Office-Local")))
                body = json.dumps({"employees": roster}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                seen.append(("POST", self.path, None))
                self.send_response(405)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        rc, out, err = self.stats(self.home, "--port", str(server.server_address[1]))
        self.assertEqual(rc, 1, err)
        report = json.loads(out)
        self.assertEqual(report["roster"]["rosterOnlyWhy"], {"active": 1})
        self.assertEqual((report["roster"]["both"], report["misses"]["sdkCli"]), (1, 1))
        self.assertEqual(seen, [("GET", "/api/office", "1")])
        for private in ("00000000-0000-4000", "PRIVATE_NAME", "PRIVATE_PROMPT"):
            self.assertNotIn(private, out)

    def test_boss_stats_failure_mid_read_is_not_a_stop(self):
        """読みの途中の失敗（ロック等）は「止まる」（終了 1）ではなく「判定できない」（終了 2）。"""
        spec = importlib.util.spec_from_file_location("boss_stats_test", ROOT / "tools" / "boss_stats.py")
        stats = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stats)
        out = io.StringIO()
        with patch.object(stats, "finished_check", side_effect=sqlite3.OperationalError("database is locked")), \
                patch("sys.stdout", out):
            code = stats.main(["--finished-check", "--json", "--no-roster", "--now", str(self.now)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["today"]["exit"], 2)


def _utc(local_dt):
    """ローカルの時刻 → 会話の記録の timestamp の形（UTC の ISO・末尾 Z・ミリ秒）。"""
    from datetime import timezone
    return local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class FirstSpeechTest(unittest.TestCase):
    """R143-S1a-3: 朝の時刻の材料＝日ごとの最初の人の発話（office_timeline.first_speech）。会話の記録の user の行のうち
    origin.kind=human（サイドチェーン・isMeta を除く）だけ・今日と窓（14 日）の外は数えない・更新が窓より古い記録・サブエージェント・
    リンク・FIFO は開かない・返すのは日付と分と本数だけ（本文を取り出さない）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_first_speech_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.events = load_module("events_first_speech_test", "office_events.py")
        with patch.dict(sys.modules, {"office_events": self.events}):
            self.t = load_module("timeline_first_speech_test", "office_timeline.py")
        self.projects = self.home / ".claude" / "projects" / "-demo-project"
        self.projects.mkdir(parents=True)
        self.now = datetime(2026, 11, 21, 12, 0).timestamp()

    def user(self, when, kind="human", **kw):
        return {"type": "user", "origin": {"kind": kind}, "timestamp": _utc(when), "entrypoint": "cli",
                "message": {"role": "user", "content": "PRIVATE_PROMPT"}, **kw}

    def write(self, name, rows, folder=None):
        path = (folder or self.projects) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def test_first_human_message_per_local_day(self):
        d = lambda day, h, m: datetime(2026, 11, day, h, m)  # noqa: E731
        self.write("a.jsonl", [
            self.user(d(20, 6, 10)), self.user(d(20, 9, 0)),
            self.user(d(19, 3, 0), kind="task-notification"), self.user(d(19, 7, 0)),
            self.user(d(19, 2, 0), kind="peer", note="human"),          # "human" の語はあるが人の発話ではない
            {"type": "user", "timestamp": _utc(d(19, 2, 30)), "message": {"content": "human"}},   # origin の無い行
            self.user(d(18, 4, 0), isSidechain=True), self.user(d(18, 4, 30), isMeta=True), self.user(d(18, 6, 30)),
            {"type": "assistant", "timestamp": _utc(d(17, 1, 0)),
             "message": {"content": [{"type": "text", "text": '{"origin":{"kind":"human"}}'}]}},
            self.user(d(17, 8, 15)),
            self.user(d(21, 4, 0)),                               # 今日は数えない
            self.user(d(6, 5, 0)),                                # 窓（14 日＝7〜20 日）の外
            {**self.user(d(16, 5, 0)), "timestamp": "not-a-time"},
        ])
        self.write("b.jsonl", [self.user(d(20, 5, 50)), self.user(d(16, 6, 45))])
        old = self.write("old.jsonl", [self.user(d(15, 4, 0))])  # 更新が窓より古い記録は開かない
        os.utime(old, (self.now - 30 * 86400, self.now - 30 * 86400))
        self.write("agent-x.jsonl", [self.user(d(15, 4, 5))], folder=self.projects / "b" / "subagents")
        os.symlink(self.projects / "b.jsonl", self.projects / "link.jsonl")
        os.mkfifo(self.projects / "fifo.jsonl")
        got = self.t.first_speech(self.home, self.now)
        self.assertEqual(got["days"], {"2026-11-20": 350, "2026-11-19": 420, "2026-11-18": 390, "2026-11-17": 495,
                                       "2026-11-16": 405})
        self.assertEqual((got["files"], got["unreadable"]), (2, 0))
        self.assertNotIn("PRIVATE", json.dumps(got))

    def test_days_bound_and_empty_home(self):
        self.assertEqual(self.t.first_speech(self.home / "missing", self.now), {"days": {}, "files": 0, "unreadable": 0})
        for bad in (0, 61, 1.5, True):
            with self.subTest(days=bad), self.assertRaises(ValueError):
                self.t.first_speech(self.home, self.now, bad)


class HumanSinceTest(unittest.TestCase):
    """関所 M1 の後（本人 2026-11-29）: 朝の報告の後の最初の人の発話（office_timeline.human_since）。人の発話の決まりは
    first_speech と同じ 1 本（`_human_ts`）・報告より前・now より後は数えない・更新が after より古い記録は開かない・末尾だけを読む・
    サブエージェント・リンク・FIFO は開かない・返すのは時刻と本数だけ。"""

    setUp = FirstSpeechTest.setUp
    user = FirstSpeechTest.user
    write = FirstSpeechTest.write

    def test_first_human_message_after_the_report(self):
        d = lambda h, m: datetime(2026, 11, 21, h, m)  # noqa: E731
        since = d(5, 30).timestamp()
        self.write("a.jsonl", [
            self.user(d(5, 0)),                                         # 報告より前
            self.user(d(6, 0), kind="task-notification"), self.user(d(6, 1), isSidechain=True),
            self.user(d(6, 2), isMeta=True), self.user(d(6, 3), kind="peer", note="human"),
            self.user(d(7, 1)), self.user(d(6, 40)),
            self.user(d(12, 30)),                                       # now より後
        ])
        self.write("b.jsonl", [self.user(d(6, 50))])
        old = self.write("old.jsonl", [self.user(d(6, 5))])             # 更新が after より古い記録は開かない
        os.utime(old, (since - 60, since - 60))
        self.write("agent-x.jsonl", [self.user(d(6, 6))], folder=self.projects / "b" / "subagents")
        os.symlink(self.projects / "b.jsonl", self.projects / "link.jsonl")
        os.mkfifo(self.projects / "fifo.jsonl")
        got = self.t.human_since(self.home, self.now, since)
        self.assertEqual(got, {"ok": True, "at": d(6, 40).timestamp(), "files": 2, "unreadable": 0})
        self.assertNotIn("PRIVATE", json.dumps(got))
        none = self.t.human_since(self.home, self.now, since, after=time.time() + 3600)   # どの記録も after より古い
        self.assertEqual((none["at"], none["files"]), (None, 0))

    def test_a_time_after_now_is_not_counted(self):
        d = lambda h, m: datetime(2026, 11, 21, h, m)  # noqa: E731
        self.write("a.jsonl", [self.user(d(12, 30))])
        self.assertIsNone(self.t.human_since(self.home, self.now, d(5, 30).timestamp())["at"])

    def test_only_the_tail_is_read(self):
        d = lambda h, m: datetime(2026, 11, 21, h, m)  # noqa: E731
        pad = {"type": "assistant", "timestamp": _utc(d(6, 0)), "message": {"content": "x" * 4000}}
        self.write("a.jsonl", [self.user(d(6, 10))] + [pad] * 80 + [self.user(d(6, 20))])
        got = self.t.human_since(self.home, self.now, d(5, 30).timestamp(), tail_bytes=64 * 1024)
        self.assertEqual(got["at"], d(6, 20).timestamp(), "末尾より前の発話を拾った（記録の全部を読んだ）")

    def test_bad_arguments(self):
        for since, after in ((0, None), (self.now + 1, None), (True, None), ("x", None), (self.now - 60, -1),
                             (self.now - 60, True)):
            with self.subTest(since=since, after=after), self.assertRaises(ValueError):
                self.t.human_since(self.home, self.now, since, after)
        self.assertEqual(self.t.human_since(self.home / "missing", self.now, self.now - 60),
                         {"ok": True, "at": None, "files": 0, "unreadable": 0})


class NightReplayTest(unittest.TestCase):
    """R143-S1a-3: 夜の控え（名簿が返事待ちと言った会話の印＝sid の SHA-1 の先頭 8 桁）を朝の finished_json が再現するか
    （office_timeline.night_replay）。数えるのは「その後に新しい事象が無い」∧ 人が動かした会話だけ・idle_prompt は新しい事象に
    数えない・返すのは数と固定の語だけ。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_replay_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"OFFICE_HOME": str(self.home), "OFFICE_TIMELINE": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.events = load_module("events_replay_test", "office_events.py")
        with patch.dict(sys.modules, {"office_events": self.events}):
            self.t = load_module("timeline_replay_test", "office_timeline.py")
        (self.home / self.events.EVENTS_DIR).mkdir(parents=True)
        self.projects = self.home / ".claude" / "projects" / "-demo-project"
        self.projects.mkdir(parents=True)
        self.now = datetime.combine(date.today(), datetime.min.time()).timestamp() + 12 * 3600
        self.at = self.now - 4 * 3600                              # 夜の控えの時刻
        rows, sessions = [], []
        cases = {   # 名前: (事象〔now から何秒前, ev, nt〕, 人が動かしたか)
            "reproduced": ([(5 * 3600 + 60, "UserPromptSubmit", ""), (5 * 3600, "Stop", "")], True),
            "idle-after": ([(5 * 3600 + 60, "UserPromptSubmit", ""), (5 * 3600, "Stop", ""),
                            (3600, "Notification", "idle_prompt")], True),
            "changed": ([(5 * 3600 + 60, "UserPromptSubmit", ""), (5 * 3600, "Stop", ""), (3600, "UserPromptSubmit", "")],
                        True),
            "not-human": ([(5 * 3600 + 60, "UserPromptSubmit", ""), (5 * 3600, "Stop", "")], False),
            "missed": ([(5 * 3600 + 60, "UserPromptSubmit", ""), (5 * 3600, "Stop", ""), (4.5 * 3600, "PostToolUse", "")],
                       True),
        }
        self.sid = {}
        for n, (name, (events, human)) in enumerate(cases.items()):
            sid = _uuid(900 + n)
            self.sid[name] = sid
            for ago, ev, nt in events:
                ts = self.now - ago
                rows.append((ts, self.t._day(ts), sid, "claude", ev, "", "", "", nt, "", "", 1))
            sessions.append((sid, "claude", "c" + sid[-6:], "p-demo", "", self.now - 6 * 3600, self.now))
            line = ({"type": "user", "origin": {"kind": "human"}, "entrypoint": "cli"} if human
                    else {"type": "user", "entrypoint": "sdk-cli"})
            (self.projects / f"{sid}.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
        with closing(self.t._connect(self.home / self.t.DB_FILE)) as db, db:
            db.executemany("""INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
            db.executemany("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?)", sessions)

    def test_counts_only_eligible_sessions(self):
        ids = [self.t.sid8(self.sid[k]) for k in ("reproduced", "idle-after", "changed", "not-human", "missed")]
        got = self.t.night_replay(self.home, self.now, self.at, ids + ["ffffffff", "NOT-HEX!", self.sid["reproduced"]])
        self.assertEqual(got, {"ok": True, "why": "", "n": 6, "eligible": 3, "reproduced": 2, "changed": 1,
                               "notHuman": 1, "unknown": 1})
        text = json.dumps(got)
        for sid in self.sid.values():
            self.assertNotIn(sid, text)
            self.assertNotIn(self.t.sid8(sid), text)

    def test_unreadable_timeline_is_not_zero(self):
        with patch.dict(os.environ, {"OFFICE_TIMELINE": "0"}):
            got = self.t.night_replay(self.home, self.now, self.at, [self.t.sid8(self.sid["reproduced"])])
        self.assertEqual((got["ok"], got["why"], got["eligible"]), (False, "timeline-off", 0))

    def test_short_mark_is_the_sha1_head(self):
        self.assertEqual(self.t.sid8("abc"), hashlib.sha1(b"abc").hexdigest()[:8])
        self.assertEqual((self.t.sid8(""), self.t.sid8(None)), ("", ""))


if __name__ == "__main__":
    unittest.main()
