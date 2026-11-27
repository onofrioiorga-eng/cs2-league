//! CPython-compatible numeric helpers.
//!
//! The engine must stay bit-exact with the Python reference, so every Python builtin whose
//! semantics differ from the obvious Rust spelling goes through this module.  See
//! docs/PORTING.md for when to use which helper.

/// Python `round(x, n)` for floats (n >= 0): correctly rounded, ties to even on the exact
/// binary value (CPython uses `_Py_dg_dtoa` mode 3, then parses the digits back).
/// Rust's `{:.n}` formatting is also exact with ties-to-even, so format + parse matches.
pub fn round_n(x: f64, n: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    if n > 22 {
        return x;
    }
    let s = format!("{:.*}", n, x);
    let r: f64 = s.parse().unwrap();
    if r == 0.0 {
        // CPython keeps the sign of zero: round(-0.0001, 2) == -0.0
        return 0.0f64.copysign(x);
    }
    r
}

/// Python `round(x)` (no ndigits) -> int, ties to even.
pub fn round_int(x: f64) -> i64 {
    x.round_ties_even() as i64
}

/// Python `int(x)` for a float: truncation toward zero.
#[inline]
pub fn int(x: f64) -> i64 {
    x.trunc() as i64
}

/// Python float `a % b`.
pub fn fmod(a: f64, b: f64) -> f64 {
    let mut m = a % b; // C fmod
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) {
            m += b;
        }
    } else {
        m = 0.0f64.copysign(b);
    }
    m
}

/// Python float `a // b` (CPython `float_floor_div` / `_float_div_mod`).
pub fn floordiv(a: f64, b: f64) -> f64 {
    let mut m = a % b;
    let mut div = (a - m) / b;
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) {
            m += b;
            div -= 1.0;
        }
    }
    let _ = m;
    if div != 0.0 {
        let mut fl = div.floor();
        if div - fl > 0.5 {
            fl += 1.0;
        }
        fl
    } else {
        0.0f64.copysign(a / b)
    }
}

/// Python int `a // b`.
#[inline]
pub fn ifloordiv(a: i64, b: i64) -> i64 {
    let q = a / b;
    if (a % b != 0) && ((a < 0) != (b < 0)) {
        q - 1
    } else {
        q
    }
}

/// Python int `a % b`.
#[inline]
pub fn imod(a: i64, b: i64) -> i64 {
    let r = a % b;
    if r != 0 && ((r < 0) != (b < 0)) {
        r + b
    } else {
        r
    }
}

/// Python float `a ** b` -> C `pow`, with production (Linux/glibc) semantics: glibc pow is
/// correctly rounded, so `x ** 2` is exactly `x * x` there (the Windows CRT pow is not; the
/// reference harness compensates, see tools/refharness.py).  Other exponents use the platform pow.
#[inline]
pub fn pow(a: f64, b: f64) -> f64 {
    if b == 2.0 {
        a * a
    } else {
        a.powf(b)
    }
}

/// `x ** 2` (the overwhelmingly common case in the reference).
#[inline]
pub fn sq(a: f64) -> f64 {
    a * a
}

/// Python 3.12+ builtin `sum()` over floats (start = int 0): Neumaier compensated summation,
/// exactly as `builtin_sum_impl`.  Plain left-to-right `+` gives different bits.
pub fn sum<I: IntoIterator<Item = f64>>(it: I) -> f64 {
    let mut iter = it.into_iter();
    let first = match iter.next() {
        None => return 0.0,
        Some(x) => 0.0 + x, // int 0 + float
    };
    let mut f = first;
    let mut c = 0.0f64;
    for x in iter {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

/// Python `max(seq, key=...)`: the FIRST maximal element (Rust's `max_by` returns the last).
pub fn argmax_first<T, K: PartialOrd, F: FnMut(&T) -> K>(items: &[T], mut key: F) -> Option<usize> {
    let mut best: Option<(usize, K)> = None;
    for (i, it) in items.iter().enumerate() {
        let k = key(it);
        match &best {
            None => best = Some((i, k)),
            Some((_, bk)) => {
                if k > *bk {
                    best = Some((i, k));
                }
            }
        }
    }
    best.map(|(i, _)| i)
}

/// Python `min(seq, key=...)`: the FIRST minimal element.
pub fn argmin_first<T, K: PartialOrd, F: FnMut(&T) -> K>(items: &[T], mut key: F) -> Option<usize> {
    let mut best: Option<(usize, K)> = None;
    for (i, it) in items.iter().enumerate() {
        let k = key(it);
        match &best {
            None => best = Some((i, k)),
            Some((_, bk)) => {
                if k < *bk {
                    best = Some((i, k));
                }
            }
        }
    }
    best.map(|(i, _)| i)
}

/// Python `float.__repr__` (shortest round-trip), e.g. for building strings/keys that the
/// reference formats with `f"{x}"` or `str(x)`.
pub fn repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if x == x.trunc() && x.abs() < 1e16 {
        return format!("{:.1}", x);
    }
    let s = format!("{}", x); // shortest round-trip digits
    let a = x.abs();
    if (1e-4..1e16).contains(&a) {
        s
    } else {
        // Python switches to exponent notation outside [1e-4, 1e16)
        let e = format!("{:e}", x); // e.g. 1.5e-5
        let (mant, exp) = e.split_once('e').unwrap();
        let exp: i32 = exp.parse().unwrap();
        format!("{}e{}{:02}", mant, if exp < 0 { '-' } else { '+' }, exp.abs())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounding_matches_cpython() {
        assert_eq!(round_n(0.125, 2), 0.12);
        assert_eq!(round_n(0.375, 2), 0.38);
        assert_eq!(round_n(2.675, 2), 2.67); // binary value is below the tie
        assert_eq!(round_n(1.0005, 3), 1.0); // 1.000499999...
        assert_eq!(round_n(-0.0001, 2).to_bits(), (-0.0f64).to_bits());
        assert_eq!(round_int(2.5), 2);
        assert_eq!(round_int(3.5), 4);
    }

    #[test]
    fn floor_and_mod() {
        assert_eq!(floordiv(-7.5, 2.0), -4.0);
        assert_eq!(fmod(-7.5, 2.0), 0.5);
        assert_eq!(ifloordiv(-7, 2), -4);
        assert_eq!(imod(-7, 2), 1);
    }

    #[test]
    fn neumaier_sum() {
        // CPython 3.12: sum([0.1] * 10) == 1.0 (plain loop gives 0.9999999999999999)
        assert_eq!(sum(std::iter::repeat(0.1).take(10)), 1.0);
        assert_eq!(sum([1e100, 1.0, -1e100, 1.0]), 2.0);
    }

    #[test]
    fn repr_like_python() {
        assert_eq!(repr(1.0), "1.0");
        assert_eq!(repr(0.1), "0.1");
        assert_eq!(repr(1e-5), "1e-05");
        assert_eq!(repr(1.5e20), "1.5e+20");
    }

    #[test]
    fn python_vectors() {
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/vectors/py.json");
        let Ok(txt) = std::fs::read_to_string(path) else {
            eprintln!("py vectors missing ({path}); run tools/gen_rng_vectors.py");
            return;
        };
        let v: serde_json::Value = serde_json::from_str(&txt).unwrap();
        for c in v["round"].as_array().unwrap() {
            let (x, n, exp) = (c[0].as_f64().unwrap(), c[1].as_u64().unwrap() as usize, c[2].as_f64().unwrap());
            assert_eq!(round_n(x, n).to_bits(), exp.to_bits(), "round({x}, {n})");
        }
        for c in v["sum"].as_array().unwrap() {
            let xs: Vec<f64> = c[0].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
            let exp = c[1].as_f64().unwrap();
            assert_eq!(sum(xs.iter().copied()).to_bits(), exp.to_bits(), "sum({xs:?})");
        }
        for c in v["libm"].as_array().unwrap() {
            let (f, x, exp) = (c[0].as_str().unwrap(), c[1].as_f64().unwrap(), c[2].as_f64().unwrap());
            let got = match f {
                "sin" => x.sin(),
                "cos" => x.cos(),
                "acos" => x.clamp(-1.0, 1.0).acos(),
                "log" => x.ln(),
                "sqrt" => x.sqrt(),
                "sq" => pow(x, 2.0),
                "atan2" => x.atan2(0.7),
                _ => unreachable!(),
            };
            assert_eq!(got.to_bits(), exp.to_bits(), "{f}({x})");
        }
    }
}
