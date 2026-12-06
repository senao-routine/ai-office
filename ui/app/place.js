// R144-M3-S2b-1 場所の札（明るい画面の見出し・読み取りだけ・正本= docs/session-identity.md 14 節・計画 3.3.3・3.4.2）。
// 選んだ会話の見出しに場所の札（アプリの端末・アプリの窓（型 A）・tmux の窓・Zed など・部屋の子・裏…）と、外で動いている会話には
// 1 行の理由と 1 つの次の一手（文言の鍵は ui/core/place.js・言葉は ui/hud/strings.js の ja／en の対）。
// 掟: 札を取るのは選んだ会話だけ・画面が見えている間だけ・PLACE_EVERY 秒おき・同時に 1 本（GET /api/term/verdict＝要求のたびに
// サーバーが取り直す）。固定時刻とデモの頁は取らない（既定の golden は変わらない）。**取れない・断られたときは札を出さない**
// （拒否は判定だけ・表示は保つ＝送信欄も今までどおり）。Codex の札は出さない（U6 の後）。書く操作は無い（何も送らない・端末に触らない）。
// R2-7: 選んでいた会話が一覧から消えても、札を取れる会話は最後の姿のまま選びを保つ（keep）＝「閉じた」と言い送信欄を隠すのは、
// 一覧に無い**かつ** サーバーが free と答えたときだけ（片方では隠さない）。一覧の外の会話の今の状態はこの画面から見えない＝写しは
// 動いている印（作業中・考え中・経過）を持たない（見直し 1 回目・見出しの状態の札も出さない＝activity.js）。
// 取り寄せは同時に 1 本: 選び直し（reset）は世代（gen）を進めて走っている取り寄せの答えを捨てるだけで、走っている印（running）は
// 終わるまで立てたまま＝走っている間は次を起こさず、終わった後の次の毎秒で今の選びを取る（見直し 1 回目＝照会を重ねない）。
import { placeView } from "/ui/core/place.js";
import { termVerdict } from "/ui/platform/api.js";
import { frozen, now } from "/ui/platform/clock.js";
import { termIdOfKey } from "./open_terms.js";

export const PLACE_EVERY = 5;   // 札を取り直す間（秒）

export function createPlace({ q, T, state, member, DEMO, onChange }) {
  const enabled = !DEMO && !frozen;
  const tag = q("#app-place"), line = q("#app-place-line");
  let shown = null;              // { sid, v }＝選んでいる会話の最後に取れた答え（取れない・断られた回は null＝出さない）
  let gen = 0;                   // 選びの世代（reset で進める）＝待つ間に選び直した取り寄せの答えを捨てる
  let running = false;           // 実際に走っている取り寄せ（終わるまで立てたまま＝重ねない）
  let lastSid = null, lastAt = -Infinity;

  const listed = (sid) => state.all.some((a) => a.session === sid);
  /** 札を取る相手＝選んでいる会話（会話の鍵 pty:<id> でない・道具が Claude）。Codex・Bot・OpenClaw は取らない。 */
  function target() {
    const m = member();
    if (!enabled || !m || termIdOfKey(m.session) || m.vendor !== "claude") return null;
    return { kind: "claude", sid: m.session };
  }
  /** 今の会話の札と 1 行（文言の鍵）。答えが無い・別の会話の答えなら null。 */
  function view() {
    const m = member();
    if (!m || !shown || shown.sid !== m.session) return null;
    return placeView(shown.v, { listed: listed(m.session) });
  }
  async function fetchNow(t) {
    const my = gen;
    running = true;
    lastSid = t.sid; lastAt = now();
    let got = null;
    try { got = await termVerdict(t.kind, t.sid); } catch { got = null; } finally { running = false; }   // 取れない・断られた＝札を出さない
    if (state.disposed || my !== gen) return;                               // 待つ間に選び直した＝古い答えを出さない
    const cur = target();
    if (!cur || cur.sid !== t.sid) return;
    const before = JSON.stringify(view());
    shown = got && typeof got === "object" && !Array.isArray(got) ? { sid: t.sid, v: got } : null;
    if (JSON.stringify(view()) !== before) onChange();
  }
  /** 毎秒のループから: 選んだ会話が替わったらすぐ・同じなら PLACE_EVERY 秒おき・画面が見えている間だけ・同時に 1 本
   *  （走っている間は起こさない＝選び直しの後は、走っている取り寄せが終わった後の次の毎秒で取る）。 */
  function tick() {
    const t = target();
    if (!t || document.visibilityState !== "visible" || running) return;
    if (t.sid !== lastSid || now() - lastAt >= PLACE_EVERY) fetchNow(t);
  }
  /** 選び直した（switchSelected）: 前の会話の札をすぐ消し、走っている取り寄せの答えは捨てる（世代を進めるだけ＝走っている印は
   *  終わるまで残す）。次の取り寄せは走っている物が終わった後の毎秒で起きる。 */
  function reset() {
    shown = null; lastSid = null; gen += 1;
  }
  function paint() {
    const v = view();
    tag.hidden = !v?.tag;
    tag.textContent = v?.tag ? T(v.tag) : "";
    tag.dataset.place = v?.tag ? v.tag.slice("place_".length) : "";
    line.hidden = !v?.reason;
    line.dataset.bundle = v?.reason ? v.bundle || "ended" : "";
    const lead = q("#app-place-lead");
    lead.hidden = !v?.bundle;
    lead.textContent = v?.bundle ? T(`place_bundle_${v.bundle}`) : "";
    q("#app-place-why").textContent = v?.reason ? T(v.reason) : "";
    q("#app-place-next").textContent = v?.next ? T(v.next) : "";
  }
  /** R2-7: 一覧に無い かつ サーバーが free＝「閉じた」（送信欄を隠す）。 */
  const ended = () => Boolean(view()?.ended);
  /** R2-7: 選んでいた会話 before が一覧から消えた。札を取れる会話なら最後の姿（待ち・問いを外した写し）を state.left に残して
   *  その会話の id を返す＝選びを保つ（閉じたかはサーバーの答えを待つ）。保てない会話（Codex・Bot・鍵・固定時刻・デモ）は null。
   *  写しは作業中・サブエージェントを持たない（一覧の外の会話の今の状態は見えない＝考え中・経過を出さない・見直し 1 回目）。 */
  function keep(before) {
    if (!enabled || !before || termIdOfKey(before.session) || before.vendor !== "claude") return null;
    state.left = { ...before, state: "resting", minionsLive: 0, attention: false, ask: null, question: "", questionOptions: [],
      approvalMin: 0 };
    return before.session;
  }
  /** R2-7: 最後の姿で保っている会話か（apply はその間、選び直しを繰り返さない＝描き直しの印を毎回崩さない）。 */
  const holds = (sid) => Boolean(sid) && state.left?.session === sid;
  return { tick, reset, paint, ended, keep, holds, debug: () => ({ shown: shown ? { ...shown } : null, view: view() }) };
}
