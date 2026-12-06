# -*- coding: utf-8 -*-
"""一覧の読み手 read_live と観測の数・門 G1（R144-M3-S1a・正本= docs/session-identity.md の 2 節・10 節）。

  ① office_proc.run_capture: 子の環境は渡した物だけ（鍵を継がない）・stdin は空・上限時間と出力の上限で自分の子の群だけを止める
  ② read_live: 実物の形の出力を 0 件にしない・理由コード・max_age（表示）と newer_than（判定）・single-flight・観測の口
  ③ test_unknown_kind_row_blocks_free: 知らない種類の行は bad にせず表示を続け、sid の取れた行はその会話を、
     sid の取れない行は全会話を free と言わない理由として数え、診断が新種で止めた回数を数える
  ④ 観測の数（office_identity）: 閉じた形・0600・14 日で削る・数と記号だけ／門 G1（tools/identity_gate.py）は終了コードで答える
CLI は起こさない（偽の run_capture）。run_capture の試験だけ /bin/sh などの小さな子を起こす。
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT / "server"))
import office_diag  # noqa: E402
import office_identity as oi  # noqa: E402
import office_proc  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402

BIN = sys.executable                       # 実在して実行できる道筋（中身は呼ばれない）
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/fixture/home", "LANG": "en_US.UTF-8", "TERM": "dumb"}
NOW = 978307200.0                          # 2001-01-01T00:00:00Z＝フィクスチャの「今」


def live_text():
    return (LIVE / "agents.json").read_text(encoding="utf-8")


class FakeRunner:
    """office_proc.run_capture の代役。出力の列を順に返し、呼ばれた引数を控える。"""

    def __init__(self, outputs=(), delay=0.0):
        self.outputs, self.delay, self.calls = list(outputs), delay, []
        self.lock = threading.Lock()

    def __call__(self, argv, timeout, env, limit=None):
        with self.lock:
            self.calls.append((list(argv), timeout, dict(env), limit))
            out = self.outputs.pop(0) if self.outputs else (0, live_text().encode("utf-8"), b"", "")
        if self.delay:
            time.sleep(self.delay)
        return out


class ReaderCase(unittest.TestCase):
    def setUp(self):
        scb._LIVE_STATE.clear()
        self.addCleanup(scb._LIVE_STATE.clear)
        self.addCleanup(scb.set_live_observer, None)
        patcher = mock.patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "", "OFFICE_AGENTS_FIXTURE": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def runner(self, outputs=(), delay=0.0):
        fake = FakeRunner(outputs, delay)
        patcher = mock.patch.object(office_proc, "run_capture", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake


class RunCaptureTest(unittest.TestCase):
    """① 子を起こす共通の口（本物の小さな子で確かめる・CLI は起こさない）。"""

    def test_child_env_is_only_what_was_passed(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "zz-not-a-real-key", "OPENAI_API_KEY": "zz-not-real"}):
            rc, out, err, why = office_proc.run_capture(["/usr/bin/env"], 5, {"PATH": "/usr/bin:/bin", "HOME": "/tmp"})
        self.assertEqual((rc, why), (0, ""))
        names = {line.split("=", 1)[0] for line in out.decode().splitlines() if "=" in line}
        self.assertTrue({"PATH", "HOME"} <= names)
        self.assertFalse({"ANTHROPIC_API_KEY", "OPENAI_API_KEY"} & names)
        self.assertNotIn(b"zz-not", out)

    def test_stdin_is_empty_and_exit_code_is_returned(self):
        rc, out, err, why = office_proc.run_capture(["/bin/cat"], 5, {})
        self.assertEqual((rc, out, why), (0, b"", ""))
        self.assertEqual(office_proc.run_capture(["/bin/cat"], None, None, limit="x")[3], "")   # 読めない上限は既定へ
        rc, out, err, why = office_proc.run_capture(["/bin/sh", "-c", "echo x >&2; exit 3"], 5, {})
        self.assertEqual((rc, err.strip(), why), (3, b"x", ""))

    def test_missing_binary_is_no_cli(self):
        for argv in (["/fixture/no-such-binary"], [], [""]):
            with self.subTest(argv=argv):
                self.assertEqual(office_proc.run_capture(argv, 5, {}), (None, b"", b"", "no_cli"))

    def test_timeout_stops_the_whole_group_of_our_child(self):
        t0 = time.monotonic()
        rc, out, err, why = office_proc.run_capture(
            ["/bin/sh", "-c", "sleep 30 & echo $!; wait"], 0.5, {"PATH": "/usr/bin:/bin"})
        self.assertEqual(why, "timeout")
        self.assertLess(time.monotonic() - t0, 4)
        grandchild = int(out.split()[0])
        for _ in range(40):                     # 孫（同じ群の sleep）も止まっている
            if subprocess.run(["/bin/ps", "-p", str(grandchild), "-o", "stat="], capture_output=True,
                              text=True).stdout.strip() in ("", "Z"):
                break
            time.sleep(0.05)
        else:
            self.fail("自分の子の群の孫が残った")

    def test_output_over_the_limit_is_too_big(self):
        t0 = time.monotonic()
        rc, out, err, why = office_proc.run_capture(["/usr/bin/yes"], 5, {}, limit=10000)
        self.assertEqual(why, "too_big")
        self.assertLess(time.monotonic() - t0, 4)
        self.assertGreater(len(out), 10000)

    def test_stderr_is_capped(self):
        rc, out, err, why = office_proc.run_capture(
            ["/bin/sh", "-c", "head -c 200000 /dev/zero >&2"], 5, {"PATH": "/usr/bin:/bin"})
        self.assertEqual((rc, why), (0, ""))
        self.assertEqual(len(err), office_proc.ERR_MAX)


class ReadLiveTest(ReaderCase):
    """② 一覧の読み手。"""

    def test_real_shape_is_read_with_the_given_bin_and_env(self):
        fake = self.runner()
        before = time.monotonic()
        live = scb.read_live(BIN, ENV, 5.0)
        self.assertTrue(live.ok)
        expected = scb.parse_live(live_text())
        self.assertEqual(live.rows, expected.rows)
        self.assertGreater(len(live.rows), 0)
        self.assertGreaterEqual(live.at, before)
        argv, timeout, env, limit = fake.calls[0]
        self.assertEqual((argv, timeout, env, limit), ([BIN, "agents", "--json"], 5.0, ENV, scb.LIVE_MAX_BYTES))

    def test_reason_codes(self):
        bad_row = json.loads(live_text())
        first = next(i for i, r in enumerate(bad_row) if r.get("kind") == "interactive")
        bad_row[first] = dict(bad_row[first], pid=None)
        cases = (((None, b"", b"", "no_cli"), "no_cli"), ((None, b"", b"", "timeout"), "timeout"),
                 ((None, b"", b"", "too_big"), "too_big"), ((None, b"", b"", "error"), "exit"),
                 ((2, b"[]", b"", ""), "exit"), ((0, b"{broken", b"", ""), "not_json"),
                 ((0, b"\xff", b"", ""), "not_json"), ((0, b'{"a": 1}', b"", ""), "not_list"),
                 ((0, json.dumps(bad_row).encode(), b"", ""), "bad_row"),
                 ((0, "not-bytes", b"", ""), "exit"))                                # 壊れた結果でも例外を出さない
        for output, why in cases:
            with self.subTest(why=why):
                scb._LIVE_STATE.clear()
                self.runner([output])
                live = scb.read_live(BIN, ENV)
                self.assertEqual((live.ok, live.why), (False, why))
        with mock.patch.object(office_proc, "run_capture", side_effect=RuntimeError("boom")):
            scb._LIVE_STATE.clear()
            self.assertEqual(scb.read_live(BIN, ENV).why, "exit")             # 例外を外へ出さない

    def test_disabled_and_missing_binary_never_start_a_child(self):
        fake = self.runner()
        with mock.patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0"}):
            self.assertEqual(scb.read_live(BIN, ENV).why, "disabled")
        for bin_ in (None, "", "/fixture/no-such-claude"):
            self.assertEqual(scb.read_live(bin_, ENV).why, "no_cli")
        self.assertEqual(fake.calls, [])

    def test_max_age_reuses_and_newer_than_refreshes(self):
        fake = self.runner()
        first = scb.read_live(BIN, ENV)
        self.assertIs(scb.read_live(BIN, ENV, max_age=60), first)              # 表示＝古さの許容の内は使い回す
        self.assertIs(scb.read_live(BIN, ENV, newer_than=first.at), first)     # 判定＝その時刻以降に始まった照会なら同じ
        self.assertEqual(len(fake.calls), 1)
        fresh = scb.read_live(BIN, ENV, newer_than=time.monotonic())           # 要求の時刻より前の照会は使わない
        self.assertGreater(fresh.at, first.at)
        time.sleep(0.02)
        self.assertGreater(scb.read_live(BIN, ENV, max_age=0.01).at, fresh.at)
        scb.read_live(BIN, ENV)                                                # どちらも無い＝呼んだ時刻以降の照会
        self.assertEqual(len(fake.calls), 4)
        other = dict(ENV, HOME="/fixture/other")                               # キャッシュは実体の道筋と環境ごと
        scb.read_live(BIN, other, max_age=60)
        self.assertEqual(len(fake.calls), 5)

    def test_single_flight_joins_a_running_query(self):
        fake = self.runner(delay=0.3)
        results = []
        call_time = time.monotonic()
        threads = [threading.Thread(target=lambda: results.append(scb.read_live(BIN, ENV, newer_than=call_time)))
                   for _ in range(4)]
        for th in threads:
            th.start()
            time.sleep(0.02)
        for th in threads:
            th.join(5)
        self.assertEqual(len(fake.calls), 1)                                   # 4 本の要求に照会は 1 本
        self.assertEqual(len({id(r) for r in results}), 1)
        late = []
        first = threading.Thread(target=lambda: scb.read_live(BIN, ENV))
        first.start()
        time.sleep(0.05)
        second = threading.Thread(target=lambda: late.append(scb.read_live(BIN, ENV, newer_than=time.monotonic())))
        second.start()
        first.join(5)
        second.join(5)
        self.assertEqual(len(fake.calls), 3)                                   # 走っている照会は要求より古い＝終わりを待ってもう 1 本
        self.assertGreater(late[0].at, results[0].at)

    def test_observer_sees_each_real_query_once(self):
        self.runner([(0, live_text().encode(), b"", ""), (None, b"", b"", "timeout")])
        seen = []
        scb.set_live_observer(lambda live, sec, data: seen.append((live.why, sec >= 0, type(data).__name__)))
        scb.read_live(BIN, ENV)
        scb.read_live(BIN, ENV, max_age=60)                                    # キャッシュ＝観測しない
        scb.set_live_observer(lambda *a: 1 / 0)                                # 観測の失敗で読み手を止めない
        self.assertEqual(scb.read_live(BIN, ENV).why, "timeout")
        self.assertEqual(seen, [("", True, "list")])

    def test_live_carries_no_more_than_the_contract(self):
        self.runner()
        live = scb.read_live(BIN, ENV)
        self.assertEqual(scb.Live._fields, ("ok", "why", "at", "rows", "bad", "ledger", "dups",
                                            "unknown_kind", "unknown_kind_sids"))
        self.assertEqual(scb.Row._fields, ("pid", "sid", "kind", "status", "waitingFor", "startedAt", "cwd", "name"))
        self.assertIsInstance(live, scb.Live)


class UnknownKindTest(ReaderCase):
    """③ 知らない種類の行は free を止める理由（bad にしない・表示は続ける）。"""

    def test_unknown_kind_row_blocks_free(self):
        rows = json.loads(live_text())
        sid = "00000000-0000-4000-8000-0000000000aa"
        with_sid = {"kind": "remote", "sessionId": sid, "pid": 4242, "status": "busy"}
        without_sid = {"kind": "teammate", "pid": 4343}
        self.runner([(0, json.dumps(rows + [with_sid, without_sid]).encode(), b"", ""),
                     (0, json.dumps(rows + [with_sid]).encode(), b"", "")])
        live = scb.read_live(BIN, ENV)
        normal = scb.parse_live(rows)
        self.assertTrue(live.ok)                                               # 表示は続く
        self.assertEqual((live.bad, live.why), (0, ""))
        self.assertEqual(live.rows, normal.rows)                               # 行は知らない種類を混ぜずに全部残る
        self.assertEqual((live.unknown_kind, live.unknown_kind_sids), (2, frozenset([sid])))
        self.assertEqual(scb.unknown_kind_block(live), (True, frozenset([sid])))    # sid の無い行＝全会話の free を止める
        only_sid = scb.read_live(BIN, ENV, newer_than=time.monotonic())
        self.assertEqual(scb.unknown_kind_block(only_sid), (False, frozenset([sid])))   # その会話だけ
        self.assertEqual(scb.unknown_kind_block(normal), (False, frozenset()))
        self.assertEqual(scb.unknown_kind_block(None), (False, frozenset()))
        # 診断が新種で止めた回数を数える
        rec = oi.new_record(0)
        for lv in (live, only_sid, normal):
            oi.fold_query(rec, lv, 0.1, interactive=len(normal.rows))
        self.assertEqual((rec["q"], rec["qok"], rec["uk"], rec["ukq"], rec["ukall"], rec["rbad"]), (3, 3, 3, 2, 1, 0))
        line = office_diag.identity_line(oi.summary([dict(rec, h=0)], 60), "ja")
        self.assertIn("新種 2 回（全会話 1）", line)
        self.assertIn("知らない種類 3 行", line)
        self.assertNotIn(sid, line)
        rc, items, short = oi.gate(oi.summary([dict(rec, h=0)], 60))
        self.assertFalse(dict((k, ok) for k, ok, _ in items)["b"])              # 門 G1 の (b) は新種 0 を求める


def good_hour(h, q=400, obs=60):
    rec = oi.new_record(h)
    rec.update(q=q, qok=q, ri=q * 20, obs=obs, dok=obs, rego=obs)
    rec["lat"][oi.lat_index(300)] = q
    rec["dd"]["0"] = obs
    return rec


class IdentityStatsTest(unittest.TestCase):
    """④ 観測の数の形・ファイル・門 G1。"""

    def test_fold_and_summary(self):
        live = scb.parse_live(live_text(), at=1.0)
        tree = sp.parse_ps((LIVE / "ps.txt").read_text(encoding="utf-8"))
        rec = oi.new_record(oi.hour_of(NOW))
        oi.fold_query(rec, live, 0.2, interactive=len(live.rows), novelty=0)
        oi.fold_query(rec, scb._live_failed("timeout", 2.0), 5.5)
        oi.fold_tree(rec, oi.tree_facts(live, tree, None, (), NOW))
        oi.fold_tree(rec, None)
        s = oi.summary([rec], NOW + 60)
        self.assertEqual((s["q"], s["qok"], s["okRate"], s["why"]["timeout"]), (2, 1, 0.5, 1))
        self.assertEqual(s["p95"], oi.LAT_OVER)                                 # 5.5 秒＝最後の境の外
        self.assertEqual((s["obs"], s["dok"], s["diffRate"], s["tfail"], s["rego"]), (1, 1, 1.0, 1, 0))
        self.assertEqual(s["rowsOkRate"], 1.0)
        self.assertEqual(oi.summary([], NOW)["okRate"], None)

    def test_tree_facts_on_the_real_shape(self):
        live = scb.parse_live(live_text(), at=1.0)
        tree = sp.parse_ps((LIVE / "ps.txt").read_text(encoding="utf-8"))
        registry = {e["pid"]: (e["sessionId"], " ".join(e["procStart"].split()))
                    for e in json.loads((LIVE / "registry.json").read_text(encoding="utf-8"))}
        facts = oi.tree_facts(live, tree, registry, (), NOW)
        self.assertEqual((facts["diff"], facts["cand"], facts["reg"], facts["persist"], facts["orph"]), (0, [], {}, 0, 0))
        dropped = live._replace(rows=live.rows[1:])
        pid = live.rows[0].pid
        facts = oi.tree_facts(dropped, tree, registry, (), NOW)
        self.assertEqual(facts["diff"], -1)
        self.assertTrue(sp._candidate(tree[pid]))                   # 先頭の行は tty の会話（2026-11-24 の採取は --resume 付き）
        self.assertIn("--resume", tree[pid].args.split())
        self.assertEqual(facts["cand"], ["resume"])
        registry[pid] = ("00000000-0000-4000-8000-000000000000", registry[pid][1])
        facts = oi.tree_facts(live, tree, registry, {pid}, NOW)
        self.assertEqual((facts["reg"], facts["persist"]), ({pid: "sid"}, 1))

    def test_stats_file_is_closed_0600_and_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / oi.STATS_NAME
            old = good_hour(oi.hour_of(NOW) - oi.KEEP_SEC - oi.HOUR)
            cur = good_hour(oi.hour_of(NOW))
            cur["why"]["/Users/someone/secret"] = 5                              # 知らない鍵は捨てる
            cur["sess-abcdef123456"] = 3
            oi.save_add(path, {old["h"]: old, cur["h"]: cur}, NOW)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            text = path.read_text(encoding="utf-8")
            for bit in ("/Users/", "secret", "sess-"):
                self.assertNotIn(bit, text)
            records = oi.load(path)
            self.assertEqual([r["h"] for r in records], [cur["h"]])                # 14 日より古い行は削った
            oi.save_add(path, {cur["h"]: good_hour(cur["h"], q=1, obs=1)}, NOW)     # 同じ時間は足し込む
            self.assertEqual(oi.load(path)[0]["q"], 401)
            for broken in ("{bad", "[]", '{"hours": [{"h": "x"}, 3, {"h": 7}]}'):
                path.write_text(broken, encoding="utf-8")
                self.assertEqual(oi.load(path), [])
            self.assertEqual(oi.load(Path(d) / "missing.json"), [])

    def test_gate(self):
        hours = [good_hour(oi.hour_of(NOW) - i * oi.HOUR) for i in range(24)]
        rc, items, short = oi.gate(oi.summary(hours, NOW))
        self.assertEqual((rc, short), (0, []))
        self.assertTrue(all(ok for _, ok, _ in items))
        self.assertEqual(oi.gate(oi.summary(hours[:3], NOW))[0], 2)               # 記録の幅が足りない
        self.assertEqual(oi.gate(oi.summary([], NOW))[0], 2)
        sparse = [hours[0], hours[-1]]                                          # 幅は 23 時間でも記録が 2 時間だけ
        rc, _, short = oi.gate(oi.summary([dict(h, q=600, obs=60) for h in sparse], NOW))
        self.assertEqual(rc, 2)
        self.assertTrue(any("記録のある時間" in s for s in short))
        slow = [dict(h, lat=[0] * 7 + [h["q"], 0, 0]) for h in hours]           # p95 が 3 秒
        bad_c = [dict(h, dok=h["obs"] // 2) for h in hours]
        lasting = [dict(h, regp=1) for h in hours[:1]] + hours[1:]
        new_keys = [dict(h, keys=1) for h in hours[:1]] + hours[1:]
        for name, recs, key in (("slow", slow, "a"), ("diff", bad_c, "c"), ("registry", lasting, "d"),
                                ("keys", new_keys, "b")):
            with self.subTest(name=name):
                rc, items, _ = oi.gate(oi.summary(recs, NOW))
                self.assertEqual(rc, 1)
                self.assertFalse(dict((k, ok) for k, ok, _ in items)[key])


class IdentityGateToolTest(unittest.TestCase):
    """tools/identity_gate.py は終了コードで答える（0 進む・1 止まる・2 データ不足）。"""

    def run_gate(self, path, *extra):
        return subprocess.run([sys.executable, str(ROOT / "tools" / "identity_gate.py"), "--stats", str(path),
                               "--now", str(NOW), *extra], capture_output=True, text=True, timeout=60)

    def test_exit_codes_and_result_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / oi.STATS_NAME
            self.assertEqual(self.run_gate(path).returncode, 2)                   # 記録なし＝データ不足
            hours = {h["h"]: h for h in (good_hour(oi.hour_of(NOW) - i * oi.HOUR) for i in range(24))}
            oi.save_add(path, hours, NOW)
            done = self.run_gate(path, "--json")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(json.loads(done.stdout)["verdict"], "進む")
            result = Path(d) / "U1.result.json"
            self.assertEqual(self.run_gate(path, "--result", str(result)).returncode, 0)
            doc = json.loads(result.read_text(encoding="utf-8"))
            self.assertEqual((doc["id"], doc["go"]), ("U1", True))
            inside = self.run_gate(path, "--result", str(ROOT / "tests" / "artifacts" / "U1.result.json"))
            self.assertNotEqual(inside.returncode, 0)                            # リポジトリの中へは書かない
            self.assertFalse((ROOT / "tests" / "artifacts" / "U1.result.json").exists())
            bad = {h: dict(r, dok=0) for h, r in hours.items()}
            path.unlink()
            oi.save_add(path, bad, NOW)
            stopped = self.run_gate(path)
            self.assertEqual(stopped.returncode, 1)
            self.assertIn("✗ (c)", stopped.stdout)


if __name__ == "__main__":
    unittest.main()
