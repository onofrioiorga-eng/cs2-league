'use strict';
/* Background decoder for the 2.5D replay: downloads one map model, inflates it and builds the vertex arrays
   (positions in three.js space, flat normals, colours / UVs) off the main thread, so the page never freezes. */
importScripts('pako.min.js?v=1');

function flatNormals(pos) {
 const n = new Float32Array(pos.length);
 for (let i = 0; i < pos.length; i += 9) {
  const ax = pos[i + 3] - pos[i], ay = pos[i + 4] - pos[i + 1], az = pos[i + 5] - pos[i + 2];
  const bx = pos[i + 6] - pos[i], by = pos[i + 7] - pos[i + 1], bz = pos[i + 8] - pos[i + 2];
  let x = ay * bz - az * by, y = az * bx - ax * bz, z = ax * by - ay * bx; const l = Math.hypot(x, y, z) || 1; x /= l; y /= l; z /= l;
  for (let v = 0; v < 9; v += 3) {n[i + v] = x; n[i + v + 1] = y; n[i + v + 2] = z;}
 }
 return n;
}

// A second copy of each map model in IndexedDB: in-app browsers (QQ / WeChat) often throw away their HTTP cache.
// Keyed by path; the stored copy is used only when its content version (?v=) matches. Every failure falls back to the network.
function idb() {
 return new Promise(ok => {
  try {const r = indexedDB.open('cs-map3d', 1); r.onupgradeneeded = () => r.result.createObjectStore('bins'); r.onsuccess = () => ok(r.result); r.onerror = () => ok(null);}
  catch (e) {ok(null);}
 });
}
function idbGet(db, key) {return new Promise(ok => {try {const q = db.transaction('bins').objectStore('bins').get(key); q.onsuccess = () => ok(q.result || null); q.onerror = () => ok(null);} catch (e) {ok(null);}});}
function idbPut(db, key, val) {try {db.transaction('bins', 'readwrite').objectStore('bins').put(val, key);} catch (e) {}}

onmessage = async e => {
 const {job, url, meta, zmin} = e.data;
 try {
  const u = new URL(url), key = u.pathname, ver = u.searchParams.get('v') || '';
  const db = await idb(), hit = db ? await idbGet(db, key) : null;
  let zb = hit && hit.v === ver && hit.data ? new Uint8Array(hit.data) : null;
  if (zb) postMessage({job, progress: zb.length});
  const r = zb ? null : await fetch(url); if (r && !r.ok) throw new Error('地图模型加载失败（' + r.status + '）');
  if (zb) {}
  else if (r.body && r.body.getReader) {
   const rd = r.body.getReader(), parts = []; let len = 0, last = 0;
   for (;;) {const {done, value} = await rd.read(); if (done) break; parts.push(value); len += value.length; if (len - last > 131072) {last = len; postMessage({job, progress: len});}}
   zb = new Uint8Array(len); let o = 0; for (const p of parts) {zb.set(p, o); o += p.length;}
  } else zb = new Uint8Array(await r.arrayBuffer());
  if (db && !(hit && hit.v === ver)) idbPut(db, key, {v: ver, data: zb.slice().buffer});
  postMessage({job, progress: zb.length, building: true});
  const blob = pako.inflate(zb), buf = blob.buffer, b0 = blob.byteOffset, nU = meta.nU;
  const q = new Int16Array(buf.slice(b0, b0 + meta.pos)), rgb = new Uint8Array(buf, b0 + meta.pos, meta.col), uvq = new Int16Array(buf.slice(b0 + meta.pos + meta.col, b0 + meta.pos + meta.col + meta.uv));
  const posArr = (t0, c) => {const a = new Float32Array(c * 9); for (let t = 0; t < c; t++) for (let v = 0; v < 3; v++) {const o = (t0 + t) * 9 + v * 3, d = t * 9 + v * 3; a[d] = q[o] / 100; a[d + 1] = q[o + 2] / 100 - zmin; a[d + 2] = -q[o + 1] / 100;} return a;};
  const lin = v => Math.pow(v / 255, 2.2), out = {job, done: true, groups: []}, transfer = [];
  {const pos = posArr(0, nU), col = new Float32Array(nU * 9);
   for (let t = 0; t < nU; t++) {const r0 = lin(rgb[t * 3]), g0 = lin(rgb[t * 3 + 1]), b1 = lin(rgb[t * 3 + 2]); for (let v = 0; v < 3; v++) {const o = t * 9 + v * 3; col[o] = r0; col[o + 1] = g0; col[o + 2] = b1;}}
   const nrm = flatNormals(pos); out.base = {pos, col, nrm}; transfer.push(pos.buffer, col.buffer, nrm.buffer);}
  for (const gr of meta.groups) {
   const us = gr.us || 256, uv = new Float32Array(gr.count * 6), o0 = (gr.start - nU) * 6; for (let i = 0; i < gr.count * 6; i++) uv[i] = uvq[o0 + i] / us;
   const pos = posArr(gr.start, gr.count), nrm = flatNormals(pos); out.groups.push({pos, uv, nrm}); transfer.push(pos.buffer, uv.buffer, nrm.buffer);
  }
  postMessage(out, transfer);
 } catch (err) {postMessage({job, error: String((err && err.message) || err)});}
};
