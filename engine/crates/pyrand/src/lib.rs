//! Bit-exact port of CPython 3.12 `random.Random`.
//!
//! * the C core (`Modules/_randommodule.c`): MT19937, `init_by_array` seeding from the absolute value
//!   of an int seed split into 32-bit little-endian words, `random()` (53-bit), `getrandbits(k)`;
//! * the pure-Python layer (`Lib/random.py`) for the methods the plugin uses: `_randbelow`
//!   (getrandbits rejection), `randrange`, `randint`, `choice`, `shuffle`, `sample` (both the pool
//!   and the set branch), `choices` (unweighted / weights / cum_weights), `uniform`, `gauss`
//!   (with the cached second value), `normalvariate`, `gammavariate`, `betavariate`.
//!
//! Seeds: `int` (any size, sign ignored: `abs(n)`), and version-2 `str` / `bytes` seeds
//! (`int.from_bytes(s.encode() + sha512(s.encode()).digest(), "big")`).
//!
//! Python raises ValueError/IndexError on invalid arguments (empty range, empty sequence, ...);
//! the port panics with the same message, as these are programming errors at every call site.
//!
//! Float pow (`x ** y`, only reached in `gammavariate` with alpha < 1): `y == 2.0` is computed as
//! `x * x` (production glibc pow is correctly rounded there), other exponents use the platform pow,
//! exactly like `emsim::py::pow`.

use sha2::{Digest, Sha512};

const N: usize = 624;
const M: usize = 397;
const MATRIX_A: u32 = 0x9908_b0df;
const UPPER_MASK: u32 = 0x8000_0000;
const LOWER_MASK: u32 = 0x7fff_ffff;

/// `2.0 * math.pi`
pub const TWOPI: f64 = 2.0 * std::f64::consts::PI;

fn log4() -> f64 {
    4.0f64.ln()
}
fn sg_magicconst() -> f64 {
    1.0 + 4.5f64.ln()
}
fn nv_magicconst() -> f64 {
    4.0 * (-0.5f64).exp() / 2.0f64.sqrt()
}

#[inline]
fn fpow(a: f64, b: f64) -> f64 {
    if b == 2.0 {
        a * a
    } else {
        a.powf(b)
    }
}

/// CPython `random.Random` (MT19937 state + `gauss_next`).
#[derive(Clone, Debug)]
pub struct Random {
    mt: [u32; N],
    index: usize,
    gauss_next: Option<f64>,
}

/// Strip high zero words; Python uses `max(1, ceil(bits / 32))` key words.
fn trim_words(words: &[u32]) -> Vec<u32> {
    let mut n = words.len();
    while n > 0 && words[n - 1] == 0 {
        n -= 1;
    }
    if n == 0 {
        vec![0]
    } else {
        words[..n].to_vec()
    }
}

/// Little-endian 32-bit words of a big-endian unsigned byte string (`int.from_bytes(b, "big")`).
fn words_from_be(bytes: &[u8]) -> Vec<u32> {
    let mut words = Vec::with_capacity(bytes.len() / 4 + 1);
    let mut i = bytes.len();
    while i > 0 {
        let lo = i.saturating_sub(4);
        let mut w = 0u32;
        for &b in &bytes[lo..i] {
            w = (w << 8) | b as u32;
        }
        words.push(w);
        i = lo;
    }
    words
}

/// Little-endian 32-bit words of a little-endian unsigned byte string (`int.from_bytes(b, "little")`).
fn words_from_le(bytes: &[u8]) -> Vec<u32> {
    bytes
        .chunks(4)
        .map(|c| {
            let mut w = 0u32;
            for (k, &b) in c.iter().enumerate() {
                w |= (b as u32) << (8 * k);
            }
            w
        })
        .collect()
}

impl Random {
    fn blank() -> Self {
        Random { mt: [0; N], index: N + 1, gauss_next: None }
    }

    /// Seed from the 32-bit little-endian words of `abs(seed)` (any length; high zero words are ignored).
    pub fn from_words(words: &[u32]) -> Self {
        let mut r = Self::blank();
        r.seed_words(words);
        r
    }

    /// `random.Random(n)` for a non-negative int up to 2^64.
    pub fn from_u64(n: u64) -> Self {
        Self::from_words(&[n as u32, (n >> 32) as u32])
    }

    /// `random.Random(n)` for any i64 (sign ignored, as CPython takes `abs(n)`).
    pub fn from_i64(n: i64) -> Self {
        Self::from_u64(n.unsigned_abs())
    }

    /// `random.Random(n)` for a non-negative int up to 2^128.
    pub fn from_u128(n: u128) -> Self {
        Self::from_words(&[n as u32, (n >> 32) as u32, (n >> 64) as u32, (n >> 96) as u32])
    }

    /// `random.Random(n)` for any i128 (sign ignored).
    pub fn from_i128(n: i128) -> Self {
        Self::from_u128(n.unsigned_abs())
    }

    /// `random.Random(int.from_bytes(b, "big"))` (e.g. a whole sha256 digest).
    pub fn from_int_bytes_be(b: &[u8]) -> Self {
        Self::from_words(&words_from_be(b))
    }

    /// `random.Random(int.from_bytes(b, "little"))`.
    pub fn from_int_bytes_le(b: &[u8]) -> Self {
        Self::from_words(&words_from_le(b))
    }

    /// `random.Random(s)` for a `str` seed (version 2).
    pub fn from_str_seed(s: &str) -> Self {
        Self::from_bytes_seed(s.as_bytes())
    }

    /// `random.Random(b)` for a `bytes`/`bytearray` seed (version 2).
    pub fn from_bytes_seed(b: &[u8]) -> Self {
        let mut r = Self::blank();
        r.seed_bytes(b);
        r
    }

    /// `seed(n)` with the words of `abs(n)`; also clears `gauss_next`.
    pub fn seed_words(&mut self, words: &[u32]) {
        let key = trim_words(words);
        self.init_by_array(&key);
        self.gauss_next = None;
    }

    /// `seed(str_or_bytes)` (version 2).
    pub fn seed_bytes(&mut self, b: &[u8]) {
        let mut all = b.to_vec();
        all.extend_from_slice(&Sha512::digest(b));
        self.seed_words(&words_from_be(&all));
    }

    /// `seed(s)` for a str (version 2).
    pub fn seed_str(&mut self, s: &str) {
        self.seed_bytes(s.as_bytes());
    }

    fn init_genrand(&mut self, s: u32) {
        let mt = &mut self.mt;
        mt[0] = s;
        for i in 1..N {
            mt[i] = 1_812_433_253u32.wrapping_mul(mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_add(i as u32);
        }
        self.index = N;
    }

    fn init_by_array(&mut self, key: &[u32]) {
        self.init_genrand(19_650_218);
        let mt = &mut self.mt;
        let len = key.len();
        let mut i = 1usize;
        let mut j = 0usize;
        let mut k = N.max(len);
        while k > 0 {
            mt[i] = (mt[i] ^ (mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_mul(1_664_525))
                .wrapping_add(key[j])
                .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= N {
                mt[0] = mt[N - 1];
                i = 1;
            }
            if j >= len {
                j = 0;
            }
            k -= 1;
        }
        k = N - 1;
        while k > 0 {
            mt[i] = (mt[i] ^ (mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_mul(1_566_083_941)).wrapping_sub(i as u32);
            i += 1;
            if i >= N {
                mt[0] = mt[N - 1];
                i = 1;
            }
            k -= 1;
        }
        mt[0] = 0x8000_0000;
    }

    /// `genrand_uint32`.
    pub fn genrand_u32(&mut self) -> u32 {
        if self.index >= N {
            let mt = &mut self.mt;
            let mag01 = [0u32, MATRIX_A];
            let mut kk = 0;
            while kk < N - M {
                let y = (mt[kk] & UPPER_MASK) | (mt[kk + 1] & LOWER_MASK);
                mt[kk] = mt[kk + M] ^ (y >> 1) ^ mag01[(y & 1) as usize];
                kk += 1;
            }
            while kk < N - 1 {
                let y = (mt[kk] & UPPER_MASK) | (mt[kk + 1] & LOWER_MASK);
                mt[kk] = mt[kk + M - N] ^ (y >> 1) ^ mag01[(y & 1) as usize];
                kk += 1;
            }
            let y = (mt[N - 1] & UPPER_MASK) | (mt[0] & LOWER_MASK);
            mt[N - 1] = mt[M - 1] ^ (y >> 1) ^ mag01[(y & 1) as usize];
            self.index = 0;
        }
        let mut y = self.mt[self.index];
        self.index += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^= y >> 18;
        y
    }

    /// `random()`: float in [0, 1) with 53 random bits.
    pub fn random(&mut self) -> f64 {
        let a = self.genrand_u32() >> 5;
        let b = self.genrand_u32() >> 6;
        (a as f64 * 67_108_864.0 + b as f64) * (1.0 / 9_007_199_254_740_992.0)
    }

    /// `getrandbits(k)` as little-endian 32-bit words (any k; `k == 0` gives `[]`, i.e. 0).
    pub fn getrandbits_words(&mut self, k: u32) -> Vec<u32> {
        if k == 0 {
            return Vec::new();
        }
        if k <= 32 {
            return vec![self.genrand_u32() >> (32 - k)];
        }
        let words = (k - 1) / 32 + 1;
        let mut out = Vec::with_capacity(words as usize);
        let mut kk = k as i64;
        for _ in 0..words {
            let mut r = self.genrand_u32();
            if kk < 32 {
                r >>= 32 - kk;
            }
            out.push(r);
            kk -= 32;
        }
        out
    }

    /// `getrandbits(k)` for `k <= 64`.
    pub fn getrandbits(&mut self, k: u32) -> u64 {
        assert!(k <= 64, "getrandbits: use getrandbits_words for k > 64");
        let w = self.getrandbits_words(k);
        let mut v = 0u64;
        for (i, x) in w.iter().enumerate() {
            v |= (*x as u64) << (32 * i);
        }
        v
    }

    /// `_randbelow(n)` (`_randbelow_with_getrandbits`), `n > 0`.
    pub fn randbelow(&mut self, n: u64) -> u64 {
        assert!(n > 0, "_randbelow: n must be > 0");
        let k = 64 - n.leading_zeros();
        let mut r = self.getrandbits(k);
        while r >= n {
            r = self.getrandbits(k);
        }
        r
    }

    /// `randrange(stop)`.
    pub fn randrange1(&mut self, stop: i64) -> i64 {
        if stop > 0 {
            return self.randbelow(stop as u64) as i64;
        }
        panic!("empty range for randrange()");
    }

    /// `randrange(start, stop, step)`.
    pub fn randrange(&mut self, start: i64, stop: i64, step: i64) -> i64 {
        let (istart, istop, istep) = (start as i128, stop as i128, step as i128);
        let width = istop - istart;
        if istep == 1 {
            if width > 0 {
                return (istart + self.randbelow(width as u64) as i128) as i64;
            }
            panic!("empty range in randrange({start}, {stop})");
        }
        let n = if istep > 0 {
            (width + istep - 1).div_euclid(istep)
        } else if istep < 0 {
            floordiv_i128(width + istep + 1, istep)
        } else {
            panic!("zero step for randrange()");
        };
        if n <= 0 {
            panic!("empty range in randrange({start}, {stop}, {step})");
        }
        (istart + istep * self.randbelow(n as u64) as i128) as i64
    }

    /// `randint(a, b)` = `randrange(a, b + 1)`.
    pub fn randint(&mut self, a: i64, b: i64) -> i64 {
        self.randrange(a, b + 1, 1)
    }

    /// Index drawn by `choice(seq)` for `len(seq) == n`.
    pub fn choice_index(&mut self, n: usize) -> usize {
        if n == 0 {
            panic!("Cannot choose from an empty sequence");
        }
        self.randbelow(n as u64) as usize
    }

    /// `choice(seq)`.
    pub fn choice<'a, T>(&mut self, seq: &'a [T]) -> &'a T {
        let i = self.choice_index(seq.len());
        &seq[i]
    }

    /// `shuffle(x)` in place.
    pub fn shuffle<T>(&mut self, x: &mut [T]) {
        let n = x.len();
        let mut i = n;
        while i > 1 {
            i -= 1;
            let j = self.randbelow((i + 1) as u64) as usize;
            x.swap(i, j);
        }
    }

    /// Indices drawn by `sample(range(n), k)` (equal to the positions `sample(population, k)` picks).
    pub fn sample_indices(&mut self, n: usize, k: usize) -> Vec<usize> {
        if k > n {
            panic!("Sample larger than population or is negative");
        }
        let mut result = Vec::with_capacity(k);
        let mut setsize: usize = 21;
        if k > 5 {
            // 4 ** _ceil(_log(k * 3, 4)); math.log(x, base) = log(x) / log(base)
            let e = ((k as f64 * 3.0).ln() / 4.0f64.ln()).ceil() as u32;
            setsize += 4usize.pow(e);
        }
        if n <= setsize {
            let mut pool: Vec<usize> = (0..n).collect();
            for i in 0..k {
                let j = self.randbelow((n - i) as u64) as usize;
                result.push(pool[j]);
                pool[j] = pool[n - i - 1];
            }
        } else {
            let mut selected = std::collections::HashSet::with_capacity(k);
            for _ in 0..k {
                let mut j = self.randbelow(n as u64) as usize;
                while selected.contains(&j) {
                    j = self.randbelow(n as u64) as usize;
                }
                selected.insert(j);
                result.push(j);
            }
        }
        result
    }

    /// `sample(population, k)`.
    pub fn sample<T: Clone>(&mut self, population: &[T], k: usize) -> Vec<T> {
        self.sample_indices(population.len(), k).into_iter().map(|i| population[i].clone()).collect()
    }

    /// Indices drawn by `choices(population, k=k)` (no weights): `floor(random() * n)`.
    pub fn choices_indices(&mut self, n: usize, k: usize) -> Vec<usize> {
        let nf = n as f64;
        (0..k).map(|_| (self.random() * nf).floor() as usize).collect()
    }

    /// Indices drawn by `choices(population, cum_weights=cum, k=k)`.
    pub fn choices_cum_indices(&mut self, cum_weights: &[f64], k: usize) -> Vec<usize> {
        let n = cum_weights.len();
        if n == 0 {
            panic!("The number of weights does not match the population");
        }
        let total = cum_weights[n - 1] + 0.0;
        if total <= 0.0 {
            panic!("Total of weights must be greater than zero");
        }
        if !total.is_finite() {
            panic!("Total of weights must be finite");
        }
        let hi = n - 1;
        (0..k)
            .map(|_| {
                let x = self.random() * total;
                bisect_right(cum_weights, x, 0, hi)
            })
            .collect()
    }

    /// Indices drawn by `choices(population, weights=w, k=k)` (weights accumulated left to right).
    /// Integer weights are exact as f64 below 2^53, so int and float weights share this path.
    pub fn choices_weighted_indices(&mut self, weights: &[f64], k: usize) -> Vec<usize> {
        let mut cum = Vec::with_capacity(weights.len());
        let mut acc = 0.0f64;
        for (i, w) in weights.iter().enumerate() {
            acc = if i == 0 { *w } else { acc + *w };
            cum.push(acc);
        }
        self.choices_cum_indices(&cum, k)
    }

    /// `choices(population, k=k)`.
    pub fn choices<T: Clone>(&mut self, population: &[T], k: usize) -> Vec<T> {
        self.choices_indices(population.len(), k).into_iter().map(|i| population[i].clone()).collect()
    }

    /// `choices(population, weights=weights, k=k)`.
    pub fn choices_weighted<T: Clone>(&mut self, population: &[T], weights: &[f64], k: usize) -> Vec<T> {
        if weights.len() != population.len() {
            panic!("The number of weights does not match the population");
        }
        self.choices_weighted_indices(weights, k).into_iter().map(|i| population[i].clone()).collect()
    }

    /// `uniform(a, b)` = `a + (b - a) * random()`.
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }

    /// `gauss(mu, sigma)` (Box-Muller, caches the second value in `gauss_next`).
    pub fn gauss(&mut self, mu: f64, sigma: f64) -> f64 {
        let z = match self.gauss_next.take() {
            Some(z) => z,
            None => {
                let x2pi = self.random() * TWOPI;
                let g2rad = (-2.0 * (1.0 - self.random()).ln()).sqrt();
                self.gauss_next = Some(x2pi.sin() * g2rad);
                x2pi.cos() * g2rad
            }
        };
        mu + z * sigma
    }

    /// `normalvariate(mu, sigma)` (Kinderman-Monahan).
    pub fn normalvariate(&mut self, mu: f64, sigma: f64) -> f64 {
        let nv = nv_magicconst();
        let z = loop {
            let u1 = self.random();
            let u2 = 1.0 - self.random();
            let z = nv * (u1 - 0.5) / u2;
            let zz = z * z / 4.0;
            if zz <= -(u2.ln()) {
                break z;
            }
        };
        mu + z * sigma
    }

    /// `gammavariate(alpha, beta)`.
    pub fn gammavariate(&mut self, alpha: f64, beta: f64) -> f64 {
        if alpha <= 0.0 || beta <= 0.0 {
            panic!("gammavariate: alpha and beta must be > 0.0");
        }
        if alpha > 1.0 {
            let ainv = (2.0 * alpha - 1.0).sqrt();
            let bbb = alpha - log4();
            let ccc = alpha + ainv;
            let sg = sg_magicconst();
            loop {
                let u1 = self.random();
                if !(1e-7 < u1 && u1 < 0.9999999) {
                    continue;
                }
                let u2 = 1.0 - self.random();
                let v = (u1 / (1.0 - u1)).ln() / ainv;
                let x = alpha * v.exp();
                let z = u1 * u1 * u2;
                let r = bbb + ccc * v - x;
                if r + sg - 4.5 * z >= 0.0 || r >= z.ln() {
                    return x * beta;
                }
            }
        } else if alpha == 1.0 {
            -(1.0 - self.random()).ln() * beta
        } else {
            let e = std::f64::consts::E;
            let x = loop {
                let u = self.random();
                let b = (e + alpha) / e;
                let p = b * u;
                let x = if p <= 1.0 { fpow(p, 1.0 / alpha) } else { -((b - p) / alpha).ln() };
                let u1 = self.random();
                if p > 1.0 {
                    if u1 <= fpow(x, alpha - 1.0) {
                        break x;
                    }
                } else if u1 <= (-x).exp() {
                    break x;
                }
            };
            x * beta
        }
    }

    /// `betavariate(alpha, beta)` (3.12: `y / (y + gammavariate(beta, 1))`, 0.0 when y == 0).
    pub fn betavariate(&mut self, alpha: f64, beta: f64) -> f64 {
        let y = self.gammavariate(alpha, 1.0);
        if y != 0.0 {
            return y / (y + self.gammavariate(beta, 1.0));
        }
        0.0
    }
}

fn floordiv_i128(a: i128, b: i128) -> i128 {
    let q = a / b;
    if (a % b != 0) && ((a < 0) != (b < 0)) {
        q - 1
    } else {
        q
    }
}

/// `bisect.bisect_right(a, x, lo, hi)`.
pub fn bisect_right(a: &[f64], x: f64, lo: usize, hi: usize) -> usize {
    let (mut lo, mut hi) = (lo, hi);
    while lo < hi {
        let mid = (lo + hi) / 2;
        if x < a[mid] {
            hi = mid;
        } else {
            lo = mid + 1;
        }
    }
    lo
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn known_values() {
        // python -c "import random; r=random.Random(42); print(r.random())"
        let mut r = Random::from_u64(42);
        assert_eq!(r.random(), 0.6394267984578837);
        let mut r = Random::from_u64(0);
        assert_eq!(r.random(), 0.8444218515250481);
    }
}
