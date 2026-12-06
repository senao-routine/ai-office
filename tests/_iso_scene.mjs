// 実際の IsoScene.update を WebGL コンテキストなしで進める。
import { registerHooks } from "node:module";
import * as THREE from "../ui/vendor/three/three.module.min.js";
import { buildWorld } from "../ui/core/world.js";
import { walkGraph } from "../ui/core/nav.js";
import { M } from "../ui/core/layout_specs.js";

const clockURL = "data:text/javascript," + encodeURIComponent(`
  export let frozen = false;
  export const freeze = value => { frozen = value; };
  export const now = () => 0, loop = () => () => {};
  export const localHour = () => 11, rand = () => .5, resetRand = () => {};
  export const randState = () => 0, withRandState = (_state, build) => build();
`);
registerHooks({ resolve(specifier, context, next) {
  if (specifier === "/ui/platform/clock.js") return { url: clockURL, shortCircuit: true };
  if (specifier.startsWith("/ui/")) return next(new URL(`..${specifier}`, import.meta.url).href, context);
  return next(specifier, context);
} });
const { freeze } = await import(clockURL);
const { IsoScene } = await import("../ui/iso/scene3d.js");
const { makeSkeleton } = await import("../ui/iso/robot.js");
export const agent = (id, extra = {}) => ({ projectId: id, state: "working", verb: "Reading", target: "guide.md", ...extra });
export const world = (roster, level = 1) => buildWorld({ roster, growth: { byProject: { a: { xp: level * 100, level } } } });
const markers = count => Array.from({ length: count }, () => new THREE.Object3D());
export function scene(frozen = false) {
  freeze(frozen);
  const s = Object.create(IsoScene.prototype);
  s._setLayoutModel(M);
  Object.assign(s, {
    container: { clientWidth: 800, clientHeight: 600 }, _w: 800, _h: 600,
    actors: new Map(), levels: new Map(), levelUps: new Map(), attnResolved: new Map(),
    markerSince: new Map(), chibiGone: new Map(), chibiPool: [], seeded: false,
    displays: { update() {} }, monitors: { userData: { clock: { userData: { minutes: 660 } } } },
    _applyHour() {}, _lampIntensity: 2.8, materials: { lampWarm: {} },
    cleaner: new THREE.Object3D(), _cleanerTotal: 100, navGraph: walkGraph(),
    boss: makeSkeleton(), bossAccent: new THREE.Color(),
    attnMarkers: markers(6), thinkMarkers: markers(6), chatMarkers: markers(4), doneMarkers: markers(4),
    robots: { begin() {}, push() {}, end() {}, faces: { render() {} } },
    prepareWorld: world => world, // Static rebuilding is covered by iso_growth.test.mjs.
    excursionFor() {}, idleLifeFor() {}, _archFor() {},
    anchorFor(a) { return { x: a.id === "b" ? 2 : -2, z: 1, y: 0, yaw: 0 }; },
  });
  return s;
}
