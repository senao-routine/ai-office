import { decodeLocalSetting, settingsByKey } from "../core/settings_schema.js";

export function readRobotColor() {
  const setting = settingsByKey.robotColor;
  try { return decodeLocalSetting(setting, localStorage.getItem(setting.store.name)); }
  catch { return setting.default; }
}
