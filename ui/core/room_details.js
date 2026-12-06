import { EVIDENCE_ERRAND } from "./errand.js";
import { tintHash, tintIndex } from "./pxroom.js";

export const MONTH_TILES = Object.freeze(Array.from({ length: 12 }, (_, i) => "month" + String(i + 1).padStart(2, "0")));
export const BADGE_TILES = Object.freeze(["badgeCircle", "badgeTriangle", "badgeSquare", "badgeDiamond",
  "badgeStar", "badgeCross", "badgeDrop", "badgeHex"]);
export const DETAIL_SIZES = Object.freeze(Object.fromEntries([
  ...[18, 16, 20, 18, 16, 20, 16, 16, 18, 17, 16, 18].map((w, i) => [MONTH_TILES[i], [w, 24]]),
  ...BADGE_TILES.map((name) => [name, [5, 5]]),
  ["spark0", [7, 7]], ["spark1", [7, 7]], ["spark2", [7, 7]],
  ["steam0", [4, 5]], ["steam1", [4, 5]], ["projectFlag", [7, 8]],
]));
export const SEASONAL_KEY = "aioffice.seasonalDecor";

export const projectBadges = (keys, prev = null) => tintIndex(keys, BADGE_TILES.length, prev);
export const projectBadge = (key, indexes) => BADGE_TILES[indexes?.get(String(key)) ?? tintHash(key) % BADGE_TILES.length];

export const CHEER_SECONDS = 1.2;
// Keep the newest event even when its gesture is suppressed. A later poll,
// a stationary frame, or a dismissed question must never replay that event.
export function evidenceCheer(actor, previous, t, stationary, live) {
  const at = actor.evidenceAt;
  const last = previous?.ev ?? null;
  const eligible = live && stationary && !actor.attention && !actor.leaving && actor.zone !== "queue";
  let since = eligible ? previous?.since ?? null : null;
  if (since !== null && (t < since || t >= since + CHEER_SECONDS)) since = null;
  if (Number.isFinite(at) && (last === null || at > last + EVIDENCE_ERRAND.jitter)) {
    const e = actor.evidence;
    since = eligible && EVIDENCE_ERRAND.kinds.includes(e?.kind) && e.ago >= 0 && e.ago <= EVIDENCE_ERRAND.fresh ? t : null;
  }
  return { ev: Number.isFinite(at) && (last === null || at > last) ? at : last, since };
}
