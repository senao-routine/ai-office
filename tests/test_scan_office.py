# -*- coding: utf-8 -*-
"""scan_office のテスト（OFFICE_HOME フィクスチャで社員一覧を検証）"""
import importlib.util
import json
import os
from datetime import date
import queue
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FX = TESTS / "fixtures"

_home = Path(tempfile.mkdtemp(prefix="office_scan_home_"))
os.environ["OFFICE_HOME"] = str(_home)
spec = importlib.util.spec_from_file_location(
    "office_server_scan", ROOT / "server" / "office_server.py")
office = importlib.util.module_from_spec(spec)
spec.loader.exec_module(office)
REAL_LOAD_CONFIG = office.load_config      # R144-M3-S1b: 設定ファイルを走査のたびに読むことを、差し替えない本物で確かめる


def put_session(proj, name, fixture, age):
    d = _home / ".claude" / "projects" / proj
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    shutil.copy(FX / fixture, p)
    t = time.time() - age
    os.utime(p, (t, t))
    return p


class ScanOfficeTest(unittest.TestCase):
    def setUp(self):
        proj_root = _home / ".claude" / "projects"
        if proj_root.exists():
            shutil.rmtree(proj_root)
        office._cache["t"] = 0.0

    def test_scan_finds_and_numbers_employees(self):
        put_session("-Users-test-demo-project", "sess-aaaa0001.jsonl", "working_tool.jsonl", age=10)
        put_session("-Users-test-demo-project", "sess-aaaa0002.jsonl", "waiting_said.jsonl", age=600)
        data = office.scan_office()
        emps = data["employees"]
        self.assertEqual(len(emps), 2)
        disps = sorted(e["disp"] for e in emps)
        self.assertEqual(disps[0], "demo-project")
        self.assertTrue(disps[1].startswith("demo-project 2号"))
        self.assertEqual(data["counts"]["working"], 1)
        self.assertEqual(data["counts"]["waiting"], 1)

    def test_old_sessions_hidden(self):
        put_session("-Users-test-demo-project", "sess-old0001.jsonl", "waiting_said.jsonl",
                    age=office.SHOW_WINDOW + 100)
        data = office.scan_office()
        self.assertEqual(len(data["employees"]), 0)

    def test_r80_no_sprite_fields(self):
        """R80: スプライト生成パイプラインは撤去済み（3D/モノグラム化で誰も表示しない）。
        誤って sprite フィールドの供給が復活したらここで気づく（不可視の$0.4生成の再発防止）。"""
        put_session("-Users-test-demo-project", "sess-aaaa0003.jsonl", "working_tool.jsonl", age=10)
        data = office.scan_office()
        self.assertNotIn("sprite", data["employees"][0])
        for prj in data["roster"]:
            self.assertNotIn("sprite", prj)


class OverlayScanTest(unittest.TestCase):
    NOW = 1_800_000_000.0

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_overlay_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        claude = self.home / ".claude"
        self.config = {"projects": {}}
        for name, value in {
            "_HOME": self.home, "PROJECTS": claude / "projects",
            "INBOX": claude / "office_inbox", "APPROVALS": claude / "office_approvals",
            "HISTORY_FILE": claude / "office_inbox/_history.json", "DATA": self.home,
            "_cache": {"t": 0.0, "data": None}, "office_events": None,
            "_LAST_PRUNE": [0.0],
        }.items():
            self._patch(patch.object(office, name, value))
        self._patch(patch.dict(os.environ, {
            "OFFICE_AGENTS_CLI": "0", "OFFICE_SOURCES_CODEX": "0",
            "OFFICE_LANG": "ja", "OFFICE_EDITION": "hybrid",
            "OFFICE_OPENCLAW_FIXTURE": str(self.home / "missing-openclaw.json"),
        }))
        self._patch(patch.object(office.time, "time", return_value=self.NOW))
        self._patch(patch.object(office, "load_config", return_value=self.config))

    def _patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def session(self, sid="sess-overlay001", age=10, fixture="working_tool.jsonl"):
        path = office.PROJECTS / "demo" / f"{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(FX / fixture, path)
        os.utime(path, (self.NOW - age, self.NOW - age))
        return path

    def job(self, state, sid="sess-overlay001", **overrides):
        path = self.home / ".claude/jobs" / sid / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = {"sessionId": sid, "daemonShort": "j0000001", "state": state,
               "updatedAt": self.NOW, "cwd": "/work/original"}
        raw.update(overrides)
        path.write_text(json.dumps(raw), encoding="utf-8")

    def test_blocked_job_makes_employee_waiting(self):
        self.session()
        self.job("blocked", detail="入力を待っています")
        data = office.scan_office()
        employee = data["employees"][0]
        self.assertEqual(employee["state"], "waiting")
        self.assertIs(employee["listening"], False)
        self.assertEqual(data["roster"][0]["detail"], "入力を待っています")

    def test_terminal_job_respects_transcript_freshness_boundary(self):
        for state in ("done", "failed", "stopped"):
            for age, expected in ((24, "working"), (25, "resting"), (600, "resting")):
                with self.subTest(state=state, age=age):
                    self.session(age=age)
                    self.job(state)
                    self.assertEqual(office.scan_office()["employees"][0]["state"], expected)

    def test_fresh_working_job_overrides_old_transcript_state(self):
        self.session(age=3000)
        for job_age, expected in ((239, "working"), (240, "resting")):
            with self.subTest(job_age=job_age):
                self.job("working", updatedAt=self.NOW - job_age)
                employee = office.scan_office()["employees"][0]
                self.assertEqual(employee["state"], expected)
                self.assertEqual(employee["age"], 3000)
                self.assertIs(employee["listening"], False)

    def test_disabled_sources_match_legacy_employee_json_golden(self):
        self.session("sess-golden001", 10)
        self.session("sess-golden002", 600, "waiting_said.jsonl")
        # R90-D3 適用前の fixture 出力を固定。vendor 以外は全キー・値・型を比較する。
        # 意図した更新: minionsLive（直近 60 秒に書いたサブエージェントの数）・tool（R110・最後の工具名＝kind tool のときだけ）を足した
        # R147 V2-a: wait（待ちの理由）を足した＝指示待ち（waiting・確認待ちでない）の行にだけ {"k":"idle"}・作業中の行には鍵ごと無い
        golden = json.loads('''[
          {"session":"sess-golden001","cwd":"/Users/test/demo-project","branch":"main",
           "title":"","aiTitle":"","age":10,"mtime":1799999990.0,"state":"working","kind":"tool",
           "verb":"実行中","tool":"Bash","target":"push to origin",
           "feed":["実行中 push to origin","💬 了解です。まずテストを回します。"],
           "skills":[],"minions":0,"minionsLive":0,"pending":false,"listening":false,
           "lastSaid":"了解です。まずテストを回します。","lastOrder":"デプロイを進めて",
           "question":"","approvalMin":0,"stuckTool":"","dept":"demo-project","role":"",
           "disp":"demo-project"},
          {"session":"sess-golden002","cwd":"/Users/test/demo-project","branch":"main",
           "title":"","aiTitle":"","age":600,"mtime":1799999400.0,"state":"waiting","kind":"said",
           "verb":"指示待ち","tool":"","target":"完了しました。次の指示をください。",
           "feed":["💬 完了しました。次の指示をください。"],
           "skills":[],"minions":0,"minionsLive":0,"pending":false,"listening":false,
           "lastSaid":"完了しました。次の指示をください。","lastOrder":"まとめて",
           "question":"","approvalMin":0,"stuckTool":"","dept":"demo-project","role":"",
           "disp":"demo-project 2号","wait":{"k":"idle"}}
        ]''')
        for relative in (".claude/jobs", ".claude/office_events", ".codex"):
            self.assertFalse((self.home / relative).exists())
        employees = office.office_json()["employees"]
        self.assertTrue(all(e["vendor"] == "claude" for e in employees))
        actual = [{k: v for k, v in e.items() if k != "vendor"} for e in employees]
        self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(golden, sort_keys=True))

    def test_fresh_jobs_do_not_resurrect_expired_or_missing_transcripts(self):
        self.session("sess-expired001", office.SHOW_WINDOW + 100)
        path = self.session("sess-touched001")
        lines = [dict(json.loads(line), timestamp=self.NOW - office.SHOW_WINDOW - 100)
                 for line in path.read_text(encoding="utf-8").splitlines()]
        path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
        os.utime(path, (self.NOW, self.NOW))
        for sid in ("sess-expired001", "sess-touched001", "sess-missing001"):
            self.job("working", sid)
        data = office.scan_office()
        self.assertEqual(data["employees"], [])
        self.assertEqual(data["sources"]["claude"], {"fg": 0, "bg": 0, "agentsCli": False})

    def test_no_events_matches_full_json_without_event_adapter(self):
        from tests.test_office_events import load_events
        self.session("sess-golden001", 10)
        self.session("sess-golden002", 600, "waiting_said.jsonl")
        baseline = office.scan_office()
        events = load_events()
        events._poll(self.home)
        with patch.object(office, "office_events", events):
            actual = office.scan_office()
        self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(baseline, sort_keys=True))
        self.assertEqual(actual["events"], {"seq": 0, "wired": False, "lastTs": 0})
        self.assertFalse((self.home / events.EVENTS_DIR).exists())

    def test_session_end_hides_employee_and_reports_event_metadata(self):
        from tests.test_office_events import load_events
        self.session()
        events = load_events()
        events._ingest(json.dumps({"v": 1, "ts": self.NOW, "sid": "sess-overlay001", "ev": "SessionEnd"}))
        with patch.object(office, "office_events", events), patch.object(office, "events_wired", return_value=True):
            data = office.scan_office()
            self.assertEqual(data["employees"], [])
            self.assertEqual(data["events"], {"seq": 1, "wired": True, "lastTs": self.NOW})
            with patch.object(office, "pending_approval", return_value={"kind": "permission", "ts": self.NOW}):
                self.assertEqual(len(office.scan_office()["employees"]), 1)

    def test_events_disabled_are_not_read_synchronously(self):
        """R102-4（別モデルレビュー）: 中継の配達員のプロセスで同期に読む refresh も OFFICE_EVENTS=0 を守る
        （無効化しても当日の SessionEnd を読んで社員が消えた）。"""
        from tests.test_office_events import load_events
        self.session()
        events = load_events()
        path = self.home / events.EVENTS_DIR / (date.today().isoformat() + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"v": 1, "ts": self.NOW, "sid": "sess-overlay001", "ev": "SessionEnd"}) + "\n")
        with patch.object(office, "office_events", events), patch.dict(os.environ, {"OFFICE_EVENTS": "0"}):
            self.assertEqual(len(office.scan_office()["employees"]), 1)
        self.addCleanup(events.stop)
        with patch.object(office, "office_events", events):
            self.assertEqual(office.scan_office()["employees"], [])     # 有効なら読む（中継の配達員のプロセス）

    def test_event_prune_is_hourly_even_without_inbox(self):
        events = SimpleNamespace(prune=Mock())
        with patch.object(office, "office_events", events):
            office.prune_inbox_litter(self.NOW)
            office.prune_inbox_litter(self.NOW + 3599)
            events.prune.assert_called_once_with(self.home)
            office.prune_inbox_litter(self.NOW + 3600)
            self.assertEqual(events.prune.call_count, 2)

    def test_serve_starts_events_unless_disabled_and_dump_never_starts(self):
        import sys
        for disabled, dump in ((False, False), (True, False), (False, True)):
            with self.subTest(disabled=disabled, dump=dump):
                events = SimpleNamespace(start=Mock(), stop=Mock())
                server = Mock()
                server.serve_forever.side_effect = KeyboardInterrupt
                with patch.object(office, "office_events", events), \
                        patch.object(office, "_OfficeHTTPServer", return_value=server), \
                        patch.object(office, "_install_ts_logging"), patch.object(office, "start_watcher"), \
                        patch.object(office, "scan_office", return_value={}), patch("builtins.print"), \
                        patch.object(sys, "argv", ["office_server.py"] + (["--dump"] if dump else [])), \
                        patch.dict(os.environ, OFFICE_EVENTS="0" if disabled else "1"):
                    office.main()
                if disabled or dump:
                    events.start.assert_not_called()
                    events.stop.assert_not_called()
                else:
                    events.start.assert_called_once()
                    self.assertEqual(events.start.call_args.args, (self.home,))
                    office._cache["t"] = self.NOW
                    events.start.call_args.kwargs["on_change"]("Stop")
                    self.assertEqual(office._cache["t"], 0)
                    events.stop.assert_called_once()

    def test_agents_waiting_and_indexes_loaded_once_per_scan(self):
        self.session()
        self.session("sess-other001")
        self.job("working")
        path = self.home / "agents.json"
        # R144-M3-S1b: 実物の形（interactive の行は state を持たない・pid と status を持つ）
        path.write_text(json.dumps([{
            "pid": 123, "kind": "interactive", "startedAt": int(self.NOW * 1000) - 60000,
            "sessionId": "sess-overlay001", "status": "waiting",
        }]), encoding="utf-8")
        with patch.dict(os.environ, OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(path)), \
                patch.object(office.source_claude_bg, "bg_index",
                             wraps=office.source_claude_bg.bg_index) as bg, \
                patch.object(office.source_claude_bg, "agents_cli",
                             wraps=office.source_claude_bg.agents_cli) as agents:
            data = office.scan_office()
            # plan.md #23: bg_index は lang を受け取る（既定 ja・外部 bg の自由文は ja のときだけ通す）。
            bg.assert_called_once_with(self.home, self.NOW, lang="ja")
            # R144-M3-S1a: 一覧の読み手へ実体の道筋と最小の環境を渡す（位置の引数は今までどおり home と now）
            agents.assert_called_once()
            self.assertEqual(agents.call_args.args, (self.home, self.NOW))
            self.assertEqual(set(agents.call_args.kwargs), {"bin_", "env"})
            self.assertLessEqual(set(agents.call_args.kwargs["env"]), {"PATH", "HOME", "LANG", "TERM"})
            employee = next(e for e in data["employees"] if e["session"] == "sess-overlay001")
            self.assertEqual(employee["state"], "waiting")
            self.assertEqual(data["sources"]["claude"], {"fg": 1, "bg": 1, "agentsCli": True})
            with patch.dict(os.environ, OFFICE_AGENTS_CLI="0"):
                agents.reset_mock()
                data = office.scan_office()
                agents.assert_not_called()
                self.assertIs(data["sources"]["claude"]["agentsCli"], False)

    def agents_rows(self, rows):
        """実物の形の一覧のフィクスチャを書いて道筋を返す（OFFICE_AGENTS_FIXTURE＝CLI を起こさない）。"""
        path = self.home / "agents.json"
        path.write_text(json.dumps([dict({"kind": "interactive", "cwd": "/fixture/scan",
                                          "startedAt": int(self.NOW * 1000) - 60000}, **row) for row in rows]),
                        encoding="utf-8")
        return path

    def test_agents_overlay_switch_is_read_on_every_scan(self):
        """R144-M3-S1b: office_config.json の agentsOverlay を走査のたびに読む（書き換えた次の走査で効く・再起動も plist も要らない）。
        false のときだけ止める（agents を空に＝agentsCli も偽・state は transcript のまま）・鍵が無い／真偽でない値は有効。
        止めてある間も一覧の照会は続ける（観測の数を止めない）。本体の道（office_json の次の走査）でも同じ。"""
        sid = "00000003-0000-4000-8000-000000000003"
        self.session(sid)                                    # working_tool＝transcript だけなら working
        fixture = self.agents_rows([{"pid": 321, "sessionId": sid, "name": "agents-only-name",
                                     "status": "waiting", "waitingFor": "permission prompt"}])
        config = self.home / "office_config.json"
        cases = ((None, True), ('{"agentsOverlay": false}', False), ('{"agentsOverlay": true}', True),
                 ('{"agentsOverlay": "false"}', True), ('{"agentsOverlay": 0}', True), ('{"agentsOverlay": null}', True),
                 ('{"agentsOverlay": false, "projects": {}}', False), ('{"projects": {}}', True), ("{broken", True))
        with patch.object(office, "load_config", REAL_LOAD_CONFIG), \
                patch.dict(os.environ, OFFICE_CONFIG=str(config), OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.object(office.source_claude_bg, "agents_cli", wraps=office.source_claude_bg.agents_cli) as cli:
            for i, (text, on) in enumerate(cases):
                if text is None:
                    self.assertFalse(config.exists())
                else:
                    config.write_text(text, encoding="utf-8")
                with self.subTest(config=text):
                    if i % 2:                                # 本体の道＝office_json の次の走査（キャッシュを失効させて読み直す）
                        office._invalidate_cache()
                        data = office.office_json()
                    else:
                        data = office.scan_office()
                    employee = data["employees"][0]
                    self.assertEqual(employee["state"], "waiting" if on else "working")
                    self.assertIs(data["sources"]["claude"]["agentsCli"], on)
                    self.assertEqual(employee.get("pid"), 321 if on else None)
                    self.assertNotIn("agents-only-name", json.dumps(data, ensure_ascii=False))
                    self.assertIs(office.overlay_summary(self.NOW)["on"], on)
            self.assertEqual(cli.call_count, len(cases))      # 止めてある間も照会は続ける
        self.assertTrue(office.agents_overlay_enabled({}))
        self.assertFalse(office.agents_overlay_enabled({"agentsOverlay": False}))
        with patch.object(office, "load_config", side_effect=PermissionError("denied")):
            self.assertTrue(office.agents_overlay_enabled())   # 設定を読めない＝有効（出荷時の既定）

    def test_unreadable_config_keeps_the_scan_and_the_last_switch(self):
        """R144-M3-S1b（差し戻し 1 の 1）: 設定ファイルが読めない回（ディレクトリ＝入出力の失敗）・不完全な UTF-8・JSON の辞書として
        読めない回（手編集の途中）でも、走査は例外を出さずに表示を続け、止め札と設定はこのプロセスで直前に読めた値のまま
        （読めない回に勝手に有効へ戻さない）。まだ 1 回も読めていなければ既定。設定が無いのは既定（読めない内に入れない）。
        load_config の意味は変えない（読めない設定は例外のまま＝書き込みの道が既定で上書きしない）。"""
        sid = "00000004-0000-4000-8000-000000000004"
        self.session(sid)                                    # transcript だけなら working
        fixture = self.agents_rows([{"pid": 654, "sessionId": sid, "status": "waiting"}])
        config = self.home / "office_config.json"
        name = "試験の事務所"

        def put(value):
            if config.is_dir():
                config.rmdir()
            elif config.exists():
                config.unlink()
            if isinstance(value, bytes):
                config.write_bytes(value)
            elif value == "dir":
                config.mkdir()
            elif value is not None:
                config.write_text(value, encoding="utf-8")

        def scan():
            data = office.scan_office()
            return data["employees"][0]["state"], data["officeName"], data["sources"]["claude"]["agentsCli"]
        off, on = ("working", name, False), ("waiting", name, True)
        cases = (('{"agentsOverlay": false, "officeName": "%s"}' % name, off),
                 ("dir", off),                                               # 読めない（入出力の失敗）
                 ('{"agentsOverlay": true, "officeName": "x"}'.encode("utf-8")[:-4] + b"\xe8\xa9", off),  # 不完全な UTF-8
                 ('{"agentsOverlay": tr', off),                               # JSON として壊れている（手編集の途中）
                 ("[1, 2]", off),                                             # 辞書でない
                 ('{"agentsOverlay": true, "projects": null}', off),          # 走査が使う形が崩れている（差し戻し 2 の 2）
                 ('{"agentsOverlay": true, "projects": {"demo": "x"}}', off),  # 項目の形が崩れている
                 ('{"agentsOverlay": true, "officeName": "%s"}' % name, on),
                 (b"\xff\xfe", on),                                           # 有効の最後の値のまま
                 ("dir", on))
        with patch.object(office, "load_config", REAL_LOAD_CONFIG), \
                patch.dict(os.environ, OFFICE_CONFIG=str(config), OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.dict(office._SCAN_CONFIG, {"path": None, "text": None}):
            for value, want in cases:
                put(value)
                with self.subTest(config=value):
                    self.assertEqual(scan(), want)
            with self.assertRaises(OSError):
                office.load_config()                         # load_config の意味は変えない（読めない設定は例外のまま）
            office._SCAN_CONFIG.update(path=None, text=None)  # まだ 1 回も読めていないプロセス＝既定（止め札は有効）
            self.assertEqual(scan(), ("waiting", office.default_office_name("ja"), True))
            put(None)                                        # 設定が無い＝既定
            self.assertEqual(scan(), ("waiting", office.default_office_name("ja"), True))
            put('{"projects": null}')                        # まだ読めていない形の崩れた設定でも走査は落ちない（既定）
            self.assertEqual(scan(), ("waiting", office.default_office_name("ja"), True))

    def test_scan_reads_the_config_file_once(self):
        """R144-M3-S1b（差し戻し 2 の 1）: 走査は設定のファイルを 1 回だけ読み、その 1 回の結果で分ける＝読みの間に書き換えの途中が
        入っても、既定の辞書を「最後に読めた設定」にしない（止め札が勝手に有効へ戻らない）。"""
        sid = "00000005-0000-4000-8000-000000000005"
        self.session(sid)
        fixture = self.agents_rows([{"pid": 655, "sessionId": sid, "status": "waiting"}])
        config = self.home / "office_config.json"
        config.write_text('{"agentsOverlay": false}', encoding="utf-8")
        real = Path.read_text
        calls = []

        def spy(path, *args, **kwargs):
            if str(path) == str(config):
                calls.append(1)
                if len(calls) > 1:
                    return '{"agentsOverlay": fal'           # 同じ走査の 2 回目の読みは書き換えの途中
            return real(path, *args, **kwargs)
        with patch.object(office, "load_config", REAL_LOAD_CONFIG), \
                patch.dict(os.environ, OFFICE_CONFIG=str(config), OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.dict(office._SCAN_CONFIG, {"path": None, "text": None}):
            # 設定を自分で読む別の読み手（起動の候補の projects_index・60 秒の控え）を先に温める＝数えるのは走査の設定の読みだけ
            office.launchable_projects(self.NOW)
            with patch.object(Path, "read_text", spy):
                for _ in range(3):
                    calls.clear()
                    data = office.scan_office()
                    self.assertEqual((data["employees"][0]["state"], data["sources"]["claude"]["agentsCli"]), ("working", False))
                    self.assertEqual(len(calls), 1)

    def test_last_config_belongs_to_its_path_and_survives_deep_nesting(self):
        """R144-M3-S1b（差し戻し 2 の 6・7）: 「最後に読めた設定」は道ごと＝別の道（OFFICE_CONFIG の切り替え）の最初の読みの失敗で前の道の
        設定を返さない（既定）。覚えるのは本文で、返すときに読み直す＝深い入れ子の設定（写しでは RecursionError になる深さ）でも走査は落ちない。"""
        sid = "00000006-0000-4000-8000-000000000006"
        self.session(sid)
        fixture = self.agents_rows([{"pid": 656, "sessionId": sid, "status": "waiting"}])
        first, second = self.home / "first.json", self.home / "second.json"
        deep = "[" * 700 + "]" * 700                             # json は通る・copy.deepcopy は RecursionError（3.9 と 3.14 で実測）
        first.write_text('{"agentsOverlay": false, "deep": %s}' % deep, encoding="utf-8")
        second.write_text("{broken", encoding="utf-8")

        def scan(path):
            with patch.dict(os.environ, OFFICE_CONFIG=str(path)):
                data = office.scan_office()
            return data["employees"][0]["state"]
        with patch.object(office, "load_config", REAL_LOAD_CONFIG), \
                patch.dict(os.environ, OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.dict(office._SCAN_CONFIG, {"path": None, "text": None}):
            self.assertEqual(scan(first), "working")             # 止めてある（深い入れ子の設定も読めた）
            self.assertEqual(scan(second), "waiting")            # 別の道の最初の読みが壊れている＝前の道の設定でなく既定
            first.write_bytes(b"\xff\xfe")
            self.assertEqual(scan(first), "working")             # 覚えた本文から作り直す（深い入れ子でも写しで落ちない）
            second.write_text("{}", encoding="utf-8")
            self.assertEqual(scan(second), "waiting")            # second の道を読めた＝覚えるのはこの道の設定
            self.assertEqual(scan(first), "waiting")             # first はまだ読めない＝覚えた道が違う＝既定

    def test_projects_shape_never_breaks_the_lookup(self):
        """R144-M3-S1b（差し戻し 2 の 2）: 走査の側も、形の崩れた projects（辞書でない・鍵が文字列でない・項目が辞書でない）で落ちない。"""
        for config in ({"projects": None}, {"projects": ["/work"]}, {"projects": "x"}, {}):
            self.assertIsNone(office.project_config_key("/work/demo", config))
        self.assertEqual(office.project_config_key("/work/demo", {"projects": {1: {}, "/work": {}}}), "/work")
        self.assertEqual(office.project_label("/work/demo", "demo", {"projects": {"/work": "broken"}}), ("demo", ""))
        self.assertEqual(office.project_label("/work/demo", "demo", {"projects": {"/work": {"name": "開発", "role": "実装"}}}),
                         ("開発", "実装"))                       # 正しい形は今までどおり
        for config in ({"projects": None}, {"projects": {"demo": "x"}}, {"projects": {"demo": {}}, "x": 1}):
            self.assertEqual(office._config_shape_ok(config), config.get("projects") == {"demo": {}})

    def test_stop_failure_reason_keeps_the_words(self):
        """R144-M3-S1b（差し戻し 2 の 3）: 25 秒以内に StopFailure が来て、transcript にまだ合成のエラー行が無い回（hook の記録だけが
        止まった理由を運ぶ）は、state は waiting・err は api になっても、言葉は「報告中」のまま（理由のある行は替えない）。"""
        from tests.test_office_events import load_events
        sid = "00000007-0000-4000-8000-000000000007"
        self.session(sid, age=10, fixture="waiting_said.jsonl")      # 25 秒以内の said＝working（報告中）
        events = load_events()
        self.addCleanup(events.stop)
        events._ingest(json.dumps({"v": 1, "ts": self.NOW - 2, "sid": sid, "ev": "StopFailure"}))
        with patch.object(office, "office_events", events):
            employee = office.scan_office()["employees"][0]
        self.assertEqual((employee["state"], employee["err"]["k"]), ("waiting", "api"))
        self.assertEqual((employee["verb"], employee["target"]), ("報告中", "完了しました。次の指示をください。"))

    def test_project_mode_group_words_follow_the_group_state(self):
        """R144-M3-S1b（差し戻し 2 の 4）: avatarMode=project で同じフォルダに 2 人いると、組の state は一番動いている人・言葉は代表
        （一番新しい人）から採る＝S1b の前から「作業中」と「指示待ち」が同じ席に並んだ。代表の定型の言葉だけを組の state に合わせる
        （代表のセッション＝宛先は変えない・office_json に項目を足さない）。agents の待ちで代表が waiting になる回も同じ。"""
        older, newer = "00000008-0000-4000-8000-000000000008", "00000009-0000-4000-8000-000000000009"
        self.session(older, age=60)                                   # 道具の実行中＝working（75 秒未満＝承認まちの推定に入らない）
        self.session(newer, age=30, fixture="waiting_said.jsonl")      # said の 30 秒＝waiting（指示待ち）
        self.config["avatarMode"] = "project"
        said = "完了しました。次の指示をください。"

        def group():
            (proj,) = office.scan_office()["roster"]
            return proj["state"], proj["session"], proj["verb"], proj["target"]
        self.assertEqual(group(), ("working", newer, "報告中", said))      # 組は working・言葉は代表の「報告中」（宛先は代表のまま）
        self.session(newer, age=10, fixture="waiting_said.jsonl")      # said の 10 秒＝working（報告中）
        fixture = self.agents_rows([{"pid": 657, "sessionId": newer, "status": "waiting"}])
        with patch.dict(os.environ, OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)):
            self.assertEqual(group(), ("working", newer, "報告中", said))  # agents の待ちで代表が waiting でも組は working
            employees = {e["session"]: e for e in office.scan_office()["employees"]}
        self.assertEqual((employees[newer]["state"], employees[newer]["verb"]), ("waiting", "指示待ち"))   # 本人の行は本人の state
        self.config["avatarMode"] = "session"
        rows = {p["session"]: (p["state"], p["verb"]) for p in office.scan_office()["roster"]}
        self.assertEqual(rows[newer], ("working", "報告中"))                 # 1 人 1 組は今までどおり（agents を渡していない回）

    def test_state_phrase_follows_the_final_state(self):
        """R144-M3-S1b（差し戻し 1 の 6）: parse_session が state から作る定型の言葉（resting＝休憩中・waiting で said＝指示待ち）を、
        重ね（agents・bg・hook の記録）の後の最後の state に合わせる（_state_phrase の 1 か所・言葉を新しく作らない）。
        掲示のある行は変えない・最後に working へ戻った行は定型を置く前の言葉（報告中＋本文）に戻る・state が替わらない行はそのまま。"""
        sids = ["%08d-0000-4000-8000-%012d" % (i, i) for i in range(21, 28)]
        for i, sid in enumerate(sids):
            self.session(sid, age=600 if i == 4 else 2400, fixture="waiting_said.jsonl")   # 30 分超＝resting・600 秒＝waiting
        self.job("done", sid=sids[4])                                  # bg が終わった＝resting へ
        self.job("blocked", sid=sids[5])                               # bg が入力を待つ＝waiting へ
        fixture = self.agents_rows([{"pid": 200 + i, "sessionId": sid, "status": status}
                                    for i, (sid, status) in enumerate(zip(sids, ("waiting", "waiting", "waiting", "idle")))])
        ask = {"kind": "permission", "ts": self.NOW - 60, "title": "確認", "options": []}
        flip = Mock(side_effect=lambda info, home, now, **kw: dict(info, state="working") if info["session"] == sids[2] else info)
        said = "完了しました。次の指示をください。"
        with patch.dict(os.environ, OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.object(office, "pending_approval", side_effect=lambda s, now=None, grace=0.0: dict(ask) if s == sids[1] else None), \
                patch.object(office, "office_events", SimpleNamespace(overlay=flip, seq=lambda: 0, prune=Mock())):
            rows = {e["session"]: (e["state"], e["verb"], e["target"]) for e in office.scan_office()["employees"]}
            self.assertEqual(rows[sids[0]], ("waiting", "指示待ち", said))     # agents の待ち＝言葉も待ち
            self.assertEqual(rows[sids[1]], ("waiting", "休憩中", ""))         # 掲示のある行は言葉を変えない
            self.assertEqual(rows[sids[2]], ("working", "報告中", said))       # 最後に working へ戻った＝定型の前の言葉
            self.assertEqual(rows[sids[3]], ("resting", "休憩中", ""))         # agents は idle＝替わらない
            self.assertEqual(rows[sids[4]], ("resting", "休憩中", ""))         # bg が終わった（waiting → resting）
            self.assertEqual(rows[sids[5]], ("waiting", "指示待ち", said))     # bg が入力を待つ（resting → waiting）
            self.assertEqual(rows[sids[6]], ("resting", "休憩中", ""))         # 重ねの無い行
            self.config["agentsOverlay"] = False
            rows = {e["session"]: (e["state"], e["verb"], e["target"]) for e in office.scan_office()["employees"]}
            self.assertEqual(rows[sids[0]], ("resting", "休憩中", ""))         # 止め札＝S1b の前の見え方

    def test_align_state_phrase_rules(self):
        """R144-M3-S1b（差し戻し 1 の 6）: 合わせ直しの決まりを関数で固定する。掲示のある行は（state が替わっても）言葉を変えない・
        定型を置かなかった行（止まった理由・中断）と state が替わらない行もそのまま・替わった行は定型を置く前の言葉から作り直す。
        走査の道では掲示のある行の state は重ねで替わらない（agents・bg の overlay も hook の記録の重ねも掲示の行を飛ばす）。"""
        est = {"phrased": True, "verb": "報告中", "target": "本文"}
        row = {"state": "working", "kind": "said", "verb": "休憩中", "target": ""}
        got = office._align_state_phrase(row, est, "resting")
        self.assertEqual((got["verb"], got["target"]), ("報告中", "本文"))
        self.assertIsNot(got, row)                                                       # 入力は書き換えない
        self.assertEqual((row["verb"], row["target"]), ("休憩中", ""))
        asked = dict(row, ask={"kind": "permission"})
        self.assertIs(office._align_state_phrase(asked, est, "resting"), asked)          # 掲示のある行は変えない
        self.assertIs(office._align_state_phrase(row, dict(est, phrased=False), "resting"), row)   # 止まった理由・中断の行
        self.assertIs(office._align_state_phrase(row, est, "working"), row)              # state が替わらない
        waiting = office._align_state_phrase(dict(row, state="waiting"), est, "resting")
        self.assertEqual((waiting["verb"], waiting["target"]), ("指示待ち", "本文"))
        resting = office._align_state_phrase(dict(row, state="resting", verb="指示待ち", target="本文"), est, "waiting")
        self.assertEqual((resting["verb"], resting["target"]), ("休憩中", ""))

    def test_parse_session_estimate_leaves_the_row_unchanged(self):
        """R144-M3-S1b（差し戻し 1 の 3・6）: estimate を渡しても返す社員の行は 1 文字も変わらない。estimate の state は transcript だけの
        推定（掲示の上書きの前）・verb と target は定型を置く前の言葉。_state_phrase は parse_session の定型の表と同じ。"""
        cases = (("working_tool.jsonl", 10, "working"), ("waiting_said.jsonl", 600, "waiting"),
                 ("waiting_said.jsonl", 2400, "resting"))
        for i, (fixture, age, state) in enumerate(cases):
            path = self.session("%08d-0000-4000-8000-%012d" % (31 + i, 31 + i), age=age, fixture=fixture)
            plain = office.parse_session(path, self.NOW)
            estimate = {}
            row = office.parse_session(path, self.NOW, estimate=estimate)
            with self.subTest(fixture=fixture, age=age):
                self.assertEqual(json.dumps(row, sort_keys=True, ensure_ascii=False),
                                 json.dumps(plain, sort_keys=True, ensure_ascii=False))
                self.assertEqual((estimate["state"], estimate["phrased"]), (state, True))
                self.assertEqual(office._state_phrase(state, row["kind"], estimate["verb"], estimate["target"]),
                                 (row["verb"], row["target"]))
        self.assertEqual((estimate["verb"], estimate["target"]), ("報告中", "完了しました。次の指示をください。"))
        ask = {"kind": "permission", "ts": self.NOW - 60, "title": "確認", "options": []}
        with patch.object(office, "pending_approval", return_value=ask):
            estimate = {}
            row = office.parse_session(path, self.NOW, estimate=estimate)
        self.assertEqual((row["state"], estimate["state"]), ("waiting", "resting"))   # 掲示の上書きの前の state
        for state, kind, want in (("working", "said", ("v", "t")), ("waiting", "tool", ("v", "t")),
                                  ("waiting", "said", ("指示待ち", "t")), ("resting", "tool", ("休憩中", ""))):
            self.assertEqual(office._state_phrase(state, kind, "v", "t"), want)

    def test_overlay_counts_feed_the_diagnostics_line(self):
        """R144-M3-S1b（門 G2 の e）: 直近の走査の数＝ask が無く agents が待ちと言った行（cand）・そのうち overlay で state が
        waiting に替わった行（changed）・その中で最後（hook の記録の重ねの後）まで waiting の行（kept）。ask のある行・待ちでない
        行・画面に出ない行は数えない。止めてある間は on が偽で 0。診断の 1 行は数だけ（sid・名前・パスが混ざらない）。"""
        sids = ["%08d-0000-4000-8000-%012d" % (i, i) for i in range(11, 16)]
        self.session(sids[0])                                        # working → agents の待ち＝替わる
        self.session(sids[1], age=600, fixture="waiting_said.jsonl")  # 元から waiting＝cand だけ
        self.session(sids[2])                                        # agents は待ちだが ask がある＝数えない（掲示で waiting）
        self.session(sids[3])                                        # agents は busy＝数えない
        self.session(sids[4], age=office.SHOW_WINDOW + 100)           # 画面に出ない＝数えない
        fixture = self.agents_rows([{"pid": 100 + i, "sessionId": sid, "name": "agents-only-name",
                                     "status": "busy" if i == 3 else "waiting"} for i, sid in enumerate(sids)])
        ask = {"kind": "permission", "ts": self.NOW, "title": "確認", "options": []}

        def pending(session, now=None, grace=0.0):
            return ask if session == sids[2] else None
        with patch.dict(os.environ, OFFICE_AGENTS_CLI="1", OFFICE_AGENTS_FIXTURE=str(fixture)), \
                patch.object(office, "pending_approval", side_effect=pending):
            data = office.scan_office()
            states = {e["session"]: e["state"] for e in data["employees"]}
            self.assertEqual((states[sids[0]], states[sids[1]], states[sids[2]], states[sids[3]]),
                             ("waiting", "waiting", "waiting", "working"))
            self.assertNotIn(sids[4], states)
            self.assertEqual(office.overlay_summary(self.NOW + 5), {"on": True, "cand": 2, "changed": 1, "kept": 1, "ago": 5})
            # hook の記録の重ねが後で working に戻した行は kept に数えない
            flip = Mock(side_effect=lambda info, home, now, **kw: dict(info, state="working") if info["session"] == sids[0] else info)
            with patch.object(office, "office_events", SimpleNamespace(overlay=flip, seq=lambda: 0, prune=Mock())):
                office.scan_office()
            self.assertEqual(office.overlay_summary(self.NOW), {"on": True, "cand": 2, "changed": 1, "kept": 0, "ago": 0})
            summ = office.overlay_summary(self.NOW)
            for lang in ("ja", "en"):
                line = office.office_diag.overlay_line(summ, lang)
                self.assertIn("1", line)
                text = office.office_diag.build({}, dict(office.office_diag.collect_env(None), overlay=summ), lang)
                self.assertIn(line, text)
                for secret in [*sids, *(s[:8] for s in sids), "agents-only-name", "/fixture/"]:
                    self.assertNotIn(secret, text)
            self.config["agentsOverlay"] = False
            office.scan_office()
        self.assertEqual(office.overlay_summary(self.NOW), {"on": False, "cand": 0, "changed": 0, "kept": 0, "ago": 0})
        self.assertIn("agentsOverlay", office.office_diag.overlay_line(office.overlay_summary(self.NOW), "ja"))

    def test_avatar_style_beats_the_folder_wide_setting_for_one_robot(self):
        """R91: 個体の見た目はフォルダ設定より強い（隣の席を巻き込まない）。"""
        self.session(sid="sess-overlay001")
        self.session(sid="sess-overlay002")
        self.config["projects"] = {"demo": {"name": "開発", "arch": "cap", "color": "oak"}}
        base = {p["projectId"]: p for p in office.scan_office()["roster"]}
        self.assertEqual({(p["arch"], p["color"]) for p in base.values()}, {("cap", "oak")})
        target = sorted(base)[0]
        self.config["avatars"] = {target: {"arch": "beret", "color": "sage", "at": self.NOW}}
        office._cache["t"] = 0.0
        after = {p["projectId"]: p for p in office.scan_office()["roster"]}
        self.assertEqual((after[target]["arch"], after[target]["color"]), ("beret", "sage"))
        for pid, proj in after.items():
            if pid != target:
                self.assertEqual((proj["arch"], proj["color"]), ("cap", "oak"))

    def test_unknown_avatar_style_values_are_ignored_rather_than_served(self):
        self.session()
        self.config["projects"] = {"demo": {"name": "開発", "arch": "cap", "color": "sand"}}
        pid = office.scan_office()["roster"][0]["projectId"]
        self.config["avatars"] = {pid: {"arch": "sombrero", "color": "neon"}}
        office._cache["t"] = 0.0
        proj = office.scan_office()["roster"][0]
        self.assertEqual((proj["arch"], proj["color"]), ("cap", "sand"))

    def test_choosing_default_on_one_robot_clears_the_folder_wide_color(self):
        """Astra レビュー指摘: 「既定」を押してもフォルダの色が残り、押しても何も起きない。"""
        self.session()
        self.config["projects"] = {"demo": {"name": "開発", "arch": "cap", "color": "oak"}}
        pid = office.scan_office()["roster"][0]["projectId"]
        self.config["avatars"] = {pid: {"color": None, "arch": None}}
        office._cache["t"] = 0.0
        proj = office.scan_office()["roster"][0]
        self.assertNotIn("color", proj)
        self.assertIsNone(proj["arch"])

    def test_a_hand_broken_avatars_table_cannot_take_down_the_whole_api(self):
        """Astra レビュー指摘: [] を集合に照合すると TypeError で scan_office ごと落ちる。"""
        self.session()
        self.config["projects"] = {"demo": {"name": "開発", "arch": "cap"}}
        pid = office.scan_office()["roster"][0]["projectId"]
        for broken in ([], {}, 3, ["cap"]):
            self.config["avatars"] = {pid: {"arch": broken, "color": broken}}
            office._cache["t"] = 0.0
            proj = office.scan_office()["roster"][0]      # 例外を出さないこと自体が検査
            self.assertEqual(proj["arch"], "cap")
            self.assertNotIn("color", proj)
        self.config["avatars"] = {pid: "not-a-dict"}
        office._cache["t"] = 0.0
        self.assertEqual(office.scan_office()["roster"][0]["arch"], "cap")

    def test_worktree_uses_background_home_project_label_as_fallback(self):
        path = self.session()
        path.write_text(path.read_text(encoding="utf-8").replace(
            "/Users/test/demo-project", "/work/.claude/worktrees/isolated"), encoding="utf-8")
        os.utime(path, (self.NOW - 10, self.NOW - 10))
        self.job("working")
        self.config["projects"] = {"/work/original": {"name": "開発", "role": "実装"}}
        employee = office.scan_office()["employees"][0]
        self.assertEqual((employee["dept"], employee["role"]), ("開発", "実装"))
        self.assertEqual(employee["cwd"], "/work/.claude/worktrees/isolated")
        self.config["projects"]["isolated"] = {"name": "専用部署"}
        self.assertEqual(office.scan_office()["employees"][0]["dept"], "専用部署")
        self.assertEqual(office.project_label("/unmatched", "demo", self.config), ("unmatched", ""))

    def test_overlay_flags_follow_the_real_hook_wiring(self):
        """別モデルレビュー: holds_seen／asks_wired の導き方を固定する。推測の ❗ を消すのは両方そろったときだけ＝
        導き方を取り違える（eventsWired をそのまま渡す・PermissionRequest の配線を見ない）と、記録できない配線で
        本物の許可待ちを隠す。"""
        self.session()
        self.job("blocked")
        ev_cmd = 'bash "$HOME/.claude/hooks/office-event.sh"'
        def wire(events, approval):
            hooks = {e: [{"matcher": "", "hooks": [{"type": "command", "command": ev_cmd}]}] for e in events}
            if approval:
                hooks.setdefault("PermissionRequest", []).append(
                    {"matcher": "", "hooks": [{"type": "command", "command": 'bash "$HOME/.claude/hooks/office-approval-wait.sh"'}]})
            (self.home / ".claude").mkdir(parents=True, exist_ok=True)
            (self.home / ".claude" / "settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
        hook = Mock(side_effect=lambda info, home, now, **kw: info)
        events = SimpleNamespace(overlay=hook, seq=lambda: 0, prune=Mock())
        with patch.object(office, "office_events", events):
            for evs, appr, want in ((["Stop"], False, (False, False)), (["Stop"], True, (True, False)),
                                    (["Stop", "PermissionRequest"], False, (False, True)),
                                    (["Stop", "PermissionRequest"], True, (True, True)),
                                    (["PermissionRequest"], True, (True, False))):
                wire(evs, appr)
                office._cache.update(t=0.0, data=None)
                office.scan_office()
                kw = hook.call_args.kwargs
                self.assertEqual((kw["asks_wired"], kw["holds_seen"]), want, (evs, appr))

    def test_hook_overlay_priority_preserves_approval_and_listening(self):
        self.session()
        self.job("blocked")
        hook = Mock(side_effect=lambda info, home, now, **kw: dict(info, state="working", listening=True))
        events = SimpleNamespace(overlay=hook, seq=lambda: 0, prune=Mock())
        with patch.object(office, "office_events", events):
            employee = office.scan_office()["employees"][0]
            self.assertEqual(hook.call_args.args[0]["state"], "waiting")
            # 承認フックの配線と PermissionRequest の記録の配線を渡す（保留を解く・推測の❗を消す判断の材料）
            self.assertEqual(sorted(hook.call_args.kwargs), ["asks_wired", "holds_seen"])
            self.assertEqual(employee["state"], "working")
            self.assertIs(employee["listening"], False)
            ask = {"kind": "permission", "ts": self.NOW, "title": "確認", "options": []}
            with patch.object(office, "pending_approval", return_value=ask):
                hook.reset_mock()
                employee = office.scan_office()["employees"][0]
                hook.assert_not_called()
                self.assertEqual(employee["state"], "waiting")
                self.assertEqual(employee["ask"], ask)


class IdentityWiringTest(unittest.TestCase):
    """R144-M3-S1a: 常駐の観測の配線（読み手へ渡す道筋と環境・数の足し込み・ファイル・診断）。
    画面・判定・office_json は変えない（観測だけ）。CLI と ps は起こさない（フィクスチャの形で足す）。"""
    LIVE = FX / "live"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="office_identity_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".claude").mkdir()
        for patcher in (patch.object(office, "_HOME", self.home),
                        patch.dict(office._IDENTITY, {"on": False, "pending": {}, "last_obs": 0.0, "last_flush": 0.0,
                                                      "prev_mis": frozenset(), "place": {}})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.drain()
        self.addCleanup(self.drain)
        self.addCleanup(office.source_claude_bg.set_live_observer, None)
        self.text = (self.LIVE / "agents.json").read_text(encoding="utf-8")
        self.data = json.loads(self.text)
        self.live = office.source_claude_bg.parse_live(self.text, at=1.0)
        self.tree = office.source_procs.parse_ps((self.LIVE / "ps.txt").read_text(encoding="utf-8"))
        self.registry = json.loads((self.LIVE / "registry.json").read_text(encoding="utf-8"))
        # 統計・診断に出てはいけない物（会話の id・cwd・名前・パス）
        self.secrets = sorted({str(r.get(k)) for r in self.data for k in ("sessionId", "cwd", "name") if r.get(k)}
                              | {"/fixture/"})

    def drain(self):
        while True:
            try:
                office._IDENTITY_Q.get_nowait()
            except queue.Empty:
                return

    def pending(self):
        recs = list(office._IDENTITY["pending"].values())
        self.assertEqual(len(recs), 1)
        return recs[0]

    def write_registry(self, tamper_sid_of=None):
        base = self.home / ".claude" / "sessions"
        base.mkdir(exist_ok=True)
        for entry in self.registry:
            entry = dict(entry)
            if entry["pid"] == tamper_sid_of:
                entry["sessionId"] = "00000000-0000-4000-8000-000000000000"
            (base / ("%d.json" % entry["pid"])).write_text(json.dumps(entry), encoding="utf-8")

    def test_reader_gets_the_claude_bin_and_a_minimal_child_env(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "zz-not-a-real-key", "OFFICE_CLAUDE_BIN": sys.executable}):
            reader = office._agents_reader()
        self.assertEqual(reader["bin_"], sys.executable)
        self.assertLessEqual(set(reader["env"]), {"PATH", "HOME", "LANG", "TERM"})
        self.assertNotIn("zz-not-a-real-key", json.dumps(reader["env"]))

    def test_observe_counts_every_query_and_hands_one_tree_observation_per_minute(self):
        office._identity_observe(self.live, 0.2, self.data)
        office._identity_observe(self.live, 3.2, self.data)               # 1 分の内＝木の観測は 1 回だけ
        failed = office.source_claude_bg._live_failed("timeout", 2.0)
        office._identity_observe(failed, 5.0, None)
        rec = self.pending()
        inter = sum(1 for r in self.data if r.get("kind") == "interactive")
        self.assertEqual((rec["q"], rec["qok"], rec["ri"], rec["rbad"], rec["why"]["timeout"]), (3, 2, 2 * inter, 0, 1))
        self.assertEqual((rec["keys"], rec["uk"], rec["ukq"], rec["ukall"]), (0, 0, 0, 0))
        self.assertEqual(sum(rec["lat"]), 3)
        self.assertEqual(office._IDENTITY_Q.qsize(), 1)
        with patch.object(office.office_identity, "fold_query", side_effect=RuntimeError("boom")):
            office._identity_observe(self.live, 0.1, self.data)                # 観測の失敗は外へ出さない

    def test_tree_observation_counts_the_diff_the_registry_and_the_places(self):
        self.write_registry()
        with patch.object(office.source_procs, "read_tree", return_value=self.tree):
            office._identity_tree_obs(self.live)
        rec = self.pending()
        self.assertEqual((rec["obs"], rec["dok"], rec["dd"]["0"], rec["cand"], rec["rego"], rec["regp"]), (1, 1, 1, 0, 1, 0))
        self.assertEqual(sum(rec["regm"].values()), 0)
        place = office._IDENTITY["place"]
        self.assertTrue({"tmux", "gui"} <= set(place) <= {"tmux", "gui", "room"})   # 今の採取は部屋の子が居ない時刻
        self.assertEqual(sum(place.values()), len(self.live.rows))
        pid = self.registry[0]["pid"]
        self.write_registry(tamper_sid_of=pid)                              # 同じ pid が 2 回続けて食い違う＝続いた物
        with patch.object(office.source_procs, "read_tree", return_value=self.tree):
            office._identity_tree_obs(self.live)
            office._identity_tree_obs(self.live)
        rec = self.pending()
        self.assertEqual((rec["regm"]["sid"], rec["regp"]), (2, 1))
        with patch.object(office.source_procs, "read_tree", return_value=None):
            office._identity_tree_obs(self.live)
        self.assertEqual(self.pending()["tfail"], 1)

    def test_flush_writes_numbers_only_with_0600_and_adds_up(self):
        self.write_registry()
        office._identity_observe(self.live, 0.2, self.data)
        with patch.object(office.source_procs, "read_tree", return_value=self.tree):
            office._identity_tree_obs(self.live)
        self.assertTrue(office._identity_flush(time.time(), force=True))
        path = self.home / ".claude" / "office_identity_stats.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = path.read_text(encoding="utf-8")
        for secret in self.secrets:
            self.assertNotIn(secret, text)
        self.assertFalse(office._identity_flush(time.time()))                # 10 分の内は書かない
        office._identity_observe(self.live, 0.2, self.data)
        office._identity_flush(time.time(), force=True)
        summ = office.identity_summary()
        self.assertEqual((summ["q"], summ["obs"]), (2, 1))
        self.assertTrue({"tmux", "gui"} <= set(summ["place"]) <= {"tmux", "gui", "room"})   # 今の採取は部屋の子が居ない時刻
        line = office.office_diag.identity_line(summ, "ja")
        self.assertIn("識別（直近 24 時間）: 照会 2", line)
        self.assertIn("直近の場所", line)
        for lang in ("ja", "en"):
            text = office.office_diag.build({}, dict(office.office_diag.collect_env(None), identity=summ), lang)
            for secret in self.secrets:
                self.assertNotIn(secret, text)

    def test_unwritable_stats_keep_the_counts_in_memory(self):
        office._identity_observe(self.live, 0.2, self.data)
        with patch.object(office.office_identity, "save_add", side_effect=PermissionError("denied")):
            self.assertFalse(office._identity_flush(time.time(), force=True))
        self.assertEqual(self.pending()["q"], 1)

    def test_start_and_stop_set_the_observer_only_while_serving(self):
        with patch.dict(os.environ, {"OFFICE_IDENTITY": "0"}):
            self.assertFalse(office.start_identity())
        self.assertIsNone(office.source_claude_bg._LIVE_OBSERVER[0])
        with patch.dict(os.environ, {"OFFICE_IDENTITY": "1"}):
            self.assertTrue(office.start_identity())
        self.assertIs(office.source_claude_bg._LIVE_OBSERVER[0], office._identity_observe)
        self.assertTrue(office._IDENTITY["on"])
        office.stop_identity()
        self.assertIsNone(office.source_claude_bg._LIVE_OBSERVER[0])
        self.assertFalse(office._IDENTITY["on"])

    def test_office_json_gets_no_new_fields(self):
        """観測は office_json に何も足さない（中継にも載らない・掟 I8）。走査は観測の数を読まない。"""
        office._identity_observe(self.live, 0.2, self.data)
        with patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0", "OFFICE_SOURCES_CODEX": "0"}):
            data = office.scan_office()
        self.assertFalse({"identity", "place", "observing"} & set(data))
        self.assertNotIn("office_identity", json.dumps(data))


class TermLinkWiringTest(unittest.TestCase):
    """R144-M3-S1c: アプリの Claude 端末の会話の結び（表示）の配線。走査（scan_office）とは別の裏の 1 本・読み手は同じ read_live の 1 本・
    常駐の serve の間だけ・走査は端末の結びを書かない（office_json に載せない＝I8）。CLI と端末は起こさない（控えと一覧を差し替える）。"""
    VIEW = {"id": "a" * 16, "kind": "claude", "pid": 4242, "alive": True, "session": "s-old", "linked": True, "writer": 4242}

    def test_runs_only_while_serving(self):
        """main の serve の間だけ裏の 1 本（2 本起こさない）・止めたら次の回の頭で抜ける（照会しない）。スレッドは起こさずに確かめる。"""
        self.addCleanup(office.stop_term_link)
        self.assertFalse(office._TERM_LINK["on"])
        with patch.object(office.threading, "Thread") as thread, \
                patch.object(office, "term_link_once", side_effect=AssertionError("止めた後に照会した")):
            self.assertTrue(office.start_term_link())
            self.assertFalse(office.start_term_link(), "裏の 1 本を 2 本起こした")
            self.assertEqual(thread.call_count, 1)
            self.assertEqual(thread.call_args.kwargs.get("name"), "office-term-link")
            gen = thread.call_args.kwargs["args"][0]
            office.stop_term_link()
            self.assertFalse(office._TERM_LINK["on"])
            office._term_link_loop(gen)                    # 止めた後の回は頭で抜ける（term_link_once を呼ばない）

    def test_one_reader_and_the_scan_never_writes_links(self):
        live = office.source_claude_bg.parse_live(json.dumps([{"kind": "interactive", "pid": 4242, "sessionId":
                                                               "0d0e0000-0000-4000-8000-000000000001", "startedAt": 1}]), at=1.0)
        reads, writes = [], []
        with patch.object(office.office_pty, "link_views", return_value=[dict(self.VIEW)]), \
                patch.object(office.office_pty, "relink", side_effect=lambda *a, **k: writes.append(a) or True), \
                patch.object(office.source_claude_bg, "read_live", side_effect=lambda *a, **k: reads.append((a, k)) or live), \
                patch.dict(os.environ, {"OFFICE_CLAUDE_BIN": sys.executable}):
            self.assertEqual(office.term_link_once(), 1)
            self.assertEqual(len(reads), 1)
            (bin_, env), kw = reads[0]
            self.assertEqual((bin_, kw.get("timeout")), (sys.executable, office.TERM_LINK_TIMEOUT))
            self.assertLessEqual(set(env), {"PATH", "HOME", "LANG", "TERM"})
            self.assertEqual(writes[0][:3], ("a" * 16, 4242, "0d0e0000-0000-4000-8000-000000000001"))
            self.assertEqual(writes[0][4], 4242, "結んだ行の pid（書き手）を書く口へ渡さない")
            writes.clear()
            with patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0", "OFFICE_SOURCES_CODEX": "0"}):
                data = office.scan_office()
            self.assertEqual(writes, [], "走査が端末の結びを書いた")
        self.assertFalse({"linkState", "identityAgeSec"} & set(json.dumps(data).split('"')))


if __name__ == "__main__":
    unittest.main()
