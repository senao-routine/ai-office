#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公開物に私的な名前を出さない門（R144-M3-S0a・正本= docs/session-identity.md の「公開物の門」）。

公開リポに入るファイル（git の追跡物と、まだ追跡していない新しいファイル。.gitignore の物と
tools/_publish_excludes.sh の EXCLUDES は除く）の語を、語の SHA-256 の先頭 16 桁の表と照合する。
表= tests/private_terms.sha256（平文は置かない＝relay/deploy.sh の公開前の門と同じ流儀）。
禁止語リストの検査は、そのリストにある語しか見ない＝緑でも私的な名前については何も言わない。この門がその穴を受ける。

  python3 tools/private_terms.py check             照合する（当たれば件数と file:line だけを出して rc 1・語は出さない）
  python3 tools/private_terms.py add < 語の一覧      標準入力の語（1 行 1 語）を表に足す（平文はどこにも書かない）
  python3 tools/private_terms.py add                端末から 1 語ずつ（画面に出さない・空行で終わる）

語の照合（大小と全角半角は無視＝NFKC のあと小文字）:
  - 連なり（英数・_・-・. と日本語の字）を語の候補にする: 連なり全体／. で割った部分／._- と字の種類の境目で割った部分
    （例 a_b.py なら a_b.py・a_b・py・a・b）。日本語の字に挟まれた英数の名前（「目視・a_b.py」）も同じく語として拾う。
    英数の語は語として当たる（部分には当たらない＝works は frameworks に当たらない）。
  - 日本語の字を含む語は、表に字数を添えて持ち（`<hash> <字数>`）、日本語の字を含む連なりの中の同じ字数の部分にも当たる
    （日本語は語の切れ目が無いため。字数は add が付ける）。
"""
import argparse
import getpass
import hashlib
import os
import re
import subprocess
import sys
import unicodedata
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "tests" / "private_terms.sha256"
_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿"
RUN_RE = re.compile("[0-9a-z_.\\-À-ɏ" + _CJK + "]+")
CJK_RE = re.compile("[" + _CJK + "]")
LINE_RE = re.compile(r"\A([0-9a-f]{16})(?:[ \t]+([1-9][0-9]?))?\Z")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".wrangler", ".venv", "artifacts", "logs", "dist"}
MAX_BYTES = 8 * 1024 * 1024
Table = namedtuple("Table", "tokens subs entries malformed")


def normalize(text):
    return unicodedata.normalize("NFKC", str(text)).lower()


def digest(term):
    return hashlib.sha256(term.encode("utf-8")).hexdigest()[:16]


def entry(term):
    """1 語 → 表の 1 行（平文を返さない）。日本語の字を含む語は字数を添える。対象外の字を含む語は None。"""
    term = normalize(term).strip().strip("._-")
    if not term or not RUN_RE.fullmatch(term):
        return None
    return digest(term) + (" %d" % len(term) if CJK_RE.search(term) else "")


def load_table(path=TABLE):
    tokens, subs, entries, malformed = set(), {}, 0, 0
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = LINE_RE.match(line)
        if not m:
            malformed += 1
            continue
        entries += 1
        tokens.add(m.group(1))
        if m.group(2):
            subs.setdefault(int(m.group(2)), set()).add(m.group(1))
    return Table(frozenset(tokens), {n: frozenset(s) for n, s in subs.items()}, entries, malformed)


def _pieces(run):
    run = run.strip("._-")
    out = {run}
    for part in run.split("."):
        out.add(part.strip("_-"))
    for atom in re.split(r"[._\-]+", run):
        out.add(atom)
        out.update(re.findall(r"[0-9a-z]+|[^0-9a-z]+", atom))
    return out


def candidates(run):
    out = _pieces(run)
    if CJK_RE.search(run):          # 日本語の字に挟まれた英数の名前（「目視・a_b.py を」）も 1 つの語として拾う
        for sub in re.findall(r"[0-9a-z_.\-]+", run):
            out |= _pieces(sub)
    out.discard("")
    return out


def _run_hits(run, table, cache):
    hit = cache.get(run)
    if hit is None:
        hit = any(digest(c) in table.tokens for c in candidates(run))
        if not hit and table.subs and CJK_RE.search(run):
            hit = any(digest(run[i:i + n]) in hashes
                      for n, hashes in table.subs.items() for i in range(0, len(run) - n + 1))
        cache[run] = hit
    return hit


def publish_excludes(root=ROOT):
    """tools/_publish_excludes.sh の EXCLUDES（公開物から落とす物）を読む。"""
    try:
        text = (Path(root) / "tools" / "_publish_excludes.sh").read_text(encoding="utf-8")
    except OSError:
        return ()
    m = re.search(r"^EXCLUDES=\((.*?)^\)", text, re.S | re.M)
    return tuple(re.findall(r'^\s*"([^"]+)"', m.group(1), re.M)) if m else ()


def _git(root, *args):
    """git の出力（失敗は None・rev-parse の失敗は ""）。"""
    try:
        out = subprocess.run(["git", "-C", str(root), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "" if args[0] == "rev-parse" else None
    if out.returncode != 0:
        return "" if args[0] == "rev-parse" else None
    return out.stdout.decode("utf-8", "surrogateescape")


def _excluded(rel, excludes):
    return any(rel == e or rel.startswith(e.rstrip("/") + "/") for e in excludes)


def public_files(root=ROOT):
    """公開リポに入るファイルの相対パス（git の追跡物＋.gitignore に無い新しいファイル − EXCLUDES）。"""
    root = Path(root)
    excludes = publish_excludes(root)
    names = None
    if _git(root, "rev-parse", "--show-toplevel").strip() == str(root.resolve()):
        listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        names = [n for n in listed.split("\0") if n] if listed is not None else None
    if names is None:                   # git の頂でない木（展開した配布物・一時の木）は歩いて拾う
        names = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                names.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted({n for n in names if not _excluded(n, excludes) and (root / n).is_file()})


def _text(path):
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def scan(root=ROOT, table=None, files=None):
    """表の語が当たった (相対パス, 行番号) の並び。表が空なら何も読まない。"""
    table = table if table is not None else load_table()
    if not table.tokens:
        return []
    root = Path(root)
    cache, hits = {}, []
    for rel in files if files is not None else public_files(root):
        text = _text(root / rel)
        if text is None:
            continue
        low = normalize(text)
        if not any(_run_hits(run, table, cache) for run in set(RUN_RE.findall(low))):
            continue
        for number, line in enumerate(low.splitlines(), 1):   # 当たったファイルだけ行を数え直す
            if any(_run_hits(run, table, cache) for run in RUN_RE.findall(line)):
                hits.append((rel, number))
    return hits


def format_hits(hits):
    """件数と file:line だけ（語は出さない）。"""
    if not hits:
        return "0 件"
    return "%d 件（語は出さない）: %s" % (len(hits), ", ".join("%s:%d" % h for h in hits))


def _read_terms():
    if sys.stdin.isatty():
        terms = []
        while True:
            term = getpass.getpass("語（画面に出ない・空で終わる）: ")
            if not term.strip():
                return terms
            terms.append(term)
    return [line for line in sys.stdin.read().splitlines() if line.strip()]


def cmd_add(args):
    path = Path(args.table)
    have = set()
    try:
        have = {line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()}
    except OSError:
        pass
    added, dup, bad, short = [], 0, 0, 0
    for term in _read_terms():
        row = entry(term)
        if row is None:
            bad += 1
        elif row in have or row in added:
            dup += 1
        else:
            added.append(row)
            if not CJK_RE.search(normalize(term)) and len(normalize(term).strip()) < 5:
                short += 1
    if added:
        new = not path.exists()
        with open(path, "a", encoding="utf-8") as fh:
            if new:
                fh.write("# 公開物に出さない私的な語の SHA-256（NFKC・小文字）の先頭 16 桁。平文は置かない。\n"
                         "# 足す= python3 tools/private_terms.py add < 語の一覧（1 行 1 語）・照合= tests/test_private_terms.py\n")
            for row in added:
                fh.write(row + "\n")
    print("%d 語を足した（重複 %d・対象外の字〔空白・/ など〕を含む %d）" % (len(added), dup, bad))
    if short:
        print("⚠ 5 字未満の英数の語が %d 個（一般の語と重なると誤検知が増える）" % short)
    return 0


def cmd_check(args):
    table = load_table(args.table)
    if table.malformed:
        print("✗ 表に読めない行が %d 行（`<16 桁> [字数]` だけを置く）" % table.malformed)
        return 1
    hits = scan(args.root, table)
    if hits:
        print("✗ 公開物に表の語: " + format_hits(hits))
        return 1
    print("✓ 公開物に表の語は 0 件（表 %d 語）" % table.entries)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="語を表に足す（標準入力・平文は書かない）")
    add.add_argument("--table", default=str(TABLE))
    check = sub.add_parser("check", help="公開物を照合する")
    check.add_argument("--table", default=str(TABLE))
    check.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    return cmd_add(args) if args.cmd == "add" else cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
