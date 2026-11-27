'use strict';
/* 2.5D replay view for the match page.
   The map is the game's own scene model (one file per map under /cs-league/map3d/), drawn with three.js and driven
   by the flat replay's clock: match_v7.js calls update(t, state) on every tick. One renderer and one scene per map
   are cached for the whole page, so the match page's periodic rebuild only moves the canvas into the new stage. */
const CSMatch3D = (() => {
 const BASE = '/cs-league/map3d/', VER = '7';
 const COLORS = [0xffb23a, 0x41d1ff], CSS_COLORS = ['#ffb23a', '#41d1ff'];
 const NADE_DUR = {smokegrenade: 18, smoke: 18, molotov: 7, incgrenade: 7, incendiary: 7, flashbang: .8, flash: .8, hegrenade: .8, he: .8, decoy: 3};
 const GSPEED = 43.956;
 // phone mode: touch device with a small screen (or <=3 GB memory): lighter map files, no log-depth, 30 fps cap, redraw only on change
 const PHONE = (matchMedia('(pointer:coarse)').matches && Math.min(screen.width, screen.height) < 600) || (navigator.deviceMemory > 0 && navigator.deviceMemory <= 3);
 const DATA = BASE + (PHONE ? 'm/' : '');
 let libs = null, R = null;            // R: shared renderer state
 const maps = {};                      // map id -> Promise<scene bundle>

 const loadScript = src => new Promise((ok, no) => {const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => no(new Error('3D 组件加载失败')); document.head.append(s);});
 function loadLibs() {
  if (!libs) libs = (window.THREE ? Promise.resolve() : loadScript(BASE + 'three.min.js?v=' + VER))
   .then(() => window.pako ? null : loadScript(BASE + 'pako.min.js?v=' + VER)).catch(e => {libs = null; throw e;});
  return libs;
 }
 function glOK() {try {const c = document.createElement('canvas'); return !!(window.WebGLRenderingContext && (c.getContext('webgl') || c.getContext('experimental-webgl')));} catch (e) {return false;}}
 const available = () => glOK();

 async function pull(url, onBytes) {
  const r = await fetch(url, {cache: 'default'}); if (!r.ok) throw new Error('地图模型加载失败（' + r.status + '）');
  if (!r.body || !r.body.getReader) {const b = new Uint8Array(await r.arrayBuffer()); onBytes && onBytes(b.length); return b;}
  const rd = r.body.getReader(), parts = []; let len = 0;
  for (;;) {const {done, value} = await rd.read(); if (done) break; parts.push(value); len += value.length; onBytes && onBytes(len);}
  const out = new Uint8Array(len); let o = 0; for (const p of parts) {out.set(p, o); o += p.length;} return out;
 }

 // ------------------------------------------------------------------ shared renderer
 function renderer() {
  if (R) return R;
  const T = THREE, lowEnd = PHONE;
  // log depth (fewer flickering coplanar surfaces) costs a lot of fill rate on phone GPUs; flat faces keep their exact height in the data anyway
  const gl = new T.WebGLRenderer({antialias: !lowEnd, logarithmicDepthBuffer: !lowEnd, powerPreference: lowEnd ? 'low-power' : 'default'});
  gl.setPixelRatio(Math.min(devicePixelRatio || 1, lowEnd ? 1.5 : 2)); gl.outputEncoding = T.sRGBEncoding; gl.localClippingEnabled = true;
  if (!lowEnd) {gl.shadowMap.enabled = true; gl.shadowMap.type = T.PCFSoftShadowMap;}
  const camera = new T.PerspectiveCamera(42, 1, lowEnd ? 2 : 1, 900);
  const cvs = gl.domElement; cvs.className = 'm3d-canvas';
  R = {gl, camera, cvs, lowEnd, dirty: true, last: 0, cam: {target: new T.Vector3(0, 0, 0), dist: 118, yaw: 0, pitch: .92}, goal: null, scene: null, ctl: null, raf: 0};
  // camera controls: drag = pan, Shift/Ctrl + drag = rotate/tilt, Ctrl + wheel / pinch = zoom, two-finger twist = rotate.
  // No right-button dragging: browsers with mouse gestures (QQ/360/Edge…) turn a right-drag into Back/Forward.
  cvs.title = '拖动平移 · Shift/Ctrl+拖动旋转 · Ctrl+滚轮缩放 · 点选手跟随';
  const ptrs = new Map(); let pinch = null, downAt = null;
  const pan = (dx, dy) => {const c = R.cam, s = c.dist / (cvs.clientHeight || 600) * 1.1;
   c.target.x += -dx * s * Math.cos(c.yaw) + dy * s * -Math.sin(c.yaw); c.target.z += dx * s * Math.sin(c.yaw) + dy * s * -Math.cos(c.yaw); R.ctl && R.ctl.unfollow();};
  cvs.addEventListener('contextmenu', e => e.preventDefault());
  cvs.addEventListener('pointerdown', e => {R.active = true; cvs.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, {x: e.clientX, y: e.clientY, b: e.button, shift: e.shiftKey}); downAt = {moved: 0}; R.goal = null;
   if (ptrs.size === 2) {const [a, b] = [...ptrs.values()]; pinch = {d: Math.hypot(a.x - b.x, a.y - b.y), dist: R.cam.dist, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, ang: Math.atan2(b.y - a.y, b.x - a.x)};}});
  cvs.addEventListener('pointermove', e => {const p = ptrs.get(e.pointerId); if (!p) return; R.dirty = true; const dx = e.clientX - p.x, dy = e.clientY - p.y; p.x = e.clientX; p.y = e.clientY; if (downAt) downAt.moved += Math.abs(dx) + Math.abs(dy);
   if (ptrs.size === 1) {if (p.b !== 0 && e.pointerType === 'mouse') return; if (e.shiftKey || e.ctrlKey || e.altKey) {R.cam.yaw -= dx * .006; R.cam.pitch += dy * .005;} else pan(dx, dy);}
   else if (ptrs.size === 2 && pinch) {const [a, b] = [...ptrs.values()], d = Math.hypot(a.x - b.x, a.y - b.y); R.cam.dist = pinch.dist * pinch.d / Math.max(20, d); const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2; pan(mx - pinch.mx, my - pinch.my); pinch.mx = mx; pinch.my = my; const ang = Math.atan2(b.y - a.y, b.x - a.x); let da = ang - pinch.ang; da = Math.atan2(Math.sin(da), Math.cos(da)); R.cam.yaw -= da; pinch.ang = ang;}});
  const end = e => {const was = ptrs.get(e.pointerId); ptrs.delete(e.pointerId); if (ptrs.size < 2) pinch = null; if (was && !ptrs.size && downAt && downAt.moved < 6 && e.type === 'pointerup' && R.ctl) R.ctl.pick(e);};
  cvs.addEventListener('pointerup', end); cvs.addEventListener('pointercancel', end);
  // the page is long: the wheel zooms only with Ctrl or after clicking into the map (until the pointer leaves it)
  cvs.addEventListener('wheel', e => {if (!e.ctrlKey && !R.active) return; e.preventDefault(); R.cam.dist *= Math.exp(e.deltaY * .0012); R.goal = null; R.dirty = true;}, {passive: false});
  cvs.addEventListener('pointerleave', () => {if (!ptrs.size) R.active = false;});
  return R;
 }
 function applyCam() {
  const c = R.cam; c.pitch = Math.min(1.53, Math.max(.18, c.pitch)); c.dist = Math.min(260, Math.max(10, c.dist));
  if (R.goal) {const g = R.goal, k = .14; c.pitch += (g.pitch - c.pitch) * k; c.dist += (g.dist - c.dist) * k; let dy = g.yaw - c.yaw; dy = Math.atan2(Math.sin(dy), Math.cos(dy)); c.yaw += dy * k; if (g.target) c.target.lerp(g.target, k);
   if (Math.abs(g.pitch - c.pitch) < .002 && Math.abs(g.dist - c.dist) < .05 && Math.abs(dy) < .002) R.goal = null;}
  const cp = Math.cos(c.pitch), sp = Math.sin(c.pitch);
  R.camera.position.set(c.target.x + c.dist * cp * Math.sin(c.yaw), c.target.y + c.dist * sp, c.target.z + c.dist * cp * Math.cos(c.yaw)); R.camera.lookAt(c.target);
 }

 // ------------------------------------------------------------------ map scene (cached per map)
 function textSprite(draw, w, h, scale) {
  const T = THREE, cv = document.createElement('canvas'); cv.width = w; cv.height = h; const ctx = cv.getContext('2d');
  const tex = new T.CanvasTexture(cv); tex.encoding = T.sRGBEncoding;
  const sp = new T.Sprite(new T.SpriteMaterial({map: tex, depthTest: false, transparent: true})); sp.scale.set(scale * w / h, scale, 1); sp.renderOrder = 20;
  sp.userData.redraw = (...a) => {ctx.clearRect(0, 0, w, h); draw(ctx, ...a); tex.needsUpdate = true;}; return sp;
 }
 function loadTex(url, done) {
  fetch(url).then(r => {if (!r.ok) throw new Error(url); return r.blob();})
   .then(b => createImageBitmap(b, {imageOrientation: 'flipY'})).then(im => {const t = new THREE.Texture(im); t.flipY = false; t.needsUpdate = true; done(t);})
   .catch(() => {});
 }
 // model decoding runs in a worker (no frozen page while a map loads); main-thread fallback if workers are unavailable
 let worker = null, jobs = 0; const pending = {};
 function decode(url, meta, zmin, progress) {
  return new Promise((ok, no) => {
   try {
    if (!worker) {worker = new Worker(BASE + 'm3d-worker.js?v=' + VER);
     worker.onmessage = e => {const d = e.data, p = pending[d.job]; if (!p) return; if (d.progress != null) p.progress(d.progress); if (d.error) {delete pending[d.job]; p.no(new Error(d.error));} else if (d.done) {delete pending[d.job]; p.ok(d);}};
     worker.onerror = e => {e.preventDefault(); worker = null; for (const k in pending) {const p = pending[k]; delete pending[k]; decodeHere(p.url, p.meta, p.zmin, p.progress).then(p.ok, p.no);}};}
    const job = ++jobs; pending[job] = {ok, no, progress, url, meta, zmin}; worker.postMessage({job, url: new URL(url, location.href).href, meta, zmin});
   } catch (e) {decodeHere(url, meta, zmin, progress).then(ok, no);}
  });
 }
 async function decodeHere(url, meta, zmin, progress) {
  const zb = await pull(url, progress), blob = pako.inflate(zb), buf = blob.buffer, b0 = blob.byteOffset, nU = meta.nU;
  const q = new Int16Array(buf.slice(b0, b0 + meta.pos)), rgb = new Uint8Array(buf, b0 + meta.pos, meta.col), uvq = new Int16Array(buf.slice(b0 + meta.pos + meta.col, b0 + meta.pos + meta.col + meta.uv));
  const posArr = (t0, c) => {const a = new Float32Array(c * 9); for (let t = 0; t < c; t++) for (let v = 0; v < 3; v++) {const o = (t0 + t) * 9 + v * 3, d = t * 9 + v * 3; a[d] = q[o] / 100; a[d + 1] = q[o + 2] / 100 - zmin; a[d + 2] = -q[o + 1] / 100;} return a;};
  const nrm = pos => {const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(pos, 3)); g.computeVertexNormals(); return g.getAttribute('normal').array;};
  const lin = v => Math.pow(v / 255, 2.2), pos0 = posArr(0, nU), col = new Float32Array(nU * 9);
  for (let t = 0; t < nU; t++) {const r = lin(rgb[t * 3]), g = lin(rgb[t * 3 + 1]), b = lin(rgb[t * 3 + 2]); for (let v = 0; v < 3; v++) {const o = t * 9 + v * 3; col[o] = r; col[o + 1] = g; col[o + 2] = b;}}
  return {base: {pos: pos0, col, nrm: nrm(pos0)}, groups: meta.groups.map(gr => {const us = gr.us || 256, uv = new Float32Array(gr.count * 6), o0 = (gr.start - nU) * 6; for (let i = 0; i < gr.count * 6; i++) uv[i] = uvq[o0 + i] / us; const pos = posArr(gr.start, gr.count); return {pos, uv, nrm: nrm(pos)};})};
 }
 function buildMap(id, progress) {
  if (maps[id]) return maps[id];
  maps[id] = (async () => {
   const meta = await (await fetch(DATA + id + '.json?v=' + VER)).json();
   const T = THREE, H = 1;
   const nodes = meta.nodes, ZMIN = Math.min(...nodes.map(n => n[2])), zHi = Math.max(...nodes.map(n => n[2]));
   const D = await decode(DATA + id + '.bin?v=' + (meta.bin_v || VER), meta, ZMIN, n => progress && progress(n, meta.bin || n));
   const W = (x, y, z) => new T.Vector3(x, (z - ZMIN) * H, -y);
   const scene = new T.Scene(); scene.background = new T.Color(0x0b1015); scene.fog = new T.Fog(0x0b1015, 170, 360);
   scene.add(new T.HemisphereLight(0xdfe8ff, 0x4a3a2c, .72));
   const sun = new T.DirectionalLight(0xfff0dc, 1.05); sun.position.set(-60, 120, 40); scene.add(sun);
   if (!R.lowEnd) {sun.castShadow = true; sun.shadow.mapSize.set(4096, 4096); const sc = sun.shadow.camera; sc.left = -85; sc.right = 85; sc.top = 85; sc.bottom = -85; sc.near = 10; sc.far = 320; sun.shadow.bias = -.0004; sun.shadow.normalBias = .04;}
   const geo = (a, extra) => {const g = new T.BufferGeometry(); g.setAttribute('position', new T.BufferAttribute(a.pos, 3)); g.setAttribute('normal', new T.BufferAttribute(a.nrm, 3)); for (const [k, v, n] of extra) g.setAttribute(k, new T.BufferAttribute(v, n)); return g;};
   const mats = [];
   {const g = geo(D.base, [['color', D.base.col, 3]]);
    const m = new T.MeshLambertMaterial({vertexColors: true, side: T.DoubleSide, shadowSide: T.BackSide}); mats.push(m); const me = new T.Mesh(g, m); me.castShadow = me.receiveShadow = !R.lowEnd; scene.add(me);}
   meta.groups.forEach((gr, gi) => {
    const g = geo(D.groups[gi], [['uv', D.groups[gi].uv, 2]]);
    const tint = new T.Color(gr.tint[0], gr.tint[1], gr.tint[2]), avg = gr.avg || [1, 1, 1];
    // coplanar layers (tiles over road, posters on walls, roof sheets): a fixed per-material depth offset decides the winner
    const m = new T.MeshLambertMaterial({color: tint.clone().multiply(new T.Color(avg[0], avg[1], avg[2]).convertSRGBToLinear()), side: T.DoubleSide, shadowSide: T.BackSide, alphaTest: gr.alpha ? .5 : 0,
     polygonOffset: true, polygonOffsetFactor: -1 - (gi % 5) * .5, polygonOffsetUnits: -2 - (gi % 5) * 2});
    const me = new T.Mesh(g, m); me.castShadow = me.receiveShadow = !R.lowEnd; me.visible = !gr.alpha; mats.push(m); scene.add(me);
    loadTex(BASE + gr.tex + '?v=' + (gr.tv || VER), tx => {R.dirty = true; tx.wrapS = tx.wrapT = T.RepeatWrapping; tx.encoding = T.sRGBEncoding; tx.anisotropy = Math.min(8, R.gl.capabilities.getMaxAnisotropy()); m.map = tx; m.color.copy(tint); m.needsUpdate = true; me.visible = true;});
   });
   // nearest walkable point: height for players / grenades / sites (engine frames have no height)
   const cell = 4, grid = new Map();
   nodes.forEach((p, i) => {const k = Math.floor(p[0] / cell) + ',' + Math.floor(p[1] / cell); (grid.get(k) || grid.set(k, []).get(k)).push(i);});
   const zAt = (x, y, prefer) => {const cx = Math.floor(x / cell), cy = Math.floor(y / cell); let best = null, bd = 1e9;
    for (let r = 0; r <= 3 && best === null; r++) for (let i = cx - r; i <= cx + r; i++) for (let j = cy - r; j <= cy + r; j++) for (const k of grid.get(i + ',' + j) || []) {
     const p = nodes[k]; let d = (p[0] - x) ** 2 + (p[1] - y) ** 2; if (prefer != null) d += Math.min(9, (p[2] - prefer) ** 2) * .5; if (d < bd) {bd = d; best = p[2];}}
    return best === null ? ZMIN : best;};
   const roofCut = new T.Plane(new T.Vector3(0, -1, 0), (zHi + 3.2 - ZMIN) * H);
   return {id, scene, W, zAt, mats, roofCut, sun, ZMIN, nodesW: nodes.map(p => W(p[0], p[1], p[2])), center: W((Math.min(...nodes.map(p => p[0])) + Math.max(...nodes.map(p => p[0]))) / 2, (Math.min(...nodes.map(p => p[1])) + Math.max(...nodes.map(p => p[1]))) / 2, ZMIN), actors: null};
  })().catch(e => {delete maps[id]; throw e;});
  return maps[id];
 }

 // ------------------------------------------------------------------ per-scene actors (players, tracers, effects)
 function actors(B) {
  if (B.actors) return B.actors;
  const T = THREE, S = B.scene, players = [];
  const bodyGeo = new T.CylinderGeometry(.55, .68, 1.7, 14), headGeo = new T.SphereGeometry(.47, 16, 12);
  for (let k = 0; k < 10; k++) {
   const g = new T.Group(), mat = new T.MeshLambertMaterial({color: 0xffffff});
   const body = new T.Mesh(bodyGeo, mat); body.position.y = .85; const head = new T.Mesh(headGeo, mat); head.position.y = 2.05;
   const ghost = new T.MeshBasicMaterial({color: 0xffffff, transparent: true, opacity: .3, depthTest: false, depthWrite: false});
   const gb = new T.Mesh(bodyGeo, ghost); gb.position.y = .85; gb.renderOrder = 5; const gh = new T.Mesh(headGeo, ghost); gh.position.y = 2.05; gh.renderOrder = 5;
   const ring = new T.Mesh(new T.RingGeometry(.9, 1.25, 28), new T.MeshBasicMaterial({color: 0xffffff, transparent: true, opacity: .9, side: T.DoubleSide, depthWrite: false})); ring.rotation.x = -Math.PI / 2; ring.position.y = .08;
   const cross = new T.Group(); for (const a of [Math.PI / 4, -Math.PI / 4]) {const b = new T.Mesh(new T.BoxGeometry(2.2, .18, .42), new T.MeshBasicMaterial({color: 0x9aa3aa})); b.rotation.y = a; b.position.y = .12; cross.add(b);}
   const label = textSprite((c, num, name, hp, col, sel, blind) => {
    c.font = '600 32px Bahnschrift,"Microsoft YaHei",sans-serif'; c.textAlign = 'center'; c.textBaseline = 'middle';
    const txt = num + ' ' + name, tw = Math.min(250, c.measureText(txt).width + 26);
    c.fillStyle = sel ? 'rgba(255,178,58,.92)' : 'rgba(5,8,12,.82)'; c.fillRect(128 - tw / 2, 4, tw, 44);
    c.fillStyle = hp > 0 ? '#f2ede2' : '#8e9ba4'; c.fillText(txt, 128, 27);
    if (hp > 0) {c.fillStyle = 'rgba(5,8,12,.82)'; c.fillRect(128 - tw / 2, 52, tw, 10); c.fillStyle = hp >= 30 ? col : '#ff5d5d'; c.fillRect(128 - tw / 2 + 2, 54, (tw - 4) * hp / 100, 6);}
    if (blind) {c.font = '700 22px "Microsoft YaHei",sans-serif'; c.fillStyle = '#fff6b0'; c.fillText('致盲', 128, 80);}
   }, 256, 96, 2.4);
   label.position.y = 4.1; g.add(body, head, gb, gh, ring, cross, label); g.scale.setScalar(1.35); g.visible = false; S.add(g);
   for (const o of [body, head, gb, gh]) o.userData.k = k;
   players.push({g, mat, ghost, ring, body, head, gb, gh, cross, label, key: '', aid: null, pos: null});
  }
  const trGeo = new T.CylinderGeometry(1, 1, 1, 6, 1, true); trGeo.translate(0, .5, 0); trGeo.rotateX(Math.PI / 2);
  const tracers = []; for (let i = 0; i < 12; i++) {const m = new T.Mesh(trGeo, new T.MeshBasicMaterial({color: 0xffffff, transparent: true, depthWrite: false})); m.visible = false; m.renderOrder = 8; S.add(m); tracers.push(m);}
  const pool = (make, n) => {const a = []; for (let i = 0; i < n; i++) {const o = make(); o.visible = false; S.add(o); a.push(o);} return a;};
  const smokes = pool(() => {const m = new T.Mesh(new T.SphereGeometry(5.6, 24, 16), new T.MeshLambertMaterial({color: 0xc9d0d4, transparent: true, opacity: .86, depthWrite: false})); m.scale.y = .62; return m;}, 10);
  const fires = pool(() => {const m = new T.Mesh(new T.CircleGeometry(3.4, 28), new T.MeshBasicMaterial({color: 0xff7a2a, transparent: true, opacity: .7, side: T.DoubleSide, depthWrite: false})); m.rotation.x = -Math.PI / 2; return m;}, 6);
  const bursts = pool(() => new T.Mesh(new T.SphereGeometry(1, 16, 12), new T.MeshBasicMaterial({color: 0xffffff, transparent: true, depthWrite: false})), 6);
  const flies = pool(() => new T.Mesh(new T.SphereGeometry(.3, 8, 6), new T.MeshBasicMaterial({color: 0xfff2c0})), 8);
  const bomb = new T.Group(); {const b = new T.Mesh(new T.BoxGeometry(1.1, .5, .8), new T.MeshLambertMaterial({color: 0x6b2a22})); b.position.y = .3; const l = new T.Mesh(new T.SphereGeometry(.22, 10, 8), new T.MeshBasicMaterial({color: 0xff4030})); l.position.y = .62;
   const pr = new T.Mesh(new T.RingGeometry(1.4, 1.7, 32), new T.MeshBasicMaterial({color: 0xff5d5d, transparent: true, side: T.DoubleSide, depthWrite: false})); pr.rotation.x = -Math.PI / 2; pr.position.y = .1; bomb.add(b, l, pr); bomb.userData.pr = pr; bomb.userData.l = l;}
  bomb.visible = false; S.add(bomb);
  // bomb sites
  const sites = [];
  B.actors = {players, tracers, smokes, fires, bursts, flies, bomb, sites, siteKey: ''};
  return B.actors;
 }

 // ------------------------------------------------------------------ mount: one controller per replay build
 function mount(stage, opt) {
  const box = document.createElement('div'); box.className = 'm3d';
  const msg = document.createElement('div'); msg.className = 'm3d-msg'; msg.textContent = '正在加载 2.5D 地图…'; box.append(msg);
  const bar = document.createElement('div'); bar.className = 'm3d-views';
  const mk = (label, fn) => {const b = document.createElement('button'); b.type = 'button'; b.textContent = label; b.addEventListener('click', () => {fn(); if (R) R.dirty = true;}); bar.append(b); return b;};
  stage.append(box);
  let dead = false, B = null, A = null, last = null, follow = -1, ready = false;
  const ctl = {
   update(t, s) {last = {t, s}; if (ready) {draw(); R.dirty = true;}},
   destroy() {dead = true; if (R && R.ctl === ctl) {R.ctl = null; cancelAnimationFrame(R.raf); R.raf = 0;} box.remove();},
   pick(e) {if (!A) return; const b = R.cvs.getBoundingClientRect(), ray = new THREE.Raycaster(), ndc = new THREE.Vector2((e.clientX - b.left) / b.width * 2 - 1, -(e.clientY - b.top) / b.height * 2 + 1);
    ray.setFromCamera(ndc, R.camera); const hits = ray.intersectObjects(A.players.filter(p => p.g.visible).flatMap(p => [p.body, p.head, p.gb, p.gh]), false);
    follow = hits.length ? (follow === hits[0].object.userData.k ? -1 : hits[0].object.userData.k) : -1; if (follow >= 0) R.cam.dist = Math.min(R.cam.dist, 60); for (const p of A.players) p.key = ''; R.dirty = true; if (ready) draw();},
   unfollow() {if (follow >= 0) {follow = -1; R.dirty = true; if (A) for (const p of A.players) p.key = '';}}
  };
  if (!available()) {msg.textContent = '这个浏览器不能显示 3D（没有可用的 WebGL），请切回“平面”。'; opt.onFail && opt.onFail(msg.textContent); return ctl;}
  loadLibs().then(() => {
   if (dead) return;
   const r = renderer(); if (r.ctl && r.ctl !== ctl) r.ctl.destroy(); r.ctl = ctl;
   return buildMap(opt.map, (got, tot) => {msg.textContent = '正在加载 2.5D 地图… ' + (got / 1048576).toFixed(1) + ' / ' + (tot / 1048576).toFixed(1) + ' MB';});
  }).then(b => {
   if (dead || !b) return; B = b; A = actors(B);
   if (!B.home) B.home = homeView(B);
   if (box.clientWidth && box.clientHeight) {R.camera.aspect = box.clientWidth / box.clientHeight; R.camera.updateProjectionMatrix();}
   if (R.scene !== B.scene) {R.scene = B.scene; const h = B.home(.92); R.cam.target.copy(h.target); R.cam.yaw = h.yaw; R.cam.pitch = h.pitch; R.cam.dist = h.dist; R.goal = null;}
   msg.remove(); box.prepend(R.cvs); box.append(bar);
   const views = {tilt: mk('斜视', () => {R.goal = B.home(.92); ctl.unfollow();}), top: mk('俯视', () => {R.goal = B.home(1.52); ctl.unfollow();})};
   const roof = mk('隐藏屋顶', () => {const on = roof.getAttribute('aria-pressed') !== 'true'; roof.setAttribute('aria-pressed', String(on)); for (const m of B.mats) {m.clippingPlanes = on ? [B.roofCut] : []; m.needsUpdate = true;}});
   roof.setAttribute('aria-pressed', String(!!(B.mats[0].clippingPlanes && B.mats[0].clippingPlanes.length))); void views;
   const turn = a => {const c = R.cam; R.goal = {pitch: c.pitch, dist: c.dist, yaw: c.yaw + a, target: c.target.clone()};};
   mk('⟲', () => turn(Math.PI / 4)).title = '向左转 45°（也可 Shift+拖动）'; mk('⟳', () => turn(-Math.PI / 4)).title = '向右转 45°';
   mk('＋', () => {R.cam.dist *= .75; R.goal = null;}).title = '放大（也可 Ctrl+滚轮）'; mk('－', () => {R.cam.dist /= .75; R.goal = null;}).title = '缩小';
   sites(); ready = true; R.dirty = true; if (last) draw(); loop();
  }).catch(e => {if (!dead) {msg.textContent = (e && e.message) || '2.5D 地图加载失败'; opt.onFail && opt.onFail(msg.textContent);}});

  // camera that shows both bomb sites: A-B axis runs left-right, the walkable area is fitted to the stage
  function homeView(B) {
   const tf = opt.layout && opt.layout.transform, pts = [];
   for (const v of Object.values((opt.layout && opt.layout.sites) || {})) {const list = Array.isArray(v) && Array.isArray(v[0]) ? v : [v], c = list.map(p => Array.isArray(p) ? p : [p.x, p.y]);
    if (tf) {const u = c.reduce((a, r) => a + r[0], 0) / c.length, w = c.reduce((a, r) => a + r[1], 0) / c.length, x = u * tf.scale + tf.x0, y = w * tf.scale + tf.y0; pts.push(B.W(x, y, B.zAt(x, y)));}}
   let yaw = 0;
   if (pts.length >= 2) {const d = pts[1].clone().sub(pts[0]); yaw = Math.atan2(-d.z, d.x); if (Math.abs(yaw) > Math.PI / 2) yaw += yaw > 0 ? -Math.PI : Math.PI;}
   return pitch => {
    const right = new THREE.Vector3(Math.cos(yaw), 0, -Math.sin(yaw)), fwd = new THREE.Vector3(-Math.sin(yaw), 0, -Math.cos(yaw));
    // fit the sites plus 45% margin each side, and keep the walkable area mostly in view
    const nodes = B.nodesW; let r0 = 1e9, r1 = -1e9, f0 = 1e9, f1 = -1e9;
    for (const p of nodes) {const a = p.dot(right), b = p.dot(fwd); if (a < r0) r0 = a; if (a > r1) r1 = a; if (b < f0) f0 = b; if (b > f1) f1 = b;}
    let wR = r1 - r0, wF = f1 - f0, cR = (r0 + r1) / 2, cF = (f0 + f1) / 2;
    if (pts.length >= 2) {const s0 = Math.min(pts[0].dot(right), pts[1].dot(right)), s1 = Math.max(pts[0].dot(right), pts[1].dot(right)), span = Math.max(20, s1 - s0); cR = (s0 + s1) / 2; wR = Math.min(wR, span * 1.9); cF = (pts[0].dot(fwd) + pts[1].dot(fwd)) / 2 * .5 + cF * .5;}
    const asp = Math.max(.5, R.camera.aspect || 1.2), vf = R.camera.fov * Math.PI / 180, hf = 2 * Math.atan(Math.tan(vf / 2) * asp);
    const dist = Math.min(240, Math.max(40, Math.max(wR / 2 / Math.tan(hf / 2), wF * Math.sin(pitch) / 2 / Math.tan(vf / 2)) * 1.08));
    const target = right.clone().multiplyScalar(cR).add(fwd.clone().multiplyScalar(cF)); target.y = B.center.y;
    return {target, yaw, pitch, dist};
   };
  }
  const toWorld = (x, y) => {const tf = opt.layout && opt.layout.transform, sc = (opt.frames && opt.frames.scale) || 1000; if (x == null || y == null || !tf) return null; return [x / sc * tf.scale + tf.x0, y / sc * tf.scale + tf.y0];};
  function sites() {
   if (A.siteKey === B.id) return; A.siteKey = B.id; const T = THREE, tf = opt.layout && opt.layout.transform; if (!tf) return;
   for (const [s, v] of Object.entries(opt.layout.sites || {})) {
    const list = Array.isArray(v) && Array.isArray(v[0]) ? v : [v], c = list.map(p => Array.isArray(p) ? p : [p.x, p.y]), u = c.reduce((a, r) => a + r[0], 0) / c.length, w = c.reduce((a, r) => a + r[1], 0) / c.length;
    const x = u * tf.scale + tf.x0, y = w * tf.scale + tf.y0, p = B.W(x, y, B.zAt(x, y));
    const ring = new T.Mesh(new T.RingGeometry(6.2, 6.9, 48), new T.MeshBasicMaterial({color: 0xd4744c, transparent: true, opacity: .75, side: T.DoubleSide, depthWrite: false})); ring.rotation.x = -Math.PI / 2; ring.position.copy(p).add(new T.Vector3(0, .12, 0)); B.scene.add(ring);
    const sp = textSprite(cx => {cx.font = '900 110px Bahnschrift,sans-serif'; cx.textAlign = 'center'; cx.textBaseline = 'middle'; cx.lineWidth = 10; cx.strokeStyle = 'rgba(10,14,18,.85)'; cx.strokeText(s, 64, 68); cx.fillStyle = '#f0a07c'; cx.fillText(s, 64, 68);}, 128, 128, 7);
    sp.userData.redraw(); sp.position.copy(p).add(new T.Vector3(0, 9, 0)); B.scene.add(sp);
   }
  }
  const zOf = {};
  function place(aid, x, y) {const w = toWorld(x, y); if (!w) return null; const z = B.zAt(w[0], w[1], zOf[aid]); zOf[aid] = z; return B.W(w[0], w[1], z);}
  function draw() {
   const {t, s} = last, T = THREE, start = s.start || [], frame = s.frame || [], byAid = {};
   for (const r of frame) byAid[r.aid] = r;
   start.forEach((p, k) => {
    const P = A.players[k]; if (!P) return; P.aid = p.aid; const r = byAid[p.aid], hp = s.dead.has(p.aid) ? 0 : Math.max(0, Math.round(r ? r.hp : 100));
    const tgt = r && r.x != null ? place(p.aid, r.x, r.y) : null; if (tgt) P.target = tgt; if (!P.target) {P.g.visible = false; return;}
    if (!P.pos) P.pos = P.target.clone(); P.g.visible = true;
    const col = COLORS[p.team] || 0xffffff, alive = hp > 0, blind = (s.blind[p.aid] || 0) > t;
    P.mat.color.setHex(col); P.ghost.color.setHex(col); P.ring.material.color.setHex(follow === k ? 0xffffff : col);
    for (const o of [P.body, P.head, P.gb, P.gh, P.ring]) o.visible = alive; P.cross.visible = !alive; P.label.visible = true;
    const key = [hp, follow === k, blind].join('|');
    if (key !== P.key) {P.key = key; P.label.userData.redraw(Number(String(p.aid).split(':')[1]) + 1, p.name || p.aid, hp, CSS_COLORS[p.team] || '#fff', follow === k, blind);}
   });
   for (let k = start.length; k < 10; k++) A.players[k].g.visible = false;
   // kill tracers (1.5 s)
   const kills = (s.raw || []).filter(e => e.kind === 'kill' && e.t <= t && t - e.t < 1.5).slice(-A.tracers.length);
   A.tracers.forEach((m, i) => {const e = kills[i]; if (!e) {m.visible = false; return;}
    const a = A.players.find(p => p.aid === e.actor), v = A.players.find(p => p.aid === e.target); if (!a || !v || !a.pos || !v.pos) {m.visible = false; return;}
    const from = a.pos.clone().add(new T.Vector3(0, 2.4, 0)), to = v.pos.clone().add(new T.Vector3(0, 1.6, 0)), len = from.distanceTo(to);
    m.position.copy(from); m.lookAt(to); m.scale.set(.09, .09, len); m.material.color.setHex(COLORS[Number(String(e.actor).split(':')[0])] || 0xffffff); m.material.opacity = 1 - (t - e.t) / 1.5; m.visible = true;});
   // grenades
   let si = 0, fi = 0, bi = 0, li = 0;
   for (const e of s.raw || []) {
    if (e.t > t) break; if (e.kind !== 'grenade') continue;
    const dur = NADE_DUR[e.type] || 2, w = e.x != null ? [e.x, e.y] : (e.lx != null ? toWorld(e.lx, e.ly) : null); if (!w) continue;
    const a = A.players.find(p => p.aid === e.actor), from = a && a.pos ? a.pos.clone().add(new T.Vector3(0, 2.2, 0)) : null;
    const to = B.W(w[0], w[1], B.zAt(w[0], w[1])); const fly = from ? Math.max(.3, Math.min(3.5, Math.hypot(from.x - to.x, from.z - to.z) / GSPEED)) : .6, age = t - e.t;
    if (age > fly + dur) continue;
    if (age < fly) {const f = A.flies[li++]; if (!f || !from) continue; const k = age / fly, mid = from.clone().lerp(to, k); mid.y += Math.sin(Math.PI * k) * Math.min(8, from.distanceTo(to) * .25); f.position.copy(mid); f.visible = true; continue;}
    const g = age - fly, fade = Math.max(0, Math.min(1, (dur - g) / 1.5));
    if (/smoke/.test(e.type)) {const m = A.smokes[si++]; if (!m) continue; m.position.copy(to).add(new T.Vector3(0, 1.6, 0)); const sc = Math.min(1, .35 + g / 1.4); m.scale.set(sc, sc * .62, sc); m.material.opacity = .86 * fade; m.visible = true;}
    else if (/molotov|inc/.test(e.type)) {const m = A.fires[fi++]; if (!m) continue; m.position.copy(to).add(new T.Vector3(0, .15, 0)); const sc = Math.min(1, .4 + g / .6); m.scale.set(sc, sc, sc); m.material.opacity = (.55 + .2 * Math.sin(t * 14)) * fade; m.visible = true;}
    else {const m = A.bursts[bi++]; if (!m) continue; const k = Math.min(1, g / dur); m.position.copy(to).add(new T.Vector3(0, 1.2, 0)); m.scale.setScalar(1 + k * (/flash/.test(e.type) ? 7 : 5)); m.material.color.setHex(/flash/.test(e.type) ? 0xffffff : 0xff9a40); m.material.opacity = 1 - k; m.visible = true;}
   }
   for (const [arr, n] of [[A.smokes, si], [A.fires, fi], [A.bursts, bi], [A.flies, li]]) for (let i = n; i < arr.length; i++) arr[i].visible = false;
   // bomb
   const plant = (s.raw || []).find(e => e.kind === 'plant' && e.t <= t), over = (s.raw || []).some(e => (e.kind === 'defuse' || e.kind === 'explode') && e.t <= t);
   if (plant && !over) {let p = null; if (plant.x != null) p = B.W(plant.x, plant.y, B.zAt(plant.x, plant.y)); else {const a = A.players.find(q => q.aid === plant.actor); p = a && a.pos ? a.pos.clone() : null;}
    if (p) {A.bomb.position.copy(p); A.bomb.visible = true; const k = .5 + .5 * Math.sin(t * 6); A.bomb.userData.pr.scale.setScalar(1 + k * .6); A.bomb.userData.pr.material.opacity = .9 - k * .6;}} else A.bomb.visible = false;
  }
  function loop() {
   if (dead || !R || R.ctl !== ctl) return;
   if (!box.isConnected) {ctl.destroy(); return;}
   R.raf = requestAnimationFrame(loop);
   if (document.hidden) return;
   const now = performance.now(); if (R.lowEnd && now - R.last < 31) return;
   const w = box.clientWidth, h = box.clientHeight; if (w && h && (R.cvs.width !== Math.round(w * R.gl.getPixelRatio()) || R.cvs.height !== Math.round(h * R.gl.getPixelRatio()))) {R.gl.setSize(w, h, false); R.camera.aspect = w / h; R.camera.updateProjectionMatrix(); R.dirty = true;}
   let moving = false;
   for (const P of A.players) if (P.g.visible && P.target) {if (!P.pos) P.pos = P.target.clone(); if (P.pos.distanceToSquared(P.target) > 1e-4) moving = true; P.pos.lerp(P.target, R.lowEnd ? .4 : .25); P.g.position.copy(P.pos);}
   if (follow >= 0 && A.players[follow] && A.players[follow].pos) R.cam.target.lerp(A.players[follow].pos, .12);
   if (!(R.dirty || moving || R.goal || follow >= 0)) return;   // nothing changed: skip the frame (battery, heat)
   R.dirty = false; R.last = now; applyCam(); R.gl.render(B.scene, R.camera);
  }
  return ctl;
 }
 return {mount, available};
})();
