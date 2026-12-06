# -*- coding: utf-8 -*-
"""動いている会話の持ち主の判定（R144-M3・正本= docs/session-identity.md の 4 節・13 節・14 節）。純関数だけ・I/O なし・office_server を import しない。

S1a はここに場所の札 where_label だけを置く（R142-S3a の置き場の地図もこの結果をそのまま使う＝分類を 2 本にしない）。
S1c は link_for_term（端末の結び＝表示）と verdict の Claude の側（here・場所の札・dup・前提）を足した。S2b-1 が verdict の残り
（free と言う前の証人＝起動中の証人・生きた登録簿・裏のセッション・置き場の地図の hosted と unlisted・一覧に載らない候補・Codex の書き手の印）を足した。
識別の掟: 時刻・cwd・名前の近さで決めない（I1）・他プロセスの環境は読まない（I6）・結びは正の観測だけ（I3）。where_label は画面の言葉の
ためのラベルで、安全の判断には使わない。種類はプロセスの args の先頭語の basename（Proc.name）で決める。持ち主は「一覧の行の pid が
端末の pid か」だけで決まる（端末の session は表示と not_listed_yet にしか使わない）。
"""
import sys
from collections import namedtuple
from pathlib import Path

try:
    import source_claude_bg
    import source_procs
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import source_claude_bg
        import source_procs
    finally:
        del sys.path[0]

# 場所の札（正本の 3 節の語）。unknown は使わない（引けないときは other）。host は使わない（gui＝置き場の地図と紛れるため）
WHERE_LABELS = ("tmux", "gui", "room", "bg", "exec", "app_shell", "other")
MAX_DEPTH = 64                            # 祖先をたどる段の上限（輪になった木で止まらない）
_ROOM_SUB = "remote-control"              # 部屋（Remote Control）の本体のサブコマンド
_ROOM_FLAGS = frozenset(("--spawn",))
_ROOM_CHILD_FLAGS = frozenset(("--sdk-url",))     # 部屋の子は自分の引数にも持つ（親が見えないときの手がかり）
_BG_SUB = "daemon"                        # 裏のセッションの supervisor（U15: 行の pid＝bg-spare → bg-pty-host → claude.exe daemon run）
_BG_FLAGS = frozenset(("--bg", "--background"))
_CODEX_NAMES = source_procs.CODEX_NAMES
_CODEX_EXEC = "exec"
# codex の大域の旗のうち値を取る物（サブコマンドを探すときに値を飛ばす・起動中の証人と同じ表＝source_procs の 1 か所）
_CODEX_VALUE_FLAGS = source_procs.CODEX_VALUE_FLAGS


def _words(proc):
    return str(getattr(proc, "args", "") or "").split()


def _flags(words):
    names = set()
    for word in words[1:]:
        if word == "--":
            break
        if word.startswith("-"):
            names.add(word.split("=", 1)[0])
    return names


def _codex_sub(words):
    """codex の最初のサブコマンド（値を取る大域の旗の値は飛ばす）。無ければ ""。"""
    i = 1
    while i < len(words):
        word = words[i]
        if word == "--":
            return ""
        if word.startswith("-"):
            i += 2 if ("=" not in word and word in _CODEX_VALUE_FLAGS) else 1
            continue
        return word
    return ""


def _is_app(args):
    """GUI のアプリ（.app の中の実行ファイル）か。空白を含む道筋も読む（最初の「 -」より前だけを見る）。"""
    return ".app/Contents/" in str(args or "").split(" -", 1)[0]


def _self_label(proc):
    """その行のプロセス自身の引数で決まる札（部屋の子・裏・Codex の自動実行）。決まらなければ ""。"""
    words = _words(proc)
    if proc.name in source_procs.CLAUDE_NAMES:
        flags = _flags(words)
        if flags & _ROOM_CHILD_FLAGS:
            return "room"
        if flags & _BG_FLAGS:
            return "bg"
    if proc.name in _CODEX_NAMES and _codex_sub(words) == _CODEX_EXEC:
        return "exec"
    return ""


def _ancestor_label(proc, app_pids):
    """祖先 1 つで決まる札。決まらなければ ""。"""
    if proc.pid in app_pids:
        return "app_shell"
    words = _words(proc)
    if proc.name in source_procs.CLAUDE_NAMES:
        sub = words[1] if len(words) > 1 else ""
        if sub == _ROOM_SUB or _flags(words) & _ROOM_FLAGS:
            return "room"
        if sub == _BG_SUB:
            return "bg"
    if proc.name in _CODEX_NAMES and _codex_sub(words) == _CODEX_EXEC:
        return "exec"
    if proc.name == "tmux":
        return "tmux"
    if _is_app(proc.args):
        return "gui"
    return ""


def where_label(tree, pid, app_pids=()):
    """pid の会話がどこで動いているかの札（WHERE_LABELS のどれか）。純関数・例外を外へ出さない。

    自分の引数（部屋の子の --sdk-url・裏の --bg・codex exec）→ 祖先を近い方から 1 つずつ見て、最初に決まった物:
      app_pids に入る祖先（アプリの端末の親＝常駐が自分の pid を渡す）→ app_shell
      claude のサブコマンド remote-control か --spawn → room／claude のサブコマンド daemon（裏の supervisor）→ bg
      codex の exec → exec／tmux（サーバー）→ tmux／.app の中の実行ファイル → gui
    どれにも当たらない・pid が木に無い・鎖が切れた・輪になった → other。時刻・cwd・名前は見ない（I1）。"""
    try:
        tree = tree if isinstance(tree, dict) else {}
        apps = frozenset(app_pids or ())
        proc = tree.get(pid)
        if proc is None:
            return "other"
        label = _self_label(proc)
        if label:
            return label
        seen = {proc.pid}
        for _ in range(MAX_DEPTH):
            parent = tree.get(proc.ppid)
            if parent is None or parent.pid in seen:
                break
            seen.add(parent.pid)
            label = _ancestor_label(parent, apps)
            if label:
                return label
            proc = parent
        return "other"
    except Exception:                     # noqa: BLE001 - ラベルは画面の言葉だけ＝引けなければ other
        return "other"


# ── R144-M3-S1c: 端末の結び（link_for_term）と判定の Claude の側（verdict）──────────────────────────────────
# 端末の控え（office_server が office_pty から作る・pid はメモリの中だけ＝API・診断・監査に出さない）。
#   id      端末の id（16 桁）
#   kind    端末の種類（shell・claude・codex）
#   pid     端末の子（Popen）の pid＝shim が execvp で同じ pid を保つ＝claude 自身の pid
#   alive   照会の前に子が生きていた（Popen.poll() が None）＝挟み撃ちの前側（後ろ側は書く側が確かめる）
#   session 端末が今見せている会話（表示・not_listed_yet と、まだ結んでいない端末の中の子の行の照合＝起動時に渡した会話か、にだけ使う）
#   owned   この端末の中の pid（{pid} ∪ 端末を制御端末に持つ pid＝Term.owned_pids・読まなかった回は空）
#   writer  前にこの端末と結んだ一覧の行の pid（書き手＝端末の子そのもの か 包みの中の claude・Term が覚える・メモリの中だけ）。
#           None＝まだ一度も結んでいない。まだ結んでいない端末が中の子の行で結ぶのは、起こしたときに渡した会話（session）の行だけ・
#           結んだ後は中の子の行で結ばない（中のほかの子＝claude -p など別の会話を書き手にしない・付け替えない）
TermView = namedtuple("TermView", "id kind pid alive session owned writer")
# 判定の答え（正本の 3 節の語）。term＝here のときの端末の id／host＝hosted のときの型 A の窓（S2b-1）／where＝elsewhere のときの場所の札／
# status＝その会話の行の status（idle・busy・waiting…）／reason＝unknown のときの理由（docs/session-identity.md の 4 節）
Verdict = namedtuple("Verdict", "answer term host where status reason")
ANSWERS = ("free", "here", "hosted", "elsewhere", "unknown")
REASONS = ("dup", "unknown_kind", "not_listed_yet", "starting_elsewhere", "stopping", "registry_only", "bg_live",
           "query", "shape")
LINK_KINDS = ("claude",)           # 一覧の pid の行で結ぶ端末の種類（Codex の端末の会話は判定が書き手の印 locks で見る）
OWNER_KINDS = ("claude", "codex")  # here の対象になる端末の種類（シェルの端末の中の claude は here にしない＝app_shell）
APP_TERM_KINDS = ("shell", "claude", "codex")   # app_shell の対象＝アプリの端末の種類（のぞき窓〔peek・R142〕は持ち主にならない）
_SHAPE_WHY = ("bad_row", "not_list")   # JSON は読めたのに形の契約が破れた＝形が変わった版（shape）。ほかの失敗は照会の失敗（query）
_NO_YOUTH = float("inf")           # now を渡さない呼び手＝一覧に載らない候補の若さ（15 秒）を見ない＝候補は全部止める側


def _live_ok(live):
    """判定と結びに使ってよい照会か: 成功し、形の契約を破った行が 0（表示は bad があっても続けるが、結びと判定は拒否＝I3）。"""
    return bool(live is not None and getattr(live, "ok", False) and not getattr(live, "bad", 1)
                and not getattr(live, "why", "x"))


def _term_row(view, rows):
    """端末 view の行（ちょうど 1 本のときだけ・時刻・cwd・名前は見ない＝I1）。順に:
      ① 端末の子の pid の完全一致の行
      ② 前に結んだ書き手（writer）の行。ただしその pid が今もこの端末の中（owned）に居るときだけ（書き手が終わった後の pid の
         使い回しで、よその会話へ結ばない）。端末の子そのものが書き手なら ① と同じ＝無ければここで止まる
      ③ まだ一度も結んでいない端末（writer なし）だけ: この端末の中（owned）の pid の行のうち、sid が端末の今の session（＝起こしたときに
         --session-id で渡した会話）と同じ行（端末の子が包み〔shim・node〕で claude がその子）。違う sid の行（同じ端末で起こした
         claude -p など別の会話）では結ばない＝unseen のまま（見直し 2 回目 high）
    どれでもなければ None。**結んだことのある端末は中のほかの子（claude -p など別の会話）へ付け替えない**＝最後の結びを保つ。"""
    exact = [r for r in rows if r.pid == view.pid]
    if exact:
        return exact[0] if len(exact) == 1 else None
    owned = frozenset(view.owned or ())
    if view.writer is not None:
        mine = [r for r in rows if r.pid == view.writer and r.pid in owned]
        return mine[0] if len(mine) == 1 else None
    inner = [r for r in rows if r.pid != view.pid and r.pid in owned and r.sid == view.session]
    return inner[0] if len(inner) == 1 else None


def link_row_for_term(term_view, live):
    """端末 → その端末が今書いている会話の一覧の行（正の観測）か None（呼び手は何も書き換えない）。純関数・例外を外へ出さない。

    正の観測＝照会が成功して形が契約どおり（_live_ok）・端末の子が生きている（alive）・この端末の行がちょうど 1 本（_term_row＝
    pid の完全一致・前に結んだ書き手・まだ結んでいない端末だけ中の子で一意の行、の順）。端末の claude が claude -p の子を動かしている間も、
    完全一致（包みなら書き手）が先なので /clear の追従は止まらない。照会の失敗・行なし・形違い・行が 2 本は None＝最後の正の観測を保つ
    （I3・R2-4）。結ぶのは LINK_KINDS の端末だけ（シェルの端末は会話を持たない・Codex の端末は結ばない＝判定が書き手の印で見る）。
    呼び手は行の sid を端末の session に、行の pid を次の照会の書き手（writer）に書く（office_pty.relink）。"""
    try:
        if term_view.kind not in LINK_KINDS or not term_view.alive or not _live_ok(live):
            return None
        row = _term_row(term_view, tuple(live.rows or ()))
        return row if row is not None and isinstance(row.sid, str) and row.sid else None
    except Exception:                     # noqa: BLE001 - 結びは表示だけ＝読めなければ何も書き換えない
        return None


def link_for_term(term_view, live, locks=None):
    """端末 → その端末が今書いている会話の sid か None（link_row_for_term の行の sid）。純関数・例外を外へ出さない。"""
    del locks                             # Codex の端末は結ばない（pid から印を引く lsof の形は実物の採取が無い＝S2b-1 は判定の印だけ）
    row = link_row_for_term(term_view, live)
    return row.sid if row is not None else None


def _unknown(reason):
    return Verdict("unknown", None, None, "", "", reason)


def verdict(kind, sid, *, live, locks=None, terms=(), tree=None, registry=None, bg=None, hosts=None, stopping=None,
            now=None):
    """会話 sid（道具 kind）がどこで動いているか → Verdict。純関数・例外を外へ出さない（読めない形は unknown/query）。

    呼び手は要求の時刻で取り直した入力を渡す（I7）: live＝一覧（newer_than）・locks＝Codex の書き手の印（source_codex.read_locks）・
    terms＝照会の前に子が生きていたアプリの端末の控え（TermView・全種類）・tree＝ps の木・registry＝生きた登録簿の sid の集合
    （source_procs.read_registry_live・None は veto を使わない）・bg＝裏のセッションの sid の集合（source_claude_bg.bg_live_sids）・
    hosts＝置き場の地図（office_hosts.snapshot(newer_than=要求の時刻)・None は hosted を返さない）・stopping＝自分が閉じた子が
    まだ生きている会話の集合・now＝epoch 秒（一覧に載らない候補の若さ 15 秒に使う・無ければ若さを見ない＝止める側）。
    別プロセス（中継の配達員・MCP）は terms=()・hosts=None＝here・hosted は返らない。正本= docs/session-identity.md の 14 節（3.1.8）。
      前提（満たさなければ unknown）: 照会が成功し形が契約どおり（query／shape）・前に結んだ生きた Claude の端末の書き手（writer）の
        行がこの照会に無い（② 一覧が欠けている疑い）・ps の木に一覧に載らない候補がある（① source_procs.unlisted_candidates）→ query
      行が 2 本以上・sid が dups・行 1 本で知らない種類の行にも同じ sid → dup
      行 1 本: pid が claude／codex の生きた端末の行（_term_row）→ here(端末の id, status)／アプリの端末の中（owned）→ elsewhere/app_shell
        ／pid を持つ background の行 → elsewhere/bg／置き場の地図で型 A の窓（own）かつ台帳にある（in_ledger）→ hosted（地図で
        確かめられない sid＝stale・地図が引けずその sid が無い → query）／それ以外 → elsewhere/<where_label>
      行 0 本（_no_rows）: 知らない種類の行にだけ居る → unknown_kind／起こしたばかりの端末・台帳の窓（hosts.unlisted）→ not_listed_yet／
        地図にだけ行がある（地図が別の新しい一覧で引いた＝照会のずれ）→ query／
        起動中の証人 → starting_elsewhere／自分が閉じた子 → stopping／生きた登録簿 → registry_only／裏のセッション → bg_live／
        ps の木が無い・地図が引けない → query／sid の取れない知らない種類の行がある回 → unknown_kind／どれでもなければ free
    Codex（kind=codex・sid は cx-<スレッド> かスレッド）は一覧の行の代わりに書き手の印の持ち主（locks.holders）で同じ形に見る（_verdict_codex）。"""
    try:
        views = tuple(terms or ())
        if kind == "codex":
            return _verdict_codex(sid, locks, views, tree, stopping)
        return _verdict_claude(kind, sid, live, views, tree, stopping, registry, bg, hosts, now)
    except Exception:                     # noqa: BLE001 - 判定は拒否側＝読めない形は「確かめられない」
        return _unknown("query")


def _verdict_claude(kind, sid, live, views, tree, stopping, registry, bg, hosts, now):
    if kind != "claude" or not isinstance(sid, str) or not sid:
        return _unknown("query")
    if not _live_ok(live):
        return _unknown("shape" if getattr(live, "why", "") in _SHAPE_WHY else "query")
    rows = tuple(live.rows or ())
    pids = {r.pid for r in rows}
    for v in views:                                   # ② 前に結んだ生きた端末の書き手の行が無い＝一覧が欠けている疑い
        if v.kind in LINK_KINDS and v.alive and v.writer is not None and v.writer not in pids:
            return _unknown("query")
    if tree is not None and source_procs.unlisted_candidates(tree, rows, _NO_YOUTH if now is None else now):
        return _unknown("query")                      # ① 一覧に載らない候補（tty の claude）＝一覧が欠けている疑い
    mine = [r for r in rows if r.sid == sid]
    if len(mine) >= 2 or sid in (live.dups or ()):
        return _unknown("dup")
    if len(mine) == 1:
        if sid in (live.unknown_kind_sids or ()):    # 同じ会話が知らない種類の行としてもう 1 か所に居る疑い
            return _unknown("dup")
        row = mine[0]
        for v in views:
            if v.kind in OWNER_KINDS and v.kind == kind and v.alive:
                own = _term_row(v, rows)
                if own is not None and own.pid == row.pid:
                    return Verdict("here", v.id, None, "", row.status, "")
        for v in views:                               # アプリの端末の中（シェルの端末の子・claude の端末の中の別の会話）
            if v.kind in APP_TERM_KINDS and v.alive and row.pid in frozenset(v.owned or ()):
                return Verdict("elsewhere", None, None, "app_shell", row.status, "")
        if row.kind == "background":                  # pid を持つ background の行＝動いている裏のセッション（3.1.7）
            return Verdict("elsewhere", None, None, "bg", row.status, "")
        if hosts is not None:                         # 置き場の地図（R142-S3a）。hosts=None（別プロセス）は hosted を返さない
            host, sure = _hosted(hosts, sid)
            if not sure:
                return _unknown("query")
            if host is not None:
                return Verdict("hosted", None, host, "", row.status, "")
        return Verdict("elsewhere", None, None, where_label(tree, row.pid), row.status, "")
    return _no_rows(sid, live, views, tree, stopping, registry, bg, hosts)


def _hosted(hosts, sid):
    """置き場の地図 → (型 A の窓の HostRow か None, 確かめられたか)。hosted の証拠は 2 つ（I2）＝行の pid が型 A の pane の子孫（own）＋
    その pane がアプリの台帳にある（in_ledger）。台帳に無い窓・間借りの窓（own が偽）は None（elsewhere/tmux）。この回に確かめられなかった
    sid（stale）と、地図が引けず（ok が偽）その sid が地図に無い回は「確かめられない」。"""
    if sid in frozenset(getattr(hosts, "stale", None) or ()):
        return None, False
    row = (getattr(hosts, "by_sid", None) or {}).get(sid)
    if row is None:
        return None, bool(getattr(hosts, "ok", False))
    return (row if row.own and row.in_ledger else None), True


def _no_rows(sid, live, views, tree, stopping, registry, bg, hosts):
    """行 0 本の会話（3.1.8）。free は独立した証拠が揃ったときだけ（I2）＝一覧に行が無い（照会は成功・形も契約どおり）＋ ps の木に
    起動中のプロセスも一覧に載らない候補も無い（＋読めれば生きた登録簿・裏のセッション・置き場の地図にも居ない）。止める証拠は 1 つで足りる。"""
    if sid in (live.unknown_kind_sids or ()):                    # 知らない種類の行がその sid で動いている
        return _unknown("unknown_kind")
    if any(v.alive and v.session == sid for v in views):        # 起こしたばかりの端末（行がまだ無い）
        return _unknown("not_listed_yet")
    if hosts is not None and sid in (getattr(hosts, "unlisted", None) or {}):   # 台帳にあり pane も在るのに行がまだ無い
        return _unknown("not_listed_yet")
    if hosts is not None and sid in (getattr(hosts, "by_sid", None) or {}):     # 地図は別の（新しい）一覧でこの会話の行を見た
        return _unknown("query")                                 # ＝照会のずれ（この一覧に無いだけ）。free と言わない（見直し 1 回目）
    if tree is not None:
        boot = source_procs.starting("claude", sid, tree, live)
        if boot is None:
            return _unknown("query")
        if boot:                                                 # 引数にこの会話の id を持って起動している最中
            return _unknown("starting_elsewhere")
    if stopping and sid in stopping:                             # 自分が閉じた子がまだ生きている
        return _unknown("stopping")
    if registry and sid in registry:                             # 生きた登録簿（procStart が ps と一致）に居る
        return _unknown("registry_only")
    if bg and sid in bg:                                         # 裏のセッション（roster の worker・working の jobs）が指す
        return _unknown("bg_live")
    if tree is None:                                             # ps の木が無い＝free の 2 つ目の証拠が無い
        return _unknown("query")
    if hosts is not None and not getattr(hosts, "ok", False):   # 地図が引けない＝台帳の窓（unlisted）を確かめられない
        return _unknown("query")
    if source_claude_bg.unknown_kind_block(live)[0]:             # ④ sid の取れない知らない種類の行がある回
        return _unknown("unknown_kind")
    return Verdict("free", None, None, "", "", "")


def _thread_of(sid):
    """Codex の会話の鍵（cx-<スレッド>）かスレッドの id → スレッドの id（形は読み手 read_locks が検める）。"""
    if not isinstance(sid, str):
        return ""
    return sid[3:] if sid.startswith("cx-") else sid


def _verdict_codex(sid, locks, views, tree, stopping):
    """Codex（3.1.8 の最後の行）: 一覧の行の代わりに書き手の印を開いているプロセス（locks.holders[スレッド]）で見る。
    印の読みが失敗（ok が偽・locks が無い）→ query／持ち主 2 本 → dup／持ち主 1 本: codex の生きた端末（子かその端末の中）→ here・
    アプリの端末の中 → app_shell・それ以外 → elsewhere/<where_label>（exec など）／持ち主 0 本: 起こしたばかりの端末 → not_listed_yet・
    ps の木が無い → query・起動中の証人（resume・fork の引数）→ starting_elsewhere・自分が閉じた子 → stopping・どれでもなければ free。
    印を持たない Codex のプロセス（ほかのスレッド・exec）は見ない（R2-3＝無関係なプロセスで止めない）。"""
    thread = _thread_of(sid)
    if not thread or locks is None or not getattr(locks, "ok", False):
        return _unknown("query")
    holders = tuple((getattr(locks, "holders", None) or {}).get(thread, ()) or ())
    if len(holders) >= 2:
        return _unknown("dup")
    if len(holders) == 1:
        pid = holders[0]
        for v in views:
            if v.kind == "codex" and v.alive and (v.pid == pid or pid in frozenset(v.owned or ())):
                return Verdict("here", v.id, None, "", "", "")
        for v in views:
            if v.kind in APP_TERM_KINDS and v.alive and pid in frozenset(v.owned or ()):
                return Verdict("elsewhere", None, None, "app_shell", "", "")
        return Verdict("elsewhere", None, None, where_label(tree, pid), "", "")
    if any(v.alive and v.session in (sid, thread) for v in views):
        return _unknown("not_listed_yet")
    if tree is None:
        return _unknown("query")
    boot = source_procs.starting("codex", thread, tree, None, locks)
    if boot is None:
        return _unknown("query")
    if boot:
        return _unknown("starting_elsewhere")
    if stopping and (sid in stopping or thread in stopping):
        return _unknown("stopping")
    return Verdict("free", None, None, "", "", "")
