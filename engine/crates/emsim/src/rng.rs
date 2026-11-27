//! System.Random (.NET legacy Knuth subtractive generator), bit-exact port of `emsim/rng.py`.
//!
//! Every method performs exactly the same arithmetic, in the same order, as the Python
//! reference so that draws (and therefore whole rounds) are reproducible across both engines.

use serde::{Deserialize, Serialize};

const MBIG: i64 = 2_147_483_647;
const MSEED: i64 = 161_803_398;
const INV_MBIG: f64 = 1.0 / 2_147_483_647.0;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct NetRandom {
    a: Vec<i64>,
    i: usize,
    j: usize,
}

impl NetRandom {
    pub fn new(seed: i64) -> Self {
        let mut a = vec![0i64; 56];
        let sub = if seed == -2_147_483_648 { 2_147_483_647 } else { seed.abs() };
        let mut mj = MSEED - sub;
        a[55] = mj;
        let mut mk: i64 = 1;
        for i in 1..55 {
            let ii = (21 * i) % 55;
            a[ii] = mk;
            mk = mj - mk;
            if mk < 0 {
                mk += MBIG;
            }
            mj = a[ii];
        }
        for _ in 0..4 {
            for i in 1..56 {
                let mut v = a[i] - a[1 + (i + 30) % 55];
                v = (v + 2_147_483_648).rem_euclid(4_294_967_296) - 2_147_483_648; // int32 wrap
                if v < 0 {
                    v += MBIG;
                }
                a[i] = v;
            }
        }
        NetRandom { a, i: 0, j: 21 }
    }

    #[inline]
    fn ints(&mut self) -> i64 {
        let mut i = self.i + 1;
        if i >= 56 {
            i = 1;
        }
        let mut j = self.j + 1;
        if j >= 56 {
            j = 1;
        }
        let mut r = self.a[i] - self.a[j];
        if r == MBIG {
            r -= 1;
        }
        if r < 0 {
            r += MBIG;
        }
        self.a[i] = r;
        self.i = i;
        self.j = j;
        r
    }

    /// `NextDouble()`
    #[inline]
    pub fn next_double(&mut self) -> f64 {
        self.ints() as f64 * INV_MBIG
    }

    /// `Next(minValue, maxValue)`: upper bound exclusive; lo == hi returns lo
    /// (.NET always draws a sample, even when lo == hi).
    #[inline]
    pub fn next(&mut self, lo: i64, hi: i64) -> i64 {
        // Python: int(self._ints() * (1.0 / _MBIG) * (hi - lo)) + lo
        let x = self.ints() as f64 * INV_MBIG * ((hi - lo) as f64);
        x.trunc() as i64 + lo
    }

    /// `(float)NextDouble()` helper used by the game's float wrappers.
    #[inline]
    pub fn f(&mut self) -> f64 {
        self.ints() as f64 * INV_MBIG
    }

    /// `lo + NextDouble() * (hi - lo)`
    #[inline]
    pub fn range_f(&mut self, lo: f64, hi: f64) -> f64 {
        lo + self.ints() as f64 * INV_MBIG * (hi - lo)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Values produced by the Python reference (`emsim/rng.py`), see tools/gen_rng_vectors.py.
    #[test]
    fn matches_python_reference() {
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/vectors/rng.json");
        let Ok(txt) = std::fs::read_to_string(path) else {
            eprintln!("rng vectors missing ({path}); run tools/gen_rng_vectors.py");
            return;
        };
        let v: serde_json::Value = serde_json::from_str(&txt).unwrap();
        for case in v.as_array().unwrap() {
            let seed = case["seed"].as_i64().unwrap();
            let mut r = NetRandom::new(seed);
            for (k, exp) in case["next"].as_array().unwrap().iter().enumerate() {
                let got = r.next(0, 1_000_000);
                assert_eq!(got, exp.as_i64().unwrap(), "seed {seed} next #{k}");
            }
            for (k, exp) in case["double"].as_array().unwrap().iter().enumerate() {
                let got = r.next_double();
                assert_eq!(got.to_bits(), exp.as_f64().unwrap().to_bits(), "seed {seed} double #{k}");
            }
            for (k, exp) in case["range"].as_array().unwrap().iter().enumerate() {
                let got = r.range_f(0.03, 0.12);
                assert_eq!(got.to_bits(), exp.as_f64().unwrap().to_bits(), "seed {seed} range #{k}");
            }
        }
    }
}
