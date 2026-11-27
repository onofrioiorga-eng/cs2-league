//! Pure helpers of sim.py (py: sim.py:92-156, 3428) plus small CPython-semantics helpers.

use crate::py;
use crate::V3;

/// `_d3(a, b)` (py: sim.py:92)
#[inline]
pub fn d3(a: &V3, b: &V3) -> f64 {
    (py::sq(a[0] - b[0]) + py::sq(a[1] - b[1]) + py::sq(a[2] - b[2])).sqrt()
}

/// `math.sqrt((x - p[0]) ** 2 + (y - p[1]) ** 2 + (z - p[2]) ** 2)` written inline in many places
#[inline]
pub fn dxyz(x: f64, y: f64, z: f64, p: &V3) -> f64 {
    (py::sq(x - p[0]) + py::sq(y - p[1]) + py::sq(z - p[2])).sqrt()
}

/// `move_towards` (py: sim.py:96)
#[inline]
pub fn move_towards(px: f64, py_: f64, pz: f64, tx: f64, ty: f64, tz: f64, s: f64) -> (f64, f64, f64) {
    let dx = tx - px;
    let dy = ty - py_;
    let dz = tz - pz;
    let sq = dx * dx + dy * dy + dz * dz;
    if sq == 0.0 || (s >= 0.0 && s * s >= sq) {
        return (tx, ty, tz);
    }
    let d = sq.sqrt();
    let k = s / d;
    (px + dx * k, py_ + dy * k, pz + dz * k)
}

/// CPython `math.degrees`: `radToDeg * x` with `radToDeg = 180.0 / Py_MATH_PI`
const RAD_TO_DEG: f64 = 180.0 / std::f64::consts::PI;

#[inline]
pub fn degrees(x: f64) -> f64 {
    RAD_TO_DEG * x
}

/// `angle_deg` (py: sim.py:106)
pub fn angle_deg(a: &V3, b: &V3) -> f64 {
    let na = a[0] * a[0] + a[1] * a[1] + a[2] * a[2];
    let nb = b[0] * b[0] + b[1] * b[1] + b[2] * b[2];
    let den = (na * nb).sqrt();
    if den < 1e-15 {
        return 0.0;
    }
    let mut c = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / den;
    if c > 1.0 {
        c = 1.0;
    } else if c < -1.0 {
        c = -1.0;
    }
    degrees(c.acos())
}

/// `slerp_dir` (py: sim.py:121)
pub fn slerp_dir(a: &V3, b: &V3, t: f64) -> V3 {
    if t <= 0.0 {
        return *a;
    }
    let nb = (b[0] * b[0] + b[1] * b[1] + b[2] * b[2]).sqrt();
    if nb < 1e-12 {
        return *a;
    }
    let (bx, by, bz) = (b[0] / nb, b[1] / nb, b[2] / nb);
    if t >= 1.0 {
        return [bx, by, bz];
    }
    let mut c = a[0] * bx + a[1] * by + a[2] * bz;
    if c > 0.9999999 {
        // py: `(bx, by, bz) if t >= 1.0 else _norm(...)` -- t < 1 here
        return norm(&[a[0] + (bx - a[0]) * t, a[1] + (by - a[1]) * t, a[2] + (bz - a[2]) * t], a);
    }
    if c < -1.0 {
        c = -1.0;
    }
    let th = c.acos();
    let s = th.sin();
    if s < 1e-9 {
        let (mut px, mut py_, mut pz) = if a[2].abs() < 0.9 { (-a[1], a[0], 0.0) } else { (0.0, -a[2], a[1]) };
        let n = (px * px + py_ * py_ + pz * pz).sqrt();
        px /= n;
        py_ /= n;
        pz /= n;
        let ang = std::f64::consts::PI * t;
        let (ca, sa) = (ang.cos(), ang.sin());
        return [a[0] * ca + px * sa, a[1] * ca + py_ * sa, a[2] * ca + pz * sa];
    }
    let w1 = ((1.0 - t) * th).sin() / s;
    let w2 = (t * th).sin() / s;
    norm(&[a[0] * w1 + bx * w2, a[1] * w1 + by * w2, a[2] * w1 + bz * w2], a)
}

/// `_norm` (py: sim.py:152)
pub fn norm(v: &V3, fallback: &V3) -> V3 {
    let n = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    if n < 1e-12 {
        return *fallback;
    }
    [v[0] / n, v[1] / n, v[2] / n]
}

/// Python `max(a, b)` (returns a unless b > a)
#[inline]
pub fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// Python `min(a, b)` (returns a unless b < a)
#[inline]
pub fn pmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// index of the last maximal element (= `sorted(xs, key=k)[-1]`, stable sort)
pub fn argmax_last<T, K: PartialOrd, F: FnMut(&T) -> K>(items: &[T], mut key: F) -> Option<usize> {
    let mut best: Option<(usize, K)> = None;
    for (i, it) in items.iter().enumerate() {
        let k = key(it);
        match &best {
            None => best = Some((i, k)),
            Some((_, bk)) => {
                if k >= *bk {
                    best = Some((i, k));
                }
            }
        }
    }
    best.map(|(i, _)| i)
}

/// stable sort by a PartialOrd key (Python `list.sort(key=...)`)
pub fn sort_by_key_f<T, K: PartialOrd, F: FnMut(&T) -> K>(v: &mut [T], mut key: F) {
    v.sort_by(|a, b| key(a).partial_cmp(&key(b)).unwrap());
}

/// first index of the minimum (Python `min(seq, key=...)`), returning the element
pub fn min_by_first<T: Clone, K: PartialOrd, F: FnMut(&T) -> K>(items: &[T], key: F) -> T {
    items[py::argmin_first(items, key).expect("min() arg is an empty sequence")].clone()
}

/// first index of the maximum (Python `max(seq, key=...)`), returning the element
pub fn max_by_first<T: Clone, K: PartialOrd, F: FnMut(&T) -> K>(items: &[T], key: F) -> T {
    items[py::argmax_first(items, key).expect("max() arg is an empty sequence")].clone()
}

/// Python tuple-of-floats equality (`==` element-wise; -0.0 == 0.0)
#[inline]
pub fn veq(a: &V3, b: &V3) -> bool {
    a[0] == b[0] && a[1] == b[1] && a[2] == b[2]
}

#[inline]
pub fn has(items: &[String], s: &str) -> bool {
    items.iter().any(|x| x == s)
}

/// `list.remove(x)` if present (callers check `x in list` first in Python)
#[inline]
pub fn remove_first(items: &mut Vec<String>, s: &str) {
    if let Some(i) = items.iter().position(|x| x == s) {
        items.remove(i);
    }
}
