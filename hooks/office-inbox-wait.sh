#!/bin/bash
# AIオフィス「指示ポスト」受信フック（グローバル Stop hook・asyncRewake）
#
# 仕組み: 各セッションのターン終了時に起動し、~/.claude/office_inbox/<session_id>.json を
# 最長12時間ポーリング。AIオフィス(localhost:4780)から指示が投函されたら、その内容を
# 出力して exit 2 → asyncRewake がセッションを起こし、指示がモデルに届く。
# - 同一セッションで新しいターンが終わると新インスタンスが立ち、古い方は自動退場（pidfile）
# - 失敗・タイムアウトは常に exit 0（セッションを邪魔しない）
# - R142-S2a: 受信箱は追記の形（items＝投函の順）。領収の無い・期限内の items を、先頭から 4000 字までずつ配る
#   （残りは受信箱に残し、起きた会話の次のターンの終わりに立つ hook が配る）。
#   形と掟の正本= .claude/rules/hooks.md（書き手= server/office_server.py の _post_inbox）
set -u
# 起動の環境から errexit（SHELLOPTS=errexit）を継いでも、失敗は必ず exit 0 の側（下の read -d '' は EOF で 1 を返す）。
# noclobber を継いでも、pidfile（世代交代の印）を書き換えられる（書けないと、この hook は最初の周で退場して配らない）。
set +e +C
# R97-A: python の解決を 1 本化する（従来は /usr/bin/python3 固定・/usr/bin/env python3・python3 の 3 通り混在）。
# `/usr/bin/python3` は Xcode CLT が無い Mac では実体が無く、この hook は**無出力 exit 0** で終わっていた
# ＝「❗は出るのに答えても届かない」がログも無しに起きる（2026-09-17 の棚卸し）。
# 探索結果はキャッシュする（office-event.sh は毎ツール呼び出しで走る＝python の起動を増やさない）。
OFFICE_PY=""
OFFICE_PY_CACHE="${OFFICE_HOME:-$HOME}/.claude/.office_python"
if [ -s "$OFFICE_PY_CACHE" ]; then
  OFFICE_PY=$(cat "$OFFICE_PY_CACHE" 2>/dev/null || true)
  [ -n "$OFFICE_PY" ] && [ -x "$OFFICE_PY" ] || OFFICE_PY=""
fi
if [ -z "$OFFICE_PY" ]; then
  for OFFICE_PY_CAND in /usr/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
    [ -n "$OFFICE_PY_CAND" ] && [ -x "$OFFICE_PY_CAND" ] || continue
    "$OFFICE_PY_CAND" -I -c 'import json,sys' >/dev/null 2>&1 || continue
    OFFICE_PY="$OFFICE_PY_CAND"
    mkdir -p "${OFFICE_PY_CACHE%/*}" 2>/dev/null || true
    printf '%s' "$OFFICE_PY" 2>/dev/null > "$OFFICE_PY_CACHE" || true
    break
  done
fi
if [ -z "$OFFICE_PY" ]; then
  # 黙って消えない。オフィス側が「なぜ届かないか」を言えるように 1 行だけ残す（本文は書かない）。
  OFFICE_EVD="${OFFICE_HOME:-$HOME}/.claude/office_events"
  mkdir -p "$OFFICE_EVD" 2>/dev/null || true
  { printf '{"t":%s,"kind":"hook_no_python"}\n' "$(date +%s 2>/dev/null || echo 0)" >> "$OFFICE_EVD/hook_errors.jsonl"; } 2>/dev/null || true
  exit 0
fi
IN=$(cat 2>/dev/null || true)
SID=$(printf '%s' "$IN" | "$OFFICE_PY" -I -c 'import json,sys
try: print(json.load(sys.stdin).get("session_id",""))
except Exception: print("")' 2>/dev/null)
case "$SID" in *[!a-zA-Z0-9-]*|"") exit 0;; esac

DIR="${OFFICE_HOME:-$HOME}/.claude/office_inbox"
mkdir -p "$DIR"
MSGF="$DIR/$SID.json"
PIDF="$DIR/.$SID.pid"
echo $$ > "$PIDF"

# R142-S2a: 配る 1 回分。終了コード 2＝出力した（この hook も exit 2）／ほか＝配る物が無かった・失敗・ロックが取れない＝待機を続ける。
# ★全部の段を書き手（office_server の _post_inbox）と同じロック（_inbox.lock）の中で行う: 最初にロックを取り（待ち続けない＝
#   50ms おきに 8 回まで）、その中で「開く→fstat→読む→配る物を選ぶ→出力→領収を書く→（出し切ったら）同一性を確かめて消す」、
#   最後に放す。ロックが取れなければ何も読まず何も出さずに次の周へ（同じ会話に hook が 2 本いる瞬間に、片方が出力して領収を
#   書く前にもう片方が同じ指示を拾う二重配達を塞ぐ）。ロックの開き方は書き手（office_common._open_lockfile）と同じ＝リンクは
#   辿らない・読み手のいない FIFO で止まらない（O_NONBLOCK）・通常のファイルでなければ取れなかった扱い。
# ★1 回に出すのは、配る物の先頭から本文を "\n\n" でつないだ長さが 4000 字に収まる所まで（最低 1 通＝4000 字を超える 1 通は
#   それだけ）。残りがあれば最後に「（続きの N 件は、この返事の後に届きます）」を足し、受信箱は消さない（残りは、起きた会話の
#   次のターンの終わりに立つ hook が配る）。領収はその回に出した物だけ。全部を出し切ったときだけ同一性を確かめて消す。
#   領収のフォルダが使えない（フォルダでない・書けない）ときは分けずに全部を出して消す（領収なしで残すと同じ物を配り続ける）。
# ★順序は「読む→出力→領収→消す」。出力の後・領収の前に殺されたら、次の周か次のターンで配り直す（at-least-once・
#   ロックはプロセスが死ねば外れる）。領収（.delivered/<id>・空のファイル）のある id は二度配らない。
#   出力した回は片づけを待たずに os._exit(2) で終える（領収の後・exit 2 を返す前に殺される窓を縮める）。
# ★消すのは、読んだ fd の fstat と今のファイルが同じ（inode・更新時刻・大きさ）ときだけ（ロックを取らない古い版の書き手が
#   いる間の保険＝違えば上書きされた新しいファイル＝消さない）。
# ★配る物が無い（全部が領収済み・期限切れ・空・壊れ）ファイルも、同じ確かめの上で消して待機を続ける（無限ループにしない）。
# items の無い古い形（前の版の書き手）は今までどおり `text` を配る（id は書き手と同じ式＝写された後も二重に出ない）。
read -r -d '' DELIVER <<'PYEOF' || true
import errno, hashlib, json, os, re, stat, sys, time

P = sys.argv[1]
D = os.path.dirname(P)
RD = os.path.join(D, ".delivered")
ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
READ_MAX = 1 << 20
DELIVER_MAX = 4000      # 1 回に渡す本文の上限（"\n\n" でつないだ長さ・書き手の 1 通の上限 INBOX_TEXT_MAX と同じ値）
HEAD = "📨 AIオフィス（ユーザー）からの指示: "
MORE = "（続きの %d 件は、この返事の後に届きます）"
SAID = [False]


def same(a, b):
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns)


def hold_lock():
    """書き手と同じロックを取る（待ち続けない＝50ms おきに 8 回まで）。→ ロックの fd／取れなければ None。
    開き方は書き手と同じ: リンクは辿らない・読み手のいない FIFO で止まらない（O_NONBLOCK）・通常のファイルでなければ取れない扱い。"""
    try:
        import fcntl
        lk = os.open(os.path.join(D, "_inbox.lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except Exception:
        return None
    try:
        regular = stat.S_ISREG(os.fstat(lk).st_mode)
    except Exception:
        regular = False
    if not regular:
        os.close(lk)
        return None
    for i in range(8):
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lk
        except OSError:
            if i < 7:
                time.sleep(0.05)
    os.close(lk)
    return None


def drop(st0):
    """読んだときと同じファイルのときだけ消す。ロックは main が握っている（取り直さない＝同じプロセスの別の fd で
    取り直すと自分と衝突する）。"""
    try:
        if same(st0, os.lstat(P)):
            os.unlink(P)
    except OSError:
        pass


def legacy_id(doc):
    raw = json.dumps([doc.get("ts"), doc.get("text")], ensure_ascii=True)
    return "l" + hashlib.sha256(raw.encode("ascii")).hexdigest()[:31]


def pick(doc, now):
    """配る物 [(id, 本文)]（投函の順）。領収済み・期限切れ（item ごとの ts と ttl）・形の違う item は落とす。"""
    ttl = float(doc.get("ttl") or 0)
    top = float(doc.get("ts") or 0)
    rows = doc.get("items")
    if not isinstance(rows, list):
        rows = [{"id": legacy_id(doc), "text": doc.get("text"), "ts": top}]
    out, seen = [], set()
    for it in rows:
        try:
            iid, txt = it.get("id"), it.get("text")
            ts = float(it.get("ts") or 0) or top
        except Exception:
            continue
        if not (isinstance(iid, str) and ID_RE.fullmatch(iid) and isinstance(txt, str) and txt.strip()) or iid in seen:
            continue
        seen.add(iid)
        if (ttl > 0 and ts > 0 and now - ts > ttl) or os.path.lexists(os.path.join(RD, iid)):
            continue
        out.append((iid, txt))
    return out


def take(out):
    """この回に出す数: 先頭から、本文を "\\n\\n" でつないだ長さが DELIVER_MAX に収まる所まで（最低 1 通）。"""
    n = total = 0
    for _, txt in out:
        add = len(txt) + (2 if n else 0)
        if n and total + add > DELIVER_MAX:
            break
        n += 1
        total += add
    return n


def receipts_ready():
    """領収のフォルダ（0700）を用意する。→ 使えるか（フォルダでない・作れない・書けない＝偽＝この回は分けずに全部を出して消す）。"""
    try:
        os.mkdir(RD, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        if not stat.S_ISDIR(os.lstat(RD).st_mode):
            return False
    except OSError:
        return False
    try:
        os.chmod(RD, 0o700)
    except OSError:
        pass
    try:                                # 本当に作れるかを試す（ディスクの満杯・入出力の失敗は os.access では見えない）
        probe = os.path.join(RD, ".probe-%d" % os.getpid())
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
        os.unlink(probe)
    except OSError:
        return False
    return True


def receipts(out):
    """出した物だけの領収（空のファイル・0600）。receipts_ready() が真のときだけ呼ぶ（フォルダと確かめた後）。
    FIFO などが置かれていても止まらない（O_NONBLOCK）。"""
    for iid, _ in out:
        try:
            os.close(os.open(os.path.join(RD, iid), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
        except OSError:
            pass


def main():
    lk = hold_lock()
    if lk is None:
        return 0                        # 取れない＝何も読まず何も出さない（次の周に回す）
    try:
        return deliver()
    finally:
        os.close(lk)                    # 閉じればロックも外れる（殺されたときもカーネルが外す）


def deliver():
    """ロックの中で: 開く→fstat→読む→配る物を選ぶ→この回の分（先頭から 4000 字まで）を出力→その分の領収→
    （全部を出し切ったときだけ）同一性を確かめて消す。"""
    try:
        fd = os.open(P, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        if e.errno == errno.ELOOP:      # リンクは辿らない＝壊れと同じ扱いで消す
            drop(os.lstat(P))
        return 0
    try:
        st0 = os.fstat(fd)
        out = []
        if stat.S_ISREG(st0.st_mode) and st0.st_size <= READ_MAX:
            try:
                raw = b""
                while len(raw) <= READ_MAX:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    raw += chunk
                doc = json.loads(raw.decode("utf-8")) if len(raw) <= READ_MAX else None
                out = pick(doc, time.time()) if isinstance(doc, dict) else []
            except Exception:
                out = []
        if not out:
            drop(st0)
            return 0
        # この回の分。領収のフォルダが使えなければ分けない（領収なしで残すと、次の回も同じ物を配り続ける）
        ready = receipts_ready()
        k = take(out) if ready else len(out)
        batch, rest = out[:k], out[k:]
        n = len(batch)
        if n == 1:
            msg = HEAD + batch[0][1]
        else:
            msg = HEAD + "%d 件（送った順）\n" % n + "\n\n".join(
                "[%d/%d] %s" % (i + 1, n, txt) for i, (_, txt) in enumerate(batch))
        if rest:
            msg += "\n\n" + MORE % len(rest)
        try:
            sys.stdout.buffer.write((msg + "\n").encode("utf-8", "replace"))
            sys.stdout.flush()
        except Exception:
            return 0                    # 出せなかった＝領収も書かず消さない
        SAID[0] = True
        try:
            hold = float(os.environ.get("OFFICE_INBOX_TEST_HOLD_MS") or 0)   # テストの注入口（出力の後・領収の前に待つ）
            if hold > 0:
                time.sleep(min(hold, 60000.0) / 1000.0)
        except Exception:
            pass
        try:
            if ready:                   # フォルダでない（リンクなど）ときは書かない（リンクの先に書かない）
                receipts(batch)         # 領収はこの回に出した物だけ
        except Exception:
            pass
        if not rest:
            drop(st0)                   # 出し切ったときだけ消す（残りがあれば残す＝次のターンの終わりの hook が配る）
        return 2
    finally:
        os.close(fd)


try:
    rc = main()
except Exception:
    rc = 2 if SAID[0] else 0            # 出力した後の失敗でも「出力した」で終える＝同じ周で二重に出さない
if rc == 2:
    # 出力した回は片づけを待たずに終える（領収を書いた後・exit 2 を返す前に殺される窓を縮める）。
    # ロックと fd はプロセスの終了でカーネルが閉じる。
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(2)
sys.exit(rc)
PYEOF

# R86-D: 既定 5秒 × 8640 = **12時間**（旧 1440=2時間）。実測で「離席→次に指示を出すまで」の
# 間隔は2時間窓では79%しかカバーできず、12時間で92.5%（24時間でも+4%で割に合わない）。
# ★不変条件: settings.json の hook timeout > LOOPS × INTERVAL（verify ▶6 が機械ピン）。
#   timeout に達した hook は Claude Code が**出力を破棄して kill** する（公式docs）ので、
#   下の「読む→出力→消す」の途中で殺されると指示が消える。ループが先に尽きる形を保つ。
LOOPS="${OFFICE_WAIT_LOOPS:-8640}"
INTERVAL="${OFFICE_WAIT_INTERVAL:-5}"
for _ in $(seq 1 "$LOOPS"); do
  # 新しいポーラーに交代していたら退場
  [ "$(cat "$PIDF" 2>/dev/null)" = "$$" ] || exit 0
  # R86-D 心拍: pidfile の mtime を毎周更新する（中身の $$ は変えない＝上の世代交代判定は不変）。
  # オフィス側はこの鮮度だけで「受信待機中か」を判定する。pid の生存確認は**PID再利用で嘘をつく**
  # （実測: 素朴な os.kill 判定で7件中4件が Google Drive や login の pid を「待機中」と誤報）。
  touch "$PIDF" 2>/dev/null || true
  if [ -f "$MSGF" ]; then
    # R79: ttl 切れは配達しない（閉じたセッション宛の指示が数時間後に突然実行されるのを防ぐ）。
    # ★出力の**後**に領収→消す（上の DELIVER・全部の段をロックの中で）。逆順だと、その隙間で kill されたときに指示が恒久ロストする。
    #   ファイルが無い周は python を起こさない（[ -f ] だけ＝python は会話の id を読む 1 回だけ）。
    #   終了コードは `|| DRC=$?` で読む（errexit を継いだ環境でも、python の 0 以外で hook ごと終わらない）。
    DRC=0
    "$OFFICE_PY" -I -c "$DELIVER" "$MSGF" 2>/dev/null || DRC=$?
    [ "$DRC" = 2 ] && exit 2
  fi
  sleep "$INTERVAL"
done
exit 0
