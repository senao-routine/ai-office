#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""たまにしか居ない形が居る瞬間に、実物の形を採り直す見張り（R144-M3・正本= docs/session-identity.md の 6〜7 節）。

  python3 tools/shape_watch.py --once [--want room,waiting]          今 1 回だけ確かめ、居れば採る（定時の仕組み向け）
  python3 tools/shape_watch.py --until 23:30 [--want room,waiting]   その時刻まで見続け、居たら採って終わる
  python3 tools/shape_watch.py --apply <候補の置き場>                  候補を tests/fixtures/live/ と server/cli_attest.json へ対で写す

形（--want・既定 room）:
  room     部屋の子（電話から開いた会話）＝ps の木の claude のうち、実行ファイルの後ろの語（source_procs.claude_rest）に
           --print と --sdk-url の両方を持つ物（tests/_live_recorded.is_room_child と同じ読み方）
  waiting  返事を待っている行＝claude agents --json の interactive の行のうち、status が waiting か waitingFor を持つ物
  主の形は --want に在る room（無ければ waiting）。主の形の同じ物（同じ pid・同じ sessionId）が --interval 秒（既定 30）を空けて
  2 回続けて見えたら採る（立ち上がりの瞬間を避ける）。ほかの形は主の形が居る回だけ見て（一覧の照会を無駄に起こさない）、
  主の形が続いて見えてから --grace-min 分（既定 10）まで待ち、来なければ居る形だけで採る。期限の最後の回は grace を待たない。
  --once は 1 回の確かめ（主の形が居れば --interval 秒後にもう 1 回だけ見る・grace は待たない）。

採る: tools/probe_cli.py --capture <一時フォルダの下の新しい aioffice-probe-*>（終了コードが 0 でなければその採取を消して終わる）
  → tools/capture_fixture.py --kind live <採取> --out <候補の置き場>（既定は一時フォルダの下の aioffice-live-candidate-<時刻>
  ＝匿名化済みの 6 ファイルと cli_attest.json）→ 匿名化が通れば生の採取は capture_fixture が消す（--keep-raw で残す）・
  断った回は残す（規則を直して同じ採取で撮り直す）→ 候補に欲しい形が残ったか・木と一覧が合うかを数える
  （残らない・合わない回＝採る間に起動か終わりが重なった見込みは、--interval 秒の後に 1 回だけ取り直す・--out は <out>-2 へ）。
--apply: 候補の 6 ファイルと cli_attest.json がちょうど揃っていれば対で写し（片方だけは写さない）、写した後に回す試験を出す。
出すのは数と道筋だけ（引数の中身・名前・id は出さない）。生の採取も候補もリポジトリの中に置かない（probe_cli の門）。
本番の常駐（4780・launchctl）には触らない。モデルは呼ばない。

終了コード: 0＝採れた（--apply は写した）／1＝採ったが probe か匿名化が断った・取り直しても候補に欲しい形が残らない・木と一覧が合わない
（--apply は写す途中で失敗＝写し先は元のまま）／2＝使い方の誤り（--apply は候補が揃っていない・形が違う＝何も写さない）／
3＝期限まで（--once は今）欲しい形が続いて見えなかった。
"""
import argparse
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tools"))
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402
import probe_cli  # noqa: E402
import capture_fixture as cf  # noqa: E402

SHAPES = ("room", "waiting")                     # 主の形を選ぶ順（--want に在る最初の物が主）
LABELS = {"room": "部屋の子", "waiting": "返事を待っている行"}
SOURCES = {"room": "ps の木", "waiting": "一覧（claude agents --json）"}
INTERVAL = 30.0                                  # 見る間隔の既定（秒）
GRACE_MIN = 10.0                                 # 主の形の後にほかの形を待つ長さの既定（分）
TREE_TIMEOUT = 5.0                               # ps 1 回の上限（見張りは急がない）
AGENTS_TIMEOUT = 20.0                            # claude agents --json 1 回の上限
CHILD_TIMEOUT = 600.0                            # probe_cli・capture_fixture 1 本の上限
CANDIDATE_PREFIX = "aioffice-live-candidate-"
CANDIDATE_FILES = tuple(cf.LIVE_FILES) + (cf.LIVE_ATTEST_OUT,)
LIVE_DIR = cf.LIVE_DIR                           # --apply の写し先（試験は差し替える）
SERVER_ATTEST = cf.LIVE_SERVER_ATTEST
# 写した後に回す試験（tests/fixtures/live と server/cli_attest.json を読む物と、フィクスチャの字を名指しする変異の表の当たり）
AFTER_APPLY = ("tests.test_live_contract", "tests.test_fixture_anonymity", "tests.test_private_terms",
               "tests.test_source_procs", "tests.test_live_claude", "tests.test_sources_claude_bg",
               "tests.test_session_identity", "tests.test_office_hosts", "tests.test_mutation_check")
_copy = shutil.copyfile                          # --apply の書き方（試験が途中の失敗を差し込む）
_replace = os.replace

Seen = namedtuple("Seen", "held counts looks fails")


def _log(text):
    print(text, flush=True)


# ── 形の読み方（純関数）──────────────────────────────────────────────────────────────────────
def room_children(tree):
    """部屋の子の pid の集合: claude（空白を含む道筋も＝claude_rest）で、実行ファイルの後ろの語に --print と --sdk-url の両方。"""
    out = set()
    for pid, proc in (tree or {}).items():
        rest = sp.claude_rest(proc.args)
        if rest is not None and "--print" in rest and "--sdk-url" in rest:
            out.add(pid)
    return frozenset(out)


def waiting_sids(live):
    """返事を待っている行の sessionId の集合: interactive の行で、status が waiting か waitingFor を持つ物。"""
    return frozenset(row.sid for row in live.rows
                     if row.kind == "interactive" and (row.status == "waiting" or row.waitingFor))


class Reader:
    """本物の読み手（読み取りだけ）。room は ps の木を 1 回（source_procs.read_tree）・waiting は claude agents --json を 1 回
    （source_claude_bg.read_live＝一覧の読み手の 1 本・最小の環境＝鍵を渡さない）。読めなければ None（見張りは居ないに数える）。"""

    def __init__(self, claude, env):
        self.claude, self.env = claude, env

    def room(self):
        tree = sp.read_tree(timeout=TREE_TIMEOUT)
        return None if tree is None else room_children(tree)

    def waiting(self):
        live = scb.read_live(self.claude, self.env, timeout=AGENTS_TIMEOUT)
        return waiting_sids(live) if live.why in ("", "bad_row") else None


# ── 見張り ────────────────────────────────────────────────────────────────────────────────
def _look(reader, shape, fails):
    try:
        ids = getattr(reader, shape)()
    except Exception:  # noqa: BLE001 - 読み手の失敗で見張りを止めない（読めなかった回に数える）
        ids = None
    if ids is None:
        fails[shape] += 1
        return frozenset()
    return frozenset(ids)


def _hms(at):
    return time.strftime("%H:%M:%S", time.localtime(at))


def _counts_text(counts):
    return "・".join("%s %s" % (LABELS[shape], "—" if n is None else "%d 本" % n) for shape, n in counts.items())


def watch(want, reader, interval, grace, deadline, once, clock, sleep, log):
    """形を見る → Seen（held＝同じ物が 2 回続けて見えた形の集合・空なら採らない）。want は SHAPES の順の tuple（先頭が主の形）。

    主の形の同じ物（同じ pid／sessionId）が interval 秒を空けて 2 回続けて見えたら採る。ほかの形は主の形が居る回だけ見て、
    主の形が続いて見えてから grace 秒まで待つ（来なければ居る形だけで）。次に見る時刻が deadline を越える回（期限の最後の回）は
    grace を待たない。once＝1 回の確かめ（主の形が居れば interval 秒後にもう 1 回だけ見る・grace は待たない）。
    出すのは数だけ（pid・id は出さない）。"""
    primary, extras = want[0], want[1:]
    prev, since, looks, shown = {}, None, 0, None
    fails = {shape: 0 for shape in SHAPES}
    while True:
        now = clock()
        cur = {primary: _look(reader, primary, fails)}
        if cur[primary]:
            for shape in extras:
                cur[shape] = _look(reader, shape, fails)
        looks += 1
        counts = {shape: len(cur[shape]) if shape in cur else None for shape in want}
        if counts != shown:
            log("  %s %s" % (_hms(now), _counts_text(counts)))
            shown = counts
        held = frozenset(shape for shape, ids in cur.items() if ids & prev.get(shape, frozenset()))
        if primary in held:
            since = now if since is None else since
            if once or set(extras) <= held or now - since >= grace or now + interval > deadline:
                return Seen(held, counts, looks, fails)
        else:
            since = None
        if (once and (looks >= 2 or not cur[primary])) or (not once and now + interval > deadline):
            return Seen(frozenset(), counts, looks, fails)
        prev = cur
        sleep(interval)


# ── 採る ──────────────────────────────────────────────────────────────────────────────────
def run_child(argv, timeout):
    """子を 1 本起こす（shell なし・入力は閉じる・出力はこの道具の出力へそのまま・作業フォルダは根）→ 終了コード
    （時間切れ・起こせないは None）。"""
    try:
        return subprocess.run(list(argv), stdin=subprocess.DEVNULL, cwd=str(ROOT), timeout=timeout).returncode
    except (subprocess.TimeoutExpired, OSError):
        return None


def out_problem(out):
    """候補の置き場を断る理由（空なら使える）: リポジトリの外の、無いか空のフォルダ。"""
    out = Path(out)
    if probe_cli.inside_repo(out):
        return "リポジトリの中"
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        return "フォルダでない"
    if out.is_dir() and any(out.iterdir()):
        return "空でない"
    return ""


def candidate_facts(cand):
    """候補（匿名化済みの 6 ファイル）に残った形の数と、木と一覧の食い違い（一覧の interactive の行の pid と expected_rows。
    どちらかにだけ在る物があると tests/test_live_contract の「差 0」が赤）。読めなければ None。"""
    cand = Path(cand)
    try:
        tree = sp.parse_ps((cand / "ps.txt").read_text(encoding="utf-8"))
        live = scb.parse_live((cand / "agents.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None
    rows = frozenset(row.pid for row in live.rows if row.kind == "interactive")
    expected = sp.expected_rows(tree)
    return {"room": len(room_children(tree)), "waiting": len(waiting_sids(live)),
            "only_rows": len(rows - expected), "only_tree": len(expected - rows)}


def _drop_raw(raw, log):
    removed, why = cf.discard_raw(raw)
    log("▶ 生の採取を消した（%s）: %s" % (why, raw) if removed
        else "⚠ 生の採取を消せない（%s）: %s（手で消す）" % (why, raw))


def take(held, tmp, out, keep_raw, claude, run, clock, log, sleep, interval):
    """採る（_take_once）。候補に欲しい形が残らない・木と一覧が合わない回（起動か終わりの途中＝待てば揃う見込み）だけ、
    interval 秒の後に 1 回だけ取り直す（--out を渡されていれば <out>-2 へ）。probe と匿名化の断りは取り直さない
    （形か数が契約と合わない・規則の問題＝同じ事をもう一度しても揃わない・生の採取を増やさない）。"""
    rc, transient = _take_once(held, tmp, out, keep_raw, claude, run, clock, log)
    if not transient:
        return rc
    log("▶ 採る間に動いた見込み＝ %g 秒後に 1 回だけ取り直す（前の候補は残す）" % interval)
    sleep(interval)
    again = None if out is None else Path(out).with_name(Path(out).name + "-2")
    return _take_once(held, tmp, again, keep_raw, claude, run, clock, log)[0]


def _take_once(held, tmp, out, keep_raw, claude, run, clock, log):
    """採る 1 回 → (終了コード, 取り直す値打ちがあるか): probe_cli --capture（終了コードが 0 でなければその採取を消して 1）→
    capture_fixture --kind live（断ったら生の採取を残して 1）→ 候補に欲しい形（held）が残ったか・木と一覧が合うかを数える
    （残らない・合わないなら 1＝取り直す値打ちあり）→ 0。"""
    if out is None:
        out = Path(tmp) / (CANDIDATE_PREFIX + time.strftime("%Y%m%d-%H%M%S", time.localtime(clock())))
    why = out_problem(out)
    if why:
        log("✗ 候補の置き場が使えない（%s）: %s" % (why, out))
        return 2, False
    raw = Path(tempfile.mkdtemp(prefix=probe_cli.CAPTURE_PREFIX, dir=str(tmp)))
    probe = [sys.executable, str(ROOT / "tools" / "probe_cli.py"), "--capture", str(raw)]
    rc = None
    try:
        rc = run(probe + (["--claude", claude] if claude else []), CHILD_TIMEOUT)
    finally:
        if rc != 0:                       # 断った回・時間切れ・中断も、その採取は使わない（実物の値を残さない）
            _drop_raw(raw, log)
    if rc != 0:
        log("✗ probe_cli の終了コード %s＝この採取は使わない（形か数が契約と合わない・測れない・設定が変わった）" % rc)
        return 1, False
    fixture = [sys.executable, str(ROOT / "tools" / "capture_fixture.py"), "--kind", "live", str(raw), "--out", str(out)]
    rc = run(fixture + (["--keep-raw"] if keep_raw else []), CHILD_TIMEOUT)
    if rc != 0:
        log("✗ 匿名化が断った（終了コード %s）＝生の採取は残した: %s（規則を直して capture_fixture.py --kind live で"
            "撮り直す・済んだら消す）" % (rc, raw))
        return 1, False
    if raw.exists() and not keep_raw:
        log("⚠ 生の採取が残っている: %s（済んだら消す）" % raw)
    facts = candidate_facts(out)
    if facts is None:
        log("✗ 候補を読めない: %s" % out)
        return 1, False
    text = "・".join("%s %d 本" % (LABELS[shape], facts[shape]) for shape in SHAPES)
    missing = [LABELS[shape] for shape in SHAPES if shape in held and not facts[shape]]
    if missing:
        log("✗ 候補に %s が残らなかった（採る間に消えた）＝この候補は使わない: %s（%s）" % ("・".join(missing), out, text))
        return 1, True
    if facts["only_rows"] or facts["only_tree"]:
        log("✗ 候補の木と一覧が合わない（一覧にだけ %d・木にだけ %d＝起動か終わりの途中）＝この候補は使わない: %s"
            % (facts["only_rows"], facts["only_tree"], out))
        return 1, True
    log("✓ 候補: %s（%s・%d ファイルと %s）→ 中を確かめてから python3 tools/shape_watch.py --apply %s"
        % (out, text, len(cf.LIVE_FILES), cf.LIVE_ATTEST_OUT, out))
    return 0, False


# ── 写す（--apply）─────────────────────────────────────────────────────────────────────────
def candidate_problem(cand, live_dir):
    """候補を断る理由（空なら写せる）: 写し先そのものでない・6 ファイルと cli_attest.json がちょうど揃う・普通のファイルだけ・
    JSON が読める・attest に置けない値（probe_cli.attest_problems）が無い。"""
    cand = Path(cand)
    if cand.is_symlink() or not cand.is_dir():
        return "フォルダでない"
    if cand.resolve() == Path(live_dir).resolve():
        return "写し先そのもの"
    try:
        with os.scandir(cand) as entries:
            found = {entry.name: entry for entry in entries}
    except OSError as exc:
        return "中を読めない（%s）" % type(exc).__name__
    missing = [name for name in CANDIDATE_FILES if name not in found]
    if missing:
        return "揃っていない（無い物 %d 件: %s）" % (len(missing), "・".join(missing))
    extra = [name for name in found if name not in CANDIDATE_FILES]
    if extra:
        return "知らない物がある（%d 件）" % len(extra)
    if any(entry.is_symlink() or not entry.is_file(follow_symlinks=False) for entry in found.values()):
        return "普通のファイルでない物がある"
    for name in CANDIDATE_FILES:
        if not name.endswith(".json"):
            continue
        try:
            doc = json.loads((cand / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "%s が JSON として読めない" % name
        if name == cf.LIVE_ATTEST_OUT and (not isinstance(doc, dict) or probe_cli.attest_problems(doc)):
            return "%s に置けない値がある" % name
    return ""


def apply_candidate(cand, live_dir, attest_path, log):
    """候補を live_dir（tests/fixtures/live/）と attest_path（server/cli_attest.json）へ対で写す → 終了コード。
    揃っていなければ何も写さない（2）。片方だけにしない: 先に写し先の隣の一時ファイルへ全部写し、揃ってから名前を替える
    （途中で失敗したら、替えた物を元のバイト列へ戻して 1）。"""
    cand, live_dir, attest_path = Path(cand), Path(live_dir), Path(attest_path)
    why = candidate_problem(cand, live_dir)
    if not why and not (live_dir.is_dir() and attest_path.parent.is_dir()):
        why = "写し先が無い"
    if why:
        log("✗ 候補を写さない（%s）: %s" % (why, cand))
        return 2
    pairs = [(cand / name, live_dir / name) for name in cf.LIVE_FILES] + [(cand / cf.LIVE_ATTEST_OUT, attest_path)]
    before = {}
    for _, dest in pairs:
        try:
            before[dest] = dest.read_bytes()
        except FileNotFoundError:
            before[dest] = None
        except OSError as exc:            # 戻せない写し先には書かない
            log("✗ 候補を写さない（写し先を読めない: %s）: %s" % (type(exc).__name__, dest))
            return 2
    staged, swapped = [], []
    try:
        for src, dest in pairs:
            staged.append(dest.with_name(".%s.shape-watch" % dest.name))
            _copy(src, staged[-1])
        for (_, dest), tmp in zip(pairs, staged):
            _replace(tmp, dest)
            swapped.append(dest)
    except OSError as exc:
        broken = []
        for dest in swapped:
            try:
                if before[dest] is None:
                    dest.unlink()
                else:
                    dest.write_bytes(before[dest])
            except OSError:
                broken.append(str(dest))
        for tmp in staged:
            try:
                tmp.unlink()
            except OSError:
                pass
        log("✗ 写す途中で失敗した（%s）＝%s" % (type(exc).__name__, "写し先は元のまま" if not broken else
                                               "戻せなかった物がある（git で戻す）: " + " ".join(broken)))
        return 1
    log("✓ 写した: %s の %d ファイルと %s（対で）" % (live_dir, len(cf.LIVE_FILES), attest_path))
    log("次に回す: python3 -m unittest " + " ".join(AFTER_APPLY))
    log("  変異の表がフィクスチャの字を名指しする行（tests.test_mutation_check が赤）は old を今の字に合わせ直す・"
        "grep と目視・禁止語の検査・git diff を見てから commit・候補の置き場は済んだら消す")
    return 0


# ── 入口 ──────────────────────────────────────────────────────────────────────────────────
def parse_want(text):
    """--want → SHAPES の順の tuple（先頭が主の形）。知らない形・空は None。"""
    words = [word.strip() for word in str(text or "").split(",") if word.strip()]
    if not words or any(word not in SHAPES for word in words):
        return None
    return tuple(shape for shape in SHAPES if shape in words)


def deadline_of(text, now):
    """--until の HH:MM → now より後に最初に来るその時刻（epoch 秒・今日が過ぎていれば明日）。形が違えば None。"""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(text or ""))
    if not m:
        return None
    at = datetime.datetime.fromtimestamp(now).replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0,
                                                      microsecond=0)
    if at.timestamp() <= now:
        at += datetime.timedelta(days=1)
    return at.timestamp()


def main(argv=None, reader=None, run=None, clock=None, sleep=None, tmp=None, log=None):
    """入口 → 終了コード（試験は読み手・子の起こし方・時計・眠り方・一時フォルダ・出力を差し替える）。"""
    log, run = log or _log, run or run_child
    clock, sleep = clock or time.time, sleep or time.sleep
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="今 1 回だけ確かめ、居れば採る（定時の仕組み向け）")
    mode.add_argument("--until", metavar="HH:MM", help="その時刻（次に来る HH:MM）まで見続け、居たら採って終わる")
    mode.add_argument("--apply", metavar="DIR", help="候補を tests/fixtures/live/ と server/cli_attest.json へ対で写す")
    parser.add_argument("--want", help="欲しい形（room・waiting をカンマで並べる・既定 room）")
    parser.add_argument("--interval", type=float, default=INTERVAL, help="見る間隔の秒（既定 30・1 以上）")
    parser.add_argument("--grace-min", type=float, default=GRACE_MIN, help="主の形が続いて見えてからほかの形を待つ分（既定 10）")
    parser.add_argument("--out", help="候補の置き場（既定: 一時フォルダの下の aioffice-live-candidate-<時刻>・"
                                      "リポジトリの外の、無いか空のフォルダ）")
    parser.add_argument("--keep-raw", action="store_true", help="匿名化が通っても生の採取を消さない")
    parser.add_argument("--claude", help="claude の実体（既定は PATH から）")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 2
    if args.apply is not None:
        if args.want or args.out or args.keep_raw or args.claude:
            log("✗ --apply は --want・--out・--keep-raw・--claude と一緒に使わない")
            return 2
        return apply_candidate(args.apply, LIVE_DIR, SERVER_ATTEST, log)
    want = parse_want(args.want or "room")
    if want is None:
        log("✗ --want は room と waiting をカンマで並べる（例 room,waiting）")
        return 2
    if not (math.isfinite(args.interval) and args.interval >= 1):
        log("✗ --interval は 1 秒以上")
        return 2
    if not (math.isfinite(args.grace_min) and args.grace_min >= 0):
        log("✗ --grace-min は 0 分以上")
        return 2
    deadline = math.inf if args.once else deadline_of(args.until, clock())
    if deadline is None:
        log("✗ --until は HH:MM（例 23:30）")
        return 2
    tmp = Path(tmp) if tmp else Path(tempfile.gettempdir())
    if probe_cli.inside_repo(tmp):
        log("✗ 一時フォルダがリポジトリの中（生の採取はリポジトリの外に置く）: %s" % tmp)
        return 2
    out = Path(args.out).expanduser() if args.out else None
    why = out_problem(out) if out is not None else ""
    if why:
        log("✗ 候補の置き場が使えない（%s）: %s" % (why, out))
        return 2
    if args.claude and not probe_cli.resolve_bin(args.claude, "claude"):
        log("✗ --claude の実体を実行できない")
        return 2
    if reader is None:
        claude = probe_cli.resolve_bin(args.claude, "claude")
        if not claude:
            log("✗ claude が見つからない（--claude で実体を渡す）")
            return 2
        reader = Reader(claude, probe_cli.child_env(Path.home(), claude))
    primary, extras = want[0], want[1:]
    rule = "%s の同じ物が %g 秒を空けて 2 回続けて見えたら採る" % (LABELS[primary], args.interval)
    if extras and not args.once:
        rule += "（%s は続いて見えてから %g 分まで待つ）" % ("・".join(LABELS[shape] for shape in extras), args.grace_min)
    log("▶ %s: %s" % ("今 1 回だけ確かめる" if args.once else
                      "見張り（%s まで）" % time.strftime("%m/%d %H:%M", time.localtime(deadline)), rule))
    try:
        seen = watch(want, reader, args.interval, args.grace_min * 60.0, deadline, args.once, clock, sleep, log)
        fails = "".join("・%sを読めなかった回 %d" % (SOURCES[shape], n) for shape, n in seen.fails.items() if n)
        if not seen.held:
            log("▶ %s %s は 2 回続けて見えなかった（見た回数 %d%s）→ 採らない"
                % ("今は" if args.once else "期限まで", LABELS[primary], seen.looks, fails))
            return 3
        absent = [LABELS[shape] for shape in want if shape not in seen.held]
        log("▶ %s が 2 回続けて見えた%s（見た回数 %d%s）→ 採る"
            % ("・".join(LABELS[shape] for shape in want if shape in seen.held),
               "・%s は来なかった" % "・".join(absent) if absent else "", seen.looks, fails))
        return take(seen.held, tmp, out, args.keep_raw, args.claude, run, clock, log, sleep, args.interval)
    except KeyboardInterrupt:
        log("▶ 中断した")
        return 130


if __name__ == "__main__":
    sys.exit(main())
