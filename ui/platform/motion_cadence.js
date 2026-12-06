import { frameRate } from "../core/cadence.js";
import { now } from "./clock.js";

// 描かない rAF にも dt が届く。12fps の小窓自身の間引きを処理落ちと数えない。
export function motionCadence(host) {
  let touched = -Infinity, dropped = -Infinity, readAt = -Infinity;
  let mode = "auto", rate = 0, next = 0;
  const touch = () => { touched = now(); };
  host.addEventListener("pointerdown", touch, { passive: true });
  const drag = (e) => { if (e.buttons || e.pointerType === "touch") touch(); };
  host.addEventListener("pointermove", drag, { passive: true });
  return {
    due(surface, scene, t, dt) {
      if (dt > .05) dropped = t;
      if (t - readAt >= 1) {
        readAt = t;
        try { mode = localStorage.getItem("aioffice.motion.smooth") === "calm" ? "calm" : "auto"; }
        catch { mode = "auto"; }
      }
      const fps = frameRate({ ...scene?.motionState?.(), surface, mode, sinceTouch: t - touched, sinceDrop: t - dropped });
      if (fps !== rate) { next = t; rate = fps; }
      // rAF の端数を次に残す。16.67ms にわずかに届かないだけで描画数が半減するのを防ぐ。
      if (t + .001 < next) return false;
      next += (Math.floor((t + .001 - next) * fps) + 1) / fps;
      return true;
    },
    dispose() {
      host.removeEventListener("pointerdown", touch);
      host.removeEventListener("pointermove", drag);
    },
  };
}
