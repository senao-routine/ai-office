// Screen expressions are pure: callers supply elapsed seconds and the actor seed.
export const FACE_KEYS = Object.freeze([
  "idle", "blink", "focus", "think", "question", "happy", "sleepy", "alert",
]);

const mod = (value, period) => ((value % period) + period) % period;

/** 表情を描く最後に適用する。瞬きのコマでも挙手や思考の状態は続く。 */
export function blinkFace(face, t, seed = 0, resting = false) {
  const period = 5.5 + mod(seed, 1) * 1.5;
  return !resting && mod(t + seed * .91, period) >= period - .16 ? "blink" : face;
}

/** Agent state → atlas key. No history: seeking backwards yields the same face. */
export function exprFor(agent, t = 0, seed = 0) {
  const time = Number.isFinite(t) ? t : 0;
  const phaseSeed = Number.isFinite(seed) ? seed : 0;
  const state = agent?.state;
  if (agent?.attention || state === "attention") return "question";
  if (state === "alert" || agent?.kind === "alert") return "alert";
  if (state === "resting") {
    return mod(time + phaseSeed * 2.3, 14) < 10 ? "sleepy" : "happy";
  }
  if (state === "thinking" || agent?.kind === "think") return "think";
  if (state === "working" || state === "waiting") {
    return blinkFace(state === "working" ? "focus" : "idle", time, phaseSeed);
  }
  return "idle";
}
