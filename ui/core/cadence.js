// 秒数は呼び出し側の時計で測る。履歴のないイベントは Infinity。
export function frameRate({ surface = "room", mode = "auto", moving = false,
  sinceMotion = Infinity, sinceTouch = Infinity, sinceDrop = Infinity } = {}) {
  if (surface === "pip") return mode === "calm" ? 8 : 12;
  if (mode === "calm") return surface === "phone" ? 30 : 24;
  if (sinceDrop < 10) return 30;
  return moving || sinceMotion <= .8 || sinceTouch < 2 ? 60 : 30;
}
