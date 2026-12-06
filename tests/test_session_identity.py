# -*- coding: utf-8 -*-
"""場所の札 where_label（R144-M3-S1a・正本= docs/session-identity.md の 4 節）と、判定 verdict の Claude の側（S1c・13 節）・
判定の全部（S2b-1・14 節＝VerdictMatrixTest〔計画 3.1.8 の全分岐〕・WitnessTest〔free の前の veto・U15 の裏の会話の形〕・HostedTest〔hosted の
6 通り・のぞき窓・別プロセスの呼び方〕・CodexVerdictTest〔書き手の印の 4 分岐ほか〕・ReviewTableTest〔計画 3.2 の表の再現〕）。
端末の結び link_for_term は tests/test_term_link.py。判定の口と読み手は tests/test_term_verdict.py。

木は tests/fixtures/live/ps.txt（実物の形・匿名化済み）。実物に居ない置き場（裏の supervisor・codex exec・アプリの端末）は、
同じ形の行（pid ppid tty lstart args）を足して確かめる。前の採取（2026-11-20）に居て今の採取（2026-11-24）に居ない形
（エディタ直・Terminal・部屋の子）も、記録された形のまま足す（部屋の子は tests/_live_recorded.py）。札は画面の言葉のためで、
安全の判断には使わない。識別の掟 I1（時刻・cwd・名前の近さで決めない）は、札が lstart と cwd に依らないことと、
モジュールがそれを読まないことで確かめる。
"""
import ast
import inspect
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))
import _live_recorded as recorded  # noqa: E402
import office_hosts as oh  # noqa: E402
import session_identity as si  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_codex as sc  # noqa: E402
import source_procs as sp  # noqa: E402

LSTART = "Fri Dec 29 22:31:58 2000"


def line(pid, ppid, tty, args, lstart=LSTART):
    return "%5d %5d %-8s %s     %s" % (pid, ppid, tty, lstart, args)


# 実物の形の木に足す行（置き場の種類ごと）。親子と tty の付き方は実物の ps.txt と同じ形
# 親に使う実物の行: 100＝tmux のサーバーの下の zsh（ttys001）・110＝エディタ（.app）→ login の下の -zsh（ttys004）
EXTRA = "\n".join([
    # 裏のセッション: supervisor（claude daemon）と、その下の会話（tty なし）／裏へ出す起動（--bg）
    line(700, 1, "??", "/fixture/bin/claude daemon run"),
    line(701, 700, "??", "/fixture/bin/claude --session-id"),
    line(702, 110, "ttys004", "claude --bg"),
    # Codex の自動実行: node の包み → 本体（exec）→ 本体が走らせた命令
    line(710, 100, "ttys001", "node /fixture/bin/codex exec --json"),
    line(711, 710, "ttys001", "/fixture/lib/codex/codex exec --json"),
    line(712, 711, "ttys001", "/bin/zsh -c ls"),
    line(713, 100, "ttys001", "/fixture/lib/codex/codex -c model=x exec"),
    line(714, 100, "ttys001", "/fixture/lib/codex/codex resume"),
    # アプリの端末: 常駐（python）→ 端末のシェル（tty）→ claude ／ 常駐の直の子の claude
    line(720, 1, "??", "/usr/bin/python3 /fixture/app/server/office_server.py"),
    line(721, 720, "ttys030", "/bin/zsh -il"),
    line(722, 721, "ttys030", "claude"),
    line(723, 720, "ttys031", "/fixture/bin/claude --session-id"),
    # アプリの端末の中の tmux の窓（tmux のサーバーは launchd の子＝近い方の tmux が勝つ）
    line(730, 721, "ttys030", "tmux new -s x"),
    line(731, 1, "??", "tmux new -s x"),
    line(732, 731, "ttys032", "/bin/zsh"),
    line(733, 732, "ttys032", "claude"),
    # 空白を含む道筋の GUI アプリ（エディタの端末）
    line(740, 1, "??", "/Applications/Some Editor.app/Contents/MacOS/Some Editor"),
    line(741, 740, "ttys033", "/bin/zsh -l"),
    line(742, 741, "ttys033", "claude"),
    # 親の見えない行・輪になった木
    line(750, 9999, "ttys034", "claude"),
    line(760, 761, "ttys035", "claude"),
    line(761, 760, "ttys035", "/bin/zsh"),
    # 前の採取（2026-11-20）に居て今の採取に居ない形（記録された形のまま）:
    # エディタ直＝エディタ（.app）→ login → -zsh の下の claude ／ Terminal（.app）→ login → -zsh の下の claude --chrome
    line(780, 110, "ttys004", "claude"),
    line(785, 1, "??", "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"),
    line(786, 785, "ttys040", "login"),
    line(787, 786, "ttys040", "-zsh"),
    line(788, 787, "ttys040", "claude --chrome"),
])


class WhereLabelTest(unittest.TestCase):
    def setUp(self):
        self.text = (LIVE / "ps.txt").read_text(encoding="utf-8")
        self.tree = sp.parse_ps(self.text)
        rooms, pairs = recorded.room_children(self.tree)           # 記録された形の部屋の子（部屋の本体の下）
        self.room = [pid for pid, _body in pairs]
        self.full = sp.parse_ps(self.text + "\n" + EXTRA + "\n" + "\n".join(rooms))
        self.live = scb.parse_live((LIVE / "agents.json").read_text(encoding="utf-8"))

    def test_real_rows_are_tmux_gui_or_room(self):
        labels = {r.pid: si.where_label(self.tree, r.pid) for r in self.live.rows}
        self.assertTrue({"tmux", "gui"} <= set(labels.values()) <= {"tmux", "gui", "room"})   # 今の採取は部屋の子が居ない時刻
        for pid, label in labels.items():
            proc = self.tree[pid]
            with self.subTest(pid=pid):
                if "--sdk-url" in proc.args.split():
                    self.assertEqual(label, "room")              # 部屋の子（親は remote-control --spawn）
                elif proc.name not in sp.CLAUDE_NAMES:
                    self.assertEqual(label, "gui")               # デスクトップアプリの中の会話（道筋に空白・中の実行ファイル → .app）
                else:
                    self.assertIn(label, ("tmux", "gui"))
        self.assertEqual(si.where_label(self.tree, 101), "tmux")   # zsh → tmux のサーバー
        self.assertEqual(si.where_label(self.tree, 120), "gui")    # デスクトップアプリの中の会話 → 中の実行ファイル → .app
        self.assertEqual(si.where_label(self.full, 780), "gui")    # 記録された形: -zsh → login → エディタ（.app）
        self.assertEqual(si.where_label(self.full, 788), "gui")    # 記録された形: -zsh → login → Terminal（.app）
        self.assertTrue(self.room)
        for pid in self.room:
            self.assertEqual(si.where_label(self.full, pid), "room")   # 記録された形の部屋の子

    def test_named_real_pids_keep_their_roles(self):
        """この試験が名指しする実物の行（ps.txt の pid）が、採り直した木でも同じ役＝pid がずれたら黙って別の行を見ずに赤。"""
        t = self.tree
        self.assertEqual((t[100].name, t[t[100].ppid].name), ("zsh", "tmux"))           # tmux のサーバーの下の zsh
        self.assertEqual((t[101].ppid, t[101].name in sp.CLAUDE_NAMES), (100, True))    # その下の会話
        self.assertEqual((t[110].args, t[t[110].ppid].name), ("-zsh", "login"))         # login の下の -zsh（その親はエディタ）
        self.assertIn(".app/Contents/", t[t[t[110].ppid].ppid].args)
        for pid in (120, 141):                                                          # デスクトップアプリの中の会話（道筋に空白）
            self.assertTrue(t[pid].name not in sp.CLAUDE_NAMES and sp.claude_rest(t[pid].args) is not None)
        self.assertIn("--chrome-native-host", sp.claude_rest(t[107].args))              # Chrome 連携の口
        self.assertIn(148, recorded.room_bodies(t))                                     # 部屋の本体

    def test_every_label_on_real_shape_trees(self):
        app = (720,)
        cases = {
            101: "tmux", 120: "gui", 141: "gui", 780: "gui", 788: "gui",
            107: "other",                       # Chrome 連携の口（親は launchd の子のプロセス）
            701: "bg", 702: "bg",
            711: "exec", 712: "exec", 713: "exec", 714: "tmux",       # codex resume は自動実行でない（親の zsh → tmux）
            722: "app_shell", 723: "app_shell",
            733: "tmux", 742: "gui",
            750: "other", 760: "other", 999999: "other",
        }
        cases.update({pid: "room" for pid in self.room})
        got = {pid: si.where_label(self.full, pid, app) for pid in cases}
        self.assertEqual(got, cases)
        self.assertEqual(set(got.values()), set(si.WHERE_LABELS))
        self.assertEqual(si.where_label(self.full, 722), "other")             # 常駐の pid を渡さなければアプリの端末と言わない
        self.assertEqual(si.where_label(self.full, 710, app), "tmux")          # node の包みは codex でない（親の zsh → tmux）

    def test_room_body_itself_and_nearest_first(self):
        self.assertEqual(si.where_label(self.tree, 148), "tmux")               # 部屋の本体は会話でない（親は bash → tmux）
        tree = sp.parse_ps(self.text + "\n" + EXTRA + "\n" + line(770, 722, "ttys030", "claude -p x"))
        self.assertEqual(si.where_label(tree, 770, (720,)), "app_shell")       # 近い方から＝アプリの端末の中の claude の子

    def test_labels_do_not_use_time_or_cwd(self):
        moved = sp.parse_ps("\n".join(
            line(p.pid, p.ppid, p.tty, p.args, "Mon Jan  1 00:00:00 2001") for p in self.full.values()))
        for pid in self.full:
            self.assertEqual(si.where_label(moved, pid, (720,)), si.where_label(self.full, pid, (720,)))
        renamed = self.live._replace(rows=tuple(r._replace(cwd="/elsewhere", name="x") for r in self.live.rows))
        self.assertEqual([si.where_label(self.tree, r.pid) for r in renamed.rows],
                         [si.where_label(self.tree, r.pid) for r in self.live.rows])

    def test_broken_inputs_are_other(self):
        for tree in (None, [], {}, {5: "not-a-proc"}):
            self.assertEqual(si.where_label(tree, 5), "other")
        self.assertNotIn("host", si.WHERE_LABELS)
        self.assertNotIn("unknown", si.WHERE_LABELS)
        deep = "\n".join(line(1000 + i, 1000 + i + 1, "ttys040", "/bin/zsh") for i in range(200))
        tree = sp.parse_ps(deep + "\n" + line(1200, 1, "??", "tmux"))
        self.assertEqual(si.where_label(tree, 1000), "other")                  # 段の上限で止まる（輪でも長い鎖でも）

    def test_module_reads_no_time_cwd_or_environment(self):
        """I1・I6: 札は時刻・cwd・名前の近さ・他プロセスの環境で決めない（読む口そのものを持たない）。"""
        src = (ROOT / "server" / "session_identity.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertFalse(imported & {"time", "datetime", "os", "subprocess", "office_server"})
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(attrs & {"lstart", "cwd", "startedAt", "environ", "name_since"})
        self.assertEqual(json.loads(json.dumps(si.WHERE_LABELS)), list(si.WHERE_LABELS))


# ── R144-M3-S1c: 判定の Claude の側（verdict）──────────────────────────────────────────────────────
SA, SB, SC = ("0c0e0000-0000-4000-8000-%012d" % n for n in (1, 2, 3))


def arow(pid, sid, status="idle", **extra):
    return {"kind": "interactive", "pid": pid, "sessionId": sid, "startedAt": 978307200000, "status": status,
            "cwd": "/fixture/1", "name": "s-1", **extra}


def alive_view(tid, kind, pid, owned=(), writer=None, session=None, alive=True):
    return si.TermView(tid, kind, pid, alive, session, frozenset(owned), writer)


class VerdictTest(unittest.TestCase):
    """3.1.8 の Claude の側（S1c）。持ち主は「一覧の行の pid が端末の pid か」だけで決まる。S1c は free と言わない（S2b-1 が証人を足す）。"""

    def live(self, *rows):
        return scb.parse_live(json.dumps(list(rows)), at=1.0)

    def test_shell_term_child_is_app_shell(self):
        """シェルの端末の中で人が起こした claude（tty の子・シェルで exec した claude＝端末の子の pid そのもの）は、端末の中（owned）に
        入っても here にならない＝elsewhere/app_shell。"""
        shell = alive_view("s" * 16, "shell", 300, owned=(300, 301))
        live = self.live(arow(301, SA, "busy"))
        got = si.verdict("claude", SA, live=live, terms=(shell,))
        self.assertEqual((got.answer, got.where, got.status, got.term), ("elsewhere", "app_shell", "busy", None))
        exec_live = self.live(arow(300, SA, "busy"))            # シェルで exec claude（端末の子の pid のまま claude になる）
        got = si.verdict("claude", SA, live=exec_live, terms=(shell,))
        self.assertEqual((got.answer, got.where), ("elsewhere", "app_shell"), "シェルの端末の子そのもの（exec した claude）を here と言った")
        claude = alive_view("c" * 16, "claude", 301, owned=(301,), writer=301)   # 同じ pid でも種類が shell の端末は持ち主にならない
        self.assertEqual(si.verdict("claude", SA, live=live, terms=(shell,)).answer, "elsewhere")
        self.assertEqual(si.verdict("claude", SA, live=live, terms=(shell, claude)).answer, "here")
        self.assertEqual(si.link_for_term(shell._replace(pid=301), live), None, "シェルの端末は結ばない")

    def test_here_is_the_live_claude_term_whose_own_row_it_is(self):
        term = alive_view("c" * 16, "claude", 100, owned=(100, 200), writer=100, session=SA)
        live = self.live(arow(100, SA, "waiting"), arow(200, SB, "busy"))
        got = si.verdict("claude", SA, live=live, terms=(term,))
        self.assertEqual((got.answer, got.term, got.status, got.reason), ("here", "c" * 16, "waiting", ""))
        child = si.verdict("claude", SB, live=live, terms=(term,))
        self.assertEqual((child.answer, child.where), ("elsewhere", "app_shell"), "端末の claude の子の別の会話は here でない")
        dead = term._replace(alive=False, owned=frozenset())
        self.assertNotEqual(si.verdict("claude", SA, live=live, terms=(dead,)).answer, "here", "子が生きていない端末は持ち主でない")
        self.assertNotEqual(si.verdict("claude", SA, live=live, terms=(term._replace(kind="codex"),)).answer, "here")

    def test_here_through_the_unique_child_row_until_the_term_is_linked(self):
        wrapper = alive_view("w" * 16, "claude", 100, owned=(100, 200), session=SA)
        live = self.live(arow(200, SA))
        self.assertEqual(si.verdict("claude", SA, live=live, terms=(wrapper,)).answer, "here")
        linked = si.verdict("claude", SA, live=live, terms=(wrapper._replace(writer=100),))
        self.assertEqual((linked.answer, linked.reason), ("unknown", "query"), "結んだ書き手の行が消えた＝一覧が欠けている疑い")

    def test_first_child_row_is_here_only_for_the_launch_session(self):
        """見直し 2 回目（high）: まだ結んでいない包みの端末の中の子の行が here になるのは、起動時の会話（session）の行だけ。
        同じ端末の claude -p（別の会話）は here にならない（端末の中＝elsewhere/app_shell）。"""
        wrapper = alive_view("w" * 16, "claude", 100, owned=(100, 200, 300), session=SA)
        only_p = self.live(arow(200, SB))
        got = si.verdict("claude", SB, live=only_p, terms=(wrapper,))
        self.assertEqual((got.answer, got.where), ("elsewhere", "app_shell"), "起動時の会話でない中の子（claude -p）を here と言った")
        both = self.live(arow(200, SB), arow(300, SA))
        self.assertEqual(si.verdict("claude", SA, live=both, terms=(wrapper,)).answer, "here")
        self.assertEqual(si.verdict("claude", SB, live=both, terms=(wrapper,)).answer, "elsewhere")

    def test_here_follows_the_remembered_writer_only(self):
        """見直し 1 回目（high）: 包み（100）の中の claude（200）と結んだ端末は、200 の行の会話だけが here。200 の行が消えた照会で
        中の別の会話（claude -p・201）を here と言わない・200 が端末の外（pid の使い回し）なら 200 の行も here でない。"""
        wrapper = alive_view("w" * 16, "claude", 100, owned=(100, 200, 201), writer=200, session=SA)
        both = self.live(arow(200, SA, "busy"), arow(201, SB))
        got = si.verdict("claude", SA, live=both, terms=(wrapper,))
        self.assertEqual((got.answer, got.term, got.status), ("here", "w" * 16, "busy"))
        self.assertEqual((si.verdict("claude", SB, live=both, terms=(wrapper,)).answer,
                          si.verdict("claude", SB, live=both, terms=(wrapper,)).where), ("elsewhere", "app_shell"))
        gone = si.verdict("claude", SB, live=self.live(arow(201, SB)), terms=(wrapper,))
        self.assertNotEqual(gone.answer, "here", "書き手の行が消えた照会で、端末の中の別の会話を here と言った")
        self.assertEqual((gone.answer, gone.reason), ("unknown", "query"))
        reused = si.verdict("claude", SA, live=self.live(arow(200, SA)), terms=(wrapper._replace(owned=frozenset((100,))),))
        self.assertNotEqual(reused.answer, "here", "書き手の pid が端末の外に居るのに here と言った")

    def test_other_processes_never_get_here(self):
        """別プロセス（中継の配達員・出勤の口）は terms=()＝here は返らない（場所の札で言う）。"""
        live = self.live(arow(100, SA))
        got = si.verdict("claude", SA, live=live, terms=())
        self.assertEqual((got.answer, got.where), ("elsewhere", "other"))

    def test_dup_and_unknown_kind(self):
        two = self.live(arow(100, SA), arow(101, SA))
        self.assertEqual(si.verdict("claude", SA, live=two).reason, "dup")
        mixed = self.live(arow(100, SA), {"kind": "headless", "sessionId": SA})
        self.assertEqual((si.verdict("claude", SA, live=mixed).answer, si.verdict("claude", SA, live=mixed).reason),
                         ("unknown", "dup"), "同じ会話が知らない種類の行にも居る＝dup")
        only = self.live({"kind": "headless", "sessionId": SB})
        self.assertEqual(si.verdict("claude", SB, live=only).reason, "unknown_kind")

    def test_preconditions_are_query_or_shape(self):
        self.assertEqual(si.verdict("claude", SA, live=None).reason, "query")
        for why in ("timeout", "exit", "no_cli", "disabled", "not_json", "too_big"):
            with self.subTest(why=why):
                self.assertEqual(si.verdict("claude", SA, live=scb._live_failed(why, 1.0)).reason, "query")
        self.assertEqual(si.verdict("claude", SA, live=scb.parse_live("{}")).reason, "shape")
        broken = self.live(arow(100, SA), {"kind": "interactive", "pid": 5, "sessionId": "x", "startedAt": 1})
        got = si.verdict("claude", SA, live=broken, terms=(alive_view("c" * 16, "claude", 100, writer=100),))
        self.assertEqual((got.answer, got.reason), ("unknown", "shape"), "形の契約を破った行がある回は here も言わない")
        missing = si.verdict("claude", SB, live=self.live(arow(101, SB)),
                             terms=(alive_view("c" * 16, "claude", 100, writer=100, session=SA),))
        self.assertEqual(missing.reason, "query", "前に結んだ生きた端末の書き手の行が無い＝一覧が欠けている疑い")
        self.assertEqual(si.verdict("codex", SA, live=self.live()).reason, "query", "Codex は書き手の印（S2b-1）まで確かめられない")
        self.assertEqual(si.verdict("claude", "", live=self.live()).reason, "query")

    def test_no_rows_without_a_tree_is_never_free(self):
        """S2b-1: 行 0 本の free は ps の木（2 つ目の独立した証拠＝起動中の証人・一覧に載らない候補）が要る（I2）。
        木を渡さない呼び手には free と言わない（S1c の「free と言わない」の後継・木がある回の証人は VerdictMatrixTest）。"""
        live = self.live(arow(100, SC))
        booting = alive_view("c" * 16, "claude", 999, session=SA)      # 起こしたばかりで行がまだ無い端末
        self.assertEqual(si.verdict("claude", SA, live=live, terms=(booting,)).reason, "not_listed_yet")
        self.assertEqual(si.verdict("claude", SB, live=live, stopping={SB}).reason, "stopping")
        for kwargs in ({}, {"terms": (booting,)}, {"registry": frozenset(), "bg": frozenset(), "hosts": None, "stopping": set()}):
            got = si.verdict("claude", SB, live=live, **kwargs)
            self.assertEqual((got.answer, got.reason), ("unknown", "query"), "ps の木が無いのに free と言った")
        self.assertNotIn("free", {si.verdict("claude", s, live=live).answer for s in (SA, SB, SC)})

    def test_elsewhere_labels_on_the_real_shape_tree(self):
        tree = sp.parse_ps((LIVE / "ps.txt").read_text(encoding="utf-8"))
        live = scb.parse_live((LIVE / "agents.json").read_text(encoding="utf-8"))
        self.assertTrue(live.ok and live.rows)
        for r in live.rows:
            if r.sid in live.dups or r.sid in live.unknown_kind_sids:
                continue
            with self.subTest(pid=r.pid):
                got = si.verdict("claude", r.sid, live=live, tree=tree)
                self.assertEqual((got.answer, got.where), ("elsewhere", si.where_label(tree, r.pid)))
                self.assertIn(got.where, si.WHERE_LABELS)

    def test_verdict_ignores_time_cwd_and_name(self):
        """I1: 行の時刻・cwd・名前を替えても答えは変わらない。"""
        term = alive_view("c" * 16, "claude", 100, owned=(100,), writer=100)
        base = self.live(arow(100, SA), arow(200, SB))
        moved = self.live(arow(100, SA, startedAt=5, cwd="/x", name="y"), arow(200, SB, startedAt=1, cwd="/fixture/1"))
        for sid in (SA, SB, SC):
            self.assertEqual(si.verdict("claude", sid, live=moved, terms=(term,)), si.verdict("claude", sid, live=base, terms=(term,)))

    def test_vocabulary_is_closed(self):
        self.assertEqual(si.ANSWERS, ("free", "here", "hosted", "elsewhere", "unknown"))
        for sid in (SA, SB):
            got = si.verdict("claude", sid, live=self.live(arow(100, SA)))
            self.assertIn(got.answer, si.ANSWERS)
            if got.answer == "unknown":
                self.assertIn(got.reason, si.REASONS)


# ── R144-M3-S2b-1: 判定の全部（計画 3.1.8・正本= docs/session-identity.md 14 節）────────────────────────────────────────
# 木は実物の形（tests/fixtures/live/ps.txt＝21 本が tmux・2 本がデスクトップアプリの中）と一覧（agents.json）に、同じ形の行を足して見る。
# 時刻は固定（NOW＝フィクスチャの架空の日付より後）＝一覧に載らない候補の若さ（15 秒）だけに使う（持ち主は時刻で決めない＝I1）。
NOW = 1000000000.0
SD, SE = ("0c0e0000-0000-4000-8000-%012d" % n for n in (4, 5))
THREAD, THREAD2 = "00000901-0000-4000-8000-000000000901", "00000902-0000-4000-8000-000000000902"


def lstart_of(epoch):
    """epoch 秒 → ps の lstart の綴り（TZ=UTC・C ロケール）。"""
    return time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(epoch))


def hosts_of(by_sid=None, unlisted=None, stale=(), ok=True):
    return oh.Hosts(ok, 1.0, dict(by_sid or {}), dict(unlisted or {}), frozenset(stale))


def host_row(own, in_ledger, kind="tmux"):
    sock = "aioffice" if own else "claude"
    return oh.HostRow(kind, "tmux:%s:700:1700000000:%%1" % sock, sock, own, in_ledger, "@1", "%1", (80, 24))


def locks_of(holders, ok=True):
    held = {}
    for thread, pids in holders.items():
        for pid in pids:
            held.setdefault(pid, []).append(thread)
    return sc.Locks(ok, "" if ok else "stderr", 1.0, dict(holders), {p: tuple(t) for p, t in held.items()})


class _Real(unittest.TestCase):
    def setUp(self):
        self.text = (LIVE / "ps.txt").read_text(encoding="utf-8")
        self.tree = sp.parse_ps(self.text)
        self.live = scb.parse_live((LIVE / "agents.json").read_text(encoding="utf-8"), at=1.0)
        self.assertTrue(self.live.ok and not self.live.dups and not self.live.unknown_kind)
        self.tmux = next(r for r in self.live.rows if si.where_label(self.tree, r.pid) == "tmux")
        self.gui = next(r for r in self.live.rows if si.where_label(self.tree, r.pid) == "gui")

    def grow(self, *lines):
        """実物の木に同じ形の行を足した木。"""
        return sp.parse_ps(self.text + "\n" + "\n".join(lines))

    def live_with(self, *extra, change=None):
        """実物の一覧の行を保ったまま（＝実物の木の claude が一覧に載らない候補にならない）、pid の行を替え（change＝{pid: 項}）、
        行を足した一覧。"""
        rows = json.loads((LIVE / "agents.json").read_text(encoding="utf-8"))
        rows = [dict(r, **(change or {}).get(r.get("pid"), {})) for r in rows]
        return scb.parse_live(json.dumps(rows + list(extra)), at=1.0)

    def judge(self, sid, **kw):
        kw.setdefault("live", self.live)
        kw.setdefault("tree", self.tree)
        kw.setdefault("now", NOW)
        return si.verdict("claude", sid, **kw)

    def assertSays(self, got, answer, detail="", why=""):
        said = (got.answer, got.where if answer == "elsewhere" else got.reason if answer == "unknown" else "")
        self.assertEqual(said, (answer, detail), why)


class VerdictMatrixTest(_Real):
    """3.1.8 の全分岐（Claude）: 前提・行 2 本・行 1 本・行 0 本（free の前の証人）。"""

    def test_preconditions(self):
        self.assertSays(self.judge(self.tmux.sid, live=scb._live_failed("timeout", 1.0)), "unknown", "query")
        broken = scb.parse_live(json.dumps([arow(100, SA), {"kind": "interactive", "pid": 5, "sessionId": "x", "startedAt": 1}]))
        self.assertSays(self.judge(SA, live=broken), "unknown", "shape")
        writer = alive_view("c" * 16, "claude", 424242, writer=424242)
        self.assertSays(self.judge(self.tmux.sid, terms=(writer,)), "unknown", "query", "② 前に結んだ書き手の行が無い")
        old = self.grow(line(950, 100, "ttys001", "claude", lstart_of(NOW - 600)))
        for sid in (self.tmux.sid, SD):
            self.assertSays(self.judge(sid, tree=old), "unknown", "query", "① 一覧に載らない候補（15 秒より古い tty の claude）")
        young = self.grow(line(950, 100, "ttys001", "claude", lstart_of(NOW - 5)))
        self.assertSays(self.judge(self.tmux.sid, tree=young), "elsewhere", "tmux", "起動直後（15 秒未満）の候補で止めた")
        self.assertSays(self.judge(SD, tree=young), "free", "", "起動直後の候補（会話の id を持たない）で free を止めた")
        self.assertSays(self.judge(self.tmux.sid, tree=young, now=None), "unknown", "query", "now が無い呼び手は若さを見ない")

    def test_dup(self):
        two = scb.parse_live(json.dumps([arow(100, SA), arow(101, SA)]))
        self.assertSays(self.judge(SA, live=two, tree=None), "unknown", "dup")
        mixed = scb.parse_live(json.dumps([arow(100, SA), {"kind": "headless", "sessionId": SA}]))
        self.assertSays(self.judge(SA, live=mixed, tree=None), "unknown", "dup")

    def test_one_row(self):
        live = self.live_with(change={101: {"sessionId": SA, "status": "busy"}, 120: {"sessionId": SB}})
        term = alive_view("c" * 16, "claude", 101, owned=(101,), writer=101, session=SA)
        got = self.judge(SA, live=live, terms=(term,))
        self.assertEqual((got.answer, got.term, got.status), ("here", "c" * 16, "busy"))
        wrapper = alive_view("w" * 16, "claude", 777, owned=(777, 101), session=SA)
        self.assertSays(self.judge(SA, live=live, terms=(wrapper,)), "here", "", "まだ結んでいない包みの端末の起動時の会話")
        shell = alive_view("s" * 16, "shell", 778, owned=(778, 101))
        self.assertSays(self.judge(SA, live=live, terms=(shell,)), "elsewhere", "app_shell")
        self.assertSays(self.judge(SA, live=live), "elsewhere", "tmux")
        self.assertSays(self.judge(SB, live=live), "elsewhere", "gui")
        self.assertSays(self.judge(self.gui.sid), "elsewhere", "gui")

    def test_background_row_with_a_pid_is_bg(self):
        """U15（記録された形）: 生きている裏の会話の行は pid を持つ（state が done／blocked でも claude stop まで）＝state の語でなく
        pid で決める＝elsewhere/bg。行の pid（tty ありの bg-spare）の場所の札も bg（祖先の claude.exe daemon）。"""
        for state, status in (("working", "busy"), ("done", "idle"), ("blocked", "idle")):
            with self.subTest(state=state):
                bg = recorded.bg_session(self.tree, SA, state=state, status=status)
                tree, live = self.grow(*bg["lines"]), self.live_with(bg["row"])
                self.assertTrue(live.ok)
                got = self.judge(SA, live=live, tree=tree)
                self.assertEqual((got.answer, got.where, got.status), ("elsewhere", "bg", status))
                self.assertEqual(si.where_label(tree, bg["pids"]["spare"]), "bg")
        bg = recorded.bg_session(self.tree, SA)
        self.assertSays(self.judge(SA, live=self.live_with(bg["row"]), tree=None), "elsewhere", "bg",
                        "pid を持つ background の行を木の札（other）で言った")

    def test_no_rows(self):
        self.assertSays(self.judge(SD), "free", "", "行が無く証人も無い会話は free")
        uk = self.live_with({"kind": "headless", "sessionId": SD})
        self.assertSays(self.judge(SD, live=uk), "unknown", "unknown_kind")
        booting = alive_view("c" * 16, "claude", 999, session=SD)
        self.assertSays(self.judge(SD, terms=(booting,)), "unknown", "not_listed_yet")
        self.assertSays(self.judge(SD, terms=(booting._replace(alive=False),)), "free", "", "終わった端末の session で止めた")
        self.assertSays(self.judge(SD, hosts=hosts_of(unlisted={SD: "tmux:aioffice:700:1700000000:%1"})),
                        "unknown", "not_listed_yet")
        self.assertSays(self.judge(SD, stopping={SD}), "unknown", "stopping")
        self.assertSays(self.judge(SD, registry=frozenset({SD})), "unknown", "registry_only")
        self.assertSays(self.judge(SD, registry=None), "free", "", "登録簿の無い版は veto を使わず free")
        self.assertSays(self.judge(SD, bg=frozenset({SD})), "unknown", "bg_live")
        self.assertSays(self.judge(SD, tree=None), "unknown", "query", "ps の木が無いのに free と言った")
        self.assertSays(self.judge(SD, hosts=hosts_of(ok=False)), "unknown", "query", "地図が引けないのに free と言った")
        self.assertSays(self.judge(SD, hosts=hosts_of()), "free", "")
        nosid = scb.parse_live(json.dumps([{"kind": "headless"}] + [arow(r.pid, r.sid) for r in self.live.rows]))
        self.assertSays(self.judge(SD, live=nosid), "unknown", "unknown_kind", "④ sid の取れない知らない種類の行がある回")

    def test_starting_witness(self):
        """起動中の証人: 引数に会話の id を持つのに、まだ一覧の行に載っていない claude（--resume・-r・--session-id・= の形）。"""
        young = lstart_of(NOW - 3)
        for args in ("claude --resume " + SD, "claude -r " + SD, "/fixture/bin/claude --session-id " + SD,
                     "claude --resume=" + SD, "claude -p --resume " + SD + " --fork-session"):
            with self.subTest(args=args):
                tree = self.grow(line(960, 110, "ttys004", args, young))
                self.assertSays(self.judge(SD, tree=tree), "unknown", "starting_elsewhere")
        listed = self.grow(line(960, 110, "ttys004", "claude --resume " + SD, young))
        moved = scb.parse_live(json.dumps([arow(960, SE)] + [arow(r.pid, r.sid) for r in self.live.rows]))
        self.assertSays(self.judge(SD, tree=listed, live=moved), "free", "", "/clear の後（引数の id が古く行がある pid）で止めた")
        other = self.grow(line(960, 110, "ttys004", "claude --resume " + SE, young))
        self.assertSays(self.judge(SD, tree=other), "free", "", "別の会話の id の起動で止めた")
        self.assertEqual(sp.starting("claude", SD, None), None, "木の無い証人は「起動中なし」と言わない")


class WitnessTest(_Real):
    """free の前の veto（3.1.6・3.1.7）: 止める証拠は 1 つで足りる（I2）。"""

    def test_bg_live_blocks_free(self):
        self.assertSays(self.judge(SD, bg=frozenset({SD})), "unknown", "bg_live")
        self.assertSays(self.judge(SD, bg=frozenset({SE})), "free", "", "別の会話の裏のセッションで止めた")
        ledger = scb.parse_live(json.dumps([{"kind": "background", "id": "0c0e0000", "state": "stopped", "sessionId": SD}]
                                           + [arow(r.pid, r.sid) for r in self.live.rows]))
        self.assertEqual(ledger.ledger, 1)
        self.assertSays(self.judge(SD, live=ledger, bg=frozenset()), "free", "",
                        "N1: pid の無い台帳の行だけで永久に止めた（生きているかは roster・jobs の veto で決める）")
        self.assertSays(self.judge(SD, live=ledger, bg=frozenset({SD})), "unknown", "bg_live")

    def u15(self, state="working", pid_on_row=False, start_ago=1.0):
        """U15 の記録された形の裏の会話（既定は起こした直後の約 1 秒＝行に pid が無く state が working・プロセスは若い）。"""
        bg = recorded.bg_session(self.tree, SD, state=state, pid_on_row=pid_on_row, lstart=lstart_of(NOW - start_ago))
        return bg, self.grow(*bg["lines"]), self.live_with(bg["row"])

    def test_bg_veto_from_roster_while_the_row_has_no_pid(self):
        """U15: 起こした直後の約 1 秒は行に pid が無い（state working）＝roster の worker（pid が生きていて procStart が ps の lstart と
        一致）が同じ sid を指す＝unknown/bg_live。procStart が食い違う（pid の使い回し）worker は veto しない。"""
        bg, tree, live = self.u15()
        self.assertEqual(live.ledger, 6, "行に pid の無い background の行（台帳に数える）")
        veto = scb.bg_live({"w": bg["worker"]}, [], tree, NOW)
        self.assertEqual(veto, frozenset({SD}))
        self.assertSays(self.judge(SD, live=live, tree=tree, bg=veto), "unknown", "bg_live")
        reused = dict(bg["worker"], procStart=lstart_of(NOW - 7200))
        self.assertEqual(scb.bg_live({"w": reused}, [], tree, NOW), frozenset(), "procStart の食い違う worker で veto した")
        self.assertSays(self.judge(SD, live=live, tree=tree, bg=frozenset()), "free", "")
        gone = dict(bg["worker"], pid=max(tree) + 50)
        self.assertEqual(scb.bg_live({"w": gone}, [], tree, NOW), frozenset(), "木に居ない worker で veto した")

    def test_bg_veto_from_working_jobs(self):
        """U15: jobs の state が working で更新が新しい（起こした直後は 1 秒以内）物は同じ sid を veto する・stop の後の done で古い物は外れる。"""
        _bg, tree, live = self.u15()
        fresh = [{"state": "working", "updatedAt": NOW - 1, "sessionId": SD, "resumeSessionId": "", "transcriptStem": ""}]
        self.assertEqual(scb.bg_live({}, fresh, tree, NOW), frozenset({SD}))
        stale = [dict(fresh[0], updatedAt=NOW - scb.BG_WORKING_FRESH - 1)]
        done = [dict(fresh[0], state="done")]
        for records in (stale, done):
            self.assertEqual(scb.bg_live({}, records, tree, NOW), frozenset())
        resumed = [dict(fresh[0], sessionId="", resumeSessionId=SE)]
        self.assertEqual(scb.bg_live({}, resumed, tree, NOW), frozenset({SE}), "resumeSessionId の鍵を見ない")

    def test_after_stop_is_free(self):
        """U15: claude stop の後＝行は pid なし・state done・roster から worker が消える・jobs は done のまま古い＝veto は外れて free。"""
        bg = recorded.bg_session(self.tree, SD, state="done", pid_on_row=False)
        live = self.live_with(bg["row"])
        records = [{"state": "done", "updatedAt": NOW - 138, "sessionId": SD, "resumeSessionId": "", "transcriptStem": ""}]
        veto = scb.bg_live({}, records, self.tree, NOW)
        self.assertSays(self.judge(SD, live=live, bg=veto), "free", "")

    def test_registry_veto_only_blocks_free(self):
        self.assertSays(self.judge(self.tmux.sid, registry=frozenset({self.tmux.sid})), "elsewhere", "tmux",
                        "登録簿は veto だけ＝行のある会話の答えを変えない")
        self.assertSays(self.judge(SD, registry=frozenset({SD})), "unknown", "registry_only")


class HostedTest(_Real):
    """hosted の分岐（3.1.8・R142-S3a の地図）: 型 A の窓（own）かつ台帳にある（in_ledger）ときだけ。"""

    def test_own_window_in_the_ledger_is_hosted(self):
        row = host_row(True, True)
        got = self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: row}))
        self.assertEqual((got.answer, got.host, got.term, got.where), ("hosted", row, None, ""))

    def test_window_not_in_the_ledger_is_elsewhere_tmux(self):
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: host_row(True, False)})), "elsewhere", "tmux")

    def test_borrowed_window_is_elsewhere_tmux(self):
        """間借りの窓（本人の tmux にアプリが足した窓）は台帳にあっても own が偽＝hosted にしない。"""
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: host_row(False, True)})), "elsewhere", "tmux")

    def test_no_hosts_never_hosted(self):
        self.assertSays(self.judge(self.tmux.sid, hosts=None), "elsewhere", "tmux")

    def test_stale_hosts_is_query(self):
        row = host_row(True, True)
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: row}, stale={self.tmux.sid}, ok=False)),
                        "unknown", "query", "確かめられなかった地図で hosted と言った")
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of(ok=False)), "unknown", "query",
                        "地図が引けずその会話が地図に無い回は確かめられない")
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: row}, stale={self.gui.sid}, ok=False)),
                        "hosted", "", "ほかの会話だけが確かめられなかった回")

    def test_unlisted_is_never_free(self):
        key = "tmux:aioffice:700:1700000000:%1"
        self.assertSays(self.judge(SD, hosts=hosts_of(unlisted={SD: key})), "unknown", "not_listed_yet")
        self.assertSays(self.judge(SD, hosts=hosts_of(unlisted={SD: key}, stale={SD}, ok=False)), "unknown", "not_listed_yet")

    def test_map_row_without_a_list_row_is_never_free(self):
        """見直し 1 回目: 地図（別の一覧で引いた）にこの会話の行があるのに、照会した一覧に行が無い＝照会のずれ。free と言わない。"""
        self.assertSays(self.judge(SD, hosts=hosts_of()), "free", "", "地図にも一覧にも無い会話（対照）")
        for row in (host_row(True, True), host_row(False, False), oh.HostRow("gui", None, None, False, False, None, None, None)):
            with self.subTest(kind=row.kind, own=row.own, in_ledger=row.in_ledger):
                self.assertSays(self.judge(SD, hosts=hosts_of({SD: row})), "unknown", "query", "地図にある会話を free と言った")

    def test_peek_child_is_never_the_owner(self):
        """のぞき窓（kind=peek・R142）は会話の持ち主にならない（here にも app_shell にもならない）。"""
        peek = alive_view("p" * 16, "peek", self.tmux.pid, owned=(self.tmux.pid,), writer=None, session=self.tmux.sid)
        self.assertSays(self.judge(self.tmux.sid, terms=(peek,)), "elsewhere", "tmux")

    def test_other_process_call_never_says_here_or_hosted(self):
        """別プロセス（中継の配達員・MCP）の呼び方＝terms=()・hosts=None では here・hosted は返らない（場所の札で言う）。"""
        live = scb.parse_live(json.dumps([arow(r.pid, r.sid) for r in self.live.rows]))
        term = alive_view("c" * 16, "claude", self.gui.pid, owned=(self.gui.pid,), writer=self.gui.pid)
        self.assertSays(self.judge(self.gui.sid, live=live, terms=(term,)), "here", "")
        self.assertSays(self.judge(self.tmux.sid, hosts=hosts_of({self.tmux.sid: host_row(True, True)})), "hosted", "")
        self.assertSays(self.judge(self.gui.sid, live=live, terms=(), hosts=None), "elsewhere", "gui")
        self.assertSays(self.judge(self.tmux.sid, terms=(), hosts=None), "elsewhere", "tmux")


class CodexVerdictTest(_Real):
    """Codex（3.1.8 の最後の行）: 一覧の行の代わりに書き手の印を開いているプロセス（locks.holders）で見る。"""

    def codex_tree(self, *more):
        return self.grow(*EXTRA.splitlines(), line(1100, 100, "ttys001", "/fixture/lib/codex/codex"), *more)

    def judge_cx(self, sid, **kw):
        kw.setdefault("tree", self.codex_tree())
        return si.verdict("codex", sid, live=None, **kw)

    def test_four_branches(self):
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}, ok=False)), "unknown", "query")
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=None), "unknown", "query")
        term = alive_view("x" * 16, "codex", 1200, owned=(1200, 1201))
        got = self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: (1201,)}), terms=(term,))
        self.assertEqual((got.answer, got.term), ("here", "x" * 16), "Codex の端末の中の持ち主（node の包みの子）")
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: (1100,)})), "elsewhere", "tmux")
        self.assertSays(self.judge_cx(THREAD, locks=locks_of({THREAD: (711,)})), "elsewhere", "exec")
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()})), "free", "")

    def test_two_holders_and_shell(self):
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: (1100, 711)})), "unknown", "dup")
        shell = alive_view("s" * 16, "shell", 1300, owned=(1300, 1100))
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: (1100,)}), terms=(shell,)), "elsewhere", "app_shell")
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}), tree=None), "unknown", "query")

    def test_starting_and_stopping(self):
        for args in ("/fixture/lib/codex/codex resume " + THREAD, "/fixture/lib/codex/codex -m x fork " + THREAD,
                     "/fixture/lib/codex/codex exec resume " + THREAD):
            with self.subTest(args=args):
                tree = self.codex_tree(line(1400, 100, "ttys001", args))
                self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}), tree=tree), "unknown", "starting_elsewhere")
        held = self.codex_tree(line(1400, 100, "ttys001", "/fixture/lib/codex/codex resume " + THREAD))
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: (), THREAD2: (1400,)}), tree=held), "free", "",
                        "印を持つプロセス（ほかのスレッドへ移った）を起動中と数えた")
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}), stopping={"cx-" + THREAD}), "unknown", "stopping")

    def test_starting_witness_reads_every_word_after_the_subcommand(self):
        """見直し 1 回目: exec の旗の値（-o <ファイル>）を会話の id と取り違えて起動中を見落とさない＝resume・fork より後ろの語を
        全部見る（サブコマンドの後ろの旗の値の表は持たない・止める側）。ほかのスレッドの resume は数えない。"""
        for args in ("/fixture/lib/codex/codex exec resume -o /tmp/out " + THREAD,
                     "/fixture/lib/codex/codex exec -o /tmp/out resume " + THREAD,
                     "/fixture/lib/codex/codex fork --unknown-flag value " + THREAD):
            with self.subTest(args=args):
                tree = self.codex_tree(line(1400, 100, "ttys001", args))
                self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}), tree=tree), "unknown",
                                "starting_elsewhere")
        other = self.codex_tree(line(1400, 100, "ttys001", "/fixture/lib/codex/codex exec resume -o /tmp/out " + THREAD2))
        self.assertSays(self.judge_cx("cx-" + THREAD, locks=locks_of({THREAD: ()}), tree=other), "free", "",
                        "ほかのスレッドの resume を起動中と数えた")


class ReviewTableTest(_Real):
    """計画 3.2 の表（見直し 13 件）のうち、判定で消える物の再現（偽の外の会話）。"""

    def test_unlisted_new_term_is_never_owner_of_other_session(self):
        """R2-1（high）: 起動時刻だけで持ち主を決め、起動直後の別の端末を閉じる、の再現。行がまだ無い起動直後の端末 B は、同じ時刻に
        始まった外の会話 A の持ち主に見える入口が無い（A は外の札・B は not_listed_yet・A が閉じても B の here にはならない）。"""
        b = alive_view("b" * 16, "claude", 990, owned=(990,), session=SD)
        same = scb.parse_live(json.dumps([dict(arow(r.pid, r.sid), startedAt=978307200000) for r in self.live.rows]))
        tree = self.grow(line(990, 1, "ttys060", "/fixture/bin/claude --session-id " + SD, lstart_of(NOW - 2)))
        got = self.judge(self.tmux.sid, live=same, terms=(b,), tree=tree)
        self.assertSays(got, "elsewhere", "tmux", "起動直後の端末 B を外の会話 A の持ち主と言った")
        self.assertSays(self.judge(SD, live=same, terms=(b,), tree=tree), "unknown", "not_listed_yet")
        self.assertSays(self.judge(SE, live=same, terms=(b,), tree=tree), "free", "", "A（行が無い）を B の here と言った")
        self.assertNotEqual(self.judge(SE, live=same, terms=(b,), tree=tree).term, b.id)

    def test_liveness_ignores_display_state(self):
        """R1-2: 生存は claude の行（pid つき）・Codex の印・自分の Popen だけ＝表示の状態（心拍・state・受信待機）を入力に持たない。"""
        params = set(inspect.signature(si.verdict).parameters)
        self.assertEqual(params, {"kind", "sid", "live", "locks", "terms", "tree", "registry", "bg", "hosts", "stopping", "now"})
        for status in ("idle", "busy", "waiting", "shell", ""):
            live = scb.parse_live(json.dumps([arow(r.pid, r.sid, status) for r in self.live.rows]))
            self.assertSays(self.judge(self.tmux.sid, live=live), "elsewhere", "tmux", f"status={status!r} で生死が変わった")
        dead = alive_view("d" * 16, "claude", 991, session=SD, alive=False)
        self.assertSays(self.judge(SD, terms=(dead,)), "free", "", "子の終わった端末（Popen）を生きている印にした")

    def test_unrelated_codex_processes_do_not_block(self):
        """R2-3: 無関係な Codex のプロセス（ほかのスレッド・exec・素の codex）で再開を止めない＝対象のスレッドの印の持ち主だけを見る。"""
        tree = self.grow(*EXTRA.splitlines(), line(1500, 100, "ttys001", "/fixture/lib/codex/codex"),
                         line(1501, 100, "ttys001", "/fixture/lib/codex/codex resume " + THREAD2),
                         line(1502, 100, "ttys001", "/fixture/lib/codex/codex exec --json"))
        locks = locks_of({THREAD: (), THREAD2: (1501,)})
        self.assertSays(si.verdict("codex", "cx-" + THREAD, live=None, locks=locks, tree=tree), "free", "")


if __name__ == "__main__":
    unittest.main()
