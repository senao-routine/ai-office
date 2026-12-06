#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""実物の CLI の形を読み取りだけで確かめる（R144-M3-S0a・正本= docs/session-identity.md）。

  python3 tools/probe_cli.py --readonly                 形と数を確かめて要約を出す（名前・パス・id は出さない）
  python3 tools/probe_cli.py --readonly --json          同じ要約を JSON で
  python3 tools/probe_cli.py --capture [DIR]            生の採取を DIR にだけ書く（既定は $TMPDIR 下の使い捨て。
                                                        リポジトリの中は断る）。rc 0 の回は同じ回の確かめた事実
                                                        attest.json（--write-attest と同じ中身・0600）も DIR に書く
                                                        → tools/capture_fixture.py --kind live でフィクスチャと attest を対で切り出す
                                                        （通れば生の採取はその場で消える・たまにしか居ない形は tools/shape_watch.py）
  python3 tools/probe_cli.py --readonly --write-attest server/cli_attest.json
                                                        確かめた事実（真偽・数値・版だけ）を書く（rc 0 の回だけ）

読むもの: claude の --version・--help・agents --json／/bin/ps／登録簿の <pid>.json（隣の *.key は開かない）／
使い捨ての印に対する /usr/sbin/lsof（U9）／codex の --version と models_cache の effort の列。
モデルは呼ばない・会話は起こさない・子の環境は最小（鍵を渡さない）・shell なし・stdin は DEVNULL・上限時間つき。
前後で既定の設定（.claude/settings.json・.codex/config.toml）の sha1 を比べ、変わっていたら止める。
.claude.json は動いている会話が常に書く状態のファイルなので、変化は知らせるだけ（止めない）。

終了コード: 0＝形は契約どおり・interactive の行数と expected_rows の差が ±1 以内・U9 の形どおり／
1＝形か数が合わない／2＝測れない（CLI が無い・照会の失敗・会話が 0 本で形を確かめられない）／
3＝既定の設定（settings.json・config.toml）が確かめの間に変わった（止まる・原因の切り分けが先）。
"""
import argparse
import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402

CHILD_TIMEOUT = 10.0
PS_COMM_ARGV = ("/bin/ps", "-axww", "-o", "pid=,comm=,args=")   # comm が最後でないと 16 字の列で切れる（F29 の実例）
LSOF = "/usr/sbin/lsof"
LSOF_MARK_ARGS = ("-nP", "-w", "-F", "pcn0", "--")
LSOF_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "LANG": "C"}
CONFIGS = (".claude/settings.json", ".claude.json", ".codex/config.toml")
STRICT_CONFIGS = (".claude/settings.json", ".codex/config.toml")   # 止めるのはこの 2 つの変化だけ。.claude.json は他の会話も常に書く＝知らせるだけ
REQUIRED_INTERACTIVE = ("kind", "pid", "sessionId", "startedAt", "cwd", "name")
UUID_LOCK_RE = re.compile(r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.lock\Z")
VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")
HOLD_SRC = "import sys\nf = [open(p) for p in sys.argv[1:]]\nprint('ready', flush=True)\nsys.stdin.read()\n"
U9_CASES = (("idle", ("idle",)), ("missing", ("missing",)), ("held", ("held",)),
            ("held+idle", ("held", "idle")), ("held+held2", ("held", "held2")),
            ("held+missing", ("held", "missing")))

Res = namedtuple("Res", "rc out err why sec")


def run(argv, env, timeout=CHILD_TIMEOUT):
    """子を 1 本起こして (rc, out, err, why, sec) を返す。例外は外へ出さない（why に理由）。"""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, timeout=timeout, shell=False)
        return Res(proc.returncode, proc.stdout, proc.stderr, "", time.monotonic() - t0)
    except FileNotFoundError:
        return Res(None, b"", b"", "no_cli", time.monotonic() - t0)
    except subprocess.TimeoutExpired:
        return Res(None, b"", b"", "timeout", time.monotonic() - t0)
    except OSError:
        return Res(None, b"", b"", "os_error", time.monotonic() - t0)


def _sha1(path):
    try:
        return hashlib.sha1(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "absent"


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


class ConfigGuard:
    """既定の設定の前後の sha1 と、自分の CLI 呼び出しの間の mtime の変化を見る（中身は読まない・出さない）。"""

    def __init__(self, home):
        self.paths = {name: Path(home) / name for name in CONFIGS}
        self.before = {name: _sha1(path) for name, path in self.paths.items()}
        self.touched = set()

    def call(self, fn):
        before = {name: _mtime(path) for name, path in self.paths.items()}
        try:
            return fn()
        finally:
            for name, path in self.paths.items():
                if _mtime(path) != before[name]:
                    self.touched.add(name)

    def result(self):
        out = {}
        for name, path in self.paths.items():
            after = _sha1(path)
            if self.before[name] == after:
                out[name] = "absent" if after == "absent" else "unchanged"
            elif name not in STRICT_CONFIGS:
                # 動いている会話が常に書く状態のファイル（.claude.json）＝自分の呼び出しの間に変わっても、誰が書いたかは分からない。
                # 止める理由にしない（2026-11-21: 全体検査の最中にほかの会話が書いて、カナリアが赤になった）。知らせるだけ
                out[name] = "changed_shared"
            else:
                out[name] = "changed_during_calls" if name in self.touched else "changed"
        return out


def resolve_bin(given, name):
    if given:
        return given if os.access(given, os.X_OK) else None
    return shutil.which(name)


def child_env(home, *bins):
    dirs = []
    for b in bins:
        if b:
            for d in (os.path.dirname(b), os.path.dirname(os.path.realpath(b))):
                if d and d not in dirs:
                    dirs.append(d)
    dirs += [d for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin") if d not in dirs]
    return {"PATH": ":".join(dirs), "HOME": str(home), "LANG": "en_US.UTF-8", "TERM": "dumb"}


def _interactive_pids(out):
    return frozenset(r.pid for r in scb.parse_live(out).rows if r.kind == "interactive")


def snapshot(claude, env, guard, tries=3):
    """agents → ps → ps(comm) → agents の順に読み、前後の agents の pid の集合が同じ回を採る（行の途中の出入りを避ける）。"""
    snap = {}
    for attempt in range(1, tries + 1):
        first = guard.call(lambda: run([claude, "agents", "--json"], env))
        ps = run(sp.PS_ARGV, sp.PS_ENV)
        comm = run(PS_COMM_ARGV, sp.PS_ENV)
        second = guard.call(lambda: run([claude, "agents", "--json"], env))
        same = (first.rc == 0 and second.rc == 0
                and _interactive_pids(first.out) == _interactive_pids(second.out))
        snap = {"agents": second, "agents_sec": max(first.sec, second.sec), "ps": ps, "comm": comm,
                "attempts": attempt, "consistent": same}
        if same:
            break
    return snap


def read_registry(home, pids):
    """登録簿は <pid>.json だけを名前で開く（一覧も *.key も開かない）。"""
    out = {}
    base = Path(home) / ".claude" / "sessions"
    for pid in sorted(pids):
        path = base / ("%d.json" % pid)
        try:
            if path.is_file() and not path.is_symlink() and path.stat().st_size < 1024 * 1024:
                out[pid] = path.read_bytes()
        except OSError:
            continue
    return out


def lsof_marks(timeout=CHILD_TIMEOUT):
    """U9: 使い捨ての印（一時フォルダのファイル）で lsof の形を確かめる。印を開く子は自分の Popen（入力を閉じれば終わる）。"""
    with tempfile.TemporaryDirectory(prefix="aioffice-u9-") as tmp:
        marks = {"held": os.path.join(tmp, "a.lock"), "held2": os.path.join(tmp, "b.lock"),
                 "idle": os.path.join(tmp, "c.lock"), "missing": os.path.join(tmp, "d.lock")}
        for role in ("held", "held2", "idle"):
            with open(marks[role], "w"):
                pass
        child = subprocess.Popen([sys.executable, "-I", "-c", HOLD_SRC, marks["held"], marks["held2"]],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 env=LSOF_ENV, shell=False)
        cases = []
        try:
            child.stdout.readline()
            for case, roles in U9_CASES:
                res = run([LSOF, *LSOF_MARK_ARGS, *[marks[r] for r in roles]], LSOF_ENV, timeout)
                cases.append({"case": case, "roles": list(roles), "rc": res.rc, "why": res.why,
                              "stdout": res.out.decode("utf-8", "replace"),
                              "stderr": res.err.decode("utf-8", "replace")})
        finally:
            try:
                child.stdin.close()
                child.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                child.kill()
                child.wait()
        return {"dir": tmp, "real": os.path.realpath(tmp), "holder": child.pid, "marks": marks, "cases": cases}


def parse_lsof_f0(text):
    """`lsof -F pcn0` の出力 → {pid: {"c": 名前, "n": [パス…]}}（フィールドは NUL・組は改行で区切る）。"""
    out, pid = {}, None
    for line in str(text).split("\n"):
        for field in line.split("\0"):
            if not field:
                continue
            tag, val = field[0], field[1:]
            if tag == "p":
                try:
                    pid = int(val)
                except ValueError:
                    pid = None
                    continue
                out.setdefault(pid, {"c": "", "n": []})
            elif pid is not None and tag == "c":
                out[pid]["c"] = val
            elif pid is not None and tag == "n":
                out[pid]["n"].append(val)
    return out


def codex_self_report(codex, env, home, guard):
    """codex の版と、models_cache の各モデルの effort の列だけ（他の項目は読み捨てる）。"""
    out = {"found": bool(codex), "version": "", "models": []}
    if codex:
        res = guard.call(lambda: run([codex, "--version"], env))
        m = VERSION_RE.search(res.out.decode("utf-8", "replace")) if res.rc == 0 else None
        out["version"] = m.group(1) if m else ""
    try:
        data = json.loads((Path(home) / ".codex" / "models_cache.json").read_text(encoding="utf-8"))
        models = data.get("models") if isinstance(data, dict) else None
        for model in models if isinstance(models, list) else []:
            if not isinstance(model, dict):
                continue
            levels = model.get("supported_reasoning_levels")
            efforts = [x.get("effort") for x in levels if isinstance(x, dict) and isinstance(x.get("effort"), str)] \
                if isinstance(levels, list) else []
            out["models"].append({"slug": model.get("slug") if isinstance(model.get("slug"), str) else "",
                                  "efforts": efforts})
        del data
    except (OSError, ValueError):
        pass
    return out


def tools_table_vs_cache(models):
    """表（ui/core/tools.json）の Codex の行のうち、自己申告（models_cache）に無い・ultra の無い行の数（名前は出さない）。"""
    try:
        table = json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = next((t.get("models") for t in table if isinstance(t, dict) and t.get("id") == "codex"), None)
    if not isinstance(rows, list):
        return {}
    cache = {m["slug"]: m["efforts"] for m in models if m.get("slug")}
    ids = [r.get("id") for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]
    return {"rows": len(ids), "missing_in_cache": sum(1 for i in ids if i not in cache),
            "without_ultra_in_cache": sum(1 for i in ids if i in cache and "ultra" not in cache[i])}


def codex_thread_locks(home):
    """本物の印のフォルダは名前の数だけ数える（開いている人は lsof で数だけ）。"""
    base = Path(home) / ".codex" / "thread-writer-locks"
    try:
        names = [n for n in os.listdir(base) if UUID_LOCK_RE.match(n)]
    except OSError:
        return {"locks": 0, "holders": 0}
    holders = 0
    if names:
        res = run([LSOF, *LSOF_MARK_ARGS, *[str(base / n) for n in names]], LSOF_ENV)
        holders = len(parse_lsof_f0(res.out.decode("utf-8", "replace")))
    return {"locks": len(names), "holders": holders}


def help_facts(text):
    """--help から effort の列と --permission-mode の選択肢を拾う（折り返しを 1 行に戻して読む）。"""
    lines, blocks = text.splitlines(), {}
    for i, line in enumerate(lines):
        m = re.match(r"\s+(--effort|--permission-mode)\b", line)
        if not m:
            continue
        block = [line.strip()]
        for nxt in lines[i + 1:]:
            if re.match(r"\s+-", nxt) or not nxt.strip():
                break
            block.append(nxt.strip())
        blocks[m.group(1)] = " ".join(block)
    efforts = []
    m = re.search(r"\(([a-z, ]+)\)", blocks.get("--effort", ""))
    if m:
        efforts = [x.strip() for x in m.group(1).split(",") if x.strip()]
    modes = re.findall(r'"([A-Za-z]+)"', blocks.get("--permission-mode", ""))
    flags = sorted(set(re.findall(r"(?<![\w-])(--?[A-Za-z][A-Za-z0-9-]*)", text)))   # 匿名化で残してよい旗の名前
    return {"efforts": efforts, "permission_modes": modes, "flags": flags}


def lstart_localized():
    """ロケールが日本語のとき ps の lstart の綴りが変わるか（C を必ず渡す理由）。"""
    c = run(["/bin/ps", "-o", "lstart=", "-p", "1"], dict(sp.PS_ENV))
    ja = run(["/bin/ps", "-o", "lstart=", "-p", "1"], {"TZ": "UTC", "LANG": "ja_JP.UTF-8", "PATH": "/usr/bin:/bin"})
    if c.rc != 0 or ja.rc != 0:
        return None
    return " ".join(c.out.decode("utf-8", "replace").split()) != " ".join(ja.out.decode("utf-8", "replace").split())


def collect(args):
    """読み取りだけの採取（生の値を含む＝表示もファイルへの書き出しも summarize／write_capture を通す）。"""
    home = Path(args.home).expanduser()
    guard = ConfigGuard(home)
    claude = resolve_bin(args.claude, "claude")
    codex = resolve_bin(args.codex, "codex")
    env = child_env(home, claude, codex)
    cap = {"home": str(home), "user": pwd.getpwuid(os.getuid()).pw_name, "host": socket.gethostname(),
           "capturedAt": time.time(), "attested": datetime.date.today().isoformat(), "claude_found": bool(claude)}
    if claude:
        version = guard.call(lambda: run([claude, "--version"], env))
        m = VERSION_RE.search(version.out.decode("utf-8", "replace")) if version.rc == 0 else None
        cap["claude_version"] = m.group(1) if m else ""
        helped = guard.call(lambda: run([claude, "--help"], env))
        cap["help"] = help_facts(helped.out.decode("utf-8", "replace")) if helped.rc == 0 else {}
        cap.update(snapshot(claude, env, guard))
    else:
        cap.update({"agents": Res(None, b"", b"", "no_cli", 0.0), "agents_sec": 0.0, "attempts": 0, "consistent": False,
                    "ps": run(sp.PS_ARGV, sp.PS_ENV), "comm": run(PS_COMM_ARGV, sp.PS_ENV)})
    cap["registry"] = read_registry(home, _interactive_pids(cap["agents"].out)) if cap["agents"].rc == 0 else {}
    cap["lstart_localized"] = lstart_localized()
    cap["u9"] = lsof_marks()
    lsof_version = run([LSOF, "-v"], LSOF_ENV)
    m = re.search(r"revision:\s*(\d+(?:\.\d+)+)", (lsof_version.out + lsof_version.err).decode("utf-8", "replace"))
    cap["lsof_version"] = m.group(1) if m else ""
    cap["codex"] = codex_self_report(codex, env, home, guard)
    cap["codex_locks"] = codex_thread_locks(home)
    cap["config"] = guard.result()
    return cap


def _keys(rows):
    return sorted({k for row in rows for k in row})


def _comm_lines(text):
    """`PS_COMM_ARGV` の出力 → [(pid, comm, args)]（comm は 16 字の固定幅の列）。"""
    out = []
    for line in str(text).splitlines():
        m = re.match(r"\s*(\d+) ", line)
        if not m:
            continue
        rest = line[m.end():]
        out.append((int(m.group(1)), rest[:16].rstrip(), rest[17:] if len(rest) > 16 else ""))
    return out


def summarize(cap):
    """採取 → 要約（件数・キーの名前・真偽・版だけ。名前・パス・id・引数は入れない）と判定。"""
    reasons, rc = [], 0
    agents = cap["agents"]
    raw_text = agents.out.decode("utf-8", "replace") if agents.rc == 0 else ""
    try:
        raw = json.loads(raw_text) if raw_text else None
    except ValueError:
        raw = None
    live = scb.parse_live(raw_text) if raw_text else scb.parse_live(None)
    items = raw if isinstance(raw, list) else []
    inter = [r for r in items if isinstance(r, dict) and r.get("kind") == "interactive"]
    back = [r for r in items if isinstance(r, dict) and r.get("kind") == "background"]
    tree = sp.parse_ps(cap["ps"].out) if cap["ps"].rc == 0 else {}
    expected = sp.expected_rows(tree)
    rows_i = frozenset(r.pid for r in live.rows if r.kind == "interactive")
    comm = _comm_lines(cap["comm"].out.decode("utf-8", "replace")) if cap["comm"].rc == 0 else []
    tmux_comm = [c for pid, c, a in comm if sp.proc_name(a) == "tmux"]
    registry = {}
    for pid, blob in cap.get("registry", {}).items():
        try:
            registry[pid] = json.loads(blob.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
    sid_by_pid = {r.pid: r.sid for r in live.rows}
    reg_ok = [pid for pid, entry in registry.items() if isinstance(entry, dict) and pid in tree
              and " ".join(str(entry.get("procStart", "")).split()) == " ".join(tree[pid].lstart.split())]
    reg_sid = [pid for pid, entry in registry.items() if isinstance(entry, dict) and entry.get("sessionId") == sid_by_pid.get(pid)]
    u9 = cap["u9"]
    cases = {c["case"]: c for c in u9["cases"]}

    def lists(case, role):
        found = parse_lsof_f0(cases[case]["stdout"]) if case in cases else {}
        target = os.path.join(u9["real"], os.path.basename(u9["marks"][role]))
        return any(target in v["n"] for v in found.values())
    u9_facts = {
        "unopened_mark_rc": cases.get("idle", {}).get("rc"),
        "unopened_mark_stderr": bool(cases.get("idle", {}).get("stderr")),
        "unopened_mark_stdout": bool(cases.get("idle", {}).get("stdout")),
        "missing_mark_rc": cases.get("missing", {}).get("rc"),
        "missing_mark_stderr": bool(cases.get("missing", {}).get("stderr")),
        "opened_mark_rc": cases.get("held", {}).get("rc"),
        "opened_mark_listed": lists("held", "held"),
        "mixed_marks_rc": cases.get("held+idle", {}).get("rc"),
        "mixed_marks_lists_opener": lists("held+idle", "held"),
        "two_marks_one_holder_rc": cases.get("held+held2", {}).get("rc"),
        "missing_with_opened_rc": cases.get("held+missing", {}).get("rc"),
        "missing_with_opened_stderr": bool(cases.get("held+missing", {}).get("stderr")),
        "name_field_is_realpath": u9["real"] != u9["dir"] and lists("held", "held"),
        "nul_terminated_fields": "\0" in cases.get("held", {}).get("stdout", ""),
    }
    u9_go = (u9_facts["unopened_mark_rc"] == 1 and not u9_facts["unopened_mark_stderr"]
             and not u9_facts["unopened_mark_stdout"] and u9_facts["missing_mark_rc"] == 1
             and u9_facts["missing_mark_stderr"] and u9_facts["opened_mark_rc"] == 0
             and u9_facts["opened_mark_listed"] and u9_facts["mixed_marks_lists_opener"])
    efforts_by_model = [m["efforts"] for m in cap["codex"]["models"]]
    table = tools_table_vs_cache(cap["codex"]["models"])
    summary = {
        "claude": {"found": cap["claude_found"], "version": cap.get("claude_version", ""),
                   "efforts": cap.get("help", {}).get("efforts", []),
                   "permission_modes": len(cap.get("help", {}).get("permission_modes", [])),
                   "permission_mode_lists_default": "default" in cap.get("help", {}).get("permission_modes", [])},
        "agents": {"rc": agents.rc, "why": agents.why or live.why, "sec": round(cap.get("agents_sec", 0.0), 3),
                   "rows": len(items), "interactive": len(inter), "background": len(back),
                   "unknown_kind": live.unknown_kind, "bad": live.bad, "ledger": live.ledger, "dups": len(live.dups),
                   "keys_interactive": _keys(inter), "keys_background": _keys(back),
                   "interactive_have_pid": bool(inter) and all(type(r.get("pid")) is int and r["pid"] > 0 for r in inter),
                   "interactive_have_uuid_sid": bool(inter) and all(scb._UUID_RE.match(str(r.get("sessionId", ""))) for r in inter),
                   "interactive_have_int_ms_started_at": bool(inter) and all(
                       type(r.get("startedAt")) is int and r["startedAt"] > 10 ** 11 for r in inter),
                   "interactive_have_status": bool(inter) and all(isinstance(r.get("status"), str) for r in inter),
                   "interactive_have_state": any("state" in r for r in inter),
                   "interactive_missing_required": sorted({k for r in inter for k in REQUIRED_INTERACTIVE if k not in r}),
                   "background_have_pid": any("pid" in r for r in back),
                   "background_have_state": bool(back) and all("state" in r for r in back),
                   "sid_unique": len({r.get("sessionId") for r in items if isinstance(r, dict)}) == len(items),
                   "consistent": cap.get("consistent", False), "attempts": cap.get("attempts", 0)},
        "ps": {"rc": cap["ps"].rc, "procs": len(tree), "expected_rows": len(expected),
               "diff": len(rows_i) - len(expected), "only_rows": len(rows_i - expected), "only_ps": len(expected - rows_i),
               "args_longest": max((len(parts[8]) for parts in (line.split(None, 8) for line in
                                    cap["ps"].out.decode("utf-8", "replace").splitlines()) if len(parts) > 8), default=0),
               "comm_width": max((len(c) for _, c, _ in comm), default=0),
               "tmux_procs": len(tmux_comm),
               "tmux_comm_basename_differs": bool(tmux_comm) and all(os.path.basename(c) != "tmux" for c in tmux_comm),
               "lstart_tokens": min((len(p.lstart.split()) for p in tree.values()), default=0),
               "lstart_localized_without_c_locale": cap.get("lstart_localized")},
        "registry": {"json": len(registry), "of": len(rows_i), "proc_start_equals_lstart": len(reg_ok),
                     "sid_equals_row": len(reg_sid), "keys": _keys([e for e in registry.values() if isinstance(e, dict)])},
        "u9": dict(u9_facts, go=u9_go, lsof_version=cap.get("lsof_version", "")),
        "codex": {"found": cap["codex"]["found"], "version": cap["codex"]["version"],
                  "models": len(efforts_by_model), "without_ultra": sum(1 for e in efforts_by_model if "ultra" not in e),
                  "table_rows": table.get("rows"), "table_rows_missing_in_cache": table.get("missing_in_cache"),
                  "table_rows_without_ultra": table.get("without_ultra_in_cache"),
                  "thread_locks": cap["codex_locks"]["locks"], "thread_lock_holders": cap["codex_locks"]["holders"]},
        "config": cap["config"],
    }
    a = summary["agents"]
    if any(v in ("changed", "changed_during_calls") for v in cap["config"].values()):
        rc, reasons = 3, reasons + ["既定の設定が確かめの間に変わった"]
    elif not cap["claude_found"] or agents.rc != 0 or cap["ps"].rc != 0 or not raw_text:
        rc, reasons = 2, reasons + ["測れない（CLI が無い・照会の失敗）"]
    elif not isinstance(raw, list):
        rc, reasons = 1, reasons + ["一覧が JSON の配列でない"]
    elif not inter and not expected:
        rc, reasons = 2, reasons + ["会話が 0 本＝形を確かめられない"]
    else:
        if live.bad or a["interactive_missing_required"]:
            reasons.append("interactive の行が形の契約を欠く")
        if not rows_i:
            reasons.append("parse_live が interactive の行を 0 件にした")
        if abs(summary["ps"]["diff"]) > 1:
            reasons.append("interactive の行数と expected_rows の差が ±1 を超えた")
        if not u9_go:
            reasons.append("印の lsof（U9）の形が違う")
        rc = 1 if reasons else 0
    summary["verdict"] = {"rc": rc, "reasons": reasons}
    return summary


def _drop_unknown(doc):
    """分からなかった事実（None・空の版）は書かずに落とす（null を置かない）。"""
    if isinstance(doc, dict):
        out = {}
        for key, value in doc.items():
            value = _drop_unknown(value)
            if value is None or value == "" or value == {}:
                continue
            out[key] = value
        return out
    return doc


def attest_of(summary, attested):
    """要約 → server/cli_attest.json の中身（真偽・数値・版だけ・null を置かない＝分からない事実は書かない）。"""
    a, ps, reg, u9, cx, cl = (summary[k] for k in ("agents", "ps", "registry", "u9", "codex", "claude"))
    doc = {
        "schema": 1,
        "stage": "M3-S0a",
        "attested": attested,
        "claude": {
            "version": cl["version"],
            "agents_json": {
                "interactive_rows_have_pid": a["interactive_have_pid"],
                "interactive_rows_have_uuid_session_id": a["interactive_have_uuid_sid"],
                "interactive_rows_have_int_ms_started_at": a["interactive_have_int_ms_started_at"],
                "interactive_rows_have_status": a["interactive_have_status"],
                "interactive_rows_have_state": a["interactive_have_state"],
                "background_rows_have_pid": a["background_have_pid"],
                "background_rows_have_state": a["background_have_state"],
                "session_ids_unique": a["sid_unique"],
                "interactive_rows": a["interactive"],
                "background_rows": a["background"],
                "unknown_kind_rows": a["unknown_kind"],
                "interactive_minus_expected_rows": ps["diff"],
            },
            "registry": {
                "json_per_interactive_row": reg["json"] == reg["of"] and reg["of"] > 0,
                "proc_start_equals_ps_lstart": reg["proc_start_equals_lstart"] == reg["json"] and reg["json"] > 0,
                "session_id_equals_agents_row": reg["sid_equals_row"] == reg["json"] and reg["json"] > 0,
            },
            "help": {
                "effort_levels": len(cl["efforts"]),
                "permission_mode_choices": cl["permission_modes"],
                "permission_mode_lists_default": cl["permission_mode_lists_default"],
            },
        },
        "ps": {
            "comm_column_chars": ps["comm_width"],
            "tmux_comm_basename_differs": ps["tmux_comm_basename_differs"],
            "lstart_tokens": ps["lstart_tokens"],
            "lstart_localized_without_c_locale": ps["lstart_localized_without_c_locale"],
            "args_longest_chars": ps["args_longest"],
        },
        "lsof": {k: u9[k] for k in ("lsof_version", "unopened_mark_rc", "unopened_mark_stderr", "missing_mark_rc",
                                    "missing_mark_stderr", "opened_mark_rc", "mixed_marks_rc", "mixed_marks_lists_opener",
                                    "two_marks_one_holder_rc", "missing_with_opened_rc", "name_field_is_realpath",
                                    "nul_terminated_fields")},
        "codex": {"version": cx["version"], "models_in_cache": cx["models"], "models_without_ultra": cx["without_ultra"],
                  "tools_json_rows_missing_in_cache": cx["table_rows_missing_in_cache"],
                  "tools_json_rows_without_ultra": cx["table_rows_without_ultra"]}
        if cx["version"] else {},
    }
    doc["lsof"]["version"] = doc["lsof"].pop("lsof_version")
    doc = _drop_unknown(doc)
    bad = attest_problems(doc)
    if bad:
        raise ValueError("attest に置けない値: %d 件" % len(bad))
    return doc


def attest_text(doc):
    """attest の書き方（--write-attest・採取の attest.json・capture_fixture が書く server/cli_attest.json で同じ）。"""
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def attest_problems(doc, path=""):
    """null・真偽／数値／版の文字列以外を探す（キー名の道筋だけを返す）。"""
    out = []
    if isinstance(doc, dict):
        for key, value in doc.items():
            out += attest_problems(value, path + "/" + str(key))
        return out
    if doc is None:
        return [path]
    if isinstance(doc, (bool, int, float)):
        return []
    if isinstance(doc, str):
        leaf = path.rsplit("/", 1)[-1]
        ok = (leaf == "version" and re.fullmatch(r"\d+(\.\d+)+", doc)) or \
             (leaf == "attested" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc)) or \
             (leaf == "stage" and re.fullmatch(r"[A-Za-z0-9-]+", doc))
        return [] if ok else [path]
    return [path]


def _repo_roots():
    """この作業ツリーと、作業ツリーの元のリポジトリ（git の共通フォルダの親）。"""
    roots = {ROOT.resolve()}
    res = run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
              {"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(Path.home())}, 5.0)
    if res.rc == 0 and res.out.strip():
        roots.add(Path(res.out.decode("utf-8", "replace").strip()).resolve().parent)
    return roots


def inside_repo(target):
    target = Path(target).expanduser().resolve()
    for root in _repo_roots():
        try:
            target.relative_to(root)
            return True
        except ValueError:
            continue
    return False


# 生の採取（write_capture が書く物）の形。capture_fixture の後始末は、名前がこの頭で始まり、中がこの名前と registry/ の下の
# <pid>.json だけの採取を消す＝書く物を足したら、ここにも足す（足さないと後始末が「probe_cli の書かない物」で断る）
CAPTURE_PREFIX = "aioffice-probe-"
CAPTURE_FILES = ("agents.json", "ps.txt", "ps_comm.txt", "lsof.json", "self.json", "meta.json", "attest.json")
CAPTURE_REGISTRY = "registry"


def write_capture(cap, target, attest=None):
    """生の採取を target にだけ書く（0700・0600）。リポジトリ（作業ツリーと元のリポジトリ）の中は断る。
    attest（rc 0 の回の attest_of の中身）を渡されたら、同じ回の確かめた事実として attest.json も同じ形（0600）で書く
    ＝capture_fixture.py --kind live がフィクスチャと対で切り出す（無い採取は断られる）。"""
    target = Path(target).expanduser().resolve()
    if inside_repo(target):
        raise SystemExit("✗ 生の採取はリポジトリの外に置く（リポジトリと tests/artifacts の中は断る）")
    if target.exists() and any(target.iterdir()):
        raise SystemExit("✗ 採取先が空でない（上書きしない）")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target, 0o700)

    def put(name, data):
        path = target / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    put("agents.json", cap["agents"].out)
    put("ps.txt", cap["ps"].out)
    put("ps_comm.txt", cap["comm"].out)
    for pid, blob in cap["registry"].items():
        put("registry/%d.json" % pid, blob)
    put("lsof.json", json.dumps(cap["u9"], ensure_ascii=False, indent=1))
    put("self.json", json.dumps({"claude": {"version": cap.get("claude_version", ""),
                                            "efforts": cap.get("help", {}).get("efforts", []),
                                            "flags": cap.get("help", {}).get("flags", [])},
                                 "codex": {"version": cap["codex"]["version"], "models": cap["codex"]["models"]}},
                                ensure_ascii=False, indent=1))
    put("meta.json", json.dumps({"capturedAt": cap["capturedAt"], "home": cap["home"], "user": cap["user"],
                                 "host": cap["host"], "consistent": cap.get("consistent", False),
                                 "attempts": cap.get("attempts", 0)}, ensure_ascii=False, indent=1))
    if attest is not None:
        put("attest.json", attest_text(attest))
    return target


def print_summary(s):
    a, ps, reg, u9, cx, cl = (s[k] for k in ("agents", "ps", "registry", "u9", "codex", "claude"))
    yes = lambda b: "はい" if b else "いいえ"  # noqa: E731
    print("▶ claude %s・effort の列 %d（%s）" % (cl["version"] or "（無い）", len(cl["efforts"]), " ".join(cl["efforts"])))
    print("▶ 一覧（agents --json）: 行 %d（interactive %d・background %d・知らない種類 %d）・bad %d・ledger %d・重複 %d・所要 %.2f 秒・前後一致 %s（%d 回目）"
          % (a["rows"], a["interactive"], a["background"], a["unknown_kind"], a["bad"], a["ledger"], a["dups"],
             a["sec"], yes(a["consistent"]), a["attempts"]))
    print("  interactive のキー: %s" % " ".join(a["keys_interactive"]))
    print("  background のキー: %s" % " ".join(a["keys_background"]))
    print("  interactive は pid %s・uuid の sid %s・整数ミリ秒の startedAt %s・state を持つ %s／background が pid を持つ %s"
          % (yes(a["interactive_have_pid"]), yes(a["interactive_have_uuid_sid"]),
             yes(a["interactive_have_int_ms_started_at"]), yes(a["interactive_have_state"]), yes(a["background_have_pid"])))
    print("▶ ps の木: %d 本・expected_rows %d・差 %+d（行にだけ %d・木にだけ %d）・comm の列 %d 字・tmux の comm の basename が違う %s・lstart は %d 語"
          % (ps["procs"], ps["expected_rows"], ps["diff"], ps["only_rows"], ps["only_ps"], ps["comm_width"],
             yes(ps["tmux_comm_basename_differs"]), ps["lstart_tokens"]))
    print("▶ 登録簿: json %d/%d・procStart＝lstart %d・sessionId 一致 %d" % (reg["json"], reg["of"], reg["proc_start_equals_lstart"], reg["sid_equals_row"]))
    print("▶ 印の lsof（U9・使い捨ての印・lsof %s）: 開かれていない rc %s／stderr %s・無い rc %s／stderr %s・開いた rc %s・混在 rc %s で開いた物は出る %s・n は実の道筋 %s → %s"
          % (u9["lsof_version"], u9["unopened_mark_rc"], yes(u9["unopened_mark_stderr"]), u9["missing_mark_rc"],
             yes(u9["missing_mark_stderr"]), u9["opened_mark_rc"], u9["mixed_marks_rc"], yes(u9["mixed_marks_lists_opener"]),
             yes(u9["name_field_is_realpath"]), "形どおり" if u9["go"] else "違う"))
    print("▶ codex %s・models_cache %d 行（ultra の無い行 %d）・表（tools.json）の Codex %s 行のうち自己申告に無い %s・ultra の無い %s・本物の印 %d（開いている人 %d）"
          % (cx["version"] or "（無い）", cx["models"], cx["without_ultra"], cx["table_rows"], cx["table_rows_missing_in_cache"],
             cx["table_rows_without_ultra"], cx["thread_locks"], cx["thread_lock_holders"]))
    print("▶ 既定の設定: " + "・".join("%s %s" % (k.rsplit("/", 1)[-1], v) for k, v in s["config"].items()))
    v = s["verdict"]
    print(("✓ 形は契約どおり（rc 0）" if v["rc"] == 0 else "✗ rc %d: %s" % (v["rc"], "／".join(v["reasons"]))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--readonly", action="store_true", help="読み取りだけで形と数を確かめる")
    mode.add_argument("--capture", nargs="?", const="", metavar="DIR",
                      help="生の採取を DIR にだけ書く（既定は $TMPDIR 下の使い捨て・rc 0 の回は attest.json も）")
    parser.add_argument("--json", action="store_true", help="要約を JSON で出す")
    parser.add_argument("--write-attest", metavar="PATH", help="確かめた事実を PATH へ書く（rc 0 の回だけ）")
    parser.add_argument("--claude", help="claude の実体（既定は PATH から）")
    parser.add_argument("--codex", help="codex の実体（既定は PATH から）")
    parser.add_argument("--home", default=str(Path.home()), help="読む HOME（既定は今のユーザー）")
    args = parser.parse_args(argv)
    cap = collect(args)
    summary = summarize(cap)
    rc = summary["verdict"]["rc"]
    # 確かめた事実は rc 0 の回だけ（採取の attest.json も --write-attest も同じ中身）
    doc = attest_of(summary, cap["attested"]) if rc == 0 and (args.capture is not None or args.write_attest) else None
    if args.capture is not None:
        target = args.capture or tempfile.mkdtemp(prefix=CAPTURE_PREFIX, dir=os.environ.get("TMPDIR") or None)
        where = write_capture(cap, target, attest=doc)
        print("▶ 生の採取: %s（匿名化= python3 tools/capture_fixture.py --kind live <この道筋>・通ればその場で消える）" % where)
        if doc is None:
            print("✗ rc %d の回は採取に attest.json を書かない（capture_fixture.py --kind live はこの採取を断る）" % rc)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print_summary(summary)
    if args.write_attest:
        if doc is None:
            print("✗ rc %d の回は attest を書かない" % rc)
        else:
            Path(args.write_attest).write_text(attest_text(doc), encoding="utf-8")
            print("✓ attest を書いた: %s" % args.write_attest)
    return rc


if __name__ == "__main__":
    sys.exit(main())
