import test from "node:test";
import assert from "node:assert/strict";
import {
  SETTINGS_SCHEMA, decodeLocalSetting, encodeLocalSetting, settingsByKey, settingsForSurface, validateSettingsSchema,
} from "./settings_schema.js";

// 配布する辞書そのもののキーで照合する。core の実装は HUD に依存しない。
const strings = await import(new URL("../hud/strings.js", import.meta.url));
const dictionaries = strings.dictKeys();
const errorsFor = (rows) => validateSettingsSchema(rows, dictionaries);

test("設定表のキー・保存先は一意で、全ての既定値と表示文言を使える", () => {
  assert.deepEqual(errorsFor(SETTINGS_SCHEMA), []);
});

test("同じキー・同じ保存先・選べない既定値を検出する", () => {
  for (const setting of [settingsByKey.smooth, settingsByKey.lang]) {
    const errors = errorsFor([setting, { ...setting, default: "unknown" }]);
    assert.ok(errors.some((e) => e.includes("duplicate key")));
    assert.ok(errors.some((e) => e.includes("duplicate store")));
    assert.ok(errors.some((e) => e.includes("invalid default")));
  }
});

test("片方の言語で欠けた見出し・項目名・ヒント・選択肢を検出する", () => {
  const setting = settingsByKey.smooth;
  for (const lang of ["ja", "en"]) {
    const missing = ["set_section_motion", setting.label, setting.hint, setting.choices[1].label];
    const incomplete = { ...dictionaries, [lang]: dictionaries[lang].filter((k) => !missing.includes(k)) };
    assert.equal(validateSettingsSchema([setting], incomplete).length, missing.length);
  }
});

test("様式ごとのテーマと画面の選択肢を保ち、全様式からなめらかさを設定できる", () => {
  for (const surface of ["cockpit", "app", "iso"]) {
    const rows = settingsForSurface(surface);
    const themes = rows.filter((row) => row.label === "set_theme");
    assert.deepEqual(themes.map((row) => row.key), [surface === "cockpit" ? "cockpitTheme" : "theme"]);
    const styles = rows.find((row) => row.key === "style").choices.map((c) => c.value);
    assert.equal(styles.includes("pixel"), surface !== "cockpit");
    assert.ok(rows.some((row) => row.key === "smooth"));
  }
});

test("なめらかさは控えめだけを保存し、自動に戻したらキーを消す", () => {
  const setting = settingsByKey.smooth;
  assert.equal(setting.store.name, "aioffice.motion.smooth");
  assert.equal(encodeLocalSetting(setting, "calm"), "calm");
  assert.equal(encodeLocalSetting(setting, "auto"), null);
  assert.equal(decodeLocalSetting(setting, "calm"), "calm");
  assert.equal(decodeLocalSetting(setting, null), "auto");
  assert.equal(decodeLocalSetting(setting, "unknown"), "auto");
});

test("R142-S1-A2 数字キーで許可: 明るい画面だけ・出荷時はオフ（保存を外す）・壊れた値はオフ・全部 1 キーと危ない種類は 2 回は選んだ時だけ保存", () => {
  const setting = settingsByKey.allowKey;
  assert.deepEqual(setting.surfaces, ["app"]);
  assert.equal(setting.store.name, "aioffice.app.allowKey");
  assert.deepEqual(setting.choices.map((c) => c.value), ["all", "danger2", "off"]);
  assert.equal(setting.default, "off", "出荷時はオフ（本人の裁定 2026-11-21）＝戻すのは本人が次に決めた時だけ");
  assert.equal(encodeLocalSetting(setting, "off"), null);
  for (const value of ["all", "danger2"]) {
    assert.equal(encodeLocalSetting(setting, value), value);
    assert.equal(decodeLocalSetting(setting, value), value);
  }
  for (const raw of [null, "", "ALL", "1", "on", "danger"]) assert.equal(decodeLocalSetting(setting, raw), "off", String(raw));
  for (const surface of ["cockpit", "iso"]) assert.ok(!settingsForSurface(surface).some((row) => row.key === "allowKey"), surface);
  assert.ok(settingsForSurface("app").some((row) => row.key === "allowKey"));
});

test("R143-S2b ボスの下書きを出す: 明るい画面の「表示」だけ・既定オン・既存の POST /api/boss/config の report.drafts・今の値は GET /api/boss/drafts", () => {
  const setting = settingsByKey.bossDrafts;
  assert.deepEqual(setting.surfaces, ["app"], "iso・pixel・cockpit の ⚙ には出さない（コックピットの ⚙ は 6 群のまま）");
  assert.equal(setting.section, "display");
  assert.equal(setting.type, "toggle");
  assert.equal(setting.default, true, "既定オン（本人の裁定 2026-11-26）");
  assert.deepEqual(setting.store, { kind: "server", api: "/api/boss/config", body: ["report", "drafts"], read: "/api/boss/drafts",
    live: true, fail: "set_boss_drafts_fail" }, "新しい口を作らない・固定時刻の頁では書かない");
  for (const surface of ["cockpit", "iso", "pixel"]) assert.ok(!settingsForSurface(surface).some((row) => row.key === "bossDrafts"), surface);
  const app = settingsForSurface("app").filter((row) => row.section === "display").map((row) => row.key);
  assert.ok(app.indexOf("bossDrafts") === app.indexOf("labels") + 1, "明るい画面だけの表示の行（名札）の次");
  // 書き方の足しの形が違えば赤
  for (const [store, why] of [[{ body: [] }, "invalid store body"], [{ body: ["report", 1] }, "invalid store body"],
    [{ read: "boss/drafts" }, "invalid store read"], [{ live: 1 }, "invalid store live"], [{ fail: "no_such_label" }, "missing ja label"]]) {
    const errors = errorsFor([{ ...setting, store: { ...setting.store, ...store } }]);
    assert.ok(errors.some((e) => e.includes(why)), `${JSON.stringify(store)}: ${errors}`);
  }
});

test("通知の既存データを 1 / 0 で読み書きする", () => {
  const setting = settingsByKey.notify;
  for (const [value, raw] of [[true, "1"], [false, "0"]]) {
    assert.equal(encodeLocalSetting(setting, value), raw);
    assert.equal(decodeLocalSetting(setting, raw), value);
  }
});
