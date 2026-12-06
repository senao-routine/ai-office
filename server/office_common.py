"""Shared local file I/O for the office server and status board.

Both services coordinate updates to shared files and read growing transcripts.
Keeping locking and incremental offsets here avoids fixes drifting between the
services, while separate tail readers preserve their different line-boundary
and decoding rules; transcript-specific decisions stay with the caller.
"""
import errno
import fcntl
import json
import os
import stat
import tempfile
import time
from pathlib import Path


# 質問の上限（R112-H の掲示の questions・R126 の出勤の口の相談が同じ値を使う）。承認フック
# hooks/office-approval-wait.sh も同じ値で切る（hooks/ は配布先で単独に動くので import せず数字で持つ）。
ASK_Q_MAX, ASK_Q_LEN, ASK_OPT_MAX, ASK_OPT_LEN = 8, 200, 4, 40


def config_shape_ok(config):
    """office_config.json の形の決まり（1 か所・走査の道 office_server._scan_config と一覧の projects_index が共有）:
    根が辞書・projects は無いか辞書・その鍵は文字列・値は辞書。崩れていれば False（どちらの読み手も「読めない」と同じ扱い）。"""
    if not isinstance(config, dict):
        return False
    projects = config.get("projects", {})
    return isinstance(projects, dict) and all(isinstance(k, str) and isinstance(v, dict) for k, v in projects.items())


def model_settings(model, effort):
    """項目ごとに長さと UTF-8 を検証し、有効な設定だけを返す。"""
    settings = {}
    for key, value, limit in (("model", model, 128), ("effort", effort, 32)):
        if not isinstance(value, str) or len(value) > limit:
            continue
        value = value.strip()
        if value:
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                continue
            settings[key] = value
    return settings


def _open_lockfile(lockpath):
    """ロックのファイルを 0600 で開く（無ければ作る・中身は空のまま＝切り詰めない）。
    前の版が作った緩い権限（0644 など）も、ここで開くたびに締める（R142-S2a・ロックを握れるのは本人だけ）。
    開き方は受信箱の hook（hooks/office-inbox-wait.sh の hold_lock）と同じ（R142-S2a の見直し M5・M7）:
    リンクは辿らない（O_NOFOLLOW＝リンク先を開いて権限を変えない）・読み手のいない FIFO で止まらない（O_NONBLOCK＝
    ENXIO ですぐ失敗）・開けても通常のファイルでなければ閉じて OSError（fchmod もしない）。
    通常のファイルでは O_NONBLOCK は何も変えない（flock の待つ・待たないは LOCK_NB だけで決まる）。"""
    fd = os.open(lockpath, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "lock file is not a regular file")
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "w", encoding="utf-8")


class file_flock:
    """Lock <target>.lock exclusively; acquire any thread lock before this lock."""

    def __init__(self, target):
        target = Path(target)
        self._lockpath = target.with_name(target.name + ".lock")

    def __enter__(self):
        self._lockpath.parent.mkdir(parents=True, exist_ok=True)
        self._f = _open_lockfile(self._lockpath)
        try:
            fcntl.flock(self._f, fcntl.LOCK_EX)
        except BaseException:
            self._f.close()
            raise
        return self._f

    def __exit__(self, *exc):
        try:
            fcntl.flock(self._f, fcntl.LOCK_UN)
        finally:
            self._f.close()


class try_flock(file_flock):
    """file_flock と同じ <target>.lock を、待ち続けずに取る（tries 回・wait 秒おき）。

    `with try_flock(p) as got:` の got は取れている間だけ真（偽なら「消さない」「断る」など安全な側で進む）。
    止まってはいけない呼び手（受信箱の書き手＝約 3 秒まで・受信箱を消す掃除・hook と同じ作法）のため。
    """

    def __init__(self, target, tries=8, wait=0.05):
        super().__init__(target)
        self._tries, self._wait, self._got = max(1, int(tries)), float(wait), False

    def __enter__(self):
        self._lockpath.parent.mkdir(parents=True, exist_ok=True)
        self._f = _open_lockfile(self._lockpath)
        for i in range(self._tries):
            try:
                fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._got = True
                return True
            except OSError:
                if i + 1 < self._tries:
                    time.sleep(self._wait)
        return False

    def __exit__(self, *exc):
        try:
            if self._got:
                fcntl.flock(self._f, fcntl.LOCK_UN)
        finally:
            self._got = False
            self._f.close()


def tail_lines(path, nbytes=80_000, *, preserve_invalid=False):
    """Use the historical window rule, optionally preserving bad bytes via surrogateescape."""
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - nbytes))
            data = f.read()
        try:
            text = data.decode("utf-8", errors="strict" if preserve_invalid else "ignore")
        except UnicodeDecodeError:
            # Keep the historical single-line exception even if trailing bad bytes look like another line.
            drop_first = size > nbytes and len(data.decode("utf-8", errors="ignore").splitlines()) > 1
            lines = data.decode("utf-8", errors="surrogateescape").splitlines()
            return lines[1:] if drop_first else lines
        lines = text.splitlines()
        return lines[1:] if size > nbytes and len(lines) > 1 else lines
    except OSError:
        return []


def tail_lines_exact(path, nbytes, *, boundary_in_window=False):
    """Read to the opened file's observed end. Optionally count the boundary byte in nbytes."""
    with Path(path).open("rb", buffering=0) as f:
        if nbytes <= 0:
            return []
        size = os.fstat(f.fileno()).st_size
        start = max(0, size - nbytes)
        previous = b"\n"
        if start:
            if boundary_in_window:
                start += 1
            f.seek(start - 1)
            previous = f.read(1)
        data = f.read(size - start)
    if start and previous != b"\n":
        newline = data.find(b"\n")
        if newline < 0:
            return []
        data = data[newline + 1:]
    return data.splitlines()


class IncrementalTail:
    """Read complete UTF-8 lines, retaining byte offsets separately for each key.

    The first window (also after truncation) discards its first line if it starts
    after byte zero. A hold_last(line) callback may defer the last complete line.
    offsets is shared with legacy callers; state(key) returns its live entry.
    """

    def __init__(self, initial_bytes):
        self.initial_bytes = initial_bytes
        self.offsets = {}
        self._skip_first = set()
        self._sizes = {}

    def state(self, key):
        return self.offsets.get(key)

    def drop(self, key):
        self.offsets.pop(key, None)
        self._skip_first.discard(key)
        self._sizes.pop(key, None)

    def read(self, path, key, now=None, hold_last=None):
        try:
            size = Path(path).stat().st_size
        except OSError:
            return []
        state = self.state(key)
        reset = (state is None or not 0 <= state["offset"] <= size
                 or size < self._sizes.get(key, size))
        start = max(0, size - self.initial_bytes) if reset else state["offset"]
        skip_first = start > 0 if reset else key in self._skip_first
        if not reset and start >= size:
            if now is not None:
                state["seen"] = now
            return []
        try:
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return []
        self._sizes[key] = size
        consumed = data.rfind(b"\n") + 1
        chunk = data[:consumed]
        if skip_first and chunk:
            chunk = chunk[chunk.find(b"\n") + 1:]
            skip_first = False
        lines = chunk.decode("utf-8", errors="ignore").splitlines()
        if lines and hold_last is not None and hold_last(lines[-1]):
            # Count source bytes, including CRLF and any undecodable bytes.
            last_start = chunk.rfind(b"\n", 0, len(chunk) - 1) + 1
            consumed -= len(chunk) - last_start
            lines = lines[:-1]
        self.offsets[key] = {
            "offset": start + consumed,
            "seen": now if now is not None else 0.0,
        }
        if skip_first:
            self._skip_first.add(key)
        else:
            self._skip_first.discard(key)
        return lines


def atomic_write_json(path, obj, mode=0o600):
    """Replace a JSON file atomically, with the requested permissions."""
    path = Path(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump(obj, f, ensure_ascii=False)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
