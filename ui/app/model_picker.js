// R144-M3-S2a 新しく始める（選び口）: 道具・モデル・effort・プロジェクトを選んで、新しい会話を始める（いまはアプリの端末だけ）。
// 既定は「指定しない（既定のまま）」＝旗なし（いつも打つ claude・codex と同じ・既定の設定は変えない）。モデルと effort の候補は
// 表 ui/core/tools.json の組だけ（サーバーの office_tools.check が同じ表で引き直す＝画面の値を信じない）。
// 候補のプロジェクト・使える置き場と既定・旗の門の札はサーバー（GET /api/term/targets）が決める＝画面は描くだけ。
// 開いている間は共有のモーダル（#modalwrap）＝ui/app/turns.js の coveredBy が覆う面に数える（J／K・数字は後ろの会話へ届かない）。
// 起こせた後は、一覧が届いて中央に出すまで選び口を開いたまま待つ（閉じるのは受け手 ui/app/open_terms.js）。始めている途中で
// 閉じた（Escape など）なら、受け手は「人が待っていなかった」として選択とフォーカスを奪わない。閉じた後に断られたら知らせ（onFailed）。
import { effortsFor, toolById } from "/ui/core/tools.js";
import { termOpen, termTargets } from "/ui/platform/api.js";

const TOOLS = ["claude", "codex"];
const PLACE_WORDS = { app: "app_place_app", borrow: "app_place_borrow", pty: "app_place_pty" };

/** 候補の見出し: 同じ名前がぶつかった候補にだけサーバーが添える見分けの 1 語（hint＝親フォルダの名前）を括弧で。 */
export const targetLabel = (T, t) => {
  const name = t?.name || t?.projectId || "";
  return t?.hint ? T("app_pick_target", name, t.hint) : name;
};

/**
 * @param {object} ctx { T, modals: { modal, openModal, closeModal, mEl },
 *   onOpened(term, { form, seq, close })＝アプリの端末で起きた端末の公開の形・選び口のフォーム（まだ開いているか＝待っていたか）・
 *   送った時の選びの世代・選び口を閉じる関数（受け手が中央に出す直前に呼ぶ）。Promise を返せば選び口はそれまで「起動中…」,
 *   onFailed(text)＝選び口を閉じた後に断られた, generation()＝今の選びの世代, onTargets(list)＝候補を受け取った（名前の控えに使う） }
 */
export function createModelPicker({ T, modals, onOpened, onFailed = () => {}, generation = () => 0, onTargets = () => {} }) {
  const { modal, openModal, closeModal, mEl } = modals;
  let starting = false;

  function open() {
    if (starting) return;
    const form = mEl("form", "app-pick");
    form.id = "app-pick";
    form.noValidate = true;
    const grid = mEl("div", "app-pick-grid");
    const field = (key, id) => {
      const label = mEl("label", "app-pick-field");
      const select = mEl("select", "minput");
      select.id = id;
      label.append(mEl("span", "app-pick-label", T(key)), select);
      grid.append(label);
      return { label, select };
    };
    const tool = field("app_pick_tool", "app-pick-tool");
    const project = field("app_pick_project", "app-pick-project");
    const model = field("app_pick_model", "app-pick-model");
    const effort = field("app_pick_effort", "app-pick-effort");
    const place = field("app_pick_place", "app-pick-place");
    place.label.hidden = true;
    // 「スマホから触る」と名前の 1 欄（Claude だけ・値はサーバーが旗の許可リストで検める）
    const phone = mEl("div", "app-pick-phone");
    phone.id = "app-pick-phone-box";
    const remoteLabel = mEl("label", "mopt");
    const remote = mEl("input");
    remote.type = "checkbox"; remote.id = "app-pick-remote";
    remoteLabel.append(remote, document.createTextNode(T("app_pick_phone")));
    const name = mEl("input", "minput");
    name.type = "text"; name.id = "app-pick-name"; name.maxLength = 120; name.autocomplete = "off";
    name.placeholder = T("app_pick_name"); name.setAttribute("aria-label", T("app_pick_name"));
    phone.append(remoteLabel, name);
    const notes = mEl("div", "app-pick-notes");
    const note = mEl("p", "mnote", T("app_pick_note"));
    const deploy = mEl("p", "mnote", T("app_pick_deploy"));
    deploy.id = "app-pick-deploy";
    const gate = mEl("p", "mnote app-pick-gate");
    gate.id = "app-pick-gate"; gate.hidden = true;
    notes.append(note, deploy, gate);
    const status = mEl("p", "mnote");
    status.id = "app-pick-status"; status.setAttribute("role", "status");
    const start = mEl("button", "mgo app-pick-start", T("app_pick_start"));
    start.id = "app-pick-start"; start.type = "submit";
    form.append(mEl("b", "mtitle", T("app_pick_title")), grid, phone, notes, status, start);

    for (const id of TOOLS) tool.select.add(new Option(toolById(id)?.label || id, id));
    let targets = null, loading = true;

    function fillModels() {
      const kind = tool.select.value, keep = model.select.value;
      model.select.replaceChildren(new Option(T("app_pick_default"), ""));
      for (const m of toolById(kind)?.models || []) model.select.add(new Option(m.short || m.id, m.id));
      model.select.value = [...model.select.options].some((o) => o.value === keep) ? keep : "";
      fillEfforts();
    }
    function fillEfforts() {
      const keep = effort.select.value;
      effort.select.replaceChildren(new Option(T("app_pick_default"), ""));
      for (const e of effortsFor(tool.select.value, model.select.value)) effort.select.add(new Option(e, e));
      effort.select.value = [...effort.select.options].some((o) => o.value === keep) ? keep : "";
    }
    const gateOf = () => targets?.gate?.[tool.select.value] || { state: "open" };
    const placeOf = () => (place.label.hidden ? targets?.places?.default : place.select.value) || "pty";
    function sync() {
      if (!form.isConnected) return;
      const kind = tool.select.value, view = gateOf();
      const blocked = view.state === "blocked" || view.state === "strict";
      if (blocked) { model.select.value = ""; fillEfforts(); effort.select.value = ""; }   // この版では指定しない＝旗なしで始める
      model.select.disabled = effort.select.disabled = blocked || loading || starting;
      gate.hidden = !(blocked || view.state === "none");
      const sep = T("app_usage_separator");
      gate.textContent = view.state === "none" ? T("app_pick_no_cli", toolById(kind)?.label || kind)
        : view.state === "strict" ? T("app_pick_gate_strict")
          : T("app_pick_gate", (view.keys || []).join(sep) || "—",
            Object.entries(view.prev || {}).map(([k, v]) => `${k}: ${v}`).join(sep));
      phone.hidden = kind !== "claude";
      deploy.hidden = placeOf() !== "pty";
      tool.select.disabled = project.select.disabled = place.select.disabled = loading || starting;
      remote.disabled = name.disabled = loading || starting;
      start.disabled = loading || starting || !project.select.value || view.state === "none";
      start.textContent = T(starting ? "app_pick_starting" : "app_pick_start");
    }

    tool.select.addEventListener("change", () => { fillModels(); sync(); });
    model.select.addEventListener("change", () => { fillEfforts(); sync(); });
    for (const input of [effort.select, project.select, place.select]) input.addEventListener("change", sync);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      sync();
      if (start.disabled) return;
      const kind = tool.select.value;
      const options = { model: model.select.value, effort: effort.select.value };
      if (kind === "claude") Object.assign(options, { remoteControl: remote.checked, name: name.value.trim() });
      if (!place.label.hidden && place.select.value !== targets.places.default) options.place = place.select.value;
      // 送ったら、止める前にフォーカスをダイアログの枠へ移す（押したボタンが止まるとフォーカスが body へ落ち、Esc が枠に届かない）
      (modal.closest("#modalwrap") || modal).focus({ preventScroll: true });
      starting = true; status.textContent = ""; sync();
      const seq = generation();                       // 送った時の選びの世代（届いた時に人が別の操作をしていたかを見る）
      let res = null;
      try {
        res = await termOpen(kind, project.select.value, 100, 30, options);
      } catch (error) {
        if (form.isConnected) status.textContent = T("cp_term_err", error?.message);
        else onFailed(T("cp_term_err", error?.message));
        starting = false; sync();
        return;
      }
      // 起こせた: 一覧が届いて中央に出すまで選び口は開いたまま（「起動中…」）＝待つ間に後ろの会話へ打てない（覆う面）。
      // 閉じるのは受け手（onOpened の close）＝閉じてから中央に出すまでの間に人の操作が入らない
      try {
        if (res?.term) await onOpened(res.term, { form, seq, close: () => { if (form.isConnected) closeModal(); } });
        else if (form.isConnected) closeModal();
      } finally {
        starting = false; sync();
      }
    });

    fillModels();
    modal.replaceChildren(form);
    openModal();
    status.textContent = T("app_pick_loading");
    sync();
    termTargets().then((res) => {
      if (!form.isConnected) return;
      targets = res || {};
      const list = Array.isArray(targets.targets) ? targets.targets : [];
      onTargets(list);
      for (const t of list) project.select.add(new Option(targetLabel(T, t), t.projectId));
      const usable = (targets.places?.usable || []).filter((p) => PLACE_WORDS[p]);
      for (const p of usable) place.select.add(new Option(T(PLACE_WORDS[p]), p));
      place.label.hidden = usable.length < 2;          // 使える置き場が 1 つだけなら項を出さない
      if (!place.label.hidden) place.select.value = targets.places.default;
      loading = false;
      status.textContent = list.length ? "" : T("app_pick_empty");
      sync();
      tool.select.focus();
    }).catch(() => {
      if (!form.isConnected) return;
      status.textContent = T("app_pick_failed");
      sync();
    });
  }

  return { open, busy: () => starting };
}
