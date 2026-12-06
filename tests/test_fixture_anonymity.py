# -*- coding: utf-8 -*-
"""実物の形のフィクスチャの匿名化の番人（R144-M3-S0a・規則の正本= docs/session-identity.md の 6 節）。

対象= tests/fixtures/live/ の全部・docs/session-identity.md・server/cli_attest.json（どれも公開物に入る）。
  ① `/Users/`・`~/`・実在のユーザー名・ホスト名が 0（名前は pwd と socket から取る＝検査は一時 HOME で走るので HOME に頼らない。
     4 字以上は大小を無視した部分一致・3 字以下は語の一致＝短いホスト名が「MacOS」の中に当たる誤検知を避ける）
  ② 公開前の禁止語（relay/deploy.sh の語の SHA-256 の表）が 0
  ③ 形: uuid は決定的な形だけ・cwd は /fixture/<n>・name は s-<n>・時刻は架空の日付（2000〜2001 年）・ps の実行ファイルは
     系の置き場か /fixture/bin・モデルの名前は m-<n>・権限の確認を飛ばす類の旗は 0（--help に載っていても落とす）
  ④ 匿名化の道具そのもの: 合成の「採取」（偽のホーム・名前・sid・引数）を通すと元の値が 1 つも残らず、木と sid の結びは保たれる
     （同じ回の attest も --out の隣に対で書く）。元の値が残る形を作ると書き出しを断る（断る理由まで見る）
落ちたときの出力は件数と file:line だけ（語を出さない）。
"""
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIVE = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))
import capture_fixture as cf  # noqa: E402
import source_procs as sp  # noqa: E402

TARGETS = sorted(p for p in LIVE.rglob("*") if p.is_file()) + [ROOT / "docs" / "session-identity.md",
                                                               ROOT / "server" / "cli_attest.json"]
GENERIC_USERS = {"root", "runner", "user", "admin", "test", "ubuntu", "nobody", "build", "ci"}
FIXTURE_UUID = re.compile(r"\A\d{8}-0000-4000-8000-\d{12}\Z")
ANY_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
YEAR_MS = (946684800000, 978393600000)          # 2000-01-01 〜 2001-01-02（架空の「今」は 2001-01-01）


def _rel(path):
    return str(Path(path).relative_to(ROOT))


def _lines(path):
    return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()


def _report(hits):
    return "%d 件: %s" % (len(hits), ", ".join(hits[:40]))


def _identities():
    user = pwd.getpwuid(os.getuid()).pw_name
    host = socket.gethostname()
    out = set()
    for value in (user, host, host.split(".")[0]):
        if value and not (value is user and value.lower() in GENERIC_USERS):
            out.add(value.lower())
    return out


def _identity_hits(text, idents):
    low = text.lower()
    tokens = set(re.findall(r"[a-z0-9]+", low))
    return [v for v in idents if (v in low if len(v) >= 4 else v in tokens)]


def _banned_sha():
    try:
        text = (ROOT / "relay" / "deploy.sh").read_text(encoding="utf-8")
    except OSError:
        return set()
    m = re.search(r'^BANNED_SHA="([0-9a-f ]+)"', text, re.M)
    return set(m.group(1).split()) if m else set()


def _walk_json(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk_json(item, path + "/" + str(key))
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item, path + "[]")
    else:
        yield path, value


class LiveFixturesAreAnonymousTest(unittest.TestCase):
    def test_fixture_set_is_present(self):
        names = {p.name for p in LIVE.iterdir()} if LIVE.is_dir() else set()
        self.assertEqual(names, set(cf.LIVE_FILES))

    def test_no_home_user_or_host(self):
        idents, hits = _identities(), []
        for path in TARGETS:
            for number, line in enumerate(_lines(path), 1):
                if "/Users/" in line or "~/" in line or _identity_hits(line, idents):
                    hits.append("%s:%d" % (_rel(path), number))
        self.assertEqual(hits, [], _report(hits))

    def test_no_permission_skipping_flags(self):
        """権限の確認を飛ばす類の旗（--dangerously-… など）は、--help に載っていても公開のフィクスチャに残さない（使い方の癖）。"""
        hits = []
        for path in sorted(p for p in LIVE.rglob("*") if p.is_file()):
            for number, line in enumerate(_lines(path), 1):
                if any(cf.LIVE_DROP_FLAG_RE.match(token) for token in re.split(r"[\s\"',\0]+", line)):
                    hits.append("%s:%d" % (_rel(path), number))
        self.assertEqual(hits, [], _report(hits))

    def test_no_banned_words(self):
        banned = _banned_sha()
        if not banned:
            self.skipTest("relay/deploy.sh の表が無い木")
        word, hits = re.compile(r"[A-Za-zÀ-￿]+"), []
        for path in TARGETS:
            for number, line in enumerate(_lines(path), 1):
                if any(hashlib.sha256(w.lower().encode("utf-8")).hexdigest()[:16] in banned for w in word.findall(line)):
                    hits.append("%s:%d" % (_rel(path), number))
        self.assertEqual(hits, [], _report(hits))

    def test_values_follow_the_fixture_shapes(self):
        hits = []
        for name in ("agents.json", "registry.json", "lsof_marks.json", "self_report.json"):
            data = json.loads((LIVE / name).read_text(encoding="utf-8"))
            for path, value in _walk_json(data):
                key = path.rsplit("/", 1)[-1].rstrip("[]")
                bad = False
                if isinstance(value, str):
                    bad = any(not FIXTURE_UUID.match(u) for u in ANY_UUID.findall(value))
                    bad = bad or (key == "cwd" and not re.fullmatch(r"/fixture/\d+", value))
                    bad = bad or (key == "name" and not re.fullmatch(r"s-\d+", value))
                    bad = bad or (path.startswith("/codex/models") and key == "id" and not re.fullmatch(r"m-\d+", value))
                elif type(value) is int and key in cf.LIVE_MS_KEYS:
                    bad = not YEAR_MS[0] <= value < YEAR_MS[1]
                if bad:
                    hits.append("%s:%s" % (name, path))
        spaced_exe = re.compile(re.escape(cf.LIVE_SPACED_DIR) + r"claude(?:\.exe)?\Z")
        for name in ("ps.txt", "ps_comm.txt"):
            for number, line in enumerate(_lines(LIVE / name), 1):
                words = line.split()
                if name == "ps.txt":
                    if not re.fullmatch(r"200[01]", words[7]):
                        hits.append("%s:%d" % (name, number))
                    args = line.split(None, 8)[8] if len(words) > 8 else ""
                else:
                    args = line.split(None, 1)[1][17:] if len(line.split(None, 1)) > 1 else ""
                exe = args.split(" ", 1)[0]
                if exe and not (exe.startswith(("/fixture/bin/",) + cf.LIVE_SAFE_DIRS) or cf.LIVE_APP_RE.match(exe)
                                or (exe in cf.LIVE_SAFE_BASENAMES)):
                    hits.append("%s:%d" % (name, number))
                # 空白を含む道筋の claude（expected_rows が読む形）は LIVE_SPACED_DIR の下の名前だけ（元の道筋の切れ端を残さない）
                if (sp.proc_name(args) not in sp.CLAUDE_NAMES and sp.claude_rest(args) is not None
                        and not spaced_exe.match(args.split(" -", 1)[0].strip())):
                    hits.append("%s:%d" % (name, number))
        self.assertEqual(hits, [], _report(hits))


class AnonymizerTest(unittest.TestCase):
    """合成の「採取」を capture_fixture.py --kind live に通す（実物には触らない）。"""

    SECRETS = ("/Users/zzfakeuser", "zzfakeuser", "zzfakehost", "zz-secret-session", "zz-secret-room",
               "zz-private-script", "zz-secret-tmux", "zz-model-secret", "zz-bridge-secret", "zz-feature-secret",
               "zz-secret-app", "zz-desk-secret", "ZzDesk")

    def setUp(self):
        base = ROOT / "tests" / "artifacts" / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="anon-", dir=base))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src, self.out = self.tmp / "raw", self.tmp / "out"
        (self.src / "registry").mkdir(parents=True)
        home = "/Users/zzfakeuser"
        sid1, sid2, sid3, sid4 = ("aaaaaaaa-1111-4111-8111-%012d" % n for n in (1, 2, 3, 4))
        now = 1763600000.0
        (self.src / "meta.json").write_text(json.dumps({"capturedAt": now, "home": home, "user": "zzfakeuser",
                                                        "host": "zzfakehost.local"}), encoding="utf-8")
        agents = [
            {"id": sid3[:8], "cwd": home + "/zz-secret-proj", "kind": "background", "startedAt": int(now * 1000) - 9000000,
             "sessionId": sid3, "name": "zz-secret-session-old", "state": "blocked"},
            {"pid": 5001, "cwd": home + "/zz-secret-proj", "kind": "interactive", "startedAt": int(now * 1000) - 60000,
             "sessionId": sid1, "name": "zz-secret-session", "status": "idle"},
            {"pid": 5101, "cwd": home + "/zz-secret-proj", "kind": "interactive", "startedAt": int(now * 1000) - 50000,
             "sessionId": sid2, "name": "zz-secret-session-two", "status": "waiting", "waitingFor": "permission prompt"},
            # デスクトップアプリの中の会話（tty なし・実行ファイルの道筋に空白）
            {"pid": 5302, "cwd": home + "/zz-secret-proj", "kind": "interactive", "startedAt": int(now * 1000) - 40000,
             "sessionId": sid4, "name": "zz-secret-session-desk", "status": "idle"},
        ]
        (self.src / "agents.json").write_text(json.dumps(agents), encoding="utf-8")
        lstart = "Wed Nov 19 01:00:00 2025"          # 採取（capturedAt）より前に起きたプロセス
        ps = "\n".join([
            "    1     0 ??       %s     /sbin/launchd" % lstart,
            " 4000     1 ??       %s     /opt/homebrew/bin/tmux -L zz-secret-tmux new-session -s zz-secret-tmux" % lstart,
            " 5000  4000 ttys001  %s     /bin/zsh -c %s/zz-private-script.sh" % (lstart, home),
            " 5001  5000 ttys001  %s     %s/.local/bin/claude --remote-control zz-secret-room --model zz-model-secret"
            " --zz-fragment --dangerously-skip-permissions" % (lstart, home),
            " 5100  4000 ttys002  %s     /bin/bash %s/zz-private-script.sh" % (lstart, home),
            " 5050  5100 ttys002  %s     %s/.local/bin/claude remote-control --spawn --name zz-secret-room" % (lstart, home),
            " 5101  5050 ttys002  %s     %s/bin/claude.exe --print --sdk-url https://zz-secret-room/x --resume zz" % (lstart, home),
            " 6000     1 ??       %s     /usr/bin/python3 %s/zz-private-script.py" % (lstart, home),
            # デスクトップアプリ → 中の小さな実行ファイル → 会話の claude（道筋に空白・tty なし）
            " 5300     1 ??       %s     /Applications/ZzDesk.app/Contents/MacOS/ZzDesk --zz-desk-secret" % lstart,
            " 5301  5300 ??       %s     /Applications/ZzDesk.app/Contents/Helpers/zz-desk-secret" % lstart,
            " 5302  5301 ??       %s     %s/Library/Application Support/zz-secret-app/claude-code/9.9.9/claude"
            " --output-format stream-json --verbose --input-format stream-json --model zz-model-secret"
            " --permission-prompt-tool stdio" % (lstart, home),
        ]) + "\n"
        (self.src / "ps.txt").write_text(ps, encoding="utf-8")
        comm = "\n".join([
            "    1 /sbin/launchd    /sbin/launchd",
            " 4000 /opt/homebrew/bi /opt/homebrew/bin/tmux -L zz-secret-tmux",
            " 5001 %-16s %s/.local/bin/claude --remote-control zz-secret-room" % ((home + "/.local")[:16], home),
        ]) + "\n"
        (self.src / "ps_comm.txt").write_text(comm, encoding="utf-8")
        for pid, sid in ((5001, sid1), (5101, sid2)):
            (self.src / "registry" / ("%d.json" % pid)).write_text(json.dumps({
                "pid": pid, "sessionId": sid, "cwd": home + "/zz-secret-proj", "startedAt": int(now * 1000) - 60000,
                "procStart": lstart, "version": "9.9.9", "kind": "interactive", "entrypoint": "cli",
                "name": "zz-secret-session", "tmux": "zz-secret-tmux:@3.%7", "bridgeSessionId": "zz-bridge-secret",
                "messagingSocketPath": home + "/.sock/%d.sock" % pid, "peerFeatures": ["zz-feature-secret"],
                "formerNames": [{"name": "zz-secret-session-old", "sessionId": sid3, "until": int(now * 1000) - 1000}],
                "zzUnknownKey": home + "/zz-secret-proj"}), encoding="utf-8")
        tmpd = "/var/folders/zz/zzfakeuser/T/aioffice-u9-x"
        real = "/private" + tmpd
        marks = {r: "%s/%s.lock" % (tmpd, c) for r, c in (("held", "a"), ("held2", "b"), ("idle", "c"), ("missing", "d"))}
        cases = [{"case": "held", "roles": ["held"], "rc": 0, "why": "",
                  "stdout": "p7000\0cPython\0\nf3\0n%s/a.lock\0\n" % real, "stderr": ""},
                 {"case": "missing", "roles": ["missing"], "rc": 1, "why": "", "stdout": "",
                  "stderr": "lsof: status error on %s/d.lock: No such file or directory\nlsof 4.91\n" % real}]
        (self.src / "lsof.json").write_text(json.dumps({"dir": tmpd, "real": real, "holder": 7000, "marks": marks,
                                                        "cases": cases}), encoding="utf-8")
        (self.src / "self.json").write_text(json.dumps({
            "claude": {"version": "9.9.9", "efforts": ["low", "high"],
                       "flags": ["--remote-control", "--model", "--print", "--resume", "-n", "--name",
                                 "--dangerously-skip-permissions", "--output-format", "--input-format", "--verbose",
                                 "--permission-prompt-tool"]},
            "codex": {"version": "9.9.9", "models": [{"slug": "zz-model-secret", "efforts": ["low", "ultra"]}]}}),
            encoding="utf-8")
        # 同じ回の確かめた事実（probe_cli.py --capture が rc 0 の回に書く attest.json の代わり＝この採取から数えた値）。
        # 無い・合わない採取の断りは tests/test_live_contract.py の CaptureAttestPairTest が見る
        (self.src / cf.LIVE_ATTEST).write_text(json.dumps(cf.live_attest_from_capture(self.src)), encoding="utf-8")

    def test_secrets_are_gone_and_structure_is_kept(self):
        cf.capture_live(self.src, self.out)
        texts = {p.name: p.read_text(encoding="utf-8") for p in self.out.iterdir()}
        self.assertEqual(set(texts), set(cf.LIVE_FILES) | {cf.LIVE_ATTEST_OUT})   # attest は --out の隣（server を書き換えない）
        self.assertEqual(json.loads(texts[cf.LIVE_ATTEST_OUT]),
                         json.loads((self.src / cf.LIVE_ATTEST).read_text(encoding="utf-8")))
        leaked = [name for name, text in texts.items() for s in self.SECRETS if s.lower() in text.lower()]
        self.assertEqual(leaked, [], "元の値が残った: %d 件" % len(leaked))
        self.assertNotIn("--zz-fragment", texts["ps.txt"])                  # --help に無い「旗の形の値」は捨てる
        self.assertNotIn("dangerously", texts["ps.txt"] + texts["ps_comm.txt"])   # 権限を飛ばす旗は --help にあっても落とす
        self.assertIn("--remote-control --model", texts["ps.txt"])           # --help の旗は名前だけ残る
        self.assertIn("remote-control --spawn --name", texts["ps.txt"])      # 内部の旗とサブコマンドも残る
        tree = sp.parse_ps(texts["ps.txt"])
        agents = json.loads(texts["agents.json"])
        interactive = {row["pid"] for row in agents if row.get("kind") == "interactive"}
        self.assertEqual(sp.expected_rows(tree), frozenset(interactive))      # 木と一覧の pid の結びは保たれる
        self.assertTrue(all(tree[pid].ppid in tree for pid in interactive))
        # 空白を含む道筋の claude（デスクトップアプリの中の会話）は、空白を保った道筋・旗の名前・祖先の鎖で残る
        spaced = [p for p in tree.values() if p.name not in sp.CLAUDE_NAMES and sp.claude_rest(p.args) is not None]
        self.assertEqual(len(spaced), 1)
        desk = spaced[0]
        self.assertEqual(desk.args.split(" -", 1)[0], cf.LIVE_SPACED_DIR + "claude")
        self.assertIn(" ", desk.args.split(" -", 1)[0])
        self.assertEqual(sp.claude_rest(desk.args),
                         ("--output-format", "--verbose", "--input-format", "--model", "--permission-prompt-tool"))
        self.assertFalse(sp.has_tty(desk))
        self.assertIn(desk.pid, interactive)
        self.assertIn(tree[desk.ppid].ppid, tree)                             # 中の小さな実行ファイル → アプリ → launchd
        self.assertNotIn("stream-json", texts["ps.txt"] + texts["ps_comm.txt"])   # 旗の値は捨てる
        self.assertNotIn("stdio", texts["ps.txt"] + texts["ps_comm.txt"])
        reg = json.loads(texts["registry.json"])
        for entry in reg:
            self.assertEqual(" ".join(entry["procStart"].split()), " ".join(tree[entry["pid"]].lstart.split()))
            self.assertIn(entry["sessionId"], {row["sessionId"] for row in agents})
            self.assertTrue(entry["formerNames"][0]["sessionId"].startswith("0000"))
        back = [row for row in agents if row["kind"] == "background"][0]
        self.assertEqual(back["id"], back["sessionId"][:8])                   # id＝sid の先頭 8 字の関係も保つ
        self.assertTrue(texts["ps.txt"].split("\n")[0].split()[7] == "2000")  # 採取より前の起動は架空の「今」の前へずれる
        lsof = json.loads(texts["lsof_marks.json"])
        held = [c for c in lsof["cases"] if c["case"] == "held"][0]
        self.assertIn("n" + lsof["marks"]["held"] + "\0", held["stdout"])
        self.assertEqual(json.loads(texts["self_report.json"])["codex"]["models"][0]["id"], "m-1")

    def test_background_session_subcommands_are_kept(self):
        """見直し 1 回目: 裏の会話のプロセスのサブコマンド（bg-spare・bg-pty-host＝U15）は匿名化で消さない（消すと切り出した木で
        expected_rows がそれを interactive の行に数え、カナリアの守りが実物と違う形で試される）。旗の値（ソケットの名前）は捨てる。"""
        home, lstart = "/Users/zzfakeuser", "Wed Nov 19 01:00:00 2025"
        extra = [" 7000     1 ??       %s     %s/.local/share/claude/versions/9.9.9/claude.exe daemon run --origin zz-secret-app"
                 % (lstart, home),
                 " 7001  7000 ??       %s     %s/.local/bin/claude bg-pty-host --bg-pty-host zz-secret-tmux" % (lstart, home),
                 " 7002  7001 ttys009  %s     %s/.local/bin/claude bg-spare --bg-spare zz-secret-tmux" % (lstart, home)]
        ps = self.src / "ps.txt"
        ps.write_text(ps.read_text(encoding="utf-8") + "\n".join(extra) + "\n", encoding="utf-8")
        (self.src / cf.LIVE_ATTEST).write_text(json.dumps(cf.live_attest_from_capture(self.src)), encoding="utf-8")
        cf.capture_live(self.src, self.out)
        text = (self.out / "ps.txt").read_text(encoding="utf-8")
        tree = sp.parse_ps(text)
        heads = sorted(rest[0] for rest in (sp.claude_rest(p.args) for p in tree.values()) if rest)
        self.assertEqual([h for h in heads if h in sp.BG_SESSION_SUBCOMMANDS], ["bg-pty-host", "bg-spare"],
                         "裏の会話のプロセスのサブコマンドを匿名化で消した")
        agents = json.loads((self.out / "agents.json").read_text(encoding="utf-8"))
        interactive = {row["pid"] for row in agents if row.get("kind") == "interactive"}
        self.assertEqual(sp.expected_rows(tree), frozenset(interactive), "裏の会話のプロセスを interactive の行に数えた")
        self.assertNotIn("zz-secret", text.lower())

    def test_refuses_to_write_when_a_value_would_remain(self):
        original = cf.LiveRedactor.enum
        try:
            cf.LiveRedactor.enum = lambda self, value: value      # 列挙の値を検めずに残す形にする
            reg = json.loads((self.src / "registry" / "5001.json").read_text(encoding="utf-8"))
            reg["status"] = "zz-secret-session"                    # 元の名前と同じ値を列挙の鍵へ
            (self.src / "registry" / "5001.json").write_text(json.dumps(reg), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "元の値が"):     # 断る理由まで見る（別の断りで緑にならない）
                cf.capture_live(self.src, self.out)
        finally:
            cf.LiveRedactor.enum = original
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))

    def test_refuses_a_capture_without_the_help_flags(self):
        report = json.loads((self.src / "self.json").read_text(encoding="utf-8"))
        del report["claude"]["flags"]
        (self.src / "self.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "--help の旗の一覧が無い"):
            cf.capture_live(self.src, self.out)
        self.assertFalse(self.out.exists())

    def test_leak_counter_sees_short_host_as_a_word_only(self):
        red = cf.LiveRedactor({"capturedAt": 0, "home": "/Users/zzfakeuser", "user": "zzfakeuser", "host": "mac.local"})
        self.assertEqual(cf._leaks(["/Applications/X.app/Contents/MacOS/x"], red), 0)
        self.assertEqual(cf._leaks(["built on mac today"], red), 1)


if __name__ == "__main__":
    unittest.main()
