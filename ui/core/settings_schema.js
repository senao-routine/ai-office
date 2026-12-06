import { SEASONAL_KEY } from "./room_details.js";

// Mac の設定。配列内の順が各節での表示順。pixel は従来どおり iso と同じ設定を使う。
const surfaces = ["app", "iso", "cockpit"];

export const SETTINGS_SECTIONS = {
  display: "set_section_display",
  motion: "set_section_motion",
  keys: "set_section_keys",
  notifications: "set_section_notifications",
  phone: "set_section_phone",
};

export const SETTINGS_SCHEMA = [
  {
    key: "style", section: "display", label: "set_style", type: "choice",
    choices: [
      { value: "app", label: "set_style_app" }, { value: "iso", label: "set_style_iso" },
      { value: "pixel", label: "set_style_pixel" }, { value: "cockpit", label: "set_style_cockpit" },
    ],
    default: "app", store: { kind: "local", name: "aioffice.ui.v3" }, surfaces, since: "R98",
  },
  {
    key: "theme", section: "display", label: "set_theme", type: "choice",
    choices: [{ value: "light", label: "set_theme_light" }, { value: "dark", label: "set_theme_dark" }],
    default: "light", store: { kind: "local", name: "aioffice.iso.theme" }, surfaces: ["app", "iso"], since: "R85",
  },
  {
    key: "cockpitTheme", section: "display", label: "set_theme", type: "choice",
    choices: [
      { value: "auto", label: "set_theme_auto" }, { value: "dark", label: "set_theme_dark" },
      { value: "light", label: "set_theme_light" },
    ],
    default: "dark", store: { kind: "local", name: "aioffice.theme" }, surfaces: ["cockpit"], since: "R101",
  },
  {
    key: "robotColor", section: "display", label: "set_robot_color", type: "choice",
    choices: [{ value: "vendor", label: "set_robot_vendor" }, { value: "project", label: "set_robot_project" }],
    default: "vendor", store: { kind: "local", name: "aioffice.robotColor" }, surfaces: ["app", "pixel", "cockpit"], since: "R145",
  },
  {
    key: "seasonalDecor", section: "display", label: "set_seasonal_decor", type: "toggle",
    default: true, store: { kind: "local", name: SEASONAL_KEY }, surfaces: ["app", "cockpit"], since: "R147",
  },
  {
    key: "labels", section: "display", label: "set_labels", type: "choice",
    choices: [{ value: "auto", label: "set_labels_auto" }, { value: "always", label: "set_labels_always" },
      { value: "off", label: "set_labels_off" }],
    default: "auto", store: { kind: "local", name: "aioffice.app.labels" }, surfaces: ["app"], since: "R141",
  },
  {
    // R143-S2b: ボスの下書き（AI なし・「あなたの番」の下の別枠）を出す（既定オン・本人の裁定 2026-11-26「既定オン」）。値はサーバー
    // （office_config.json の boss.report.drafts）だけにある＝書くのは既存の POST /api/boss/config の {report: {drafts}}（body＝鍵の道）・
    // 今の値は GET /api/boss/drafts の on（read＝道）。新しい口は作らない・office_json に載せない。固定時刻の頁では書かない（live）・
    // 書けなければチェックを戻して fail の文で知らせる。明るい画面の ⚙ にだけ出す（iso・pixel・cockpit の ⚙ は今のまま＝コックピットは 6 群）
    key: "bossDrafts", section: "display", label: "set_boss_drafts", hint: "set_boss_drafts_hint", type: "toggle",
    default: true, store: { kind: "server", api: "/api/boss/config", body: ["report", "drafts"], read: "/api/boss/drafts", live: true,
      fail: "set_boss_drafts_fail" }, surfaces: ["app"], since: "R143",
  },
  {
    key: "lang", section: "display", label: "set_lang", type: "choice",
    choices: [{ value: "ja", label: "set_lang_ja" }, { value: "en", label: "set_lang_en" }],
    default: "ja", store: { kind: "server", api: "/api/lang" }, surfaces, since: "R85",
  },
  {
    key: "smooth", section: "motion", label: "set_smooth", hint: "set_smooth_hint", type: "choice",
    choices: [{ value: "auto", label: "set_smooth_auto" }, { value: "calm", label: "set_smooth_calm" }],
    default: "auto", store: { kind: "local", name: "aioffice.motion.smooth" }, surfaces, since: "R141",
  },
  {
    // R142-S1-A2: 明るい画面の許可のカードの数字キー。全部 1 キー（種類が分からない掲示だけ 1 を 2 回・本人の裁定 2026-11-20）・
    // 危ない種類（mac の段）も 2 回・オフ（許可のカードのキーを全部止める）。回数の決まりの正本は ui/core/turnnav.js の allowPresses。
    // **出荷時はオフ**（本人の裁定 2026-11-21: 別モデルの見直しが 3 回とも「人がカードを見る前に 1 が効く道が残る」で不合格＝
    // 指摘を直して次の束でもう一度聞くまで、自分で選んだ人にだけ効かせる）
    key: "allowKey", section: "keys", label: "set_allow_key", hint: "set_allow_key_hint", type: "choice",
    choices: [{ value: "all", label: "set_allow_key_all" }, { value: "danger2", label: "set_allow_key_danger2" },
      { value: "off", label: "set_allow_key_off" }],
    default: "off", store: { kind: "local", name: "aioffice.app.allowKey" }, surfaces: ["app"], since: "R142",
  },
  {
    // R142-S3a: ［ターミナルを前へ］で tmux の窓まで切り替える（試験中・出荷時はオフ＝本人の裁定 2026-11-22）。
    // 値はサーバー（office_config.json の tmuxFocus）だけにある＝今の値は同じ道の GET で読む（read）。office_json には載せない。
    // 設定の行は明るい画面にだけ出す（コックピットの ⚙ は 6 群のまま＝形状の門。値はサーバーの 1 つなので、どの様式のボタンにも効く）
    key: "tmuxFocus", section: "keys", label: "set_tmux_focus", hint: "set_tmux_focus_hint", type: "toggle",
    default: false, store: { kind: "server", api: "/api/config/host_tmux_focus", read: true }, surfaces: ["app"], since: "R142",
  },
  {
    key: "notify", section: "notifications", label: "set_notify", hint: "set_notify_hint", type: "toggle",
    default: false, store: { kind: "local", name: "aioffice.iso.notify" }, surfaces, since: "R96",
  },
  {
    // R142-S1-0 ①b: Mac で出した許可の通知を 60 秒でまとめて音を絞る（既定 ON）・OFF＝毎回（1 件ごと・音つき）。
    // 値はサーバー（office_config.json）だけにある＝今の値は同じ道の GET で読む（read）。office_json には載せない
    key: "approvalNotify", section: "notifications", label: "set_approval_notify", hint: "set_approval_notify_hint",
    type: "toggle", default: true, store: { kind: "server", api: "/api/config/host_approval_notify", read: true },
    surfaces, since: "R142",
  },
  {
    key: "dialog", section: "phone", label: "pair_dialog_toggle", hint: "pair_dialog_note", type: "toggle",
    default: false, store: { kind: "server", api: "/api/config/dialog_relay" }, surfaces, since: "R87",
  },
];

export const settingsByKey = Object.fromEntries(SETTINGS_SCHEMA.map((s) => [s.key, s]));

export function settingsForSurface(surface) {
  const inherited = surface === "pixel" ? "iso" : surface;
  return SETTINGS_SCHEMA.filter((s) => s.surfaces.includes(surface) || s.surfaces.includes(inherited)).map((s) => {
    if (s.key === "style" && surface === "cockpit") {
      return { ...s, choices: s.choices.filter((choice) => choice.value !== "pixel") };
    }
    return s;
  });
}

// 通常の端末設定は既定値なら保存を外す。通知など保存形式が決まっているスイッチは 1 / 0。
export function encodeLocalSetting(setting, value) {
  if (setting.type === "toggle") return value ? "1" : "0";
  return value === setting.default ? null : String(value);
}

export function decodeLocalSetting(setting, raw) {
  if (setting.type === "toggle") {
    if (raw === "1") return true;
    if (raw === "0") return false;
    return setting.default;
  }
  return setting.choices.find(({ value }) => String(value) === raw)?.value ?? setting.default;
}

/** 辞書のキー集合を呼び手から渡す。設定と保存先の衝突、選べない既定値、翻訳漏れを報告する。 */
export function validateSettingsSchema(rows, dictionaries) {
  const errors = [];
  const keys = new Set();
  const stores = new Set();
  for (const row of rows) {
    if (keys.has(row.key)) errors.push(`duplicate key: ${row.key}`);
    keys.add(row.key);
    const address = { local: row.store.name, server: row.store.api }[row.store.kind];
    if (!address || stores.has(address)) errors.push(`${row.key}: invalid or duplicate store ${address}`);
    stores.add(address);
    if (!["choice", "toggle"].includes(row.type)) errors.push(`${row.key}: unknown type ${row.type}`);
    if (row.type === "choice" && !row.choices?.some(({ value }) => value === row.default)) {
      errors.push(`${row.key}: invalid default ${row.default}`);
    }
    if (row.type === "toggle" && typeof row.default !== "boolean") errors.push(`${row.key}: expected boolean default`);
    // R143-S2b: サーバーの項目の書き方の足し（body＝POST の本文の鍵の道・read＝今の値を読む GET の道・live＝固定時刻の頁では書かない・
    // fail＝書けなかったときの文）。どれも省略可・形が違えば赤
    const { body, read, live, fail } = row.store;
    if (body !== undefined && (row.store.kind !== "server" || !Array.isArray(body) || !body.length
      || !body.every((part) => typeof part === "string" && /^[A-Za-z]+$/.test(part)))) errors.push(`${row.key}: invalid store body`);
    if (read !== undefined && read !== true && !(typeof read === "string" && read.startsWith("/api/"))) errors.push(`${row.key}: invalid store read`);
    if (live !== undefined && live !== true) errors.push(`${row.key}: invalid store live`);
    const labels = [SETTINGS_SECTIONS[row.section], row.label, ...(row.choices || []).map((c) => c.label)];
    if (row.hint) labels.push(row.hint);
    if (fail !== undefined) labels.push(fail);
    for (const lang of ["ja", "en"]) {
      for (const label of labels) {
        if (!dictionaries[lang].includes(label)) errors.push(`${row.key}: missing ${lang} label ${label}`);
      }
    }
  }
  return errors;
}
