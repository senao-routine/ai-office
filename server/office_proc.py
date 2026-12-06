# -*- coding: utf-8 -*-
"""子を起こす共通の口（R144-M3-S1a・正本= docs/session-identity.md の 2 節）。

  run_capture(argv, timeout, env, limit=OUT_MAX) -> (rc, out, err, why)

- shell なし・stdin は DEVNULL・新しいセッション（子は自分の群の頭）。
- env は呼び手が渡した物だけ（None は空）＝親の環境を継がない＝鍵になりうる変数を渡さない。
- 上限時間つき。超えたら**自分が起こした子の群だけ**を SIGKILL で止める（子をまだ回収していない間だけ送る＝
  回収の後は pid と群の番号が別のプロセスへ回りうる・外の pid へ signal を送らない＝識別の掟 I4）。
- 標準出力は limit バイトまで（超えたら止めて too_big）。標準エラーは ERR_MAX バイトまで持ち、残りは読み捨てる。
- 例外を外へ出さない。why: ""＝最後まで走った（rc を見る）／"no_cli"＝起こせなかった（実体が無い・実行できない）／
  "timeout"／"too_big"／"error"＝読みの途中の失敗。rc は走り終えた子の終了コード（起こせなかったときは None）。

office_common には subprocess を入れない（ボスが office_common を import するため・正本の 4 節 #1）＝子を起こす口はここ。
"""
import os
import selectors
import signal
import subprocess
import time

OUT_MAX = 2 * 1024 * 1024
ERR_MAX = 64 * 1024
DEFAULT_TIMEOUT = 5.0                     # 上限時間が読めないときの値
_CHUNK = 65536
_REAP_WAIT = 2.0


def _stop_group(proc):
    """自分の子の群だけを止める。回収済み（returncode がある）なら何も送らない。"""
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _drain(proc, deadline, limit):
    """標準出力と標準エラーを締め切りまで読む → (out, err, why)。"""
    out, err, why = bytearray(), bytearray(), ""
    sel = selectors.DefaultSelector()
    try:
        sel.register(proc.stdout, selectors.EVENT_READ, "out")
        sel.register(proc.stderr, selectors.EVENT_READ, "err")
        while sel.get_map() and not why:
            left = deadline - time.monotonic()
            if left <= 0:
                why = "timeout"
                break
            for key, _ in sel.select(left):
                try:
                    chunk = os.read(key.fd, _CHUNK)
                except OSError:
                    chunk = b""
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "out":
                    out += chunk
                    if len(out) > limit:
                        why = "too_big"
                        break
                elif len(err) < ERR_MAX:
                    err += chunk[:ERR_MAX - len(err)]
    finally:
        sel.close()
    return out, err, why


def run_capture(argv, timeout, env, limit=OUT_MAX, cwd=None):
    """子を 1 本起こして (rc, out, err, why) を返す（out・err は bytes）。例外は外へ出さない。cwd＝子の作業フォルダ（省略は今の場所・
    無いフォルダは no_cli）。"""
    t0 = time.monotonic()
    try:
        span = max(0.0, float(timeout))
    except (TypeError, ValueError):
        span = DEFAULT_TIMEOUT
    limit = limit if type(limit) is int and limit > 0 else OUT_MAX
    try:
        args = [str(a) for a in argv]
        if not args or not args[0]:
            return None, b"", b"", "no_cli"
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=dict(env or {}), shell=False, start_new_session=True, close_fds=True,
                                cwd=cwd if isinstance(cwd, str) and cwd else None)
    except (OSError, ValueError, TypeError):
        return None, b"", b"", "no_cli"
    deadline = t0 + span
    out, err, why = b"", b"", ""
    try:
        out, err, why = _drain(proc, deadline, limit)
        if not why:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                why = "timeout"
    except Exception:                     # noqa: BLE001 - 子の読みの失敗は値で返す
        why = why or "error"
    finally:
        if why:
            _stop_group(proc)
        try:
            proc.wait(timeout=_REAP_WAIT)
        except (subprocess.TimeoutExpired, OSError):
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, AttributeError):
                pass
    return proc.returncode, bytes(out), bytes(err), why
