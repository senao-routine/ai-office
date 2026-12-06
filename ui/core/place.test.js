// R144-M3-S2b-1 場所の札の純関数（ui/core/place.js）と、その文言（ui/hud/strings.js の ja／en の対・「閉じた」と「終わった」の分け方）。
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { PLACE_BUNDLES, PLACE_REASONS, PLACE_WHERE, bundleOf, placeKeys, placeView } from "./place.js";

const stringsURL = new URL("../hud/strings.js", import.meta.url);
const source = readFileSync(stringsURL, "utf8").replace(/from "(\.[^"]+)"/g,
  (_, path) => `from "${new URL(path, stringsURL).href}"`);
const { __DICT } = await import("data:text/javascript;base64," + Buffer.from(source + "\nexport { DICT as __DICT };\n").toString("base64"));

test("place: here・hosted は札だけ（外で動いていない＝1 行は出さない）", () => {
  assert.deepEqual(placeView({ answer: "here", termId: "t" }), { tag: "place_here", bundle: null, reason: null, next: null, ended: false });
  assert.deepEqual(placeView({ answer: "hosted" }), { tag: "place_hosted", bundle: null, reason: null, next: null, ended: false });
});

test("place: elsewhere は場所の札と 1 行（理由＋次の一手）・言い方は「別の所で動いている」", () => {
  for (const where of PLACE_WHERE) {
    assert.deepEqual(placeView({ answer: "elsewhere", where }),
      { tag: `place_${where}`, bundle: "elsewhere", reason: `place_why_${where}`, next: `place_next_${where}`, ended: false });
  }
  assert.equal(placeView({ answer: "elsewhere", where: "host" }).tag, null, "閉じた語の外の札は出さない");
});

test("place: unknown は札なしの 1 行・待てば通る（not_listed_yet・stopping）と確かめられない（ほか）に束ねる", () => {
  for (const reason of PLACE_REASONS) {
    const got = placeView({ answer: "unknown", reason });
    assert.equal(got.tag, null);
    assert.equal(got.bundle, ["not_listed_yet", "stopping"].includes(reason) ? "wait" : "unknown", reason);
    assert.deepEqual([got.reason, got.next, got.ended], [`place_why_${reason}`, `place_next_${reason}`, false]);
  }
  assert.equal(placeView({ answer: "unknown", reason: "bogus" }).reason, null);
});

test("place: 5 つの言い方（計画 3.3.3）", () => {
  assert.deepEqual(PLACE_BUNDLES, ["wait", "elsewhere", "unknown", "setting", "limit"]);
  for (const code of ["busy", "waiting", "draft", "not_listed_yet", "pending", "reopening", "stopping", "still_listed"]) {
    assert.equal(bundleOf("unknown", code), "wait", code);
  }
  for (const code of ["replace_off", "flag_blocked_version", "cannot_reproduce", "skip_permissions_window", "place_unavailable"]) {
    assert.equal(bundleOf("unknown", code), "setting", code);
  }
  assert.equal(bundleOf("unknown", "too_many"), "limit");
  assert.equal(bundleOf("elsewhere", "tmux"), "elsewhere");
  assert.equal(bundleOf("unknown", "query"), "unknown");
});

test("place: R2-7「閉じた」は一覧に無い かつ free のときだけ（片方では何も出さない＝送信欄を隠さない）", () => {
  assert.deepEqual(placeView({ answer: "free" }, { listed: false }),
    { tag: "place_ended", bundle: null, reason: "place_why_ended", next: "place_next_ended", ended: true });
  assert.equal(placeView({ answer: "free" }, { listed: true }).ended, false, "一覧にある free を閉じたと言った");
  assert.equal(placeView({ answer: "free" }).ended, false, "一覧にあるかが分からない回は閉じたと言わない");
  for (const v of [{ answer: "elsewhere", where: "tmux" }, { answer: "unknown", reason: "query" }, { answer: "here" }, null]) {
    assert.equal(placeView(v, { listed: false }).ended, false, "free でない答えで閉じたと言った");
  }
});

test("place: 読めない答えは何も出さない（拒否は判定だけ・表示は保つ）", () => {
  for (const v of [null, undefined, "free", 3, [], {}, { answer: "FREE" }, { answer: "maybe" }]) {
    assert.deepEqual(placeView(v, { listed: false }), { tag: null, bundle: null, reason: null, next: null, ended: false });
  }
});

test("place の語: ja／en の辞書に全部の鍵がそろう・ja の「閉じた」は M3 の語・「終わった」は使わない（ボスの鍵だけ）", () => {
  for (const key of placeKeys()) {
    assert.equal(typeof __DICT.ja[key], "string", `ja に無い: ${key}`);
    assert.equal(typeof __DICT.en[key], "string", `en に無い: ${key}`);
    assert.ok(__DICT.ja[key] && __DICT.en[key], key);
  }
  const ja = Object.entries(__DICT.ja).filter(([k]) => k.startsWith("place_"));
  assert.deepEqual(ja.filter(([, v]) => String(v).includes("終わった")).map(([k]) => k), [], "場所の札の語に「終わった」");
  assert.equal(__DICT.ja.place_ended, "閉じた");
  assert.deepEqual(ja.map(([k]) => k).sort(), Object.keys(__DICT.en).filter((k) => k.startsWith("place_")).sort());
});
