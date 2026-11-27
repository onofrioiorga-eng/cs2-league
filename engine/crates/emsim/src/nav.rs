//! A* pathfinding and node queries (port of `emsim/nav.py`).  OWNER: geom/nav agent.
//!
//! Paths are lists of node indices (including the start node, like the original).  All path
//! queries are pure functions of the static graph, so they are memoised per map (process wide,
//! behind Mutexes, so `Nav: Send + Sync`).  The caches are transparent: a cached answer is
//! identical to a fresh computation.
//!
//! Differences to the Python API (documented for the sim port):
//! * `get_nav(name)` takes only the map name and loads `data::map_json(name)` itself
//!   (Python: `get_nav(name, mj)`; `Nav::new(mj)` is available for a custom map JSON).
//! * `generate_path` returns `Option<Vec<usize>>` (a fresh copy, like Python's `list(r)`).
//! * `smart_paths` returns the shared cached `Arc<Smart>` (paths as u16 node lists + lengths;
//!   Python returns the cached tuple of path tuples; `(None, None)` -> `None`).
//!
//! The memo tables are bounded (see `memo`): a long-lived runner keeps at most
//! `PATH_KB + SMART_KB` per loaded map.  Evicted entries are recomputed identically.

use crate::data;
use crate::memo::{self, Memo, ALLOC_OVERHEAD};
use crate::py;
use crate::V3;
use once_cell::sync::Lazy;
use serde_json::Value;
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::sync::{Arc, Mutex};

pub const FLT_MAX: f64 = 3.4028234663852886e38;

/// `(start, end, avoid_oneway, avoid_flagged)` packed into one word.
type PathKey = u64;
#[inline]
fn path_key(start: usize, end: usize, avoid_oneway: bool, avoid_flagged: bool) -> PathKey {
    ((start as u64) << 34) | ((end as u64) << 2) | ((avoid_oneway as u64) << 1) | avoid_flagged as u64
}

/// Default memo budgets per map (KiB); `EMSIM_MEMO_PATH_KB` / `EMSIM_MEMO_SMART_KB` override.
pub const PATH_KB: usize = 1024;
pub const SMART_KB: usize = 6 * 1024;

/// GetSmartAlternativePaths result: up to 3 paths (node lists) and their lengths.
pub struct Smart {
    nodes: Box<[u16]>,
    off: [u32; 4],
    np: u8,
    lens: [f64; 3],
}
pub type SmartPaths = Arc<Smart>;

impl Smart {
    fn new(paths: &[Vec<usize>], lens: &[f64]) -> Smart {
        assert!(paths.len() <= 3 && paths.len() == lens.len());
        let mut nodes = Vec::with_capacity(paths.iter().map(|p| p.len()).sum());
        let mut off = [0u32; 4];
        let mut l = [0.0; 3];
        for (i, p) in paths.iter().enumerate() {
            nodes.extend(p.iter().map(|&x| x as u16));
            off[i + 1] = nodes.len() as u32;
            l[i] = lens[i];
        }
        Smart { nodes: nodes.into_boxed_slice(), off, np: paths.len() as u8, lens: l }
    }
    /// number of paths
    #[inline]
    pub fn len(&self) -> usize {
        self.np as usize
    }
    #[inline]
    pub fn is_empty(&self) -> bool {
        self.np == 0
    }
    /// path `i` (node indices, start node first)
    #[inline]
    pub fn path(&self, i: usize) -> &[u16] {
        &self.nodes[self.off[i] as usize..self.off[i + 1] as usize]
    }
    pub fn paths(&self) -> impl Iterator<Item = &[u16]> + '_ {
        (0..self.len()).map(move |i| self.path(i))
    }
    /// path lengths, parallel to the paths
    #[inline]
    pub fn lens(&self) -> &[f64] {
        &self.lens[..self.len()]
    }
    fn heap_bytes(&self) -> usize {
        std::mem::size_of::<Smart>() + 16 + ALLOC_OVERHEAD + if self.nodes.is_empty() { 0 } else { self.nodes.len() * 2 + ALLOC_OVERHEAD }
    }
}

pub struct Nav {
    /// Python `P`: node positions.
    pub p: Vec<V3>,
    pub n: usize,
    pub conn: Vec<Vec<usize>>,
    pub tele: HashSet<usize>,
    pub flag: HashSet<usize>,
    /// edge lengths, parallel to `conn`
    pub elen: Vec<Vec<f64>>,
    flag_v: Vec<bool>,
    // spatial hash (xy) for nearest queries, dense: cell (kx, ky) -> nodes (ascending index)
    pub hc: f64,
    pub hx0: f64,
    pub hy0: f64,
    pub hnx: i64,
    pub hny: i64,
    cell_start: Vec<u32>,
    cell_items: Vec<u32>,
    /// `_rings`, precomputed for every ring the searches can reach (0..=max(hnx, hny) + 2)
    rings: Vec<Vec<(i64, i64)>>,
    path_cache: Mutex<Memo<PathKey, Option<Arc<[u16]>>>>,
    smart_cache: Mutex<Memo<PathKey, Option<SmartPaths>>>,
    pub zmin: f64,
    pub zmax: f64,
}

/// A* open-list entry: Python tuple `(f, cnt, node, g)`; `cnt` is unique so the order is total.
struct HeapEntry {
    f: f64,
    cnt: u64,
    node: usize,
    g: f64,
}

impl PartialEq for HeapEntry {
    fn eq(&self, o: &Self) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for HeapEntry {}
impl PartialOrd for HeapEntry {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for HeapEntry {
    /// Reversed (BinaryHeap is a max-heap; heapq is a min-heap on (f, cnt)).
    fn cmp(&self, o: &Self) -> Ordering {
        match o.f.partial_cmp(&self.f) {
            Some(Ordering::Equal) | None => o.cnt.cmp(&self.cnt),
            Some(ord) => ord,
        }
    }
}

fn ring_cells(ring: i64) -> Vec<(i64, i64)> {
    // py: nav.py:_ring_cells
    if ring == 0 {
        return vec![(0, 0)];
    }
    let mut rc = Vec::with_capacity((8 * ring) as usize);
    for d in -ring..=ring {
        rc.push((d, -ring));
    }
    for d in -ring..=ring {
        rc.push((d, ring));
    }
    for d in (-ring + 1)..ring {
        rc.push((-ring, d));
    }
    for d in (-ring + 1)..ring {
        rc.push((ring, d));
    }
    rc
}

#[inline]
fn d2(p: &V3, x: f64, y: f64, z: f64) -> f64 {
    py::sq(p[0] - x) + py::sq(p[1] - y) + py::sq(p[2] - z)
}

impl Nav {
    pub fn new(mj: &Value) -> Nav {
        let p: Vec<V3> = mj["nodes"]
            .as_array()
            .expect("nodes")
            .iter()
            .map(|q| {
                let a = q.as_array().expect("node");
                [a[0].as_f64().unwrap(), a[1].as_f64().unwrap(), a[2].as_f64().unwrap()]
            })
            .collect();
        let n = p.len();
        assert!(n <= u16::MAX as usize, "memo tables store node indices as u16");
        let conn: Vec<Vec<usize>> = mj["conn"]
            .as_array()
            .expect("conn")
            .iter()
            .map(|c| c.as_array().unwrap().iter().map(|k| k.as_u64().unwrap() as usize).collect())
            .collect();
        let idset = |key: &str| -> HashSet<usize> {
            mj.get(key)
                .and_then(|v| v.as_array())
                .map(|a| a.iter().map(|k| k.as_u64().unwrap() as usize).collect())
                .unwrap_or_default()
        };
        let tele = idset("tele");
        let flag = idset("flag");
        let mut flag_v = vec![false; n];
        for &f in &flag {
            if f < n {
                flag_v[f] = true;
            }
        }
        let elen: Vec<Vec<f64>> = conn
            .iter()
            .enumerate()
            .map(|(i, c)| {
                let a = p[i];
                c.iter()
                    .map(|&k| (py::sq(a[0] - p[k][0]) + py::sq(a[1] - p[k][1]) + py::sq(a[2] - p[k][2])).sqrt())
                    .collect()
            })
            .collect();
        let hc = 4.0;
        // py: min(xs) - 1.0 etc. (min/max of floats: exact)
        let minf = |it: &mut dyn Iterator<Item = f64>| it.fold(f64::INFINITY, |m, v| if v < m { v } else { m });
        let maxf = |it: &mut dyn Iterator<Item = f64>| it.fold(f64::NEG_INFINITY, |m, v| if v > m { v } else { m });
        let hx0 = minf(&mut p.iter().map(|q| q[0])) - 1.0;
        let hy0 = minf(&mut p.iter().map(|q| q[1])) - 1.0;
        let hnx = py::int((maxf(&mut p.iter().map(|q| q[0])) - hx0) / hc) + 2;
        let hny = py::int((maxf(&mut p.iter().map(|q| q[1])) - hy0) / hc) + 2;
        // dense CSR spatial hash; nodes appended in index order (like hash.setdefault(k, []).append(i))
        let ncell = (hnx * hny) as usize;
        let keys: Vec<usize> = p
            .iter()
            .map(|q| {
                let kx = py::floordiv(q[0] - hx0, hc) as i64;
                let ky = py::floordiv(q[1] - hy0, hc) as i64;
                assert!(kx >= 0 && kx < hnx && ky >= 0 && ky < hny);
                (kx * hny + ky) as usize
            })
            .collect();
        let mut cell_start = vec![0u32; ncell + 1];
        for &k in &keys {
            cell_start[k + 1] += 1;
        }
        for c in 0..ncell {
            cell_start[c + 1] += cell_start[c];
        }
        let mut fill = cell_start.clone();
        let mut cell_items = vec![0u32; n];
        for (i, &k) in keys.iter().enumerate() {
            cell_items[fill[k] as usize] = i as u32;
            fill[k] += 1;
        }
        let maxring = (if hny > hnx { hny } else { hnx }) + 2;
        let rings = (0..=maxring).map(ring_cells).collect();
        let zmin = minf(&mut p.iter().map(|q| q[2]));
        let zmax = maxf(&mut p.iter().map(|q| q[2]));
        Nav {
            p,
            n,
            conn,
            tele,
            flag,
            elen,
            flag_v,
            hc,
            hx0,
            hy0,
            hnx,
            hny,
            cell_start,
            cell_items,
            rings,
            path_cache: Mutex::new(Memo::new(memo::budget("PATH", PATH_KB))),
            smart_cache: Mutex::new(Memo::new(memo::budget("SMART", SMART_KB))),
            zmin,
            zmax,
        }
    }

    /// Python `self.hash.get((cx, cy))` (empty slice for a missing cell).
    #[inline]
    fn cell(&self, cx: i64, cy: i64) -> &[u32] {
        if cx < 0 || cy < 0 || cx >= self.hnx || cy >= self.hny {
            return &[];
        }
        let c = (cx * self.hny + cy) as usize;
        &self.cell_items[self.cell_start[c] as usize..self.cell_start[c + 1] as usize]
    }

    // ------------------------------------------------------------------ nearest queries

    /// `(nearest index, d1, d2)`: FindNearestNode (strict min, ties -> lowest index) plus the
    /// distance to the second nearest node.
    pub fn nearest2(&self, x: f64, y: f64, z: f64) -> (usize, f64, f64) {
        let hc = self.hc;
        let cx = py::floordiv(x - self.hx0, hc) as i64;
        let cy = py::floordiv(y - self.hy0, hc) as i64;
        let mut best: i64 = -1;
        let mut bd = FLT_MAX;
        let mut sd = FLT_MAX;
        let maxring = (if self.hny > self.hnx { self.hny } else { self.hnx }) + 2;
        let mut ring = 0;
        while ring <= maxring {
            for &(ox, oy) in self.rings[ring as usize].iter() {
                for &i in self.cell(cx + ox, cy + oy) {
                    let i = i as i64;
                    let d = d2(&self.p[i as usize], x, y, z);
                    if d < bd || (d == bd && i < best) {
                        if best >= 0 {
                            sd = if bd < sd { bd } else { sd };
                        }
                        bd = d;
                        best = i;
                    } else if d < sd {
                        sd = d;
                    }
                }
            }
            if best >= 0 {
                let lim = ring as f64 * hc;
                if lim * lim >= sd {
                    break;
                }
            }
            ring += 1;
        }
        (best as usize, bd.sqrt(), if sd < FLT_MAX { sd.sqrt() } else { FLT_MAX })
    }

    /// FindNearestNode: strictly smallest 3D distance, ties -> lowest index.
    pub fn nearest(&self, x: f64, y: f64, z: f64) -> usize {
        let hc = self.hc;
        let cx = py::floordiv(x - self.hx0, hc) as i64;
        let cy = py::floordiv(y - self.hy0, hc) as i64;
        let mut best: i64 = -1;
        let mut bd = FLT_MAX;
        let maxring = (if self.hny > self.hnx { self.hny } else { self.hnx }) + 2;
        let mut ring = 0;
        while ring <= maxring {
            for &(ox, oy) in self.rings[ring as usize].iter() {
                for &i in self.cell(cx + ox, cy + oy) {
                    let i = i as i64;
                    let d = d2(&self.p[i as usize], x, y, z);
                    if d < bd || (d == bd && i < best) {
                        bd = d;
                        best = i;
                    }
                }
            }
            if best >= 0 {
                let lim = ring as f64 * hc;
                if lim * lim >= bd {
                    return best as usize;
                }
            }
            ring += 1;
        }
        best as usize
    }

    /// Indices (ascending) with dist < r.
    pub fn nodes_within(&self, x: f64, y: f64, z: f64, r: f64) -> Vec<usize> {
        let hc = self.hc;
        let x0 = py::floordiv(x - r - self.hx0, hc) as i64;
        let x1 = py::floordiv(x + r - self.hx0, hc) as i64;
        let y0 = py::floordiv(y - r - self.hy0, hc) as i64;
        let y1 = py::floordiv(y + r - self.hy0, hc) as i64;
        let r2 = r * r;
        let mut out = Vec::new();
        // only cells inside the hash can hold nodes
        let xa = if x0 > 0 { x0 } else { 0 };
        let xb = if x1 < self.hnx - 1 { x1 } else { self.hnx - 1 };
        let ya = if y0 > 0 { y0 } else { 0 };
        let yb = if y1 < self.hny - 1 { y1 } else { self.hny - 1 };
        for cx in xa..=xb {
            for cy in ya..=yb {
                for &i in self.cell(cx, cy) {
                    if d2(&self.p[i as usize], x, y, z) < r2 {
                        out.push(i as usize);
                    }
                }
            }
        }
        out.sort();
        out
    }

    /// FindNearestNodes: all dist < r in nodes[] order; empty -> [nearest].
    pub fn nearest_nodes(&self, pos: &V3, r: f64) -> Vec<usize> {
        let out = self.nodes_within(pos[0], pos[1], pos[2], r);
        if out.is_empty() {
            return vec![self.nearest(pos[0], pos[1], pos[2])];
        }
        out
    }

    /// FindEscapeNodes: dist(n,cur) < search and dist(n,frm) > danger, nodes[] order.
    pub fn escape_nodes(&self, cur: &V3, search: f64, frm: &V3, danger: f64) -> Vec<usize> {
        let cand = self.nodes_within(cur[0], cur[1], cur[2], search);
        let dd = danger * danger;
        cand.into_iter().filter(|&i| d2(&self.p[i], frm[0], frm[1], frm[2]) > dd).collect()
    }

    // ------------------------------------------------------------------ A*

    /// A* as in GeneratePath / AStarWithPenalties (no closed set; ties by insertion order).
    fn astar(&self, start: usize, end: usize, pen: Option<&[Option<f64>]>, avoid_oneway: bool, avoid_flagged: bool) -> Option<Vec<usize>> {
        let p = &self.p;
        let [ex, ey, ez] = p[end];
        let n = self.n;
        let mut g = vec![FLT_MAX; n];
        let mut came: Vec<i64> = vec![-1; n];
        g[start] = 0.0;
        let [sx, sy, sz] = p[start];
        let mut heap = BinaryHeap::new();
        heap.push(HeapEntry { f: (py::sq(sx - ex) + py::sq(sy - ey) + py::sq(sz - ez)).sqrt(), cnt: 0, node: start, g: 0.0 });
        let mut cnt: u64 = 1;
        while let Some(HeapEntry { node: cur, g: gp, .. }) = heap.pop() {
            let gc = g[cur];
            if gp != gc {
                continue; // stale entry
            }
            if cur == end {
                let mut path = vec![end];
                let mut k = came[end];
                while k != -1 {
                    path.push(k as usize);
                    k = came[k as usize];
                }
                path.reverse();
                return Some(path);
            }
            for (j, &nb) in self.conn[cur].iter().enumerate() {
                if avoid_flagged && self.flag_v[nb] {
                    continue;
                }
                if avoid_oneway && !self.conn[nb].contains(&cur) {
                    continue;
                }
                let mut ng = gc + self.elen[cur][j];
                if let Some(pen) = pen {
                    if let Some(pv) = pen[nb] {
                        ng += pv;
                    }
                }
                if ng < g[nb] {
                    g[nb] = ng;
                    came[nb] = cur as i64;
                    let q = p[nb];
                    let dx = q[0] - ex;
                    let dy = q[1] - ey;
                    let dz = q[2] - ez;
                    heap.push(HeapEntry { f: ng + (dx * dx + dy * dy + dz * dz).sqrt(), cnt, node: nb, g: ng });
                    cnt += 1;
                }
            }
        }
        if avoid_flagged {
            return self.astar(start, end, pen, avoid_oneway, false);
        }
        None
    }

    pub fn generate_path(&self, start: usize, end: usize, avoid_oneway: bool, avoid_flagged: bool) -> Option<Vec<usize>> {
        let af = avoid_flagged && !self.flag.is_empty();
        let key = path_key(start, end, avoid_oneway, af);
        let cached = self.path_cache.lock().unwrap().get(&key);
        match cached {
            Some(r) => r.map(|v| v.iter().map(|&x| x as usize).collect()),
            None => {
                let r = self.astar(start, end, None, avoid_oneway, af);
                let c: Option<Arc<[u16]>> = r.as_ref().map(|v| v.iter().map(|&x| x as u16).collect());
                let heap = c.as_ref().map_or(0, |v| 16 + v.len() * 2 + ALLOC_OVERHEAD);
                self.path_cache.lock().unwrap().insert(key, c, heap);
                r
            }
        }
    }

    pub fn path_length(&self, path: &[usize]) -> f64 {
        let p = &self.p;
        let mut l = 0.0;
        for w in path.windows(2) {
            let pa = p[w[0]];
            let pb = p[w[1]];
            l += (py::sq(pa[0] - pb[0]) + py::sq(pa[1] - pb[1]) + py::sq(pa[2] - pb[2])).sqrt();
        }
        l
    }

    /// GetSmartAlternativePaths -> `Some((paths, lens))` or `None` (Python `(None, None)`).
    /// The result is shared (cached).
    pub fn smart_paths(&self, start: usize, end: usize, avoid_oneway: bool, avoid_flagged: bool) -> Option<SmartPaths> {
        let af = avoid_flagged && !self.flag.is_empty();
        let key = path_key(start, end, avoid_oneway, af);
        if let Some(r) = self.smart_cache.lock().unwrap().get(&key) {
            return r;
        }
        let p = &self.p;
        let mut pen: Vec<Option<f64>> = vec![None; self.n];
        let sp = p[start];
        let ep = p[end];
        let d = (py::sq(sp[0] - ep[0]) + py::sq(sp[1] - ep[1]) + py::sq(sp[2] - ep[2])).sqrt();
        let mut paths: Vec<Vec<usize>> = Vec::new();
        for _ in 0..3 {
            let path = match self.astar(start, end, Some(&pen), avoid_oneway, af) {
                Some(x) if !x.is_empty() => x,
                _ => break,
            };
            for &nn in &path {
                if nn == start || nn == end {
                    continue;
                }
                pen[nn] = Some(pen[nn].unwrap_or(0.0) + 2.0 * d);
                for &nb in &self.conn[nn] {
                    if nb != start && nb != end {
                        pen[nb] = Some(pen[nb].unwrap_or(0.0) + 2.0 * 0.5 * d);
                    }
                }
            }
            paths.push(path);
        }
        let r = if paths.is_empty() {
            None
        } else {
            let lens: Vec<f64> = paths.iter().map(|q| self.path_length(q)).collect();
            let lim = lens[0] * 1.8;
            let mut kp = Vec::new();
            let mut kl = Vec::new();
            for (q, &l) in paths.into_iter().zip(lens.iter()) {
                if l <= lim {
                    kp.push(q);
                    kl.push(l);
                }
            }
            Some(Arc::new(Smart::new(&kp, &kl)))
        };
        let heap = r.as_ref().map_or(0, |s| s.heap_bytes());
        self.smart_cache.lock().unwrap().insert(key, r.clone(), heap);
        r
    }
}

impl Nav {
    /// (path memo, smart memo) statistics
    pub fn memo_stats(&self) -> (memo::MemoStats, memo::MemoStats) {
        (self.path_cache.lock().unwrap().stats(), self.smart_cache.lock().unwrap().stats())
    }
}

/// Per loaded map: (name, nodes, path memo, smart memo).
pub fn all_memo_stats() -> Vec<(String, usize, memo::MemoStats, memo::MemoStats)> {
    let g = NAV_CACHE.lock().unwrap();
    let mut v: Vec<_> = g.iter().map(|(k, n)| { let (a, b) = n.memo_stats(); (k.clone(), n.n, a, b) }).collect();
    v.sort_by(|a, b| a.0.cmp(&b.0));
    v
}

static NAV_CACHE: Lazy<Mutex<HashMap<String, Arc<Nav>>>> = Lazy::new(|| Mutex::new(HashMap::new()));

/// Process-wide Nav per map (loads `data::map_json(name)`).
pub fn get_nav(name: &str) -> Arc<Nav> {
    if let Some(n) = NAV_CACHE.lock().unwrap().get(name) {
        return n.clone();
    }
    let nav = Arc::new(Nav::new(data::map_json(name)));
    NAV_CACHE.lock().unwrap().entry(name.to_string()).or_insert(nav).clone()
}
