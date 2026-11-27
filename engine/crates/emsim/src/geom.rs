//! Line of sight (port of `emsim/geom.py`).  OWNER: geom/nav agent.
//!
//! One `Los` reproducing the numpy backend `geom.LOS` (the production path) scalar by scalar.
//! The per-triangle tables are built in float64 from the float32 triangles exactly like the numpy
//! constructor, and every vectorised expression is evaluated per element in numpy's operation
//! order.  Three numpy kernels have a non-obvious summation order (measured, see
//! tools/gen_geom_vectors.py):
//!
//! * `UP @ [[ax,bx],[ay,by],[az,bz],[-1,-1]]` (BLAS dgemm, K = 4): sequential FMA chain
//!   `fma(u3,-1, fma(u2,az, fma(u1,ay, u0*ax)))`.  This is what MKL does in reproducible mode
//!   (`MKL_CBWR=AVX2,STRICT`) and what OpenBLAS' FMA kernels do; MKL's default mode is
//!   alignment/size dependent and NOT reproducible, so the reference must run with MKL_CBWR set.
//! * `np.einsum('kij,kj->ki', bary3, X)` (numpy SSE2 sum-of-products, 2 lanes):
//!   `(b0*x0 + b2*x2) + (b1*x1 + b3*x3)`.
//! * `pu[:, :3] @ P` (matrix @ vector) and `(A * B).sum(1)` over 3 or 4 columns: plain
//!   left-to-right sums.
//!
//! The memo caches of the Python class (`_band_cache`, `_cs_cache`, `_cell_cache`, ...) are
//! transparent; only the band cache is kept (behind a Mutex).  A band is stored as the list of
//! contiguous runs of the cell->triangle table (`items`) it concatenates, in the same order, so
//! iterating the runs yields exactly the original triangle sequence (duplicates included); the
//! table is a bounded memo (`memo`, `BAND_KB` per map).  `n_exact` is an atomic counter
//! (sim.py increments it itself after `linecast_pair`: `los.n_exact.fetch_add(1, Relaxed)`).

use crate::data;
use crate::memo::{self, Memo, ALLOC_OVERHEAD};
use crate::npz;
use crate::py;
use once_cell::sync::Lazy;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

pub const VIEW_DZ: f64 = -2.0;
pub const SPHERE_R: f64 = 0.1;
pub const EPS: f64 = 1e-7;
/// reuse margin cap (< build-time z margin 0.75 of the reduced triangle set)
pub const MU_CAP: f64 = 0.5;

/// Per-triangle data touched by every candidate in the band scan.
#[derive(Clone, Copy)]
struct TriHot {
    /// unit plane (n / |n|, d0 / |n|)
    up: [f64; 4],
    zl: f64,
    zh: f64,
}

/// Python `linecast_pair` result: `(blocked_ab, mu_ab, blocked_ba, mu_ba, ca, cb, kab, kba)`.
pub type PairResult = (bool, f64, bool, f64, i64, i64, i64, i64);

pub struct Los {
    pub n: usize,
    /// node-pair class table: 0 blocked, 1 mixed, 2 clear (`cls[i][j]`)
    pub cls: Vec<Vec<u8>>,
    pub in_wall_nodes: Vec<bool>,
    pub lox: f64,
    pub loy: f64,
    pub cell: f64,
    pub nx: i64,
    pub ny: i64,
    start: Vec<usize>,
    items: Vec<u32>,
    hot: Vec<TriHot>,
    v0: Vec<[f64; 3]>,
    e1: Vec<[f64; 3]>,
    e2: Vec<[f64; 3]>,
    tmin: Vec<[f64; 3]>,
    tmax: Vec<[f64; 3]>,
    bbxy: Vec<[f64; 4]>,
    bary: Vec<[f64; 12]>,
    heights: Vec<[f64; 3]>,
    cbox: Vec<[f64; 6]>,
    cplanes: Vec<[f64; 4]>,
    cstart: Vec<usize>,
    band_cache: Mutex<Memo<u64, Runs>>,
    /// statistics: number of exact Linecasts (clear_between + sim's linecast_pair calls)
    pub n_exact: AtomicU64,
    pub n_cached: AtomicU64,
}

// ---------------------------------------------------------------------- numpy scalar semantics

/// `np.minimum(a, b)` (NaN propagating).
#[inline]
fn npmin(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        a
    } else if b.is_nan() {
        b
    } else if b < a {
        b
    } else {
        a
    }
}

/// `np.maximum(a, b)` (NaN propagating).
#[inline]
fn npmax(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        a
    } else if b.is_nan() {
        b
    } else if b > a {
        b
    } else {
        a
    }
}

/// Running `ndarray.min()` (NaN propagating); start with `f64::INFINITY` and a `seen` flag.
#[inline]
fn red_min(acc: f64, v: f64) -> f64 {
    if acc.is_nan() || v.is_nan() {
        f64::NAN
    } else if v < acc {
        v
    } else {
        acc
    }
}

#[inline]
fn red_max(acc: f64, v: f64) -> f64 {
    if acc.is_nan() || v.is_nan() {
        f64::NAN
    } else if v > acc {
        v
    } else {
        acc
    }
}

/// Python builtin `min(a, b)` (first on ties / NaN comparisons false).
#[inline]
fn pmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// Python builtin `max(a, b)`.
#[inline]
fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// `(a * b).sum(1)` over 3 columns (numpy pairwise_sum, n < 8: left to right from 0).
#[inline]
fn dot3(a: &[f64], b: &[f64]) -> f64 {
    0.0 + a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

/// `np.cross` for one row.
#[inline]
fn cross(a: &[f64; 3], b: &[f64; 3]) -> [f64; 3] {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

#[inline]
fn sub3(a: &[f64; 3], b: &[f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// One column of `UP @ [[x],[y],[z],[-1]]` (BLAS, K = 4): sequential FMA chain.
#[inline]
fn plane_dist(u: &[f64; 4], x: f64, y: f64, z: f64) -> f64 {
    u[3].mul_add(-1.0, u[2].mul_add(z, u[1].mul_add(y, u[0] * x)))
}

/// One element of `np.einsum('kij,kj->ki', bary3, X)` with X = (x, y, z, 1).
#[inline]
fn bary_einsum(b: &[f64], x: f64, y: f64, z: f64) -> f64 {
    (0.0 + b[0] * x + b[2] * z) + (0.0 + b[1] * y + b[3] * 1.0)
}

/// One element of `(B[:, 0:4] * X).sum(1)` with X = (x, y, z, 1).
#[inline]
fn bary_sum(b: &[f64], x: f64, y: f64, z: f64) -> f64 {
    0.0 + b[0] * x + b[1] * y + b[2] * z + b[3] * 1.0
}

/// Default band memo budget per map (KiB); `EMSIM_MEMO_BAND_KB` overrides.
pub const BAND_KB: usize = 2 * 1024;

/// A band as runs `items[a..b]` (non-empty, in band order).
type Runs = Arc<[(u32, u32)]>;

enum Band {
    None,
    Shared(Runs),
    Owned(Vec<u32>),
}

impl Band {
    fn is_empty(&self) -> bool {
        match self {
            Band::None => true,
            Band::Shared(r) => r.is_empty(),
            Band::Owned(v) => v.is_empty(),
        }
    }
    /// The band's triangles as consecutive slices (their concatenation is the band).
    fn slices<'a>(&'a self, items: &'a [u32]) -> impl Iterator<Item = &'a [u32]> + 'a {
        let (runs, own): (&[(u32, u32)], &[u32]) = match self {
            Band::None => (&[], &[]),
            Band::Shared(r) => (r, &[]),
            Band::Owned(v) => (&[], v),
        };
        std::iter::once(own).filter(|o| !o.is_empty()).chain(runs.iter().map(move |&(a, b)| &items[a as usize..b as usize]))
    }
}

/// Inputs of `_lb_xy` that do not depend on the triangle.
struct LbXy {
    ax: f64,
    ay: f64,
    ux: f64,
    uy: f64,
    lxy: f64,
}

impl LbXy {
    fn new(ax: f64, ay: f64, dx: f64, dy: f64) -> Option<LbXy> {
        let lxy = (dx * dx + dy * dy).sqrt();
        if lxy < 1e-9 {
            return None;
        }
        Some(LbXy { ax, ay, ux: dx / lxy, uy: dy / lxy, lxy })
    }
}

impl Los {
    pub fn load(name: &str) -> anyhow::Result<Los> {
        let path = data::root().join("maps").join(format!("los_{name}.npz"));
        let z = npz::load(&path)?;
        let get = |k: &str| z.get(k).ok_or_else(|| anyhow::anyhow!("{}: missing array {k}", path.display()));
        let n = get("n")?.to_i64()[0] as usize;
        // cls = unpackbits(cls_any) + unpackbits(cls_all), first N columns
        let ca = get("cls_any")?;
        let cl = get("cls_all")?;
        let rb = ca.shape[1];
        let (abytes, lbytes) = (ca.as_u8(), cl.as_u8());
        let cls: Vec<Vec<u8>> = (0..n)
            .map(|i| {
                let ra = &abytes[i * rb..(i + 1) * rb];
                let rl = &lbytes[i * rb..(i + 1) * rb];
                (0..n)
                    .map(|j| {
                        let sh = 7 - (j & 7);
                        ((ra[j >> 3] >> sh) & 1) + ((rl[j >> 3] >> sh) & 1)
                    })
                    .collect()
            })
            .collect();
        let in_wall_nodes = get("in_wall")?.to_i64().into_iter().map(|v| v != 0).collect();
        let grid = get("grid")?.to_f64();
        let (lox, loy, cell) = (grid[0], grid[1], grid[2]);
        let (nx, ny) = (grid[3] as i64, grid[4] as i64);
        let start: Vec<usize> = get("start")?.to_i64().into_iter().map(|v| v as usize).collect();
        let items: Vec<u32> = get("items")?.to_i64().into_iter().map(|v| v as u32).collect();
        let t = get("tris")?.to_f64();
        let nt = t.len() / 9;
        let mut hot = Vec::with_capacity(nt);
        let mut v0s = Vec::with_capacity(nt);
        let mut e1s = Vec::with_capacity(nt);
        let mut e2s = Vec::with_capacity(nt);
        let mut tmins = Vec::with_capacity(nt);
        let mut tmaxs = Vec::with_capacity(nt);
        let mut bbxy = Vec::with_capacity(nt);
        let mut bary = Vec::with_capacity(nt);
        let mut heights = Vec::with_capacity(nt);
        for k in 0..nt {
            let r = &t[9 * k..9 * k + 9];
            let a = [r[0], r[1], r[2]];
            let b = [r[3], r[4], r[5]];
            let c = [r[6], r[7], r[8]];
            // py: geom.py:54-82 (LOS.__init__)
            let v0 = a;
            let e1 = sub3(&b, &a);
            let e2 = sub3(&c, &a);
            let nrm = cross(&e1, &e2);
            let mut tmin = [0.0; 3];
            let mut tmax = [0.0; 3];
            for d in 0..3 {
                tmin[d] = npmin(npmin(a[d], b[d]), c[d]);
                tmax[d] = npmax(npmax(a[d], b[d]), c[d]);
            }
            bbxy.push([
                (tmin[0] + tmax[0]) * 0.5,
                (tmin[1] + tmax[1]) * 0.5,
                (tmax[0] - tmin[0]) * 0.5,
                (tmax[1] - tmin[1]) * 0.5,
            ]);
            let n2 = dot3(&nrm, &nrm);
            let n2 = if n2 > 0.0 { n2 } else { 1.0 };
            let v1 = [v0[0] + e1[0], v0[1] + e1[1], v0[2] + e1[2]];
            let v2 = [v0[0] + e2[0], v0[1] + e2[1], v0[2] + e2[2]];
            let div = |x: [f64; 3]| [x[0] / n2, x[1] / n2, x[2] / n2];
            let c0 = div(cross(&nrm, &sub3(&v2, &v1)));
            let cc0 = dot3(&c0, &v1);
            let c1 = div(cross(&nrm, &sub3(&v0, &v2)));
            let cc1 = dot3(&c1, &v2);
            let c2 = div(cross(&nrm, &sub3(&v1, &v0)));
            let cc2 = dot3(&c2, &v0);
            let d0 = dot3(&nrm, &v0);
            bary.push([c0[0], c0[1], c0[2], -cc0, c1[0], c1[1], c1[2], -cc1, c2[0], c2[1], c2[2], -cc2]);
            let h = |cv: &[f64; 3]| {
                let g = dot3(cv, cv).sqrt();
                if g > 0.0 {
                    1.0 / g
                } else {
                    0.0
                }
            };
            heights.push([h(&c0), h(&c1), h(&c2)]);
            let nl = dot3(&nrm, &nrm).sqrt();
            let nl = if nl > 0.0 { nl } else { 1.0 };
            hot.push(TriHot { up: [nrm[0] / nl, nrm[1] / nl, nrm[2] / nl, d0 / nl], zl: tmin[2], zh: tmax[2] });
            v0s.push(v0);
            e1s.push(e1);
            e2s.push(e2);
            tmins.push(tmin);
            tmaxs.push(tmax);
        }
        let cb = get("cbox")?.to_f64();
        let cbox = cb.chunks_exact(6).map(|c| [c[0], c[1], c[2], c[3], c[4], c[5]]).collect();
        let cp = get("cplanes")?.to_f64();
        let cplanes = cp.chunks_exact(4).map(|c| [c[0], c[1], c[2], c[3]]).collect();
        let cstart = get("cstart")?.to_i64().into_iter().map(|v| v as usize).collect();
        Ok(Los {
            n,
            cls,
            in_wall_nodes,
            lox,
            loy,
            cell,
            nx,
            ny,
            start,
            items,
            hot,
            v0: v0s,
            e1: e1s,
            e2: e2s,
            tmin: tmins,
            tmax: tmaxs,
            bbxy,
            bary,
            heights,
            cbox,
            cplanes,
            cstart,
            band_cache: Mutex::new(Memo::new(memo::budget("BAND", BAND_KB))),
            n_exact: AtomicU64::new(0),
            n_cached: AtomicU64::new(0),
        })
    }

    /// Number of triangles.
    pub fn n_tris(&self) -> usize {
        self.hot.len()
    }

    /// The derived per-triangle float64 tables in the numpy layout (uplanes (T,4), bary (T,12),
    /// heights (T,3), bbxy (T,4), tmin (T,3), tmax (T,3)); used by the construction test.
    pub fn tables(&self) -> [Vec<f64>; 6] {
        [
            self.hot.iter().flat_map(|h| h.up).collect(),
            self.bary.iter().flat_map(|b| *b).collect(),
            self.heights.iter().flat_map(|b| *b).collect(),
            self.bbxy.iter().flat_map(|b| *b).collect(),
            self.tmin.iter().flat_map(|b| *b).collect(),
            self.tmax.iter().flat_map(|b| *b).collect(),
        ]
    }

    // ------------------------------------------------------------------ grid helpers
    #[inline]
    fn cell_tris(&self, c: i64) -> &[u32] {
        let c = c as usize;
        &self.items[self.start[c]..self.start[c + 1]]
    }

    /// `_seg_cells`: grid cells (ix * ny + iy) along the xy segment (DDA), inside the grid only.
    pub fn seg_cells(&self, ax: f64, ay: f64, bx: f64, by: f64) -> Vec<i64> {
        let (cell, lox, loy, nx, ny) = (self.cell, self.lox, self.loy, self.nx, self.ny);
        let fx = (ax - lox) / cell;
        let fy = (ay - loy) / cell;
        let gx = (bx - lox) / cell;
        let gy = (by - loy) / cell;
        let mut ix = fx.floor() as i64;
        let mut iy = fy.floor() as i64;
        let jx = gx.floor() as i64;
        let jy = gy.floor() as i64;
        let sx: i64 = if gx > fx { 1 } else { -1 };
        let sy: i64 = if gy > fy { 1 } else { -1 };
        let ddx = gx - fx;
        let ddy = gy - fy;
        let tdx = if ddx != 0.0 { (1.0 / ddx).abs() } else { 1e30 };
        let tdy = if ddy != 0.0 { (1.0 / ddy).abs() } else { 1e30 };
        let mut tmx = if ddx != 0.0 { (if sx > 0 { (ix + 1) as f64 - fx } else { fx - ix as f64 }) * tdx } else { 1e30 };
        let mut tmy = if ddy != 0.0 { (if sy > 0 { (iy + 1) as f64 - fy } else { fy - iy as f64 }) * tdy } else { 1e30 };
        let steps = (jx - ix).abs() + (jy - iy).abs() + 1;
        let mut out = Vec::with_capacity(steps.max(0) as usize);
        for _ in 0..steps {
            if 0 <= ix && ix < nx && 0 <= iy && iy < ny {
                out.push(ix * ny + iy);
            }
            if tmx < tmy {
                tmx += tdx;
                ix += sx;
            } else {
                tmy += tdy;
                iy += sy;
            }
        }
        out
    }

    /// `_band`: triangles of every cell any segment from cell ca to cell cb can cross.
    fn band(&self, ca: i64, cb: i64) -> Runs {
        let key = if ca <= cb { (ca, cb) } else { (cb, ca) };
        let mkey = ((key.0 as u64) << 32) | key.1 as u64;
        if let Some(d) = self.band_cache.lock().unwrap().get(&mkey) {
            return d;
        }
        let (ny, nx, cell) = (self.ny, self.nx, self.cell);
        let (ix0, iy0) = (key.0 / ny, key.0 % ny);
        let (ix1, iy1) = (key.1 / ny, key.1 % ny);
        let cl = self.seg_cells(
            self.lox + (ix0 as f64 + 0.5) * cell,
            self.loy + (iy0 as f64 + 0.5) * cell,
            self.lox + (ix1 as f64 + 0.5) * cell,
            self.loy + (iy1 as f64 + 0.5) * cell,
        );
        // dilated cell set, iterated sorted (py: sorted(cs))
        let mut cs: Vec<i64> = Vec::with_capacity(cl.len() * 9);
        for &c in &cl {
            let (cx, cy) = (c / ny, c % ny);
            for ox in -1..=1 {
                let x = cx + ox;
                if 0 <= x && x < nx {
                    for oy in -1..=1 {
                        let y = cy + oy;
                        if 0 <= y && y < ny {
                            cs.push(x * ny + y);
                        }
                    }
                }
            }
        }
        cs.sort_unstable(); // integers: order of equal keys is irrelevant
        cs.dedup();
        // runs of items[start[c]..start[c+1]] over the sorted cells; consecutive cells are
        // adjacent in `items`, so they merge into one run
        let mut runs: Vec<(u32, u32)> = Vec::new();
        for &c in &cs {
            let (a, b) = (self.start[c as usize] as u32, self.start[c as usize + 1] as u32);
            if a == b {
                continue;
            }
            match runs.last_mut() {
                Some(last) if last.1 == a => last.1 = b,
                _ => runs.push((a, b)),
            }
        }
        let d: Runs = runs.into();
        self.band_cache.lock().unwrap().insert(mkey, d.clone(), 16 + d.len() * 8 + ALLOC_OVERHEAD);
        d
    }

    /// `_band_for` -> (triangles, ca, cb); `Band::None` when the segment misses the grid.
    fn band_for(&self, ax: f64, ay: f64, bx: f64, by: f64) -> (Band, i64, i64) {
        let cell = self.cell;
        let ix = py::floordiv(ax - self.lox, cell) as i64;
        let iy = py::floordiv(ay - self.loy, cell) as i64;
        let jx = py::floordiv(bx - self.lox, cell) as i64;
        let jy = py::floordiv(by - self.loy, cell) as i64;
        let (nx, ny) = (self.nx, self.ny);
        if !(0 <= ix && ix < nx && 0 <= iy && iy < ny && 0 <= jx && jx < nx && 0 <= jy && jy < ny) {
            let cells = self.seg_cells(ax, ay, bx, by);
            if cells.is_empty() {
                return (Band::None, -1, -1);
            }
            let mut tri = Vec::new();
            for &c in &cells {
                tri.extend_from_slice(self.cell_tris(c));
            }
            return (Band::Owned(tri), -1, -1);
        }
        let ca = ix * ny + iy;
        let cb = jx * ny + jy;
        (Band::Shared(self.band(ca, cb)), ca, cb)
    }

    /// `_zcut` bounds: keep triangles with `zh >= lo && zl <= hi`.
    #[inline]
    fn zcut_bounds(az: f64, bz: f64) -> (f64, f64) {
        ((if az < bz { az } else { bz }) - MU_CAP, (if az > bz { az } else { bz }) + MU_CAP)
    }

    /// One element of `_lb_xy`.
    #[inline]
    fn lb_xy(&self, k: usize, q: &LbXy) -> f64 {
        let bx = &self.bbxy[k];
        let rx = bx[0] - q.ax;
        let ry = bx[1] - q.ay;
        let (hx, hy) = (bx[2], bx[3]);
        let lat = (rx * q.uy - ry * q.ux).abs() - (q.uy.abs() * hx + q.ux.abs() * hy);
        let s = rx * q.ux + ry * q.uy;
        let ext = q.ux.abs() * hx + q.uy.abs() * hy;
        let along = npmax(s - ext - q.lxy, -(s + ext));
        npmax(npmax(lat, along), 0.0)
    }

    // ------------------------------------------------------------------ exact Linecast

    /// Exact one-sided Linecast on the reduced triangle grid.  Returns `(blocked, mu, ca, cb)`.
    pub fn linecast_mu(&self, ax: f64, ay: f64, az: f64, bx: f64, by: f64, bz: f64, want_mu: bool) -> (bool, f64, i64, i64) {
        let (band, ca, cb) = self.band_for(ax, ay, bx, by);
        if band.is_empty() {
            return (false, MU_CAP, ca, cb);
        }
        let (lo, hi) = Self::zcut_bounds(az, bz);
        // zcut + plane distances
        struct C {
            k: u32,
            sa: f64,
            sb: f64,
            cross: bool,
        }
        let mut cand: Vec<C> = Vec::with_capacity(64);
        let mut ncross = 0usize;
        for all in band.slices(&self.items) {
            for &k in all {
                let h = &self.hot[k as usize];
                if !(h.zh >= lo && h.zl <= hi) {
                    continue;
                }
                let sa = plane_dist(&h.up, ax, ay, az);
                let sb = plane_dist(&h.up, bx, by, bz);
                let cross = (sa >= 0.0 && sb <= 0.0) || (sa <= 0.0 && sb >= 0.0);
                ncross += cross as usize;
                cand.push(C { k, sa, sb, cross });
            }
        }
        if cand.is_empty() {
            return (false, MU_CAP, ca, cb);
        }
        let mut mu = MU_CAP;
        let (dx, dy, dz) = (bx - ax, by - ay, bz - az);
        let l = (dx * dx + dy * dy + dz * dz).sqrt();
        if ncross > 0 {
            // per crossing triangle: (k, sa, sb, den, ok, l0, l1, l2, inside)
            struct X {
                k: usize,
                sa: f64,
                sb: f64,
                den: f64,
                ok: bool,
                l: [f64; 3],
                inside: bool,
            }
            let mut xs: Vec<X> = Vec::with_capacity(ncross);
            let mut any_hit = false;
            let mut any_inside = false;
            for c in cand.iter().filter(|c| c.cross) {
                let (sa, sb) = (c.sa, c.sb);
                let den = sa - sb;
                let ok = den != 0.0;
                let t = if ok { sa / den } else { 0.0 };
                let (x, y, z) = (ax + t * dx, ay + t * dy, az + t * dz);
                let b = &self.bary[c.k as usize];
                let l = [bary_sum(&b[0..4], x, y, z), bary_sum(&b[4..8], x, y, z), bary_sum(&b[8..12], x, y, z)];
                let inside = l[0] >= -EPS && l[1] >= -EPS && l[2] >= -EPS;
                let front = sa > sb && ok;
                any_hit |= inside && front;
                any_inside |= inside;
                xs.push(X { k: c.k as usize, sa, sb, den, ok, l, inside });
            }
            if any_hit {
                if !want_mu {
                    return (true, 0.0, ca, cb);
                }
                let mut emax = f64::NEG_INFINITY;
                for x in xs.iter().filter(|x| x.inside && x.sa > x.sb && x.ok) {
                    let h = &self.heights[x.k];
                    let din = npmin(npmin(x.l[0] * h[0], x.l[1] * h[1]), x.l[2] * h[2]);
                    let p = x.sa;
                    let qd = -x.sb;
                    let s = p + qd;
                    let eps = npmin(npmin(p, qd), s * 0.25);
                    let eps = npmin(eps, din / (1.0 + 4.0 * l / (if s > 0.0 { s } else { 1e-30 })));
                    emax = red_max(emax, eps);
                }
                return (true, pmax(0.0, pmin(MU_CAP, emax)), ca, cb);
            }
            if !want_mu {
                return (false, 0.0, ca, cb);
            }
            if any_inside {
                mu = 0.0; // passes through a back face: no reuse
            } else {
                let q = LbXy::new(ax, ay, dx, dy);
                let mut bmin = f64::INFINITY;
                let mut any_low = false;
                for x in &xs {
                    let h = &self.heights[x.k];
                    let dxm = npmax(npmax(-x.l[0] * h[0], -x.l[1] * h[1]), -x.l[2] * h[2]);
                    let cth = if l > 0.0 { x.den.abs() / l } else { 0.0 };
                    let mut bnd = dxm * cth;
                    if bnd < mu {
                        any_low = true;
                        if let Some(q) = &q {
                            bnd = npmax(bnd, self.lb_xy(x.k, q));
                        }
                        bmin = red_min(bmin, bnd);
                    }
                }
                if any_low {
                    mu = pmin(mu, bmin);
                }
            }
        } else if !want_mu {
            return (false, 0.0, ca, cb);
        }
        if mu > 0.0 {
            let q = LbXy::new(ax, ay, dx, dy);
            let mut bmin = f64::INFINITY;
            let mut any_low = false;
            for c in cand.iter().filter(|c| !c.cross) {
                let mut lb = npmin(c.sa.abs(), c.sb.abs());
                if lb < mu {
                    any_low = true;
                    if let Some(q) = &q {
                        lb = npmax(lb, self.lb_xy(c.k as usize, q));
                    }
                    bmin = red_min(bmin, lb);
                }
            }
            if any_low {
                mu = pmin(mu, bmin);
            }
        }
        (false, pmax(0.0, mu), ca, cb)
    }

    /// Both directions in one pass: `(blocked_ab, mu_ab, blocked_ba, mu_ba, ca, cb, kab, kba)`.
    pub fn linecast_pair(&self, ax: f64, ay: f64, az: f64, bx: f64, by: f64, bz: f64) -> PairResult {
        let (band, ca, cb) = self.band_for(ax, ay, bx, by);
        if band.is_empty() {
            return (false, MU_CAP, false, MU_CAP, ca, cb, -1, -1);
        }
        let (lo, hi) = Self::zcut_bounds(az, bz);
        struct C {
            k: u32,
            sa: f64,
            sb: f64,
            cross: bool,
        }
        let mut cand: Vec<C> = Vec::with_capacity(64);
        let mut ncross = 0usize;
        for all in band.slices(&self.items) {
            for &k in all {
                let h = &self.hot[k as usize];
                if !(h.zh >= lo && h.zl <= hi) {
                    continue;
                }
                let sa = plane_dist(&h.up, ax, ay, az);
                let sb = plane_dist(&h.up, bx, by, bz);
                let cross = sa * sb <= 0.0;
                ncross += cross as usize;
                cand.push(C { k, sa, sb, cross });
            }
        }
        if cand.is_empty() {
            return (false, MU_CAP, false, MU_CAP, ca, cb, -1, -1);
        }
        let mut mu = MU_CAP;
        let (dx, dy, dz) = (bx - ax, by - ay, bz - az);
        let l = (dx * dx + dy * dy + dz * dz).sqrt();
        if ncross > 0 {
            struct X {
                k: usize,
                sa: f64,
                sb: f64,
                den: f64,
                lm: [f64; 3],
                inside: bool,
            }
            let mut xs: Vec<X> = Vec::with_capacity(ncross);
            let mut any_inside = false;
            for c in cand.iter().filter(|c| c.cross) {
                let (sa, sb) = (c.sa, c.sb);
                let den = sa - sb;
                let ok = den != 0.0;
                let t = if ok { sa / den } else { 0.0 };
                let (x, y, z) = (ax + t * dx, ay + t * dy, az + t * dz);
                let b = &self.bary[c.k as usize];
                let lm = [bary_einsum(&b[0..4], x, y, z), bary_einsum(&b[4..8], x, y, z), bary_einsum(&b[8..12], x, y, z)];
                let inside = lm[0] >= -EPS && lm[1] >= -EPS && lm[2] >= -EPS;
                any_inside |= inside;
                xs.push(X { k: c.k as usize, sa, sb, den, lm, inside });
            }
            if any_inside {
                let (mut bab, mut bba) = (false, false);
                let (mut emax_ab, mut emax_ba) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
                // np.argmax(np.where(hab, eps, -1.0)): first maximum (first NaN wins)
                let (mut arg_ab, mut best_ab) = (0usize, f64::NAN);
                let (mut arg_ba, mut best_ba) = (0usize, f64::NAN);
                let mut first = true;
                for x in &xs {
                    let hab = x.inside && x.den > 0.0;
                    let hba = x.inside && x.den < 0.0;
                    let h = &self.heights[x.k];
                    let din = red_min(red_min(x.lm[0] * h[0], x.lm[1] * h[1]), x.lm[2] * h[2]);
                    let p = x.sa.abs();
                    let qd = x.sb.abs();
                    let s = p + qd;
                    let eps = npmin(npmin(p, qd), s * 0.25);
                    let eps = npmin(eps, din / (1.0 + 4.0 * l / (if s > 0.0 { s } else { 1e-30 })));
                    if hab {
                        bab = true;
                        emax_ab = red_max(emax_ab, eps);
                    }
                    if hba {
                        bba = true;
                        emax_ba = red_max(emax_ba, eps);
                    }
                    let vab = if hab { eps } else { -1.0 };
                    let vba = if hba { eps } else { -1.0 };
                    if first {
                        best_ab = vab;
                        best_ba = vba;
                        arg_ab = x.k;
                        arg_ba = x.k;
                        first = false;
                    } else {
                        if !best_ab.is_nan() && (vab.is_nan() || vab > best_ab) {
                            best_ab = vab;
                            arg_ab = x.k;
                        }
                        if !best_ba.is_nan() && (vba.is_nan() || vba > best_ba) {
                            best_ba = vba;
                            arg_ba = x.k;
                        }
                    }
                }
                let mab = if bab { pmax(0.0, pmin(MU_CAP, emax_ab)) } else { 0.0 };
                let mba = if bba { pmax(0.0, pmin(MU_CAP, emax_ba)) } else { 0.0 };
                let kab = if bab { arg_ab as i64 } else { -1 };
                let kba = if bba { arg_ba as i64 } else { -1 };
                return (bab, mab, bba, mba, ca, cb, kab, kba);
            }
            let q = LbXy::new(ax, ay, dx, dy);
            let inv_l = if l > 0.0 { 1.0 / l } else { 0.0 };
            let mut bmin = f64::INFINITY;
            let mut any_low = false;
            for x in &xs {
                let bnd = if l > 0.0 {
                    let h = &self.heights[x.k];
                    let m = red_max(red_max(-x.lm[0] * h[0], -x.lm[1] * h[1]), -x.lm[2] * h[2]);
                    m * (x.den.abs() * inv_l)
                } else {
                    0.0
                };
                if bnd < mu {
                    any_low = true;
                    let mut b2 = bnd;
                    if let Some(q) = &q {
                        b2 = npmax(b2, self.lb_xy(x.k, q));
                    }
                    bmin = red_min(bmin, b2);
                }
            }
            if any_low {
                mu = pmin(mu, bmin);
            }
        }
        if mu > 0.0 {
            let q = LbXy::new(ax, ay, dx, dy);
            let mut bmin = f64::INFINITY;
            let mut any_low = false;
            for c in cand.iter().filter(|c| !c.cross) {
                let mut lb = npmin(c.sa.abs(), c.sb.abs());
                if lb < mu {
                    any_low = true;
                    if let Some(q) = &q {
                        lb = npmax(lb, self.lb_xy(c.k as usize, q));
                    }
                    bmin = red_min(bmin, lb);
                }
            }
            if any_low {
                mu = pmin(mu, bmin);
            }
        }
        let mu = pmax(0.0, mu);
        (false, mu, false, mu, ca, cb, -1, -1)
    }

    /// Exact single-triangle test (Python scalar arithmetic): does segment A->B cross triangle k
    /// from its front side inside the triangle?
    pub fn tri_blocks(&self, k: usize, ax: f64, ay: f64, az: f64, bx: f64, by: f64, bz: f64) -> bool {
        let [n0, n1, n2, d] = self.hot[k].up;
        let t_ = &self.bary[k];
        let sa = n0 * ax + n1 * ay + n2 * az - d;
        let sb = n0 * bx + n1 * by + n2 * bz - d;
        if !(sa * sb <= 0.0 && sa > sb) {
            return false;
        }
        let t = sa / (sa - sb);
        let x = ax + t * (bx - ax);
        let y = ay + t * (by - ay);
        let z = az + t * (bz - az);
        t_[0] * x + t_[1] * y + t_[2] * z + t_[3] >= -EPS
            && t_[4] * x + t_[5] * y + t_[6] * z + t_[7] >= -EPS
            && t_[8] * x + t_[9] * y + t_[10] * z + t_[11] >= -EPS
    }

    pub fn linecast(&self, ax: f64, ay: f64, az: f64, bx: f64, by: f64, bz: f64) -> bool {
        self.linecast_mu(ax, ay, az, bx, by, bz, false).0
    }

    /// segs: (ax,ay,az,bx,by,bz) view points -> blocked flags.
    pub fn linecast_many(&self, segs: &[[f64; 6]]) -> Vec<bool> {
        segs.iter().map(|s| self.linecast(s[0], s[1], s[2], s[3], s[4], s[5])).collect()
    }

    // ------------------------------------------------------------------ public queries

    /// Linecast(a+view -> b+view) NOT blocked by static geometry (class-0 node pairs answered
    /// from the table).  a, b ground positions, ni/nj their nearest nodes.
    pub fn clear_between(&self, ni: usize, nj: usize, a: &[f64; 3], b: &[f64; 3]) -> bool {
        if self.cls[ni][nj] == 0 {
            return false;
        }
        self.n_exact.fetch_add(1, Ordering::Relaxed);
        !self.linecast_mu(a[0], a[1], a[2] + VIEW_DZ, b[0], b[1], b[2] + VIEW_DZ, false).0
    }

    /// Physics.CheckSphere(view point, 0.1) for ground position (x,y,z): `(hit, clearance)`.
    pub fn check_sphere(&self, x: f64, y: f64, z: f64) -> (bool, f64) {
        let (vx, vy, vz) = (x, y, z + VIEW_DZ);
        let r = 0.75;
        let (cell, nx, ny) = (self.cell, self.nx, self.ny);
        let i0 = pmax_i(0, ((vx - r - self.lox) / cell).floor() as i64);
        let i1 = pmin_i(nx - 1, ((vx + r - self.lox) / cell).floor() as i64);
        let j0 = pmax_i(0, ((vy - r - self.loy) / cell).floor() as i64);
        let j1 = pmin_i(ny - 1, ((vy + r - self.loy) / cell).floor() as i64);
        let inside = self.inside_convex(vx, vy, vz);
        let p = [vx, vy, vz];
        let mut any = false;
        let mut lbmin = f64::INFINITY;
        // lower bounds, kept for the second pass (same order as the concatenated parts)
        let mut lbs: Vec<(u32, f64)> = Vec::new();
        for ix in i0..=i1 {
            for iy in j0..=j1 {
                for &k in self.cell_tris(ix * ny + iy) {
                    any = true;
                    let (tn, tx) = (&self.tmin[k as usize], &self.tmax[k as usize]);
                    let dlo = [
                        npmax(tn[0] - p[0], 0.0) + npmax(p[0] - tx[0], 0.0),
                        npmax(tn[1] - p[1], 0.0) + npmax(p[1] - tx[1], 0.0),
                        npmax(tn[2] - p[2], 0.0) + npmax(p[2] - tx[2], 0.0),
                    ];
                    let lb = dot3(&dlo, &dlo).sqrt();
                    let up = &self.hot[k as usize].up;
                    let pdist = (dot3(&up[..3], &p) - up[3]).abs();
                    let lb = npmax(lb, pdist);
                    lbmin = red_min(lbmin, lb);
                    lbs.push((k, lb));
                }
            }
        }
        if !any {
            return (inside, r);
        }
        if lbmin > SPHERE_R {
            return (inside, pmin(lbmin, r));
        }
        let mut d2min = f64::INFINITY;
        let mut farmin = f64::INFINITY;
        let mut nfar = 0usize;
        for &(k, lb) in &lbs {
            if lb <= SPHERE_R {
                let k = k as usize;
                d2min = red_min(d2min, pt_tri_dist2(&p, &self.v0[k], &self.e1[k], &self.e2[k]));
            } else {
                nfar += 1;
                farmin = red_min(farmin, lb);
            }
        }
        let dmin = pmax(0.0, d2min).sqrt();
        let hit = inside || dmin <= SPHERE_R;
        let far = if nfar > 0 { farmin } else { r };
        // py: min(dmin, far, R)
        let clr = pmin(pmin(dmin, far), r);
        (hit, clr)
    }

    fn inside_convex(&self, x: f64, y: f64, z: f64) -> bool {
        for (c, b) in self.cbox.iter().enumerate() {
            if x >= b[0] && y >= b[1] && z >= b[2] && x <= b[3] && y <= b[4] && z <= b[5] {
                let pl = &self.cplanes[self.cstart[c]..self.cstart[c + 1]];
                if pl.iter().all(|q| q[0] * x + q[1] * y + q[2] * z + q[3] <= 0.0) {
                    return true;
                }
            }
        }
        false
    }
}

#[inline]
fn pmax_i(a: i64, b: i64) -> i64 {
    if b > a {
        b
    } else {
        a
    }
}

#[inline]
fn pmin_i(a: i64, b: i64) -> i64 {
    if b < a {
        b
    } else {
        a
    }
}

/// `_pt_tri_dist2` for one triangle: squared distance from P to (A, A+AB, A+AC) with the numpy
/// version's region selection (all candidates computed, later masks override earlier ones).
fn pt_tri_dist2(p: &[f64; 3], a: &[f64; 3], ab: &[f64; 3], ac: &[f64; 3]) -> f64 {
    let ap = sub3(p, a);
    let d1 = dot3(ab, &ap);
    let d2 = dot3(ac, &ap);
    let bp = sub3(&ap, ab);
    let d3 = dot3(ab, &bp);
    let d4 = dot3(ac, &bp);
    let cp = sub3(&ap, ac);
    let d5 = dot3(ab, &cp);
    let d6 = dot3(ac, &cp);
    let vc = d1 * d4 - d3 * d2;
    let vb = d5 * d2 - d1 * d6;
    let va = d3 * d6 - d5 * d4;
    let den = va + vb + vc;
    let den = if den.abs() < 1e-30 { 1e-30 } else { den };
    let v = vb / den;
    let w = vc / den;
    let mut q = [0.0; 3];
    for i in 0..3 {
        q[i] = a[i] + ab[i] * v + ac[i] * w;
    }
    let t_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6));
    if va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0 {
        for i in 0..3 {
            q[i] = a[i] + ab[i] + (ac[i] - ab[i]) * t_bc;
        }
    }
    let t_ac = d2 / (d2 - d6);
    if vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0 {
        for i in 0..3 {
            q[i] = a[i] + ac[i] * t_ac;
        }
    }
    if d6 >= 0.0 && d5 <= d6 {
        for i in 0..3 {
            q[i] = a[i] + ac[i];
        }
    }
    let t_ab = d1 / (d1 - d3);
    if vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0 {
        for i in 0..3 {
            q[i] = a[i] + ab[i] * t_ab;
        }
    }
    if d3 >= 0.0 && d4 <= d3 {
        for i in 0..3 {
            q[i] = a[i] + ab[i];
        }
    }
    if d1 <= 0.0 && d2 <= 0.0 {
        q = *a;
    }
    let r = sub3(p, &q);
    dot3(&r, &r)
}

impl Los {
    pub fn memo_stats(&self) -> memo::MemoStats {
        self.band_cache.lock().unwrap().stats()
    }
}

pub fn all_memo_stats() -> Vec<(String, memo::MemoStats)> {
    let g = LOS_CACHE.lock().unwrap();
    let mut v: Vec<_> = g.iter().map(|(k, l)| (k.clone(), l.memo_stats())).collect();
    v.sort_by(|a, b| a.0.cmp(&b.0));
    v
}

static LOS_CACHE: Lazy<Mutex<HashMap<String, Arc<Los>>>> = Lazy::new(|| Mutex::new(HashMap::new()));

/// Process-wide LOS per map (`los_<name>.npz`); panics if the file is missing (Python raises).
pub fn get_los(name: &str) -> Arc<Los> {
    if let Some(l) = LOS_CACHE.lock().unwrap().get(name) {
        return l.clone();
    }
    let los = Arc::new(Los::load(name).unwrap_or_else(|e| panic!("get_los({name}): {e:#}")));
    LOS_CACHE.lock().unwrap().entry(name.to_string()).or_insert(los).clone()
}
