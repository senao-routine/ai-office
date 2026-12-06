#!/usr/bin/env python3
"""守りを一つ外したとき、指定の試験が赤になるかを調べる（Python 3.9 以降・Unix）。

python3 tools/mutation_check.py <表.json>… [--repo <根>] [--only M1,M2]
    [--check] [--no-baseline] [--json <木の外の結果.json>] [--timeout <秒>]

表の例
{"name":"入力の検査","run":[{"unittest":["tests.test_input"]}],"mutations":[
  {"id":"M1","title":"空の入力を通す","edits":[
    {"file":"input.py","old":"if not value:","new":"if False:"}],
   "expect":"AssertionError","timeout":60}]}

表の鍵は name・run（任意）・mutations。変異の鍵は id・title・edits と任意の
run・expect・timeout。run は変異の指定を優先し、省けば表から引き継ぐ。
run の各項には unittest（モジュール列。最初の失敗で止める）・node（node --test のファイル列）・
argv（シェルを介さない引数列）の一つを指定する。argv 内の {python} は実行中の
Python、{venv_py} は VENV_PY（未設定なら根の verify.local）に置き換える。
各項に "home":"real" を指定すると HOME だけ元の値を使う。既定は "temp"。
timeout は各コマンドの上限秒数（既定 600）。共通の前後検査には共有する上限の最大値を使う。

表の道筋は起動時の作業フォルダ基準、file は根（既定はこの道具の親の親）基準。
根の外へ出る道筋と、別の名前の中身まで変わるハードリンクを断る。
edits は記載順。old はその時点で一意の空でない字、new は異なる字（空も可）。
未知の鍵・重複する鍵や id を断る。--only を付けても全表を事前検査する。
unittest の名前（モジュール・クラス・メソッド）と node のファイルが今の木に在るかも事前検査で見る。
--check は事前検査まで。--no-baseline は変異前の試験だけを省く。
終了 0 は全件が期待した赤で前後の実施した試験が緑、1 は取り逃し、2 は前提や復元の異常。
--json は変異ごとの結果の配列（id・title・files・run・rc・red・sec・restored・
tail・result）。公開の門は木の全部を読むので、ホームの道筋を含みうる出力は木の外にだけ書く。

根ごとの排他と復旧用の控えは /tmp の所有者専用フォルダに置く。強制終了の後は
同じ根で起動すれば --check でも先に復旧する。元・変異のどちらとも違うファイルが
あれば、控えを残して全ファイルに触らず止まる。試験には信頼する表を使う。
"""
import argparse
import ast
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


class Problem(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Problem(message)


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"鍵が重複している: {key}")
        obj[key] = value
    return obj


def fields(obj, required, optional=()):
    require(isinstance(obj, dict), "項にはオブジェクトが要る")
    missing = set(required) - obj.keys()
    extra = obj.keys() - set(required) - set(optional)
    require(not missing and not extra, f"鍵が合わない（不足 {sorted(missing)}・未知 {sorted(extra)}）")


def sequence(value):
    require(isinstance(value, list) and value, "空でない配列が要る")
    return value


def string(value):
    require(isinstance(value, str) and value.strip(), "空でない文字列が要る")
    return value


def seconds(value):
    require(type(value) in (float, int) and math.isfinite(value) and value > 0, "秒数は有限の正の数にする")
    return value


def source_path(repo, name):
    rel = Path(string(name))
    require(not rel.is_absolute() and ".." not in rel.parts, f"根からの相対パスが要る: {rel}")
    path = (repo / rel).resolve(strict=True)
    require(path.is_relative_to(repo) and path.is_file(), f"根の中の普通のファイルが要る: {rel}")
    require(path.stat().st_nlink == 1, f"別の名前からも書き換わるファイルは使えない: {rel}")
    return path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def state_directory(repo):
    return Path("/tmp").resolve() / f"mutation-{os.getuid()}-{digest(os.fsencode(repo))}"


@contextmanager
def lock(repo):
    folder = state_directory(repo)
    folder.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "控えの置き場が所有者専用でない")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem("同じ根の検査がロックを使用中")
        require(os.path.samestat(info, folder.stat()), "ロックの置き場が替わった")
        work = folder / "work"
        if work.exists():
            shutil.rmtree(work)  # 強制終了した回の試験環境を片づける。
        work.mkdir()
        try:
            yield folder
        finally:
            shutil.rmtree(work)
            # 空のときだけロックを手放す直前に消す。復旧前の控えは残す。
            if not any(folder.iterdir()):
                folder.rmdir()
    finally:
        os.close(fd)


@dataclass
class Change:
    original: bytes
    mutated: bytes


def save_backup(repo, folder, changes):
    rows = []
    for path, edit in changes.items():
        rows.append(dict(file=str(path.relative_to(repo)), data=base64.b64encode(edit.original).decode("ascii"),
                         original=digest(edit.original), mutated=digest(edit.mutated)))
    stage = folder / "pending"
    with stage.open("w", encoding="utf-8") as handle:
        json.dump(rows, handle)
        handle.flush()
        os.fsync(handle.fileno())
    stage.replace(folder / "backup.json")


def restore_file(path, data):
    path.write_bytes(data)
    require(path.read_bytes() == data, f"元のバイト列に戻せなかった: {path.name}")


def recover(repo, folder):
    journal = folder / "backup.json"
    (folder / "pending").unlink(missing_ok=True)  # 公開前の控え。まだ変異を当てていない。
    if not journal.exists():
        return
    pending = {}
    for row in sequence(json.loads(journal.read_bytes(), object_pairs_hook=unique_keys)):
        fields(row, ("file", "data", "original", "mutated"))
        path = source_path(repo, row["file"])
        require(path == repo / row["file"], f"控えを取った後に道筋が変わった: {row['file']}")
        require(isinstance(row["data"], str) and all(isinstance(row[key], str) and
                re.fullmatch("[0-9a-f]{64}", row[key]) for key in ("original", "mutated")),
                f"控えの形式が壊れている: {row['file']}")
        data = base64.b64decode(row["data"], validate=True)
        require(digest(data) == row["original"], f"控えが壊れている: {row['file']}")
        current = digest(path.read_bytes())
        if current != row["original"]:
            require(current == row["mutated"],
                    f"控えと食い違う: {row['file']} 現在={current} 元={row['original']} 変異={row['mutated']}"
                    f"（元のバイト列は {journal} の data に base64 で残っている）")
            pending[path] = data
    for path, data in pending.items():
        restore_file(path, data)
        print(f"控えから復元した: {path.relative_to(repo)}")
    journal.unlink()


class Interrupt:
    def __init__(self):
        self.signum = None

    def record(self, signum, frame):
        # ファイルを書いている最中や子の起動直後に例外を割り込ませない。
        self.signum = signum

    def check(self):
        require(self.signum is None, f"シグナル {self.signum} で中断した")


def stop_group(proc):
    # 先頭の子が終了していても、同じ組の孫が生きている場合がある。
    try:
        end = time.monotonic() + 5
        sig = signal.SIGTERM
        while time.monotonic() < end:
            proc.poll()
            try:
                os.killpg(proc.pid, sig)
            except PermissionError:
                # macOS では終了途中の組への送信と存在確認が一時的に EPERM になる。
                # 消えたと決めず、猶予の中で同じ事をもう一度試す。
                pass
            else:
                sig = 0  # TERM が届いた後は、居なくなるのを見るだけ。
            time.sleep(0.05)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except PermissionError:
            pass  # 猶予の後も EPERM の組は、止められる相手が残っていない。
    except ProcessLookupError:
        pass
    finally:
        proc.wait()


def unittest_target(repo, name):
    """unittest の名前（モジュール〔.クラス〔.メソッド〕〕）が根の中に在るかを見る。在るなら何も返さず、無ければ Problem。
    モジュールは根からの道筋の .py（か __init__.py のあるフォルダ）・クラスとメソッドはそのファイルの中の定義（ast で読む・実行しない）。
    メソッドがクラスの中に無くても、同じファイルの別のクラス（混ぜ物）に在れば通す（ほかのファイルから継いだ物は見分けられない＝その形は断る）。"""
    parts = name.split(".")
    require(all(part.isidentifier() for part in parts), f"unittest の名前の形が違う: {name}")
    for i in range(len(parts), 0, -1):
        base = repo.joinpath(*parts[:i])
        source = base.with_suffix(".py") if base.with_suffix(".py").is_file() else base / "__init__.py"
        if source.is_file():
            rest = parts[i:]
            break
    else:
        raise Problem(f"unittest の名前のモジュールが根の中に無い: {name}")
    if not rest:
        return
    require(len(rest) <= 2, f"unittest の名前が長すぎる（モジュール.クラス.メソッドまで）: {name}")
    tree = ast.parse(source.read_bytes(), str(source.relative_to(repo)))
    tops = {node.name: node for node in tree.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}
    require(rest[0] in tops, f"unittest の名前のクラスがファイルに無い: {name}")
    if len(rest) == 2:
        def methods(node):
            return {item.name for item in getattr(node, "body", ()) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
        found = rest[1] in methods(tops[rest[0]]) or any(rest[1] in methods(node) for node in tops.values())
        require(found, f"unittest の名前のメソッドがファイルに無い: {name}")


def node_target(repo, name):
    """node --test に渡すファイルが根の中の普通のファイルかを見る。無ければ Problem。"""
    rel = Path(name)
    require(not rel.is_absolute() and ".." not in rel.parts and (repo / rel).is_file(),
            f"node --test のファイルが根の中に無い: {name}")


@dataclass(frozen=True)
class Command:
    argv: tuple
    home: str


@dataclass
class Outcome:
    rc: int
    timeout: bool
    output: str


class Runner:
    def __init__(self, repo, temp, interrupt):
        self.repo = repo
        self.temp = temp
        self.interrupt = interrupt
        self.venv = None

    def execute(self, cmd, limit):
        self.interrupt.check()
        with tempfile.TemporaryDirectory(dir=self.temp) as dirname, tempfile.TemporaryFile(dir=self.temp) as log:
            base = Path(dirname)
            cache, home = base / "cache", base / "home"
            cache.mkdir()
            home.mkdir()
            env = dict(os.environ, PYTHONPYCACHEPREFIX=str(cache), PYTHONDONTWRITEBYTECODE="1",
                       OFFICE_HOME=str(home), TMUX_TMPDIR=str(home), NO_COLOR="1", FORCE_COLOR="0")
            if cmd.home == "temp":
                env["HOME"] = str(home)
            for key in ("OFFICE_TMUX_BIN", "OFFICE_TMUX_DIR", "TMUX", "TMUX_PANE"):
                env.pop(key, None)
            proc = subprocess.Popen(cmd.argv, cwd=self.repo, env=env, start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            timed_out = False
            try:
                end = time.monotonic() + limit
                while proc.poll() is None:
                    self.interrupt.check()
                    left = end - time.monotonic()
                    if left <= 0:
                        timed_out = True
                        break
                    try:
                        proc.wait(timeout=min(0.1, left))
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                stop_group(proc)
            self.interrupt.check()
            log.seek(0)
            return Outcome(proc.returncode, timed_out, log.read().decode("utf-8", errors="replace"))

    def venv_python(self):
        if self.venv is None:
            value = os.environ.get("VENV_PY")
            if not value and (self.repo / "verify.local").is_file():
                script = '. ./verify.local >/dev/null 2>&1 && printf "%s" "$VENV_PY"'
                res = self.execute(Command(("bash", "-c", script), "real"), 10)
                require(not res.timeout and res.rc == 0, "verify.local から VENV_PY を読めない")
                value = res.output
            require(value, "{venv_py} に使う VENV_PY が無い")
            path = self.repo / Path(value).expanduser()
            require(path.is_file() and os.access(path, os.X_OK), "VENV_PY を実行できない")
            self.venv = str(path)
        return self.venv

    def commands(self, items):
        result = []
        for item in sequence(items):
            fields(item, (), ("unittest", "node", "argv", "home"))
            kinds = item.keys() & {"unittest", "node", "argv"}
            require(len(kinds) == 1, "run の項には命令を一つだけ指定する")
            kind = kinds.pop()
            home = item.get("home", "temp")
            require(home in ("temp", "real"), "home は temp または real にする")
            args = sequence(item[kind])
            require(all(isinstance(a, str) and "\0" not in a for a in args), "命令の引数には文字列が要る")
            if kind == "argv":
                string(args[0])
                prefix = []
                args = [a.replace("{python}", sys.executable) for a in args]
                if any("{venv_py}" in a for a in args):
                    args = [a.replace("{venv_py}", self.venv_python()) for a in args]
            else:
                for arg in args:
                    string(arg)
                    # 事前検査で、名指しした試験が今の木に在るかも見る（置き場所を間違えた名前を、回す前に見つける）
                    if kind == "unittest":
                        unittest_target(self.repo, arg)
                    elif not arg.startswith("-"):
                        node_target(self.repo, arg)
                prefix = [sys.executable, "-m", "unittest", "-f"] if kind == "unittest" else ["node", "--test"]
            result.append(Command(tuple(prefix + args), home))
        return result

    def syntax(self, path, data):
        if path.suffix == ".py":
            compile(data, str(path.relative_to(self.repo)), "exec")
        elif path.suffix == ".json":
            json.loads(data)
        elif path.suffix == ".sh" or (path.suffix in (".js", ".mjs") and shutil.which("node")):
            with tempfile.NamedTemporaryFile(suffix=path.suffix, dir=self.temp) as tmp:
                tmp.write(data)
                tmp.flush()
                args = ("bash", "-n") if path.suffix == ".sh" else ("node", "--check")
                res = self.execute(Command(args + (tmp.name,), "temp"), 30)
                require(not res.timeout and res.rc == 0, f"{path.name} の構文が壊れている\n{res.output}")


@dataclass
class Mutation:
    id: str
    title: str
    changes: dict
    run: list
    expect: object
    timeout: float


def load_plans(tables, runner, limit):
    plans = {}
    for table in tables:
        doc = json.loads(table.read_bytes(), object_pairs_hook=unique_keys)
        fields(doc, ("name", "mutations"), ("run",))
        string(doc["name"])
        default = runner.commands(doc["run"]) if "run" in doc else None
        for row in sequence(doc["mutations"]):
            fields(row, ("id", "title", "edits"), ("run", "expect", "timeout"))
            mid, title = string(row["id"]), string(row["title"])
            require(mid not in plans, f"id が重複している: {mid}")
            commands = runner.commands(row["run"]) if "run" in row else default
            require(commands, f"{mid} の run が無い")
            expect = None
            if "expect" in row:
                require(isinstance(row["expect"], str), f"{mid} の expect は正規表現の文字列にする")
                expect = re.compile(row["expect"])
            changes = {}
            for edit in sequence(row["edits"]):
                fields(edit, ("file", "old", "new"))
                path = source_path(runner.repo, edit["file"])
                old, new = edit["old"], edit["new"]
                require(isinstance(old, str) and old and isinstance(new, str) and old != new,
                        f"{mid} の old・new が使えない")
                if path not in changes:
                    original = path.read_bytes()
                    changes[path] = Change(original, original)
                change = changes[path]
                src = change.mutated.decode("utf-8")
                pos = src.find(old)
                require(pos >= 0 and src.find(old, pos + 1) == -1,
                        f"{mid}: {edit['file']} の old がちょうど 1 か所でない")
                change.mutated = src.replace(old, new, 1).encode("utf-8")
            for path, change in changes.items():
                runner.syntax(path, change.mutated)
            plans[mid] = Mutation(mid, title, changes, commands, expect, seconds(row.get("timeout", limit)))
    return plans


def baseline(runner, commands, label):
    for cmd, limit in commands.items():
        res = runner.execute(cmd, limit)
        if res.timeout or res.rc:
            print("\n".join(res.output.splitlines()[-8:]))
            why = "時間切れ" if res.timeout else f"rc={res.rc}"
            raise Problem(f"{label}の試験が緑に揃わない: {cmd.argv} {why}")
    print(f"{label}の試験 {len(commands)} 通りが緑", flush=True)


def mutate(plan, runner, folder, results):
    repo = runner.repo
    for path, change in plan.changes.items():
        current = source_path(repo, str(path.relative_to(repo)))
        require(current == path and path.read_bytes() == change.original, f"事前検査後に {path.name} が変わった")
    save_backup(repo, folder, plan.changes)
    row = dict(id=plan.id, title=plan.title, files=[str(p.relative_to(repo)) for p in plan.changes],
               run=[], rc=None, red=False, sec=0.0, restored=False, tail=[], result="中断")
    results.append(row)
    touched = []
    start = time.monotonic()
    verdict = "✗ 緑のまま"
    try:
        for path, change in plan.changes.items():
            runner.interrupt.check()
            touched.append(path)
            path.write_bytes(change.mutated)
        for cmd in plan.run:
            res = runner.execute(cmd, plan.timeout)
            tail = res.output.splitlines()[-8:]
            row["run"].append(dict(argv=list(cmd.argv), home=cmd.home, rc=res.rc, timeout=res.timeout, tail=tail))
            row.update(rc=res.rc, tail=tail)
            if res.timeout:
                verdict = "✗ 時間切れ"
            elif res.rc:
                verdict = "✓ 赤" if plan.expect is None or plan.expect.search(res.output) else "✗ 赤だが理由が違う"
            if res.timeout or res.rc:
                break
        row.update(red=verdict == "✓ 赤", result=verdict)
    finally:
        # 書き込み途中の失敗や、試験自身がさらに変えた部分も元のバイト列へ戻す。
        errors = []
        for path in touched:
            try:
                rel = str(path.relative_to(repo))
                require(source_path(repo, rel) == path, f"復元先の道筋が替わった: {rel}")
                restore_file(path, plan.changes[path].original)
            except (ValueError, OSError, RuntimeError) as exc:
                errors.append(str(exc))
        row["sec"] = round(time.monotonic() - start, 3)
        require(not errors, "復元できなかった: " + "、".join(errors))
        row["restored"] = True
        (folder / "backup.json").unlink()
    print(f"{verdict}  rc={row['rc']}  {row['sec']:.3f} 秒  {plan.id}  {plan.title}", flush=True)
    for line in row["tail"]:
        print("    " + line, flush=True)


def output_path(name, repo, folder):
    dest = name.resolve()
    lexical = Path(os.path.abspath(name))
    # 大文字小文字を区別しないボリュームでも根の別名を見落とさない。
    inside = any(p.is_dir() and p.samefile(repo) for p in (dest, *dest.parents, *lexical.parents))
    require(not inside, "公開の門は木の全部を読むので、ホームの道筋を含みうる結果は木の外に置く")
    require(not dest.is_relative_to(folder) and dest.parent.is_dir(), "結果の置き場が使えない")
    require(not dest.exists() or (dest.is_file() and dest.stat().st_nlink == 1), "結果には専用のファイルが要る")
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tables", type=Path, nargs="+")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--only")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_intermixed_args()
    interrupt = Interrupt()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt.record)
    try:
        repo = args.repo.resolve(strict=True)
        require(repo.is_dir(), "リポジトリの根がフォルダでない")
        require(not state_directory(repo).is_relative_to(repo), "リポジトリの外に一時フォルダが要る")
        with lock(repo) as folder:
            recover(repo, folder)
            if args.json:
                output_path(args.json, repo, folder)
            runner = Runner(repo, folder / "work", interrupt)
            plans = load_plans(args.tables, runner, seconds(args.timeout))
            if args.only is not None:
                ids = set(args.only.split(","))
                require(ids <= plans.keys(), f"見つからない id: {sorted(ids - plans.keys())}")
                plans = {mid: plan for mid, plan in plans.items() if mid in ids}
            interrupt.check()
            if args.check:
                print(f"事前検査を終えた（対象 {len(plans)} 件）")
                return 0
            commands = {}
            for plan in plans.values():
                for cmd in plan.run:
                    commands[cmd] = max(commands.get(cmd, 0), plan.timeout)
            if not args.no_baseline:
                baseline(runner, commands, "変異前")
            results = []
            try:
                for plan in plans.values():
                    mutate(plan, runner, folder, results)
            finally:
                if args.json and results:
                    out = output_path(args.json, repo, folder)
                    out.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            baseline(runner, commands, "復元後")
            red = sum(row["red"] for row in results)
            print(f"全 {len(results)} 件・赤 {red} 件・取り逃し {len(results) - red} 件・全件復元")
            interrupt.check()
            return int(red != len(results))
    except (ValueError, OSError, RuntimeError, SyntaxError, re.error, OverflowError) as exc:
        print(f"検査を止めた: {exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
