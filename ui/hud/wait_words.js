// Shared by the room overlays and the desktop dictionary.
export const WAIT_WORDS = {
  ja: {
    zone_wait: "待機場所", wait_turn: "順番待ち", wait_number: (n) => `順番 ${n}`,
    wait_quota: "枠待ち", wait_idle: "指示待ち",
  },
  en: {
    zone_wait: "Waiting area", wait_turn: "Waiting in line", wait_number: (n) => `In line ${n}`,
    wait_quota: "Quota", wait_idle: "Awaiting input",
  },
};
