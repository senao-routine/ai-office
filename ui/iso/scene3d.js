// 3Dアイソメ・レンダラ本体。world（core が作る純データ）を受け取って絵にする。
// 契約は mount/update/dispose の3つだけ。
import { chibiBounce } from "/ui/core/overlay.js";
import {
  chatBlend, chatPose, chatSpeaker, chibiPhase, chibiPose, mixPose, pathTravel, poseFor,
  relaxPose, routeDuration, routeMotion, seedOf, smoothstep, thinkingPose, walkPhaseFor, walkPose,
  approvalPose, celebratePose, enterPose, leavePose, questionPose, readPose, runPose,
  APPROVAL_SECONDS, ENTER_SECONDS, LEAVE_SECONDS, CELEBRATE_SECONDS, waitWavePhase,
  celebrationFlash, WALK_SPEED,
} from "/ui/core/anim.js";

import { excursionFor, idleLifeFor } from "/ui/core/life.js";
import { actFor, deskAction } from "/ui/core/act.js";
import { attnKind, waitSeconds } from "/ui/core/kind.js";
import { exprFor, blinkFace } from "/ui/core/expr.js";
import { growthChanges } from "/ui/core/growth.js";
import { createDirector } from "/ui/core/broadcast.js";
import { routePath } from "/ui/core/nav.js";
import { buildLayout } from "/ui/core/layout.js";
import { DEFAULT_SPEC } from "/ui/core/layout_specs.js";
import { decorationsFor, specFor, tierFor } from "/ui/core/tier.js";
import { createGrowth } from "/ui/platform/growth.js";
import { frozen, localHour, rand, resetRand, randState, withRandState } from "/ui/platform/clock.js";
import * as THREE from "/ui/vendor/three/three.module.min.js";
import {
  buildMonitors, buildOffice, officeStops, projectSignAnchors,
  floorTexture, floorNormalTexture, updateClock, keyboardTexture, rugTexture, skyTexture, woodTexture,
} from "./office.js";
import {
  LOBSTER_TINT, GRAPHITE_TINT, BOT_TINT, RobotBatch, applyPose, makeChibiSkeleton, makeCleanerBot, makeSkeleton,
  shellTintFor,
} from "./robot.js";
import { SHELL_COLORS } from "/ui/core/archetype.js";
import { assignMeetingRooms, assignRestSpots, assignSeats, assignOverflow, stableIndex } from "/ui/core/world.js";

import { ActivityScreens, boardTexture } from "./screens.js";
import { gaitMotion, glanceSources, nearbyLook, placeActor, ROOM_AZIMUTH, ROOM_ELEVATION, trackValue, walkYaw } from "./actor_motion.js";
import { clipFor, createRigKit, STAND_LEAN_SECONDS, transitionWeight } from "./rigbot.js";
import { leafAtlasTexture } from "./plants.js";
import { PostProcess } from "./post.js";
import { roomEnvironment } from "./env.js";
import { markerTexture } from "./markers.js";

const CAPACITY = 40;                 // 同時に描けるロボット数の上限（本人32+ボス+会議チビ最大8・R56）
const CHIBI_MAX = 8;                 // 会議チビロボの総数上限（席は4室×4だが描画予算で全体8体）
// R74: 会議に使うのは主要3室（第1/第2/第4）。2席しかない第3会議室は**予備**＝
// 主要3室が満席のときだけ開く（ユーザー仕様「合計3つの会議室が使われる」）。
const RESERVE_ROOMS = ["meet3"];
// R135: 埋め込みの窓の寄せ方（frame: "fill"）。人と机の範囲の外側に残す余白（窓の 3% ずつ）・人の箱（半径と高さ＝頭の上まで）・
// 机の島の高さ（モニタの上端まで）・範囲が変わったときの寄せ直しの長さ（秒・live の時計だけ）。
const FILL_MARGIN = 0.94;
const FILL_PERSON_R = 0.45;
const FILL_PERSON_H = 2.4;
const FILL_DESK_H = 1.35;
const FILL_TWEEN_S = 0.8;
const CHIBI_WHITE = new THREE.Color(0xffffff);   // チビのアクセント淡色化（lerp先）
// Linear RGB stays <= .85, below bloom's 1.0 threshold; no additive/emissive light.
const CELEBRATION_REFLECTION = new THREE.Color(.85, .80, .70);
// 胸リングの状態色。HUD側のドットと同じ意味（作業=セージ/待機=琥珀/❗=赤/休憩=灰/外部=茶）
const ACCENTS = {
  attention: new THREE.Color(0xc0483a),
  working: new THREE.Color(0x7a9469),
  waiting: new THREE.Color(0xc28a3a),
  resting: new THREE.Color(0xb4aca0),
  external: new THREE.Color(0x8a6a45),
};
function accentFor(agent) {
  if (agent.attention) return ACCENTS.attention;
  if (agent.zone === "external") return ACCENTS.external;
  if (agent.state === "working") return ACCENTS.working;
  if (agent.state === "waiting") return ACCENTS.waiting;
  return ACCENTS.resting;
}
const std = (o) => new THREE.MeshStandardMaterial(o);
// Guide specifies daylight values; the morning/evening anchors are 07/11/18h.
// Outside that range hold the nearest daylight preset (no night scene).
const DAY_KEY = new THREE.Vector3(-15, 17, -19);
const HOUR_PRESETS = [
  { hour: 7, color: new THREE.Color(0xf4ecff), intensity: 1.35,
    position: new THREE.Vector3(-15, Math.hypot(15, 19) * Math.tan(28 * Math.PI / 180), -19), lamp: 2.2 },
  { hour: 11, color: new THREE.Color(0xffffff), intensity: 1.70, position: DAY_KEY, lamp: 2.2 },
  { hour: 18, color: new THREE.Color(0xd9d2ff), intensity: 1.20, position: DAY_KEY, lamp: 3.4 },
];

/** Guide §3: clearcoat/sheen use Physical materials; glass stays Standard. */
export function makeMaterials(quality = "high") {
  const tile = (file, texture = rugTexture()) => { texture.userData.file = file; return texture; };
  const oak = tile("oak_floor.webp", floorTexture());
  const crossOak = tile("oak_floor.webp", floorTexture()); crossOak.rotation = Math.PI / 2;
  for (const texture of [oak, crossOak]) texture.repeat.set(1 / 1.2, 1 / 1.2);
  const linenMap = tile("linen.webp"), feltMap = tile("felt.webp"), juteMap = tile("jute.webp");
  const rattanMap = tile("rattan.webp");
  const sky = tile("window_day.webp", skyTexture());
  const rugArt = rugTexture(); rugArt.repeat.set(1, 1);
  rugArt.wrapS = rugArt.wrapT = THREE.ClampToEdgeWrapping; tile("rugart.webp", rugArt);
  const cloth = { color: 0xb6bcff, roughness: .95, map: linenMap, vertexColors: true };
  const linen = quality === "mobile" ? std(cloth) : new THREE.MeshPhysicalMaterial({ ...cloth,
    sheen: .4, sheenColor: 0xf0f2ff, sheenRoughness: .85 });
  const leafCard = std({ color: 0xffffff, roughness: .65, map: leafAtlasTexture(),
    alphaTest: .5, side: THREE.DoubleSide, vertexColors: true });
  const artCanvas = document.createElement("canvas"); artCanvas.width = 512; artCanvas.height = 320;
  const ctx = artCanvas.getContext("2d");
  ctx.fillStyle = "#f1ede7"; ctx.fillRect(0, 0, 512, 320);
  ctx.strokeStyle = "#5f7d59"; ctx.lineWidth = 3;
  for (const x of [128, 384]) {
    ctx.beginPath(); ctx.moveTo(x, 280); ctx.lineTo(x, 40);
    for (let y = 75; y < 260; y += 35) {
      ctx.moveTo(x, y + 20); ctx.lineTo(x - 35, y); ctx.moveTo(x, y + 30); ctx.lineTo(x + 35, y + 10);
    }
    ctx.stroke();
  }
  const artMap = new THREE.CanvasTexture(artCanvas); artMap.colorSpace = THREE.SRGBColorSpace;
  return {
    base: std({ color: 0xe8e8f4, roughness: .85 }),
    floor: std({ color: 0xffffff, roughness: .35, map: oak,
      normalMap: floorNormalTexture(), normalScale: new THREE.Vector2(.25, .25) }),
    floor2: std({ color: 0xf6f8ff, roughness: .40, map: oak }),
    woodFloor: std({ color: 0xeef0fa, roughness: .45, map: crossOak }),
    darkFloor: std({ color: 0x3a3f66, roughness: .85 }),
    white: new THREE.MeshPhysicalMaterial({ color: 0xf6f7fd, roughness: .70 }),
    // Neutral material color: the palette is supplied once by instanceColor.
    shell: new THREE.MeshPhysicalMaterial({ color: 0xffffff, roughness: .32, clearcoat: .70,
      clearcoatRoughness: .18, envMapIntensity: 1.0, vertexColors: true }),
    dark: std({ color: 0x23213a, roughness: .55, metalness: .10 }),
    darker: std({ color: 0x1d1b30, roughness: .60, metalness: .10 }),
    steel: std({ color: 0x9a9ab4, roughness: .35, metalness: .85 }),
    wood: new THREE.MeshPhysicalMaterial({ color: 0xf6f7fd, roughness: .30,
      clearcoat: .15, clearcoatRoughness: .4 }),
    wood2: new THREE.MeshPhysicalMaterial({ color: 0xf2f3fb, roughness: .32,
      clearcoat: .15, clearcoatRoughness: .4 }),
    seat: std({ color: 0xd0c3ff, roughness: .90, map: feltMap }),
    seatB: std({ color: 0xb3e0ff, roughness: .90, map: feltMap }),
    seatC: std({ color: 0xf0e3ff, roughness: .90, map: feltMap }),
    sofa: linen, sofaB: linen, linen,
    sofaC: std({ color: 0x93ccff, roughness: .92, map: linenMap }),
    cushionA: std({ color: 0xd0c3ff, roughness: .95, map: linenMap }),
    cushionB: std({ color: 0xf0f0f8, roughness: .95, map: linenMap }),
    cushionC: std({ color: 0xb3e0ff, roughness: .95, map: linenMap }),
    rug: std({ color: 0xffffff, roughness: 1, map: juteMap }),
    rugB: std({ color: 0xf0f4ff, roughness: 1, map: juteMap }),
    rugArt: std({ color: 0xffffff, roughness: .95, map: rugArt }),
    panelA: std({ color: 0xf2ebff, roughness: .95, map: feltMap }),
    panelB: std({ color: 0xdcf0ff, roughness: .95, map: feltMap }),
    felt: std({ color: 0xffffff, roughness: .95, map: feltMap }),
    paper: std({ color: 0xf7f7fc, roughness: .92 }),
    mugA: new THREE.MeshPhysicalMaterial({ color: 0xe0538a, roughness: .40, clearcoat: .5 }),
    mugB: new THREE.MeshPhysicalMaterial({ color: 0x4fc9ff, roughness: .40, clearcoat: .5 }),
    mugC: new THREE.MeshPhysicalMaterial({ color: 0x7c5cff, roughness: .40, clearcoat: .5 }),
    bookA: std({ color: 0x7c5cff, roughness: .85 }),
    bookB: std({ color: 0x4f8dff, roughness: .85 }),
    bookC: std({ color: 0xe0538a, roughness: .85 }),
    bookD: std({ color: 0x5c5a7a, roughness: .85 }),
    bookE: std({ color: 0xf5a524, roughness: .85 }),
    leaf: leafCard, leaf2: leafCard, leafCard,
    pot: new THREE.MeshPhysicalMaterial({ color: 0xf0f0f8, roughness: .35, clearcoat: .25 }),
    potTerra: std({ color: 0xe8e8f4, roughness: .80 }),
    kbd: std({ color: 0xeef0fa, roughness: .60, map: keyboardTexture() }),
    sky: std({ color: 0xffffff, roughness: .20, map: sky, emissiveMap: sky,
      emissive: 0xffffff, emissiveIntensity: 1.10 }),
    accent: new THREE.MeshBasicMaterial({ color: 0xffffff, toneMapped: false }),
    visor: new THREE.MeshPhysicalMaterial({ color: 0x262626, roughness: .12,
      clearcoat: 1, clearcoatRoughness: .08 }),
    glass: std({ color: 0xa9c8ff, roughness: .04, transparent: true, opacity: .16,
      envMapIntensity: 1.4, depthWrite: false, side: THREE.DoubleSide }),
    glassPane: std({ color: 0xdfe9ff, roughness: .04, transparent: true, opacity: .10,
      envMapIntensity: 1.4, depthWrite: false, side: THREE.DoubleSide }),
    joint: std({ color: 0x5e5a55, roughness: .70, vertexColors: true }),
    // R96-D: Tripo 生成什器（色は頂点色に焼いてある＝全部 1 バッチ）
    generated: std({ color: 0xffffff, roughness: .72, vertexColors: true }),
    shadow: new THREE.MeshBasicMaterial({ map: softShadowTexture(), color: 0x2c2647,
      transparent: true, depthWrite: false, opacity: .50 }),
    islandShadow: new THREE.MeshBasicMaterial({ map: softShadowTexture(), color: 0x4a4386,
      transparent: true, depthWrite: false, opacity: .20 }),
    glowW: glowMaterial(0xffd9a0),
    crown: std({ color: 0xd8b45c, metalness: .70, roughness: .30 }),
    lampWarm: std({ color: 0xffe3b0, emissive: 0xffc87a, emissiveIntensity: 1.3,
      roughness: .40, toneMapped: false }),
    rattan: std({ color: 0xc9c9d8, roughness: .75, map: rattanMap }),
    wallart: new THREE.MeshBasicMaterial({ color: 0xffffff, map: artMap }),
    signWood: std({ color: 0xc9c9d8, roughness: .70 }),
    board: new THREE.MeshBasicMaterial({ map: boardTexture() }),
  };
}

/** 白のラジアルグラデーション（影・グローで共用する版の素）。 */
function radialTexture(inner, mid) {
  const c = document.createElement("canvas");
  c.width = 256; c.height = 256;
  const g = c.getContext("2d");
  const grd = g.createRadialGradient(128, 128, 8, 128, 128, 128);
  grd.addColorStop(0, `rgba(255,255,255,${inner})`);
  grd.addColorStop(0.55, `rgba(255,255,255,${mid})`);
  grd.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grd; g.fillRect(0, 0, 256, 256);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}
let _softShadowTex = null;
function softShadowTexture() {
  if (!_softShadowTex) _softShadowTex = radialTexture(1.0, 0.45);
  return _softShadowTex;
}
let _glowTex = null;
function glowMaterial(color) {
  if (!_glowTex) _glowTex = radialTexture(0.85, 0.28);
  return new THREE.MeshBasicMaterial({
    map: _glowTex, color, transparent: true, blending: THREE.AdditiveBlending,
    depthWrite: false, toneMapped: false, opacity: .12, side: THREE.DoubleSide });
}

export class IsoScene {
  constructor(container, options = {}) {
    this.container = container;
    this.tierCap = options.tierCap ?? null;
    this.actors = new Map();          // id → {nodes, from, to, startedAt, seed}
    this.disposed = false;
    this.growth = createGrowth();
    this._setLayoutModel(DEFAULT_SPEC);
    this.layoutKey = "M:legacy";
    this.seeded = false;              // 初回描画を済ませたか（出勤演出の出し分け）

    const q = new URLSearchParams(typeof location === "undefined" ? "" : location.search);
    this.streaming = q.get("stream") === "1";
    // R96-D2（本人裁定 D・2026-09-16）: 既定は Tripo 生成のリグ付きロボ。?rig=0 で従来の procedural、?rig=2 でハイブリッド C（比較用）。
    this.rigMode = q.has("rig") ? (Number(q.get("rig")) || 0) : 1;
    this.rigOn = this.rigMode > 0;
    const requestedQuality = this.streaming ? "off" : q.get("quality") || "high";
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.post = new PostProcess(this.renderer, {
      quality: requestedQuality, tilt: q.get("tilt") === "1",
    });
    this.renderer.setPixelRatio(Math.min(
      typeof window === "undefined" ? 1 : (window.devicePixelRatio || 1),
      this.post.quality === "mobile" ? 1.5 : 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = q.get("shadow") === "vsm" ? THREE.VSMShadowMap : THREE.PCFShadowMap;
    this.renderer.toneMapping = THREE.NeutralToneMapping;
    this.renderer.toneMappingExposure = 1.0;
    if (this.streaming) {
      this.renderer.setClearColor(0x000000, 0);
    }
    container.append(this.renderer.domElement);

    this.scene = new THREE.Scene();
    this.scene.fog = new THREE.Fog(0xdfe8ff, 70, 150);
    this.environments = roomEnvironment(this.renderer);
    this.scene.environment = this.environments.day;
    // Environment windows already face the office's -X and -Z window walls.
    this.scene.environmentRotation.y = 0;
    this.scene.environmentIntensity = 0.55;
    resetRand(); // All procedural textures and plants consume clock.rand in construction order.
    this.materials = makeMaterials(this.post.quality);
    this.rigKit = this.rigOn ? createRigKit(this.materials, this.scene, this.rigMode) : null;
    // GPT-Image生成デカール（ui/iso/tex/*.webp・コミット済みアセット）。
    // 非同期ロードなので「全部確定するまで probe.ready を抑え、確定のたび再描画」を守る
    // （守らないと golden が差し替え前後どちらを撮るか不定になりフレークする）。
    // 404 は手続きテクスチャのまま確定＝ファイルが無くても壊れない。
    this.assetsPending = 0;
    const swapTex = (url, apply) => {
      this.assetsPending += 1;
      new THREE.TextureLoader().load(url,
        (t) => {
          if (this.disposed) { t.dispose(); this.assetsPending -= 1; return; }
          t.colorSpace = THREE.SRGBColorSpace;
          apply(t);
          this.assetsPending -= 1;
          this._rerender();
        },
        undefined,
        () => { this.assetsPending -= 1; this._rerender(); });
    };
    // Update the existing texture images: repeat/rotation/anisotropy survive async loading.
    const texturesByFile = new Map();
    for (const mat of Object.values(this.materials)) {
      const texture = mat.map, file = texture?.userData.file;
      if (!file) continue;
      if (!texturesByFile.has(file)) texturesByFile.set(file, new Set());
      texturesByFile.get(file).add(texture);
    }
    for (const [file, textures] of texturesByFile) swapTex(`/ui/iso/tex/${file}`, (loaded) => {
      for (const texture of textures) { texture.image = loaded.image; texture.needsUpdate = true; }
      loaded.dispose();
    });
    for (const [index, file] of ["wallart_a.webp", "wallart_b.webp"].entries()) {
      swapTex(`/ui/iso/tex/${file}`, (loaded) => {
        const map = this.materials.wallart.map;
        map.image.getContext("2d").drawImage(loaded.image, index * 256, 0, 256, 320);
        map.needsUpdate = true; loaded.dispose();
      });
    }
    this._swapTex = swapTex;

    // カメラ。構図は方位角(az)と仰角(el)の2つだけで決まる。
    //   方位角 45° = 真横からの等角（初期案）
    //          0°  = 入口の正面から見る（初期案から反時計回りに45°）
    //   仰角   高いほど俯瞰（床が面として見える）・低いほど水平（奥行きが潰れる）
    // ?az=<度>&el=<度> で試せる（構図の詰めはブラウザで回して決める）。
    const num = (k, d) => {
      const v = Number.parseFloat(q.get(k));
      return Number.isFinite(v) ? v : d;
    };
    const AZIMUTH = num("az", ROOM_AZIMUTH) * Math.PI / 180;
    const ELEVATION = num("el", ROOM_ELEVATION) * Math.PI / 180;   // 上から見下ろす（?el= で調整可）
    // 下端の余分（?pad= で調整可）。0.17 は「右下ラウンジが見切れない」構図比較で本人が選んだ値（2026-07-30）＝HUD カードがステージに浮いていた頃の値で、PWA（下部ドックが重なる・viewShiftPx はこの上に乗る）では今も使う。R95: デスクトップは下段カードをステージ外の行へ戻したので 0.10（縦の潰れ 1/1.17→1/1.10・本人が pad .04/.10 の A/B で .10 を選択 2026-09-14）。
    this.botPad = this.streaming ? 0 : num("pad", requestedQuality === "mobile" ? 0.17 : 0.10);
    // R135（本人 2026-11-15「オフィスの様子は余白がすごい。ウィンドウいっぱいに」）: 埋め込みの窓（Mac の明るい画面の右の列と
    // 小窓・スマホのオフィス）だけ options.frame === "fill"＝人と机の範囲を窓の縦横比で収める（_fillFrame）。下の余白は要らない
    //（重なる面が無い）。既定（?ui=iso の全画面・配信）は部屋全体＋MARGIN＋botPad のまま＝iso の golden は不変。
    this.fillFrame = options.frame === "fill";
    if (this.fillFrame) this.botPad = 0;
    const DIST = 52;
    this.target = new THREE.Vector3(-0.2, 0.7, -0.6);
    this.camera = new THREE.OrthographicCamera(-10, 10, 6, -6, 0.1, 260);
    this.camera.position.set(
      this.target.x + Math.sin(AZIMUTH) * Math.cos(ELEVATION) * DIST,
      this.target.y + Math.sin(ELEVATION) * DIST,
      this.target.z + Math.cos(AZIMUTH) * Math.cos(ELEVATION) * DIST,
    );
    this.camera.lookAt(this.target);
    // 収めたい範囲（床＋壁の高さ）。画角はここから自動で決めるので余白が出ない。
    this.contentBox = new THREE.Box3(
      new THREE.Vector3(this.model.WALL.left - 0.25, 0, this.model.LAYOUT.floor.z - this.model.LAYOUT.floor.d / 2 - 0.25),
      new THREE.Vector3(this.model.WALL.right + 0.15, 2.8, this.model.LAYOUT.floor.z + this.model.LAYOUT.floor.d / 2 + 0.20),
    );

    this.hemi = new THREE.HemisphereLight(0xe8f2ff, 0xb9bfe0, 0.60);
    this.scene.add(this.hemi);
    this.key = new THREE.DirectionalLight(0xffffff, 1.70);
    this.key.position.set(-15, 17, -19);
    this.key.castShadow = true;
    this.key.shadow.mapSize.set(2048, 2048);
    this.key.shadow.intensity = 0.55;
    this.key.shadow.bias = -0.0004;
    this.key.shadow.normalBias = 0.02;
    this.scene.add(this.key, this.key.target);
    this.fill = new THREE.DirectionalLight(0xcfe0ff, 0.45);
    this.fill.position.set(14, 10, 15);
    this.scene.add(this.fill);
    this.rim = new THREE.DirectionalLight(0x7c5cff, 0.55);
    this.rim.position.set(-8, 5, -13);
    this.scene.add(this.rim);
    this._manualHour = null;
    this._applyHour(localHour());

    this.displays = new ActivityScreens(this.materials.board.map, undefined, this.post.quality);
    // Post can fall back to direct rendering after RT allocation or shader compilation.
    this.displays.material.onBeforeRender = () => {
      this.displays.material.emissiveIntensity = this.post.quality === "high" ? 1.5 : 1.0;
    };
    this._staticSeed = randState();
    this.staticMeshes = buildOffice(this.materials, this.spec, this.model);
    // シーン調査用の窓口（隠れた退行はレイキャストで特定できる。埋没バグの発見実績あり）
    if (typeof window !== "undefined") window.__debugScene = this;
    for (const m of this.staticMeshes) this.scene.add(m);
    this.monitors = buildMonitors(this.displays, this.materials, this.model);
    this.scene.add(this.monitors);

    // R96-D2: 生成ロボのときはバイザー形状を生成体の顔から切り出した物に差し替える（表情アトラスがぴったり載る）
    this.robots = new RobotBatch(this.scene, this.materials, CAPACITY, this.rigKit?.facePlate ? { visorRig: this.rigKit.facePlate } : null);
    // ボスロボ（データ非連動の常駐デコ・王冠つき・クリックで「ボス指令」）
    this.boss = makeSkeleton();
    this.boss.root.scale.setScalar(1.85);
    // R96-D2: ボスとチビ（サブエージェント）も生成体に揃える＝画面に 2 系統のロボが同居しない（骨格を作った後に付ける）
    this.bossRig = this.rigKit ? this.rigKit.attach(this.boss) : null;
    this.chibiRigs = [];
    this.bossAccent = new THREE.Color(0xd8b45c);
    this.bossCrown = { kind: "boss", part: "crown", accC: new THREE.Color(0xffffff) };   // 👑 頭のソケットに載る（材質 crown が金色）

    // ❗マーカー（承認/質問まちの頭上・ユーザーFB）。スプライト=常にカメラを向く
    this.attnMarkers = [];
    const attnMat = new THREE.SpriteMaterial({
      map: markerTexture("attention"), transparent: true, depthTest: false, toneMapped: false });
    for (let i = 0; i < 6; i++) {
      const sp = new THREE.Sprite(attnMat);
      sp.scale.set(0.62, 0.62, 1);
      sp.visible = false;
      sp.renderOrder = 5;
      this.scene.add(sp);
      this.attnMarkers.push(sp);
    }

    // 💭マーカー（kind==="think" の頭上・R56）。❗と同じスプライトプールの流儀。
    // 絵文字フォント依存を避け、雲形＋3点を手で描く（決定論）。
    this.thinkMarkers = [];
    const thinkMat = new THREE.SpriteMaterial({
      map: markerTexture("think"), transparent: true, depthTest: false, toneMapped: false });
    for (let i = 0; i < 6; i++) {
      const sp = new THREE.Sprite(thinkMat);
      sp.scale.set(0.58, 0.58, 1);
      sp.visible = false;
      sp.renderOrder = 5;
      this.scene.add(sp);
      this.thinkMarkers.push(sp);
    }
    // 💬 おしゃべりドット（R59・休憩の会話の話し手の頭上）。優先順は ❗ > 💭 > 💬
    this.chatMarkers = [];
    const chatMat = new THREE.SpriteMaterial({
      map: markerTexture("chat"), transparent: true, depthTest: false, toneMapped: false });
    for (let i = 0; i < 4; i++) {
      const sp = new THREE.Sprite(chatMat);
      sp.scale.set(0.5, 0.5, 1);
      sp.visible = false;
      sp.renderOrder = 5;
      this.scene.add(sp);
      this.chatMarkers.push(sp);
    }
    // 会議チビロボ（部下）の骨格プール（メッシュ無し＝スケルトンだけ・遅延生成）
    this.chibiPool = [];
    this._chibiTint = new THREE.Color();
    // R58: 通路グラフ（机すり抜け根絶）。歩行は必ずこのレーンを経由する

    // ── R68: 生命感の描画状態（すべて「初回=-∞」＝frozen では遷移完了状態で描く） ──
    // ✓マーカー（❗解消の瞬間・0.6秒だけ頭上に出す）
    this.doneMarkers = [];
    const doneMat = new THREE.SpriteMaterial({
      map: markerTexture("done"), transparent: true, depthTest: false, toneMapped: false });
    for (let i = 0; i < 4; i++) {
      const sp = new THREE.Sprite(doneMat);
      sp.visible = false;
      sp.renderOrder = 5;
      this.scene.add(sp);
      this.doneMarkers.push(sp);
    }
    this.markerSince = new Map();      // "attn:<id>"等 → 初認識t（ポップイン用）
    this.attnResolved = new Map();     // id → {at, x, y, z}（✓演出）
    this.levelUps = new Map();        // live-only event timestamps; level baseline is separate
    this.levels = new Map();
    this.chibiSeen = new Map();        // "table:idx" → 初認識t（登場バウンス）
    this.chibiGone = new Map();        // "table:idx" → {at, seat, seed, tint}（解散シュリンク）

    // 🧹 掃除ロボ（t>=30 で通路を永久巡回・golden の t=3.2 では非表示）
    this.cleaner = makeCleanerBot(this.materials);
    this.cleaner.visible = false;
    this.scene.add(this.cleaner);
    this.viewScale = 1;
    this.fitMode = "contain";
    this.resize();
  }

  _setLayoutModel(spec) {
    this.spec = spec;
    this.model = buildLayout(spec);
    this.stops = officeStops(spec, this.model);
    this.navGraph = this.model.walkGraph;
    const obstacles = this.model.obstacleRects;
    this.walkOpts = { speed: WALK_SPEED, obstacles };
    this.runOpts = { speed: 1.5, obstacles };
    this.bossOpts = { speed: .9, obstacles };
    const visits = new Map();
    this.travelSeconds = (from, to) => {
      const key = `${from}>${to}`;
      if (!visits.has(key)) {
        const path = routePath(from, to, this.navGraph);
        const [x, z] = path.at(-1);
        visits.set(key, Math.hypot(x - to[0], z - to[1]) < 1e-7 ? routeDuration(path, this.walkOpts) : Infinity);
      }
      return visits.get(key);
    };
    this._meetingRooms = this.model.anchors.meeting.byRoom;
    this._chibiSeats = this.model.anchors.chibi;
    this.anchors = { ...this.model.anchors, meeting: Object.values(this._meetingRooms).flat() };
    this._meetAssignWorld = null;
    this._cleanerTotal = this.model.cleanerRoute.slice(1).reduce((sum, point, i) =>
      sum + Math.hypot(point[0] - this.model.cleanerRoute[i][0], point[1] - this.model.cleanerRoute[i][1]), 0);
  }

  /** Share the actual seat assignment with desktop/PWA labels without mutating core worlds. */
  prepareWorld(world) {
    if (world === this._preparedWorld || world === this._sourceWorld) return this._preparedWorld;
    this.maxSeen = this.growth.observe(world.agents, world.growth?.maxSeen);
    const level = world.growth?.office?.level;
    const tier = tierFor({ agents: world.agents, maxSeen: this.maxSeen, officeLevel: level, cap: this.tierCap });
    const key = `${tier}:${level == null ? "legacy" : JSON.stringify(decorationsFor(level))}`;
    if (key !== this.layoutKey) {
      this._disposeStatic();
      this._setLayoutModel(specFor(tier, level));
      this.layoutKey = key;
      this._sourceWorld = this._preparedWorld = null;
      this.displays.resize(this.anchors.desk.length);
      withRandState(this._staticSeed, () => {
        this.staticMeshes = buildOffice(this.materials, this.spec, this.model);
        this.monitors = buildMonitors(this.displays, this.materials, this.model);
      });
      for (const mesh of this.staticMeshes) this.scene.add(mesh);
      this.scene.add(this.monitors);
      const { WALL } = this.model;
      this.contentBox.min.set(WALL.left - .25, 0, WALL.back - .25);
      this.contentBox.max.set(WALL.right + .15, 2.8, WALL.front + .20);
      this._fitShadowCamera();
      // Initial fit includes the selected tier; later growth preserves pan/zoom/focus.
      if (!this.seeded) this.resize();
      for (const actor of this.actors.values()) actor.reroute = true;
    }
    this._sourceWorld = world;
    const seats = assignSeats(world.agents, this.anchors.desk.length);
    this._preparedWorld = { ...world, seats, overflow: assignOverflow(world.agents, seats) };
    return this._preparedWorld;
  }

  projectSignAnchors() { return projectSignAnchors(this.model); }

  /** 名札用の島の占有。予約済みの机でも、散歩先にいる間や着席動作の途中は空席。 */
  deskOccupancy(id) {
    const actor = this.actors.get(id);
    const pose = actor?.placement;
    return { seat: this._lastWorld?.seats.get(id), moving: actor?.walking,
      atSeat: pose?.clip === "sit" && actor.visitState == null && actor.leavingAt == null
        && this._lastT >= pose.at + pose.dur };
  }

  /** Dispose only geometry and the layout-owned light map. Shared materials/actors survive. */
  _disposeStatic() {
    for (const mesh of this.staticMeshes) {
      mesh.geometry.dispose();
      this.scene.remove(mesh);
    }
    this.monitors.traverse((object) => { if (object.geometry) object.geometry.dispose(); });
    this.scene.remove(this.monitors);
    this.materials.floor.lightMap?.dispose();
    this.materials.floor.lightMap = null;
  }

  /** Explicit scene override, also usable while ?t= freezes the animation clock. */
  setHour(h) {
    if (!Number.isFinite(h)) return;
    this._manualHour = Math.min(24, Math.max(0, h));
    this._applyHour(this._manualHour);
    this._rerender();
  }

  _applyHour(hour) {
    const h = Math.min(18, Math.max(7, hour));
    if (this._lightingHour === h) return;
    this._lightingHour = h;
    const [a, b] = h <= 11 ? HOUR_PRESETS.slice(0, 2) : HOUR_PRESETS.slice(1, 3);
    const k = smoothstep(a.hour, b.hour, h);
    this.key.color.copy(a.color).lerp(b.color, k);
    this.key.intensity = THREE.MathUtils.lerp(a.intensity, b.intensity, k);
    this.key.position.copy(a.position).lerp(b.position, k);
    this._lampIntensity = THREE.MathUtils.lerp(a.lamp, b.lamp, k);
    this.materials.lampWarm.emissiveIntensity = this._lampIntensity;
    this.scene.environment = h >= 16 ? this.environments.evening : this.environments.day;
    this._fitShadowCamera();
  }

  /** Fit all eight content corners in light space, including the base below y=0. */
  _fitShadowCamera() {
    this.key.updateMatrixWorld();
    this.key.target.updateMatrixWorld();
    this.key.shadow.updateMatrices(this.key);
    const camera = this.key.shadow.camera;
    const bounds = this.contentBox.clone();
    bounds.min.y = Math.min(bounds.min.y, -0.72);
    const lightBounds = bounds.applyMatrix4(camera.matrixWorldInverse);
    const pad = 0.24; // Two penumbra widths beyond the projected content AABB.
    Object.assign(camera, {
      left: lightBounds.min.x - pad, right: lightBounds.max.x + pad,
      bottom: lightBounds.min.y - pad, top: lightBounds.max.y + pad,
      near: Math.max(0.1, -lightBounds.max.z - pad),
      far: Math.max(1, -lightBounds.min.z + pad),
    });
    camera.updateProjectionMatrix();
    const texel = Math.max((camera.right - camera.left) / 2048, (camera.top - camera.bottom) / 2048);
    this.key.shadow.radius = 0.12 / texel;
    this.key.shadow.updateMatrices(this.key);
  }

  /** Invalidate cached assignments so even the same world can change scale on its next update. */
  setTierCap(cap) {
    if (cap !== null && !["S", "M", "L", "XL"].includes(cap)) return;
    if (cap === this.tierCap) return;
    this.tierCap = cap;
    this._sourceWorld = this._preparedWorld = null;
  }

  /**
   * 画角の自動フィット。
   * 収めたい範囲の8隅をカメラ空間へ投影し、それが必ず入る最小の画角にする。
   * 手で VIEW を決めると窓の比率が変わるたびに床が余る／見切れるので、計算で出す。
   */
  /** User-selected views leave the default camera and frozen captures untouched. */
  setCameraView({ az, el, zoom }) {
    if (![az, el, zoom].every(Number.isFinite) || zoom <= 0) return;
    this.stopCinematic();
    const a = az * Math.PI / 180, e = el * Math.PI / 180;
    this.camera.position.set(this.target.x + Math.sin(a) * Math.cos(e) * 52,
      this.target.y + Math.sin(e) * 52, this.target.z + Math.cos(a) * Math.cos(e) * 52);
    this.camera.lookAt(this.target);
    this.camera.updateMatrixWorld();
    this._userScale = 1 / zoom;
    this._userPanX = 0; this._userPanY = 0;
    this.resize();
    if (this._cinematicPaused) this._cinematicFrame = { ...this._frame };
    this._rerender();
  }

  /** R77: カメラの寄り（1=全景フィット・小さいほど寄る）。縦長画面向け。 */
  setViewScale(k, fitMode) {
    const v = Number(k);
    this.viewScale = Number.isFinite(v) && v > 0.2 ? Math.min(1, v) : 1;
    if (fitMode) this.fitMode = fitMode;
    this.resize();
  }

  /** R86-H: 下部UIに隠れないよう、シーンを上へ px 単位で寄せる（0=従来どおり）。 */
  setViewShiftPx(px) {
    const v = Number(px) || 0;
    if (v === (this.viewShiftPx || 0)) return;
    this.viewShiftPx = v;
    this.resize();
  }

  resize() {
    const w = Math.max(1, this.container.clientWidth);
    const h = Math.max(1, this.container.clientHeight);
    const aspect = w / h;

    this.camera.updateMatrixWorld();
    if (this.fillFrame) {
      // R135: 窓の形が変わったら、人と机の範囲をその縦横比で収め直す（移り変わりの途中でも新しい形へすぐ合わせる）
      this._frame = this._fillFrame(aspect, this._preparedWorld);
      this._fillTarget = this._frame;
      this._frameTween = null;
      this.view = (this._frame.top - this._frame.bottom) / 2;
      Object.assign(this.camera, { left: this._frame.left, right: this._frame.right, top: this._frame.top, bottom: this._frame.bottom });
      this.camera.updateProjectionMatrix();
      this.renderer.setSize(w, h, false);
      this.post.resize();
      this._fitShadowCamera();
      return;
    }
    const inv = new THREE.Matrix4().copy(this.camera.matrixWorld).invert();
    const b = this.contentBox;
    // min/max を別々に取り、フレームを内容の中心に寄せる。
    // |max| だけで決めると内容が軸から外れているぶん片側に余白・逆側に見切れが出る
    // （実際に右端のサーバーラックが切れ、左に余白が出た）。
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    const v = new THREE.Vector3();
    for (const x of [b.min.x, b.max.x]) {
      for (const y of [b.min.y, b.max.y]) {
        for (const z of [b.min.z, b.max.z]) {
          v.set(x, y, z).applyMatrix4(inv);       // カメラ空間（右:+x 上:+y）
          minX = Math.min(minX, v.x); maxX = Math.max(maxX, v.x);
          minY = Math.min(minY, v.y); maxY = Math.max(maxY, v.y);
        }
      }
    }
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const hx = (maxX - minX) / 2;
    const hy = (maxY - minY) / 2;
    // 小さいほどズームイン＝端が切れる。参考画像は部屋の角がフレーム外へ
    // 切れるほど寄っている（余白の方が什器の見切れより悪い）。
    const MARGIN = 0.86;
    // R77: 既定は contain（全景が入る＝デスクトップ従来どおり・golden不変）。
    // スマホの縦長では contain だと上下が大きく余りロボットが豆粒になるので、
    // balanced（contain と cover の中間）を選べるようにした。cover は左右が切れる。
    const contain = Math.max(hy, hx / aspect);
    const cover = Math.min(hy, hx / aspect);
    const base = this.fitMode === "cover" ? cover
      : this.fitMode === "balanced" ? (contain + cover) / 2
      : contain;
    const view = base * MARGIN * (this.viewScale || 1);
    this.view = view;
    const BOT_PAD = this.botPad ?? 0.05; // 実体は constructor が必ず入れる（desktop .10 / mobile .17 / stream 0）
    // R68: フレームの基準を保存（update のカメラ呼吸ドリフトはこの基準に対する
    // 微オフセット＝frozen では常にゼロで golden 完全不変）
    this._frame = {
      left: cx - view * aspect,
      right: cx + view * aspect,
      top: cy + view,
      bottom: cy - view * (1 + BOT_PAD * 2),
    };
    // R86-H: 下部にUI（スマホの❗ドック等）が重なるぶん、可視域を上へずらす。
    // フレームの形は変えずに平行移動するだけなので歪まない（botPad を大きくすると
    // 縦だけ伸びて絵が潰れる）。既定 0＝デスクトップは完全に従来どおり＝golden不変。
    if (this.viewShiftPx) {
      const perPx = (this._frame.top - this._frame.bottom) / h;
      const d = this.viewShiftPx * perPx;
      this._frame.top -= d;
      this._frame.bottom -= d;
    }
    this.camera.left = this._frame.left;
    this.camera.right = this._frame.right;
    this.camera.top = this._frame.top;
    this.camera.bottom = this._frame.bottom;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
    this.post.resize();
    this._fitShadowCamera();
  }

  /**
   * R135: 人と机の範囲（世界の箱 [x0, z0, x1, z1, y0, y1] の並び）。机の島（天板の足元・モニタの上端まで）と、居る人の居場所
   *（席・会議室・休憩・受付・外部＝update の割り当てと同じ純関数）とボスの席。コーヒーや散歩の立ち寄り・入退場の途中は数えない
   *（一時の通り道＝寄せ方を揺らさない）。world が無い間は机とボスだけ。
   */
  _usedBoxes(world) {
    const boxes = [];
    for (const r of this.model.obstacleRects) {
      if (String(r.id).startsWith("pod:")) boxes.push([r.x1, r.z1, r.x2, r.z2, 0, FILL_DESK_H]);
    }
    const person = (p, y = p.y || 0) => boxes.push([p.x - FILL_PERSON_R, p.z - FILL_PERSON_R,
      p.x + FILL_PERSON_R, p.z + FILL_PERSON_R, y, y + FILL_PERSON_H]);
    if (this.stops?.boss) person(this.stops.boss, this.stops.boss.baseY || 0);
    if (world?.agents?.length) {
      const restAssign = assignRestSpots(world.agents, this.model.restSpots);
      const perZone = {};
      for (const agent of world.agents) {
        const idx = (perZone[agent.zone] = (perZone[agent.zone] ?? -1) + 1);
        const restIdx = restAssign.get(agent.id);
        person(restIdx !== undefined ? this.model.restSpots[restIdx] : this.anchorFor(agent, world, idx));
      }
    }
    return boxes;
  }

  /**
   * R135: 埋め込みの窓の構図。人と机の範囲（_usedBoxes）を窓の縦横比で収め（FILL_MARGIN）、窓の残りは部屋の続き（空いた床の角・
   * 窓際の帯・外周）で埋める＝空いた床の角は切ってよい・人と机は切らない。部屋全体の既定の構図（contain×0.86）より引かない。
   * 範囲が部屋の端に寄っているときは、範囲を窓に入れたまま部屋の中心の側へ寄せて、部屋の外（地の色）を窓に入れない。
   */
  _fillFrame(aspect, world) {
    const inv = new THREE.Matrix4().copy(this.camera.matrixWorld).invert();
    const v = new THREE.Vector3();
    const rectOf = (boxes) => {
      const r = { x0: Infinity, x1: -Infinity, y0: Infinity, y1: -Infinity };
      for (const [x0, z0, x1, z1, y0, y1] of boxes) {
        for (const x of [x0, x1]) for (const y of [y0, y1]) for (const z of [z0, z1]) {
          v.set(x, y, z).applyMatrix4(inv);
          r.x0 = Math.min(r.x0, v.x); r.x1 = Math.max(r.x1, v.x); r.y0 = Math.min(r.y0, v.y); r.y1 = Math.max(r.y1, v.y);
        }
      }
      return r;
    };
    const b = this.contentBox;
    const room = rectOf([[b.min.x, b.min.z, b.max.x, b.max.z, b.min.y, b.max.y]]);
    const used = rectOf(this._usedBoxes(world));
    const half = (r) => [(r.x1 - r.x0) / 2, (r.y1 - r.y0) / 2];
    const [rx, ry] = half(room), [ux, uy] = half(used);
    const whole = Math.max(ry, rx / aspect) * 0.86;          // 既定の構図（resize の contain×MARGIN）
    const view = Math.min(whole, Math.max(uy, ux / aspect) / FILL_MARGIN);
    const hw = view * aspect, hh = view;
    // 中心の置き場: 範囲を枠に入れる幅 [u1 − 半幅, u0 ＋ 半幅] と、部屋の外を枠に入れない幅 [k0 ＋ 半幅, k1 − 半幅] の重なり
    const center = (u0, u1, k0, k1, hf) => {
      let lo = u1 - hf, hi = u0 + hf;
      const lo2 = Math.max(lo, k0 + hf), hi2 = Math.min(hi, k1 - hf);
      if (lo2 <= hi2) { lo = lo2; hi = hi2; }
      return lo <= hi ? Math.min(hi, Math.max(lo, (u0 + u1) / 2)) : (u0 + u1) / 2;
    };
    const cx = center(used.x0, used.x1, room.x0, room.x1, hw);
    const cy = center(used.y0, used.y1, room.y0, room.y1, hh);
    return { left: cx - hw, right: cx + hw, top: cy + hh, bottom: cy - hh };
  }

  /**
   * R135: 居る人の居場所が変わったら（新しい world）構図を寄せ直す。固定時刻・初回・止め絵（時計が 0）はすぐ、live は
   * FILL_TWEEN_S 秒の smoothstep でなめらかに（時計が戻ったらすぐ着く）。同じ構図なら何もしない（毎回の受信で揺らさない）。
   */
  _refill(world, t) {
    const keys = ["left", "right", "top", "bottom"];
    if (world !== this._fillWorld) {
      this._fillWorld = world;
      this.camera.updateMatrixWorld();
      const aspect = Math.max(1, this.container.clientWidth) / Math.max(1, this.container.clientHeight);
      const next = this._fillFrame(aspect, world);
      const prev = this._fillTarget;
      if (!prev || keys.some((k) => Math.abs(prev[k] - next[k]) > 1e-6)) {
        this._fillTarget = next;
        this.view = (next.top - next.bottom) / 2;
        if (frozen || !this.seeded || !this._frame || !(t > 0)) {
          this._frame = { ...next };
          this._frameTween = null;
        } else {
          this._frameTween = { from: { ...this._frame }, to: next, t0: t };
        }
      }
    }
    const tw = this._frameTween;
    if (!tw) return;
    const u = t < tw.t0 ? 1 : Math.min(1, (t - tw.t0) / FILL_TWEEN_S);
    const s = u * u * (3 - 2 * u);
    this._frame = Object.fromEntries(keys.map((k) => [k, tw.from[k] + (tw.to[k] - tw.from[k]) * s]));
    if (u >= 1) this._frameTween = null;
  }

  _track(actor, key, target, t, dur = 0.45, angular = false) {
    return trackValue(actor, key, target, t, dur, angular, frozen);
  }

  /** R68: マーカーのポップイン倍率（初回=-∞ → 常に1＝frozen golden 不変）。 */
  _popScale(key, t) {
    let since = this.markerSince.get(key);
    if (since === undefined) {
      since = this.seeded && !frozen ? t : -Infinity;
      this.markerSince.set(key, since);
    }
    const dt = t - since;
    return smoothstep(0, 0.35, dt) * (1 + 0.18 * Math.sin(Math.min(dt / 0.6, 1) * Math.PI));
  }

  /** ゾーンと席番号から目的地を決める。席が尽きたら床に立たせる（決定論）。 */
  anchorFor(agent, world, index) {
    const list = this.anchors[agent.zone] || this.anchors.desk;
    if (agent.zone === "meeting") {
      // R70: 3室へ「いちばん空いている部屋」分散（純関数＝labelAnchorForとも一致）
      const as = this._roomAssign(world).get(agent.id);
      if (as) {
        const room = this._meetingRooms[as.room] || [];
        const a = room[Math.min(as.seat, room.length - 1)];
        if (a) return a;
      }
    }
    if (agent.zone === "desk") {
      const seat = world.seats.get(agent.id);
      if (seat !== undefined && list[seat]) return list[seat];
      // R86-K: 席が尽きた人は**立ち作業**（待機列の空きスペースに立つ）。
      // ここが無いと index%12 で既存の席に重なり、椅子1脚に2体が同居する
      // （実測: 20セッションで8体が誰かの中に居た）。role:"stand" で座らせない。
      const ov = world.overflow?.get(agent.id);
      const stand = this.anchors.queue;
      if (ov !== undefined && stand && stand[ov]) return { ...stand[ov], role: "stand" };
    }
    const a = list[index % list.length];
    if (a) return a;
    return { x: 0, z: this.model.LAYOUT.floor.z, yaw: 0, y: 0 };
  }

  _roomAssign(world) {
    if (this._meetAssignWorld !== world) {
      const caps = {};
      for (const [k, v] of Object.entries(this._meetingRooms)) caps[k] = v.length;
      this._meetAssign = assignMeetingRooms(world.agents, caps, RESERVE_ROOMS);
      this._meetAssignWorld = world;
    }
    return this._meetAssign;
  }

  /** 画像ロード確定時に最後の world で描き直す（frozen ではループが回らないため）。 */
  _rerender() {
    if (this._lastWorld && !this.disposed) this.update(this._lastWorld, this._lastT);
  }

  /** 非同期アセットが確定したか（probe.ready の条件）。 */
  ready() {
    return this.assetsPending === 0;
  }

  motionState() {
    return {
      moving: Boolean(this._walking || this.bossTrip || this._frameTween || this._focusAnim || this._cinematicMoving),
      sinceMotion: (this._lastT ?? 0) - Math.max(this._poseAt ?? -Infinity, this.bossChangedAt ?? -Infinity),
    };
  }

  /** world を反映する。位置が変わったアクターは歩いて移動する。 */
  update(world, t) {
    if (this.disposed) return;
    world = this.prepareWorld(world);
    this._lastWorld = world;
    this._lastT = t;
    // レイアウトが確定してから初回 resize が走るとは限らないので、変化を見て追従する
    const cw = this.container.clientWidth;
    const ch = this.container.clientHeight;
    if (cw !== this._w || ch !== this._h) {
      this._w = cw; this._h = ch;
      this.resize();
    }
    if (this.fillFrame) this._refill(world, t);

    // ── R68: 環境に t を流す（全て t の純関数＝同じ t なら同じ絵・決定論のまま） ──
    this.displays.update(world);
    const hour = localHour();
    updateClock(this.monitors, frozen ? 11 : hour);
    this._applyHour(this._manualHour ?? hour);
    this.materials.lampWarm.emissiveIntensity = this._lampIntensity + Math.sin(t * 1.3) * 0.06;
    // ④カメラの呼吸ドリフト（非frozen限定＝goldenは完全不変。振幅は視野の約1%）
    //   ＋R70 フォーカスズーム: シートで選んだロボへ 0.5s で寄る（0.90倍・操作イベント起点。
    //   golden はシート閉じ=フォーカス無しで不変。frozen 中の openCompose は1フレームで完了状態）
    if (this._frame) {
      let k = this._focusK ?? 0;
      if (this._focusAnim) {
        const a = this._focusAnim;
        if (a.t0 === null) a.t0 = t;                     // イベント後の最初のフレームで開始
        const u = frozen ? 1 : Math.min(1, (t - a.t0) / 0.5);
        const s = u * u * (3 - 2 * u);                   // smoothstep
        k = a.k0 + (a.k1 - a.k0) * s;
        if (u >= 1) {
          this._focusK = a.k1;
          this._focusAnim = null;
          if (a.k1 === 0) this._focusId = null;
        } else { this._focusK = k; }
      }
      let f = this._frame;
      const target = this._focusId != null ? this.actors.get(this._focusId) : null;
      if (k > 0 && target) {
        // 対象ロボのカメラ空間位置を寄り先フレームの中心に（毎フレーム追従＝歩行中もOK）
        this.camera.updateMatrixWorld();
        this._focusInv = (this._focusInv || new THREE.Matrix4());
        this._focusInv.copy(this.camera.matrixWorld).invert();
        const p = target.nodes.root.position;
        this._focusV = (this._focusV || new THREE.Vector3());
        this._focusV.set(p.x, p.y + 0.9, p.z).applyMatrix4(this._focusInv);
        const zoom = 0.90;
        const aspect = (f.right - f.left) / (f.top - f.bottom);
        const halfH = (f.top - f.bottom) / 2 * zoom;
        const halfW = halfH * aspect;
        const g = { left: this._focusV.x - halfW, right: this._focusV.x + halfW,
          top: this._focusV.y + halfH, bottom: this._focusV.y - halfH };
        // R86-H: 寄り先も可視域（下部UIの上）に合わせる。ここを揃えないと、
        // タップで寄った瞬間に対象ロボが**ドックの裏へ移動**し、2度目のタップが
        // ドックのボタンに当たる＝「タップしても詳細が開かない」になる（実測）。
        if (this.viewShiftPx) {
          const perPx = (g.top - g.bottom) / (this.renderer.domElement.clientHeight || 1);
          const d = this.viewShiftPx * perPx;
          g.top -= d;
          g.bottom -= d;
        }
        f = { left: f.left + (g.left - f.left) * k,
          right: f.right + (g.right - f.right) * k,
          top: f.top + (g.top - f.top) * k,
          bottom: f.bottom + (g.bottom - f.bottom) * k };
      }
      // R80.6: ピンチ/ドラッグのユーザービュー（スマホ）。既定(scale=1,pan=0)は完全no-op
      // ＝goldenとデスクトップはビット不変。focusの寄り先に対して相対＝寄った先でもパンできる。
      const us = this._userScale ?? 1;
      const upx = this._userPanX || 0;
      const upy = this._userPanY || 0;
      if (us !== 1 || upx || upy) {
        const cx = (f.left + f.right) / 2 + upx;
        const cy = (f.top + f.bottom) / 2 + upy;
        const hw = (f.right - f.left) / 2 * us;
        const hh = (f.top - f.bottom) / 2 * us;
        f = { left: cx - hw, right: cx + hw, top: cy + hh, bottom: cy - hh };
      }
      const dx = frozen ? 0 : Math.sin(t * 0.045) * this.view * 0.012 * (1 - k * 0.6);
      const dy = frozen ? 0 : Math.sin(t * 0.031 + 1.7) * this.view * 0.007 * (1 - k * 0.6);
      this.camera.left = f.left + dx;
      this.camera.right = f.right + dx;
      this.camera.top = f.top + dy;
      this.camera.bottom = f.bottom + dy;
      this.camera.updateProjectionMatrix();
    }
    // ⑤🧹掃除ロボ: t>=30 で通路を永久巡回（golden t=3.2 は非表示・首振りで掃除感）
    if (t < 30) {
      this.cleaner.visible = false;
    } else {
      this.cleaner.visible = true;
      const speed = 0.55;
      const period = this._cleanerTotal / speed;
      const ct = (((t - 30) % period) + period) % period;
      const cm = pathTravel(this.model.cleanerRoute, 0, ct, speed);
      this.cleaner.position.set(cm.x, 0, cm.z);
      this.cleaner.rotation.y = cm.yaw + Math.sin(t * 2.6) * 0.10;
    }

    const seen = new Set();
    const perZone = {};
    let welcome = false;
    const growth = growthChanges(this.levels, world.growth);
    this.levels = growth.levels;
    if (this.seeded && !frozen) {
      for (const change of growth.changes) this.levelUps.set(change.id, { at: t });
    }
    for (const [id, event] of this.levelUps) {
      if (frozen || t - event.at >= CELEBRATE_SECONDS || !world.agents.some(a => a.id === id)) this.levelUps.delete(id);
    }

    // 状態表示は全員に残す。大きな所作の枠は挙手→応答・祝い・挨拶→近くへの視線の順。
    const gesturing = new Set();
    const claim = id => {
      if (gesturing.size < 3) gesturing.add(id);
      return gesturing.has(id);
    };
    for (const agent of world.agents) {
      if ((agent.attention || agent.state === "attention") && attnKind(agent) !== "stuck") claim(agent.id);
    }
    for (const agent of world.agents) {
      if (gesturing.size >= 3) break;
      const id = agent.id;
      const actor = this.actors.get(id);
      if (!frozen && ((!actor && this.seeded) || t - (actor?.enteringAt ?? -Infinity) < ENTER_SECONDS
          || (actor?.attention && !agent.attention && agent.state !== "attention")
          || this.levelUps.has(id) || this._greet?.has(id)
          || t - (this.attnResolved.get(id)?.at ?? -Infinity) < APPROVAL_SECONDS)) claim(id);
    }
    const present = new Set(world.agents.map(a => a.id));
    for (const [id, actor] of this.actors) {
      if (!frozen && !present.has(id) && t - (actor.leavingAt ?? t) < LEAVE_SECONDS) claim(id);
    }

    // R59: 休憩スポットの分散割当（決定論）＋エリア別の会話グループ
    const restAssign = assignRestSpots(world.agents, this.model.restSpots);
    const restGroups = {};
    for (const [id, si] of restAssign) {
      const area = this.model.restSpots[si].area;
      (restGroups[area] = restGroups[area] || []).push({ id, si });
    }
    for (const g of Object.values(restGroups)) g.sort((a, b) => a.si - b.si);

    for (const agent of world.agents) {
      seen.add(agent.id);
      const idx = (perZone[agent.zone] = (perZone[agent.zone] ?? -1) + 1);
      const restIdx = restAssign.get(agent.id);
      let actor = this.actors.get(agent.id);
      const home = restIdx !== undefined ? this.model.restSpots[restIdx] : this.anchorFor(agent, world, idx);
      const current = actor && routeMotion(actor.path, actor.startedAt, t, actor.routeOpts);
      let visit = null;
      if (!frozen && actor && !actor.reroute && actor.leavingAt == null && agent.zone === "desk") {
        const atHome = current.u === 1 && Math.hypot(current.x - home.x, current.z - home.z) < 1e-7;
        if (atHome || actor.visitState === agent.state) {
          const ctx = { coffee: this.stops.coffee, idleSpots: this.model.idleSpots, home: [home.x, home.z],
            travelSeconds: this.travelSeconds, departedAt: atHome ? t : actor.visitAt };
          visit = excursionFor(agent, t, ctx) || idleLifeFor(agent, t, ctx);
          if (visit && atHome) actor.visitAt = t;
        }
      }
      const target = visit || home;
      const seed = actor?.seed ?? seedOf(agent.id);
      const act = actFor(agent, t, seed);
      const routeOpts = act.pose === "run" || agent.zone === "queue" ? this.runOpts : this.walkOpts;
      let m = current;
      if (!actor) {
        // 初回は最初から席に居る（起動した瞬間にオフィスが埋まっている状態にする）。
        // 2回目以降に現れた社員だけが入口から歩いてくる＝「出勤してきた」が伝わる。
        // ※ frozen（?t=固定）だと時間が進まないので、入口から歩かせると永遠に
        //   入口で固まる（実際にこれで全員が画面外に消えた）。
        // R58: 歩行は通路グラフ経由＝机・部屋を突き抜けない（routePath）。
        actor = {
          nodes: makeSkeleton(),
          path: this.seeded && !frozen
            ? routePath([this.stops.entrance.x, this.stops.entrance.z], [target.x, target.z], this.navGraph)
            : [[target.x, target.z]],
          dest: [target.x, target.z],
          y: target.y, yaw: target.yaw,
          targetY: target.y, targetYaw: target.yaw,
          startedAt: t, seed, routeOpts,
          enteringAt: this.seeded && !frozen ? t : null,
        };
        actor.nodes.root.scale.setScalar(1.62);   // 主役は大きめ（部屋拡張で負けない）
        if (this.rigKit) actor.rig = this.rigKit.attach(actor.nodes);
        this.actors.set(agent.id, actor);
        welcome ||= this.seeded && !frozen;
      } else if (actor.reroute || actor.leavingAt != null || actor.dest[0] !== target.x || actor.dest[1] !== target.z) {
        // 目的地が変わった＝ゾーン移動。いまの位置から通路経由で歩き直す
        actor.walkBase = this._rigWalked(actor, current.dist);
        actor.path = frozen ? [[target.x, target.z]]
          : routePath([current.x, current.z], [target.x, target.z], this.navGraph);
        actor.routeOpts = routeOpts;
        m = null;
        actor.reroute = false;
        actor.dest = [target.x, target.z];
        actor.startedAt = t + (!frozen && actor.placement?.clip === "sit" ? STAND_LEAN_SECONDS : 0);
        actor.targetY = target.y;
        actor.targetYaw = target.yaw;
        actor.leavingAt = null;
      }

      actor.visitState = visit ? agent.state : null;
      actor.act = act;
      const attention = act.expr === "question";
      if (!frozen && actor.attention && !attention) this.attnResolved.set(agent.id, { at: t });
      const stuck = attnKind(agent) === "stuck";
      const asking = attention && !stuck;
      if (asking) {
        const seconds = waitSeconds(agent), reported = t - seconds;
        actor.waitSince = seconds < actor.reportedWait ? reported : Math.min(actor.waitSince ?? reported, reported);
        actor.reportedWait = seconds;
      } else actor.waitSince = null;
      const wave = asking ? waitWavePhase(t - actor.waitSince) : null;
      const signal = asking && gesturing.has(agent.id);
      const raising = signal && !actor.signaling;
      actor.signaling = signal;
      actor.attention = attention;

      const provider = agent.provider || agent.vendor
        || agent.sessions?.find((session) => session.session === agent.session)?.vendor
        || agent.source || agent.external?.provider || agent.external;
      // Re-evaluate when a project's active session changes vendor. Legacy cx- IDs are Codex.
      actor.graphite = provider === "codex" || (!provider && agent.session?.startsWith("cx-"));
      actor.lobster = !actor.graphite && (provider === "openclaw" || Boolean(agent.external));
      actor.vendor = provider === "bot" ? "bot" : actor.graphite ? "codex" : actor.lobster ? "openclaw" : "claude";
      m ??= routeMotion(actor.path, actor.startedAt, t, actor.routeOpts);
      if (raising) actor.raised = { x: m.x, z: m.z, at: this.seeded && !frozen ? t : -Infinity };
      const walking = m.u < 1 && m.total > 0.05;
      actor.walking = walking;                     // 💬マーカーの判定で使う（R59）
      // R56: 思考中（kind==="think"）は自席で考え込むポーズ（ゾーンの優先は変えない）
      const thinking = !walking && agent.zone === "desk"
        && act.pose === "think" && !target.role;
      // R59: 休憩の社交。同エリアに2体以上=向かい合っておしゃべり・1体=くつろぎ変奏
      let pose = null;
      let poseKind = "";                           // R68: 遷移検出用のポーズ種別キー
      let chatYaw = null;
      if (!walking && restIdx !== undefined) {
        const spot = this.model.restSpots[restIdx];
        const group = restGroups[spot.area] || [];
        if (group.length >= 2) {
          const my = group.findIndex((e) => e.id === agent.id);
          // R68: 交代境界±0.4秒のクロスフェード（話し手成分が連続値で入れ替わる）
          const k = chatBlend(t, seedOf(spot.area), group.length, my);
          pose = chatPose(t, actor.seed, k);
          poseKind = "chat";
          // 相手（自分以外の重心）の方を向く＝「会話している」が構図で伝わる
          let cx = 0;
          let cz = 0;
          for (const e of group) {
            if (e.id === agent.id) continue;
            cx += this.model.restSpots[e.si].x;
            cz += this.model.restSpots[e.si].z;
          }
          const n1 = group.length - 1;
          const dx = cx / n1 - spot.x;
          const dz = cz / n1 - spot.z;
          // 一列3席（ベンチ）だと中央の人は「相手の重心＝自分の位置」になり向きが壊れる。
          // 実質ゼロなら席本来の向きのまま会話させる（R62）
          chatYaw = Math.hypot(dx, dz) > 0.05 ? Math.atan2(dx, dz) : null;
        } else if (spot.role !== "tablet") {
          // ソロ: くつろぎ（背もたれ+窓をぼんやり）と タブレット読み はhashで交代
          const solo = stableIndex(agent.id, 2) === 0;
          pose = solo
            ? relaxPose(t * 0.8, actor.seed)
            : poseFor("lounge", t, actor.seed, null, null);
          poseKind = solo ? "relax" : "loungeTab";
        }
      }
      if (!pose) {
        pose = thinking
          ? thinkingPose(t, actor.seed)
          : poseFor(agent.zone, t, actor.seed,
            walking ? walkPhaseFor(m.dist, actor.seed) : null, target.role || null);
        poseKind = thinking ? "think"
          : (walking ? "walk" : `${agent.zone}:${target.role || ""}`);
      }
      // Keep location-specific legs/hip height; gestures only change the upper body.
      const upper = (gesture) => ({ ...pose, headYaw: gesture.headYaw,
        headPitch: gesture.headPitch, arms: gesture.arms });
      const levelUp = this.levelUps.get(agent.id);
      const approved = this.attnResolved.get(agent.id);
      if (walking && actor.routeOpts === this.runOpts && claim(agent.id)) {
        pose = runPose(t, actor.seed, walkPhaseFor(m.dist, actor.seed));
        poseKind = "run";
      }
      const basePose = pose, baseKind = poseKind;
      const standingRole = target.role === "present" || target.role === "stand";
      const seated = !walking && !standingRole
        && (agent.zone === "desk" || agent.zone === "meeting" || agent.zone === "lounge");
      let eventAt;
      const task = !walking && agent.zone === "desk" ? deskAction(agent, act) : null;
      if (asking) {
        pose = upper(questionPose(t, actor.seed));
        poseKind = walking ? `${baseKind}:question` : "question";
        if (wave !== null) { poseKind += ":wave"; eventAt = t - wave; }
      } else if (stuck && attention) {
        if (!walking && !seated && claim(agent.id)) poseKind = "stuck";
      } else if (!frozen && levelUp) {
        const gesture = celebratePose(t - levelUp.at, actor.seed);
        pose = { ...upper(gesture), hipY: pose.hipY + gesture.hipY - .44 };
        poseKind = walking ? "walk:celebrate" : "celebrate";
        eventAt = levelUp.at;
      } else if (!frozen && approved && t - approved.at < APPROVAL_SECONDS) {
        const nod = approvalPose(t - approved.at, actor.seed);
        pose = { ...pose, headYaw: nod.headYaw, headPitch: nod.headPitch };
        poseKind = walking ? "walk:approval" : "approval";
        eventAt = approved.at;
      } else if (actor.enteringAt != null && t - actor.enteringAt < ENTER_SECONDS && gesturing.has(agent.id)) {
        pose = upper(enterPose(t - actor.enteringAt, actor.seed, walkPhaseFor(m.dist, actor.seed)));
        poseKind = walking ? "enter" : "greet";
        eventAt = actor.enteringAt;
      } else if (!walking && act.pose === "read" && task !== "screen" && task !== "edit") {
        pose = upper(readPose(t, actor.seed)); poseKind = `read:${act.prop || ""}`;
      } else if (!walking && act.prop === "mug") {
        // Keep lounge conversation/relaxation; only the hand holding the cup changes.
        pose = { ...pose, arms: [pose.arms[0], { side: 1, shoulder: -.65,
          elbow: -1.2 + Math.sin(t * .6 + actor.seed) * .15 }] };
        poseKind += ":mug";
      }
      actor.prop = attention || task === "screen" || task === "edit" || eventAt !== undefined
        ? null : act.prop;
      // ポーズ種別が変わったら前の clip から組み合わせに応じた時間で補間。
      // 初回は poseChangedAt=-Infinity ＝補間完了状態 → frozen の golden 不変。
      // poseKind はマーカー等が読む状態。枠を待つ間は足元の姿勢を表示する。
      actor.poseKind = poseKind;
      if (!gesturing.has(agent.id) && (attention || eventAt !== undefined)) {
        pose = basePose;
        poseKind = baseKind;
      }
      if (actor.displayKind !== poseKind) {
        actor.poseFrom = actor.lastPose || null;
        actor.poseChangedAt = actor.displayKind === undefined || frozen ? -Infinity : t;
        actor.prevPoseClip = actor.poseClip;
        actor.displayKind = poseKind;
      }
      actor.poseClip = clipFor(poseKind, seated);
      const blended = mixPose(actor.poseFrom, pose,
        transitionWeight(actor.prevPoseClip, actor.poseClip, t - (actor.poseChangedAt ?? -Infinity)));
      actor.lastPose = blended;
      applyPose(actor.nodes, blended);
      // タップの挨拶も出勤と同じ尺。質問・応答・証拠の所作が先。
      actor.agentArch = agent.arch || null;
      actor.shellColor = agent.arch?.color || null;
      actor.expression = !attention && !frozen && (levelUp || (approved && t - approved.at < APPROVAL_SECONDS))
        ? "happy" : act.expr;
      if (this._greet?.has(agent.id)) {
        let gt = this._greet.get(agent.id);
        if (gt === null) { gt = t; this._greet.set(agent.id, t); }
        const u = (t - gt) / ENTER_SECONDS;
        if (u >= 1) {
          this._greet.delete(agent.id);
        } else if (u >= 0 && !attention && eventAt === undefined && gesturing.has(agent.id) && actor.rig) {
          poseKind = "greet";
          eventAt = gt;
          // 遷移時刻は rig 側（actor.rigChangedAt）が poseKind の変化で持つ＝ここでは何も書かない
        } else if (u >= 0 && !attention && eventAt === undefined && gesturing.has(agent.id)) {
          const arm = actor.nodes.arms[1];
          arm.shoulder.rotation.x = -2.5;
          arm.shoulder.rotation.z = arm.side * 0.07 + Math.sin(u * Math.PI * 5) * 0.38;
          arm.elbow.rotation.x = -0.45;
          actor.nodes.neck.rotation.z = 0.14 * Math.sin(Math.min(u * 1.4, 1) * Math.PI);
          actor.nodes.hip.position.y += 0.06 * Math.sin(Math.min(u * 2, 1) * Math.PI);
        }
      }

      // 腰が座面に載る高さ（scale 1.62 に合わせ再調整）。R96-D3: 生成体の sit clip は腰を落とさない
      // （Hip のワールド y が全フレーム rest と同値）ので、ここで沈めると椅子と床を貫く＝rig では 0。
      const SIT_DROP = this.rigKit ? 0 : 0.24;
      const baseY = walking ? 0 : (actor.targetY ?? actor.y);
      // R68: 表示y/表示yawは遷移トラック経由（段差・着席の沈み・向き直りが滑らかに繋がる）
      const aim = placeActor(actor, m, walking, seated, baseY - (seated ? SIT_DROP : 0),
        chatYaw ?? actor.targetYaw ?? actor.yaw, t, frozen, signal ? this.stops.boss : null);
      actor.expression = blinkFace(actor.expression, t, seed, agent.state === "resting");
      if (actor.rig) {
        // R96-D2: 形と色は姿勢を作る前に決める（後回しにすると初回フレームだけ頭が claude 幅・バイザーだけ広い状態で描かれる）
        actor.rigTint = this._shellTint(actor.shellColor, actor.vendor)
          || (actor.lobster ? LOBSTER_TINT : actor.graphite ? GRAPHITE_TINT : null);
        actor.rig.setTint(this.rigKit.mode === 2 && actor.vendor !== "bot" ? null : actor.rigTint);
        actor.rig.setVendorShape?.(actor.vendor);
        // 骨は clip の純関数サンプル（同じ t → 同じ姿勢）。poseKind が変わったら前の clip から混ぜる。
        // 歩行の位相は距離駆動＝止まった後も到着時の距離（rigDist）を遷移元に渡して膝が跳ばないようにする。
        // R96-D3: 遷移時刻は rig 側で持つ。procedural の変化検出（上のブロック）は greet の上書き前に走るので、
        // actor.poseChangedAt を借りると挨拶中ずっと「いま変わった」になり補間重みが 0 から進まない（別モデルレビューの実測）。
        // R96-D3: 机の姿勢は「作業中」も「指示待ち」も同じ（procedural の poseFor も zone だけで typingPose を返す）。
        // 打鍵の所作は本当に手を動かしている人だけに出したいので、リグへ渡す種別に働きを載せる（別モデルレビュー）。
        let rigKind = poseKind;
        if (poseKind.startsWith("desk") && !poseKind.endsWith(":mug")) {
          if (task === "screen") rigKind += ":screen";
          if (task === "work" || task === "edit") rigKind += ":work";
        }
        if (actor.rigKind !== rigKind) {
          actor.rigPrev = actor.rigKind ?? null;
          actor.rigPrevChangedAt = actor.rigChangedAt ?? -Infinity;
          actor.rigChangedAt = actor.rigKind === undefined || frozen ? -Infinity : t;
          actor.rigKind = rigKind;
        }
        // 歩行の位相は「累積の歩行距離」で駆動する。経路の再計算（m.dist が 0 へ戻る）や停止でも位相が跳ばない。
        const walked = this._rigWalked(actor, m.dist);
        actor.rigFrame = { walked, seated, motion: {
          ...(walking ? gaitMotion(m, walked, actor.path, actor.startedAt, t, actor.routeOpts) : null),
          ...aim, eventAt, resting: agent.state === "resting", standing: !walking && !seated, editing: task === "edit",
        } };
      }
      if (!walking) {
        actor.y = actor.targetY ?? actor.y;
        actor.yaw = actor.targetYaw ?? actor.yaw;
      }
      // R68: 胸リングの状態色は 0.4秒で補間（❗発生/解消の瞬間色が跳ばない）
      const targetAccent = accentFor(agent);
      if (!actor.accentCur) {
        actor.accentCur = targetAccent.clone();
        actor.accentFrom = targetAccent.clone();
        actor.accentTo = targetAccent;
        actor.accentAt = -Infinity;
      } else if (actor.accentTo !== targetAccent) {
        actor.accentFrom.copy(actor.accentCur);
        actor.accentTo = targetAccent;
        actor.accentAt = t;
      }
      actor.accentCur.copy(actor.accentFrom)
        .lerp(actor.accentTo, smoothstep(0, 0.4, t - (actor.accentAt ?? -Infinity)));
      actor.accent = actor.accentCur;
      if (!frozen && levelUp && !attention) {
        actor.flashAccent ||= new THREE.Color();
        actor.accent = actor.flashAccent.copy(actor.accentCur)
          .lerp(CELEBRATION_REFLECTION, celebrationFlash(t - levelUp.at));
      }
    }

    // R68: 退勤＝即消滅ではなく、入口まで歩いて退場してから消える（出勤と対称）
    for (const [id, actor] of [...this.actors]) {
      if (seen.has(id)) { actor.leavingAt = null; continue; }
      if (!this.seeded || frozen) { actor.rig?.dispose(); this.actors.delete(id); continue; }
      if (actor.leavingAt == null) {
        const pos = routeMotion(actor.path, actor.startedAt, t, actor.routeOpts);
        actor.walkBase = this._rigWalked(actor, pos.dist);
        actor.leavingAt = t;
        actor.path = routePath([pos.x, pos.z], [this.stops.entrance.x, this.stops.entrance.z], this.navGraph);
        actor.dest = [this.stops.entrance.x, this.stops.entrance.z];
        actor.startedAt = t + LEAVE_SECONDS;
        actor.routeOpts = this.walkOpts;
        actor.visitState = null;
        actor.poseKind = "leave";
        actor.poseFrom = actor.lastPose || null;
        actor.poseChangedAt = t;
      }
      const dt = t - actor.leavingAt;
      const m = routeMotion(actor.path, actor.startedAt, t, actor.routeOpts);
      if (dt >= LEAVE_SECONDS && m.u >= 1) {
        actor.rig?.dispose();
        this.actors.delete(id);
        continue;
      }
      const preparing = dt < LEAVE_SECONDS;
      actor.walking = !preparing;
      const waving = preparing && gesturing.has(id);
      const next = preparing ? leavePose(waving ? dt : 0, actor.seed) : walkPose(walkPhaseFor(m.dist, actor.seed));
      if (!preparing && actor.poseKind !== "exit") {
        actor.poseFrom = actor.lastPose;
        actor.poseChangedAt = t;
        actor.poseKind = "exit";
      }
      const blended = mixPose(actor.poseFrom, next, smoothstep(0, .45, t - actor.poseChangedAt));
      actor.lastPose = blended;
      applyPose(actor.nodes, blended);
      actor.prop = null;
      const dispY = this._track(actor, "trY", preparing ? (actor.targetY ?? 0) : 0, t);
      actor.expression = exprFor({ state: "waiting" }, t, actor.seed);
      actor.nodes.root.position.set(m.x, dispY, m.z);
      actor.nodes.root.rotation.y = preparing ? this._track(actor, "trYaw", m.yaw, t, .45, true) : walkYaw(actor, m.yaw);
      if (actor.rig) {
        // 退勤中も同じ経路で骨を置く（放置すると scene 直下のリグが最後の位置で固まる・別モデルレビュー）
        const exitKind = preparing ? (waving ? "leave" : "idle") : "exit";
        if (actor.rigKind !== exitKind) {
          actor.rigPrev = actor.rigKind ?? null;
          actor.rigPrevChangedAt = actor.rigChangedAt ?? -Infinity;
          actor.rigChangedAt = frozen ? -Infinity : t;
          actor.rigKind = exitKind;
        }
        const walked = this._rigWalked(actor, m.dist);
        actor.rig.apply(exitKind, t, walked, false, actor.rigChangedAt ?? -Infinity, actor.rigPrev, actor.seed, walked,
          actor.rigPrevChangedAt ?? -Infinity, preparing ? { eventAt: actor.leavingAt } : gaitMotion(m, walked, actor.path, actor.startedAt, t, actor.routeOpts));
        actor.nodes.root.updateMatrixWorld(true);
      }
    }

    // 全員の経路とイベントが決まってから相手を見る。配列の後ろの社員も同じ時刻。
    const sources = this.rigKit && gesturing.size < 3 ? glanceSources(this.actors.values(), t) : [];
    for (const [id, actor] of this.actors) {
      if (!actor.rigFrame || actor.leavingAt != null) continue;
      const { walked, seated, motion } = actor.rigFrame;
      if (!actor.attention && !motion.resting && !gesturing.has(id) && gesturing.size < 3) {
        motion.look = nearbyLook(actor, sources, t);
        if (motion.look) gesturing.add(id);
      }
      actor.rig.apply(actor.rigKind, t, walked, seated, actor.rigChangedAt, actor.rigPrev,
        actor.seed, walked, actor.rigPrevChangedAt, motion);
      actor.nodes.root.updateMatrixWorld(true);
    }

    this.robots.begin();
    let n = 0;
    this._walking = false;
    this._poseAt = -Infinity;
    for (const [aid, actor] of this.actors) {
      const over = n++ >= CAPACITY;
      if (!over) {
        this._walking ||= actor.walking;
        this._poseAt = Math.max(this._poseAt, actor.poseChangedAt ?? -Infinity, actor.rigChangedAt ?? -Infinity);
      }
      if (actor.rig) {
        actor.rig.group.visible = !over;                 // リグ付きは SkinnedMesh が本体・描画人数の上限も同じ
        if (over || !this.rigKit?.headParts) continue;
        // 形と色は姿勢の段で決めてある（actor.rigTint）。ここは部品（バイザー・胸リング・アクセサリ・ハサミ）を出すだけ
        this.robots.push(actor.nodes, actor.accent || null, actor.rigTint || null, this._archFor(actor.agentArch, aid),
          actor.vendor, actor.expression, actor.prop, this.rigKit.partsFor(actor.vendor));
        continue;
      }
      if (over) continue;
      this.robots.push(actor.nodes, actor.accent || null,
        this._shellTint(actor.shellColor, actor.vendor)
          || (actor.lobster ? LOBSTER_TINT : actor.graphite ? GRAPHITE_TINT : null),
        this._archFor(actor.agentArch, aid), actor.vendor, actor.expression, actor.prop);
    }
    // Reuse this.model.bossWalk's north lane for patrol and an out-and-back welcome trip.
    // A trip starts at the displayed position, so an arrival during patrol cannot teleport the boss.
    const bph = ((t % 300) + 300) % 300;
    const patrol = t >= 30 && bph < 20;
    if (this.seeded && !frozen && ((welcome && !this.bossTrip?.welcome)
      || (patrol && !this.bossPatrol && !this.bossTrip))) {
      const pos = this.boss.root.position;
      const previous = this.bossTrip && routeMotion(this.bossTrip.route, this.bossTrip.at, t, this.bossOpts);
      if (previous) this.boss.walkBase = this._rigWalked(this.boss, previous.dist);
      const lane = welcome ? this.model.bossWalk.slice(0, 2) : this.model.bossWalk;
      const outbound = routePath(previous ? [previous.x, previous.z] : [pos.x, pos.z], lane[0], this.navGraph);
      outbound.push(...lane.slice(1));
      if (welcome) outbound.push(...routePath(lane.at(-1), [this.stops.entrance.x, this.stops.entrance.z], this.navGraph).slice(1));
      const route = [...outbound, ...routePath(outbound.at(-1), [this.stops.boss.x, this.stops.boss.z], this.navGraph).slice(1)];
      this.bossTrip = { route, at: t, welcome, poseFrom: this.bossLastPose, yFrom: pos.y };
    }
    this.bossPatrol = patrol;
    const trip = !frozen && this.seeded ? this.bossTrip : null;
    const bm = trip ? routeMotion(trip.route, trip.at, t, this.bossOpts) : null;
    const bossWalking = bm && bm.u < 1;
    let bossPose = poseFor("meeting", t * .55, 7.7);
    if (bossWalking) {
      bossPose = mixPose(trip.poseFrom, walkPose(walkPhaseFor(bm.dist, 7.7)), smoothstep(0, .45, t - trip.at));
      const y = trip.yFrom * (1 - smoothstep(0, .5, t - trip.at));
      this.boss.root.position.set(bm.x, y, bm.z);
      this.boss.root.rotation.y = walkYaw(this.boss, bm.yaw);
    } else {
      if (trip) {
        this.boss.walkBase = this._rigWalked(this.boss, bm.dist);
        this.bossReturn = { at: t, pose: this.bossLastPose, y: this.boss.root.position.y };
        this.bossTrip = null;
      }
      const back = !frozen ? this.bossReturn : null;
      const k = back ? smoothstep(0, .45, t - back.at) : 1;
      bossPose = mixPose(back?.pose, bossPose, k);
      // 生成体のボスは自席に立つ（clip の sit は椅子用で、机の天板に頭が沈む・実レンダで確認）
      const seatY = this.stops.boss.baseY - (this.bossRig ? 0 : .35);
      const y = (back?.y ?? 0) * (1 - k) + seatY * k;
      this.boss.root.position.set(this.stops.boss.x, y, this.stops.boss.z);
      this.boss.root.rotation.y = this._track(this.boss, "trYaw", 0, t, .45, true);
    }
    applyPose(this.boss, bossPose);
    this.bossLastPose = bossPose;
    if (this.bossRig) {
      // 王冠は静的家具なので身長は procedural と同じ（変換時に --fit-height 1.484）。歩いているときだけ walk clip。
      const kind = bossWalking ? "walk" : "wait";
      if (this.bossKind !== kind) {
        this.bossPrevKind = this.bossKind ?? null;
        this.bossPrevChangedAt = this.bossChangedAt ?? -Infinity;
        this.bossChangedAt = this.bossKind === undefined || frozen ? -Infinity : t;
        this.bossKind = kind;
      }
      const walked = this._rigWalked(this.boss, bossWalking ? bm.dist : 0);
      this.bossRig.apply(kind, t, walked, false, this.bossChangedAt ?? -Infinity, this.bossPrevKind, 7.7, walked,
        this.bossPrevChangedAt ?? -Infinity, bossWalking ? gaitMotion(bm, walked, trip.route, trip.at, t, this.bossOpts) : null);
      this.boss.root.updateMatrixWorld(true);
    }
    this.robots.push(this.boss, this.bossAccent, null, this.bossCrown, "claude", exprFor({ state: "waiting" }, t, 7.7),
      null, this.rigKit?.headParts || null);

    // R56: 会議チビロボ＝minions を親と同じ卓の縁に立たせて頷かせる（上限4/卓・8/全体）。
    // InstancedMesh への行列追加だけ＝drawCalls は増えない。位相は親id+序数で分散。
    // R68: 登場は床から「ぴょこん」と生え（popScale）、解散は0.3秒のシュリンクで消える。
    const tableUsed = { meet: 0, meet2: 0, meet3: 0, meet4: 0 };   // R73: 4室
    const chibiKeys = new Set();
    let chibiN = 0;
    const borrowChibi = () => {
      let ch = this.chibiPool[chibiN];
      if (!ch) {
        // R58: 2頭身のチビ骨格（大きな頭・短い手足）＝「部下のチビ感」はデザインで出す。
        // R96-D2: 生成体のときは通常の骨格＝生成体（元から頭が大きい）をそのまま小さく置く。
        ch = this.rigKit ? makeSkeleton() : makeChibiSkeleton();
        this.chibiPool[chibiN] = ch;
        if (this.rigKit) (this.chibiRigs ||= [])[chibiN] = this.rigKit.attach(ch);
      }
      chibiN += 1;
      return ch;
    };
    const chibiGesture = (key, seed) => {
      const phase = chibiPhase(t, seed);
      if (phase >= .9 && (phase < 11 || phase >= 13.2)) return false;
      if (gesturing.size >= 3) return false;
      gesturing.add(key);
      return true;
    };
    /** チビ 1 体を置いて描く（生成体のときは clip で待たせ、部品はバイザー・胸リングだけ）。 */
    const paintChibi = (ch, tint, vendor, seed, expr, gesture) => {
      const rig = this.chibiRigs?.[chibiN - 1];
      const body = vendor === "bot" ? BOT_TINT : vendor === "openclaw" ? LOBSTER_TINT : vendor === "codex" ? GRAPHITE_TINT : null;
      if (rig) {
        rig.group.visible = true;
        rig.setTint(this.rigKit.mode === 2 && vendor !== "bot" ? null : body);   // 形・色は姿勢の前に（親と同じ扱い）
        rig.setVendorShape?.(vendor);
        rig.apply("chibi", t, 0, false, -Infinity, null, seed, 0, -Infinity, { standing: true, gesture });
        ch.root.updateMatrixWorld(true);
      }
      this.robots.push(ch, tint, body, null, vendor, expr, null,
        this.rigKit ? this.rigKit.partsFor(vendor) : null);
    };
    this._chibiMeta = this._chibiMeta || new Map();
    for (const agent of world.agents) {
      if (chibiN >= CHIBI_MAX) break;
      if (agent.zone !== "meeting" || !(agent.minions > 0)) continue;
      const actor = this.actors.get(agent.id);
      if (!actor) continue;
      const as = this._roomAssign(world).get(agent.id);
      const table = as ? as.room : (actor.dest[0] < 0 ? "meet" : "meet2");
      const seats = this._chibiSeats[table];
      const count = Math.min(agent.minions, 4);
      for (let i = 0; i < count && tableUsed[table] < seats.length
        && chibiN < CHIBI_MAX; i++) {
        const seat = seats[tableUsed[table]++];
        const key = `chibi:${table}:${tableUsed[table] - 1}`;
        chibiKeys.add(key);
        const ch = borrowChibi();
        const seed = actor.seed + (i + 1) * 1.9;
        // procedural の所作（頷き・ピョコン跳ね・挙手）。生成体では骨が clip で上書きされるので、
        // 頷きと挙手は ui/core/overlay.js が clip の上に足し、跳ねだけは root の y で体ごと動かす。
        const gesture = chibiGesture(key, seed);
        applyPose(ch, chibiPose(t, seed, gesture));
        ch.root.scale.setScalar(0.95 * Math.max(0.001, this._popScale(key, t)));
        ch.root.position.set(seat.x, seat.y + (this.rigKit && gesture ? chibiBounce(t, seed) : 0), seat.z);
        ch.root.rotation.y = seat.yaw;
        // アクセントは親の淡色版＝「同じチームの部下」が色で伝わる
        this._chibiTint.copy(actor.accent || ACCENTS.resting).lerp(CHIBI_WHITE, 0.45);
        this._chibiMeta.set(key, { seat, seed, tint: this._chibiTint.clone(), vendor: actor.vendor });
        paintChibi(ch, this._chibiTint, actor.vendor, seed, exprFor({ state: "waiting" }, t, seed), gesture);
      }
    }
    // 解散したチビ（前フレームまで居た席）は0.3秒縮んで消える
    for (const key of [...this.markerSince.keys()]) {
      if (!key.startsWith("chibi:") || chibiKeys.has(key)) continue;
      this.markerSince.delete(key);
      const meta = this._chibiMeta.get(key);
      if (meta && this.seeded) this.chibiGone.set(key, { ...meta, at: t });
      this._chibiMeta.delete(key);
    }
    for (const [key, gone] of [...this.chibiGone]) {
      const k = 1 - smoothstep(0, 0.3, t - gone.at);
      if (k <= 0 || chibiN >= CHIBI_MAX) { this.chibiGone.delete(key); continue; }
      const ch = borrowChibi();
      const gesture = chibiGesture(key, gone.seed);
      applyPose(ch, chibiPose(t, gone.seed, gesture));
      ch.root.scale.setScalar(0.95 * Math.max(0.001, k));
      ch.root.position.set(gone.seat.x, gone.seat.y + (this.rigKit && gesture ? chibiBounce(t, gone.seed) : 0), gone.seat.z);
      ch.root.rotation.y = gone.seat.yaw;
      paintChibi(ch, gone.tint, gone.vendor, gone.seed, exprFor({ state: "waiting" }, t, gone.seed), gesture);
    }
    // 使わなかったプールのリグは隠す（scene 直下に居るので放置すると前フレームの位置に残る）
    for (let i = chibiN; i < (this.chibiRigs?.length || 0); i++) if (this.chibiRigs[i]) this.chibiRigs[i].group.visible = false;
    this.robots.end();

    // ❗マーカー: attention のアバター頭上でゆっくり浮く（R68: ポンと弾んで出る）
    let mi = 0;
    const attnNow = new Set();
    for (const agent of world.agents) {
      if (mi >= this.attnMarkers.length) break;
      if (!this.actors.get(agent.id)?.attention) continue;
      attnNow.add(agent.id);
      const actor = this.actors.get(agent.id);
      if (!actor) continue;
      const sp = this.attnMarkers[mi++];
      const pos = actor.nodes.root.position;
      const s = 0.62 * this._popScale(`attn:${agent.id}`, t);
      sp.scale.set(Math.max(0.001, s), Math.max(0.001, s), 1);
      sp.position.set(pos.x, pos.y + 2.55 + Math.sin(t * 2.2 + actor.seed) * 0.07, pos.z);
      sp.visible = true;
    }
    for (; mi < this.attnMarkers.length; mi++) this.attnMarkers[mi].visible = false;
    // R68: ❗解消の瞬間（worldに居るのに attention でなくなった）＝0.6秒だけ緑✓
    for (const key of [...this.markerSince.keys()]) {
      if (!key.startsWith("attn:")) continue;
      const id = key.slice(5);
      if (attnNow.has(id)) continue;
      this.markerSince.delete(key);
      // Answer events are detected per actor, independently of the six-sprite pool.
    }
    for (const [id, event] of this.attnResolved) {
      if (frozen || t - event.at >= APPROVAL_SECONDS || !seen.has(id)) this.attnResolved.delete(id);
    }
    let di = 0;
    // Share the existing four ✓ sprites; attention retains priority over completion.
    const done = new Map([...this.attnResolved, ...this.levelUps]);
    for (const [id, res] of done) {
      const dt = t - res.at, actor = this.actors.get(id);
      const duration = this.levelUps.has(id) ? CELEBRATE_SECONDS : .6;
      if (frozen || dt < 0 || dt >= duration || !actor || actor.attention || di >= this.doneMarkers.length) continue;
      const sp = this.doneMarkers[di++], pos = actor.nodes.root.position;
      const s = .60 * smoothstep(0, .15, dt) * (1 - smoothstep(duration - .18, duration, dt));
      sp.scale.set(Math.max(.001, s), Math.max(.001, s), 1);
      sp.position.set(pos.x, pos.y + 2.55 + dt * .5, pos.z);
      sp.visible = true;
    }
    for (; di < this.doneMarkers.length; di++) this.doneMarkers[di].visible = false;

    // 💭マーカー: 思考中（kind==="think"）の頭上。❗が出ている間は❗を優先
    let ti = 0;
    const thinkNow = new Set();
    for (const agent of world.agents) {
      if (ti >= this.thinkMarkers.length) break;
      if (this.actors.get(agent.id)?.attention || this.actors.get(agent.id)?.act.pose !== "think") continue;
      const actor = this.actors.get(agent.id);
      if (!actor) continue;
      thinkNow.add(agent.id);
      const sp = this.thinkMarkers[ti++];
      const pos = actor.nodes.root.position;
      const s = 0.58 * this._popScale(`think:${agent.id}`, t);
      sp.scale.set(Math.max(0.001, s), Math.max(0.001, s), 1);
      sp.position.set(pos.x + 0.30,
        pos.y + 2.62 + Math.sin(t * 1.6 + actor.seed) * 0.06, pos.z);
      sp.visible = true;
    }
    for (; ti < this.thinkMarkers.length; ti++) this.thinkMarkers[ti].visible = false;
    for (const key of [...this.markerSince.keys()]) {
      if (key.startsWith("think:") && !thinkNow.has(key.slice(6))) this.markerSince.delete(key);
    }

    // 💬マーカー: 休憩の会話グループの「いま話している人」の頭上（❗>💭>💬）。
    // R68: キーに話者idを含める＝交代のたび新キーでポップイン（ワープでなく弾んで出る）
    let ci = 0;
    const chatNow = new Set();
    for (const [area, group] of Object.entries(restGroups)) {
      if (ci >= this.chatMarkers.length || group.length < 2) continue;
      const sIdx = chatSpeaker(t, seedOf(area), group.length);
      const speakerId = group[sIdx]?.id;
      const agent = world.agents.find((a) => a.id === speakerId);
      const actor = this.actors.get(speakerId);
      if (!agent || !actor || actor.walking || agent.attention || agent.kind === "think") continue;
      const key = `chat:${area}:${speakerId}`;
      chatNow.add(key);
      const sp = this.chatMarkers[ci++];
      const pos = actor.nodes.root.position;
      const s = 0.5 * this._popScale(key, t);
      sp.scale.set(Math.max(0.001, s), Math.max(0.001, s), 1);
      sp.position.set(pos.x + 0.26,
        pos.y + 2.45 + Math.sin(t * 1.9 + actor.seed) * 0.05, pos.z);
      sp.visible = true;
    }
    for (; ci < this.chatMarkers.length; ci++) this.chatMarkers[ci].visible = false;
    for (const key of [...this.markerSince.keys()]) {
      if (key.startsWith("chat:") && !chatNow.has(key)) this.markerSince.delete(key);
    }
    this.seeded = true;            // 次に現れた社員からは入口から歩かせる
    if (this.streaming) this.cinematic(t);
    // 表情アトラスの退避（シェーダー失敗→表情別 InstancedMesh）は従来バッチと生成体用バッチの両方で守る
    const draw = () => this.post.render(this.scene, this.camera);
    this.robots.faces.render(this.renderer, () => (this.robots.facesRig ? this.robots.facesRig.render(this.renderer, draw) : draw()));
  }

  /** 画面座標へ投影（ガラスのフローティングラベルを貼るため）。 */
  project(x, y, z) {
    const v = new THREE.Vector3(x, y, z).project(this.camera);
    const w = this.container.clientWidth;
    const h = this.container.clientHeight;
    return { left: (v.x * 0.5 + 0.5) * w, top: (-v.y * 0.5 + 0.5) * h, z: v.z };
  }

  /** ボスロボのスクリーン座標（クリック判定用・胸のあたり）。 */
  projectBoss() {
    return this.project(this.stops.boss.x, 1.5, this.stops.boss.z);
  }

  /**
   * スクリーン座標に最も近いロボットの agent id（半径px内・ボスは対象外）。
   * InstancedMesh への実レイキャストではなく「胴の投影点への距離」で判定する:
   * ロボットは画面上で小さく、細い手足の隙間をレイが抜けると当たらない＝
   * 太い当たり判定の方がクリックUXが良い（projectBoss と同じ流儀・描画に一切触れない）。
   */
  pickAgent(px, py, radius = 46) {
    let best = null;
    let bestD = radius;
    for (const [id, actor] of this.actors) {
      const p = actor.nodes.root.position;
      const s = this.project(p.x, p.y + 1.1, p.z);   // 胴のあたり
      const d = Math.hypot(s.left - px, s.top - py);
      if (d < bestD) { bestD = d; best = id; }
    }
    return best;
  }

  /** 指定agentのロボット胴のスクリーン座標（テストのクリック照準用・pickAgentと同じ点）。 */
  projectAgent(id) {
    const actor = this.actors.get(id);
    if (!actor) return null;
    const p = actor.nodes.root.position;
    return this.project(p.x, p.y + 1.1, p.z);
  }

  /** 次の update でタップの挨拶を始める。 */
  greet(agentId) {
    if (!agentId) return;
    (this._greet = this._greet || new Map()).set(agentId, null);
  }

  /** core/archetype.js の {kind,tint,acc} を THREE.Color 化してキャッシュ（毎フレーム確保しない）。 */
  /** 殻の色は「名前→THREE.Color」を1度だけ作って使い回す（毎フレーム生成しない）。 */
  _shellTint(name, vendor) {
    if (vendor === "bot") return BOT_TINT;
    if (typeof name !== "string" || !Object.hasOwn(SHELL_COLORS, name)) return null;
    this._shellCache = this._shellCache || new Map();
    const key = `${vendor}:${name}`;
    let hit = this._shellCache.get(key);
    if (!hit) {
      hit = shellTintFor(vendor, SHELL_COLORS[name].tint);
      this._shellCache.set(key, hit);
    }
    return hit;
  }

  _archFor(arch, cacheKey) {
    if (!arch) return null;
    this._archCache = this._archCache || new Map();
    const hit = this._archCache.get(cacheKey);
    if (hit && hit.kind === arch.kind) return hit;
    const KIND_PART = { video: "phones", audio: "phones", dev: "cap",
      design: "beret", writer: "pencil", ops: "bowtie", research: "mortar",
      support: "headset", infra: "hardhat", finance: "eyeshade" };
    const palette = { video: 0x5e5a55, audio: 0x5f7d59, dev: 0x5f7d59, design: 0x8a6a45,
      writer: 0xc9a86a, ops: 0x2e2d2c, research: 0x5e5a55, support: 0x8a6a45,
      infra: 0xc9a86a, finance: 0x5f7d59 };
    const built = {
      kind: arch.kind,
      part: KIND_PART[arch.kind] || null,
      tintC: new THREE.Color(...[...arch.tint].sort((a, b) => b - a)), // warm ordering preserves tint variation
      accC: arch.acc ? new THREE.Color(palette[arch.kind] || 0x5e5a55) : null,
    };
    this._archCache.set(cacheKey, built);
    return built;
  }

  /** Broadcast framing is separate from the user's zoom/pan and never writes them. */
  cinematic(t) {
    if (!this._frame || !this._lastWorld) return;
    this._director ||= createDirector();
    if (!this._cinematicPaused) {
      const shot = this._director(this._lastWorld.agents, t, { frozen, bossWalking: Boolean(this.bossTrip) });
      const base = this._frame;
      let goal = { ...base };
      const target = shot.kind === "boss" ? this.boss.root
        : shot.id ? this.actors.get(shot.id)?.nodes.root : null;
      if (target) {
        this.camera.updateMatrixWorld();
        const point = target.position.clone(); point.y += 0.9;
        point.applyMatrix4(this.camera.matrixWorldInverse);
        const hw = (base.right - base.left) * .46, hh = (base.top - base.bottom) * .46;
        goal = { left: point.x - hw, right: point.x + hw, top: point.y + hh, bottom: point.y - hh };
      }
      if (this._cinematicShot !== shot.sequence) {
        this._cinematicFrom = this._cinematicFrame || goal;
        this._cinematicShot = shot.sequence;
      }
      // Frozen renders always use the first shot, with no interpolation or wall-clock drift.
      const k = frozen ? 1 : smoothstep(0, .9, t - shot.started);
      this._cinematicMoving = k < 1;
      this._cinematicFrame = Object.fromEntries(Object.keys(goal).map((key) =>
        [key, this._cinematicFrom[key] + (goal[key] - this._cinematicFrom[key]) * k]));
    }
    const f = this._cinematicFrame || this._frame, scale = this._userScale ?? 1;
    const cx = (f.left + f.right) / 2 + (this._userPanX || 0);
    const cy = (f.top + f.bottom) / 2 + (this._userPanY || 0);
    const hw = (f.right - f.left) / 2 * scale, hh = (f.top - f.bottom) / 2 * scale;
    Object.assign(this.camera, { left: cx - hw, right: cx + hw, top: cy + hh, bottom: cy - hh });
    this.camera.updateProjectionMatrix();
  }

  stopCinematic() {
    if (!this.streaming && !this._director) return;
    this._cinematicPaused = true;
    this._cinematicMoving = false;
    this._cinematicFrame ||= { ...this._frame };
  }

  /** R80.6: ピンチズーム。factor>1=寄る。pxX/pxY=ピボット（canvas px・省略時は中央）。
   *  指の下の点が動かないよう、スケール変化ぶんをパンへ繰り込む。 */
  viewZoomBy(factor, pxX, pxY) {
    if (!this._frame || !isFinite(factor) || factor <= 0) return;
    this.stopCinematic();
    const el = this.renderer.domElement;
    const W = el.clientWidth || 1;
    const H = el.clientHeight || 1;
    const s0 = this._userScale ?? 1;
    const s1 = Math.min(1.12, Math.max(0.34, s0 / factor));
    const curW = this.camera.right - this.camera.left;
    const curH = this.camera.top - this.camera.bottom;
    const px = ((pxX ?? W / 2) / W - 0.5) * curW;
    const py = (0.5 - (pxY ?? H / 2) / H) * curH;
    const r = s1 / s0;
    this._userPanX = (this._userPanX || 0) + px * (1 - r);
    this._userPanY = (this._userPanY || 0) + py * (1 - r);
    this._userScale = s1;
    this._clampUserPan();
  }

  /** R80.6: ドラッグでパン（canvas pxで受け、カメラ座標へ換算）。 */
  viewPanBy(dxPx, dyPx) {
    if (!this._frame) return;
    this.stopCinematic();
    const el = this.renderer.domElement;
    const W = el.clientWidth || 1;
    const H = el.clientHeight || 1;
    const curW = this.camera.right - this.camera.left;
    const curH = this.camera.top - this.camera.bottom;
    this._userPanX = (this._userPanX || 0) - dxPx / W * curW;
    this._userPanY = (this._userPanY || 0) + dyPx / H * curH;
    this._clampUserPan();
  }

  viewReset() {
    this.stopCinematic();
    if (this._cinematicPaused) this._cinematicFrame = { ...this._frame };
    this._userScale = 1;
    this._userPanX = 0;
    this._userPanY = 0;
  }

  viewState() {
    return { scale: this._userScale ?? 1,
      panX: this._userPanX || 0, panY: this._userPanY || 0 };
  }

  /** オフィスの外へ飛んで迷子にならない範囲（ズームで生じた余白＋12%まで）。 */
  _clampUserPan() {
    const f = this._frame;
    if (!f) return;
    const hw = (f.right - f.left) / 2;
    const hh = (f.top - f.bottom) / 2;
    const s = this._userScale ?? 1;
    const mx = hw * (1 - s) + hw * 0.12;
    const my = hh * (1 - s) + hh * 0.12;
    this._userPanX = Math.min(mx, Math.max(-mx, this._userPanX || 0));
    this._userPanY = Math.min(my, Math.max(-my, this._userPanY || 0));
  }

  /** R70: フォーカスズーム＝シートで選んだロボへ0.5sで寄る（update④が補間を描く）。 */
  focusOn(agentId) {
    if (!agentId || !this.actors.has(agentId)) return;
    this.stopCinematic();
    this._focusId = agentId;
    this._focusAnim = { t0: null, k0: this._focusK ?? 0, k1: 1 };
  }

  focusOff() {
    if ((this._focusK ?? 0) === 0 && !this._focusAnim) return;
    this._focusAnim = { t0: null, k0: this._focusK ?? 0, k1: 0 };
    // _focusId は k が 0 に落ちるまで保持（寄り先の中心が要る）
  }

  labelAnchorFor(agent, world, index) {
    // 名札は足元の下（頭上の大きな札はオフィスを隠す＝ユーザーFBで変更）
    // R59: 休憩の分散割当がある社員は、ロボ本体と同じ休憩スポットを指す
    // （assignRestSpots は純関数＝update() と同じ入力から同じ席が出る）
    const ri = assignRestSpots(world.agents, this.model.restSpots).get(agent.id);
    const a = ri !== undefined ? this.model.restSpots[ri] : this.anchorFor(agent, world, index);
    return this.project(a.x, Math.max(0, (a.y || 0) - 0.02), a.z);
  }

  /** 経路変更の瞬間だけ距離を繰り越す。フレームの飛びや時刻の巻き戻しでも位相がずれない。 */
  _rigWalked(actor, dist) {
    return (actor.walkBase ?? 0) + dist;
  }

  /** R96-D2 試作の観測口: リグ付きロボの本体が実際にどこへ描かれているか（頂点のワールド座標）。 */
  /** R96-D2: ボス（王冠は静的家具＝頭頂の高さが合っているか）とチビの検算。 */
  bossDebug() {
    const out = { root: this.boss.root.position.toArray().map((v) => +v.toFixed(3)), scale: this.boss.root.scale.x, kind: this.bossKind };
    if (this.bossRig) {
      const mesh = this.bossRig.mesh, v = new THREE.Vector3(); mesh.updateMatrixWorld(true);
      let top = -1e9, minY = 1e9;
      for (let i = 0; i < mesh.geometry.attributes.position.count; i += 7) { mesh.getVertexPosition(i, v); v.applyMatrix4(mesh.matrixWorld); top = Math.max(top, v.y); minY = Math.min(minY, v.y); }
      out.headTopWorld = +top.toFixed(3); out.feetWorld = +minY.toFixed(3);
      // 頭（y>2.2）の重心＝王冠を載せたい位置
      let hx = 0, hz = 0, n = 0;
      for (let i = 0; i < mesh.geometry.attributes.position.count; i += 3) { mesh.getVertexPosition(i, v); v.applyMatrix4(mesh.matrixWorld); if (v.y > top - 0.45) { hx += v.x; hz += v.z; n++; } }
      out.headCenter = [+(hx / n).toFixed(3), +(hz / n).toFixed(3)];
    }
    out.chibis = (this.chibiRigs || []).filter((r) => r?.group.visible).length;
    return out;
  }

  rigDebug(kindFilter = null) {
    const actor = [...this.actors.values()].find((a) => a.rig && (!kindFilter || String(a.rigKind || "").startsWith(kindFilter)));
    if (!actor) return { rigOn: this.rigOn, kit: !!this.rigKit, actors: this.actors.size, rigged: 0 };
    const mesh = actor.rig.mesh, v = new THREE.Vector3();
    mesh.updateMatrixWorld(true);
    const pts = [0, 100, 1000, 3000].filter((i) => i < mesh.geometry.attributes.position.count)
      .map((i) => { mesh.getVertexPosition(i, v); v.applyMatrix4(mesh.matrixWorld); return [+v.x.toFixed(2), +v.y.toFixed(2), +v.z.toFixed(2)]; });
    const b0 = mesh.skeleton.bones[1]; const bw = new THREE.Vector3(); b0.getWorldPosition(bw);
    return { rigOn: this.rigOn, kit: !!this.rigKit, actors: this.actors.size, rigged: [...this.actors.values()].filter((a) => a.rig).length,
      root: actor.nodes.root.position.toArray().map((x) => +x.toFixed(2)), rootScale: actor.nodes.root.scale.x,
      visible: mesh.visible, inScene: (() => { let o = mesh; while (o.parent) o = o.parent; return o === this.scene; })(), bones: mesh.skeleton.bones.length, hipWorld: bw.toArray().map((x) => +x.toFixed(2)),
      verts: mesh.geometry.attributes.position.count, hasColor: !!mesh.geometry.attributes.color, hasSkin: !!mesh.geometry.attributes.skinIndex,
      material: mesh.material?.type, points: pts, kind: actor.rigKind,
      // 向きの検算: procedural の visor（root→visor のワールド方向）と、生成体の顔（group ローカル +x のワールド方向）
      faceDir: (() => { const g = actor.rig.group; const o = new THREE.Vector3().setFromMatrixPosition(g.matrixWorld);
        const f = new THREE.Vector3(1, 0, 0).applyMatrix4(g.matrixWorld).sub(o).normalize(); return [+f.x.toFixed(2), +f.z.toFixed(2)]; })(),
      // procedural の前方＝visor のローカル +Z をワールドへ（visor の原点は首の軸上なので位置差では向きにならない・別モデルレビュー）
      visorDir: (() => { const o = new THREE.Vector3().setFromMatrixPosition(actor.nodes.visor.matrixWorld);
        const f = new THREE.Vector3(0, 0, 1).applyMatrix4(actor.nodes.visor.matrixWorld).sub(o); f.y = 0; f.normalize(); return [+f.x.toFixed(2), +f.z.toFixed(2)]; })(),
      rootYaw: +actor.nodes.root.rotation.y.toFixed(2),
      // 姿勢オーバーレイの検算: 手と頭の骨（root ローカル）。❗の挙手が本当に出ているかは
      // 静止画では机に隠れて分からない＝数値で見る（R96-D3 項目 4・向きを止め絵で判断して間違えた反省）
      hands: { r: actor.rig.bonePos("R_Hand"), l: actor.rig.bonePos("L_Hand"), head: actor.rig.bonePos("Head") },
      // 部品の載り具合: 生成体の頭頂/前面と、procedural 部品（バイザー・胸リング・帽子）のワールド位置（root ローカル基準で比較したいので root の逆行列で戻す）
      fit: (() => {
        const inv = new THREE.Matrix4().copy(actor.nodes.root.matrixWorld).invert(), P = new THREE.Vector3();
        let top = -1e9, front = -1e9, headZs = [];
        const pos = mesh.geometry.attributes.position;
        for (let i = 0; i < pos.count; i++) { mesh.getVertexPosition(i, P); P.applyMatrix4(mesh.matrixWorld).applyMatrix4(inv); top = Math.max(top, P.y); if (P.y > 0.9) { front = Math.max(front, P.z); headZs.push(P.z); } }
        const local = (node) => { node.getWorldPosition(P); P.applyMatrix4(inv); return [+P.x.toFixed(3), +P.y.toFixed(3), +P.z.toFixed(3)]; };
        const acc = actor.nodes.acc ? Object.entries(actor.nodes.acc)[0] : null;
        const deg = (q) => { const e = new THREE.Euler().setFromQuaternion(q, "YXZ"); return [e.x, e.y, e.z].map((r) => Math.round(r * 180 / Math.PI)); };
        const headBone = mesh.skeleton.bones.find((b) => b.name === "Head");
        const hq = new THREE.Quaternion(); headBone?.getWorldQuaternion(hq); const rq = new THREE.Quaternion(); actor.nodes.root.getWorldQuaternion(rq); hq.premultiply(rq.invert());
        Object.assign(P, {});
        var extra = { neckEulerDeg: deg(actor.nodes.neck.quaternion), headBoneLocalDeg: deg(hq) };
        return { ...extra, headTop: +top.toFixed(3), headFront: +front.toFixed(3), headBackZ: +Math.min(...headZs).toFixed(3), visor: local(actor.nodes.visor), neck: local(actor.nodes.neck), chest: local(actor.nodes.chest), acc: acc ? [acc[0], local(acc[1])] : null };
      })() };
  }

  stats() {
    const info = this.renderer.info;
    const materials = new Set(Object.values(this.materials));
    this.scene.traverse((o) => {
      for (const mat of Array.isArray(o.material) ? o.material : [o.material]) if (mat) materials.add(mat);
    });
    return {
      tier: this.spec.id,
      tierCap: this.tierCap,
      deskSeats: this.anchors.desk.length,
      maxSeen: this.maxSeen ?? 0,
      drawCalls: info.render.calls,
      materials: materials.size,
      quality: this.post.quality,
      triangles: info.render.triangles,
      geometries: info.memory.geometries,
      textures: info.memory.textures,
      robots: this.actors.size,
      chibis: this.chibiPool.length,
    };
  }

  dispose() {
    this.disposed = true;
    this.robots.dispose();
    this._disposeStatic();
    const textures = new Set();
    for (const m of new Set(Object.values(this.materials))) {
      for (const key of ["map", "normalMap", "emissiveMap", "lightMap"]) if (m[key]) textures.add(m[key]);
      m.dispose();
    }
    for (const texture of textures) texture.dispose();
    this.displays.dispose();
    this.environments.dispose();
    this.post.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
    // WebGL コンテキストは明示的に手放す（スタイル切替でリークさせない）
    this.renderer.forceContextLoss?.();
  }
}
