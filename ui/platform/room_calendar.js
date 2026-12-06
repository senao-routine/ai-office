// Calendar input comes from the shared clock, including its local day and
// lighting rules. A frozen page has no calendar until a preview is requested.
import { absenceDays, epochNow, frozen } from "./clock.js";
import { SEASONAL_KEY } from "../core/room_details.js";

const params = new URLSearchParams(typeof location === "undefined" ? "" : location.search);
const previewMonth = Number(params.get("month"));
let minute, day;
export function localDay() {
  if (frozen) return "";
  const epoch = epochNow();
  const next = Math.floor(epoch / 60);
  if (next !== minute) { minute = next; day = absenceDays(epoch, epoch)[0]; }
  return day;
}

export function readSeasonalDecor() {
  try { return localStorage.getItem(SEASONAL_KEY) !== "0"; } catch { return true; }
}

export function roomCalendar(enabled, lightStage) {
  const month = Number.isInteger(previewMonth) && previewMonth >= 1 && previewMonth <= 12
    ? previewMonth : Number(localDay().slice(5, 7));
  return { lightStage, month: enabled ? month : 0, coffee: enabled && lightStage === "morning" };
}
