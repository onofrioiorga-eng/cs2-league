//! CPython `random.Random` (3.12), bit-exact: MT19937 seeded like `random.seed(int | str | bytes)` (version 2),
//! and the methods the plugin uses.  Vector-tested against CPython (tools/pyrandom_vectors.py).
use sha2::{Digest, Sha512};

pub struct PyRandom {
    mt: [u32; 624],
    idx: usize,
}

impl PyRandom {
    fn init_genrand(s: u32) -> [u32; 624] {
        let mut mt = [0u32; 624];
        mt[0] = s;
        for i in 1..624 {
            mt[i] = 1812433253u32.wrapping_mul(mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_add(i as u32);
        }
        mt
    }
    /// init_by_array with the 32-bit words of the seed (least significant first)
    pub fn from_key(key: &[u32]) -> PyRandom {
        let mut mt = Self::init_genrand(19650218);
        let n = 624usize;
        let (mut i, mut j) = (1usize, 0usize);
        let klen = key.len();
        let mut k = n.max(klen);
        while k > 0 {
            mt[i] = (mt[i] ^ (mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_mul(1664525)).wrapping_add(key[j]).wrapping_add(j as u32);
            i += 1; j += 1;
            if i >= n { mt[0] = mt[n - 1]; i = 1; }
            if j >= klen { j = 0; }
            k -= 1;
        }
        k = n - 1;
        while k > 0 {
            mt[i] = (mt[i] ^ (mt[i - 1] ^ (mt[i - 1] >> 30)).wrapping_mul(1566083941)).wrapping_sub(i as u32);
            i += 1;
            if i >= n { mt[0] = mt[n - 1]; i = 1; }
            k -= 1;
        }
        mt[0] = 0x8000_0000;
        PyRandom { mt, idx: 624 }
    }
    /// random.seed(n) for a non-negative integer given as big-endian bytes (abs value)
    pub fn from_int_be(bytes: &[u8]) -> PyRandom {
        let b: Vec<u8> = bytes.iter().copied().skip_while(|&x| x == 0).collect();
        if b.is_empty() {
            return Self::from_key(&[0]);
        }
        let mut words = Vec::new();
        let mut end = b.len();
        while end > 0 {
            let start = end.saturating_sub(4);
            let mut w = 0u32;
            for &x in &b[start..end] { w = (w << 8) | x as u32; }
            words.push(w);
            end = start;
        }
        Self::from_key(&words)
    }
    pub fn from_u64(n: u64) -> PyRandom {
        Self::from_int_be(&n.to_be_bytes())
    }
    /// random.seed(str) / seed(bytes), version 2: int.from_bytes(a + sha512(a).digest(), 'big')
    pub fn from_bytes_seed(a: &[u8]) -> PyRandom {
        let mut v = a.to_vec();
        v.extend_from_slice(&Sha512::digest(a));
        Self::from_int_be(&v)
    }
    pub fn from_str_seed(s: &str) -> PyRandom {
        Self::from_bytes_seed(s.as_bytes())
    }

    fn genrand(&mut self) -> u32 {
        if self.idx >= 624 {
            for kk in 0..624 {
                let y = (self.mt[kk] & 0x8000_0000) | (self.mt[(kk + 1) % 624] & 0x7fff_ffff);
                let mut v = self.mt[(kk + 397) % 624] ^ (y >> 1);
                if y & 1 == 1 { v ^= 0x9908_b0df; }
                self.mt[kk] = v;
            }
            self.idx = 0;
        }
        let mut y = self.mt[self.idx];
        self.idx += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^ (y >> 18)
    }
    /// random()
    pub fn random(&mut self) -> f64 {
        let a = (self.genrand() >> 5) as f64;
        let b = (self.genrand() >> 6) as f64;
        (a * 67108864.0 + b) * (1.0 / 9007199254740992.0)
    }
    /// getrandbits(k), k <= 64
    pub fn getrandbits(&mut self, k: u32) -> u64 {
        assert!(k <= 64);
        if k == 0 { return 0; }
        if k <= 32 { return (self.genrand() >> (32 - k)) as u64; }
        let lo = self.genrand() as u64;
        let hi = (self.genrand() >> (64 - k)) as u64;
        lo | (hi << 32)
    }
    /// _randbelow(n), n > 0
    pub fn randbelow(&mut self, n: u64) -> u64 {
        let k = 64 - n.leading_zeros();
        let mut r = self.getrandbits(k);
        while r >= n { r = self.getrandbits(k); }
        r
    }
    /// randrange(start, stop) (step 1)
    pub fn randrange(&mut self, start: i64, stop: i64) -> i64 {
        let width = stop - start;
        assert!(width > 0, "empty range for randrange");
        start + self.randbelow(width as u64) as i64
    }
    pub fn randint(&mut self, a: i64, b: i64) -> i64 {
        self.randrange(a, b + 1)
    }
    pub fn choice<'a, T>(&mut self, seq: &'a [T]) -> &'a T {
        assert!(!seq.is_empty(), "Cannot choose from an empty sequence");
        &seq[self.randbelow(seq.len() as u64) as usize]
    }
    pub fn shuffle<T>(&mut self, x: &mut [T]) {
        for i in (1..x.len()).rev() {
            let j = self.randbelow(i as u64 + 1) as usize;
            x.swap(i, j);
        }
    }
    /// sample(population, k): indices into the population, CPython's two strategies
    pub fn sample_indices(&mut self, n: usize, k: usize) -> Vec<usize> {
        assert!(k <= n, "Sample larger than population or is negative");
        let mut setsize = 21usize;
        if k > 5 {
            let e = ((3 * k) as f64).ln() / 4f64.ln();
            setsize += 4usize.pow(e.ceil() as u32);
        }
        let mut out = Vec::with_capacity(k);
        if n <= setsize {
            let mut pool: Vec<usize> = (0..n).collect();
            for i in 0..k {
                let j = self.randbelow((n - i) as u64) as usize;
                out.push(pool[j]);
                pool[j] = pool[n - i - 1];
            }
        } else {
            let mut selected = std::collections::HashSet::new();
            for _ in 0..k {
                let mut j = self.randbelow(n as u64) as usize;
                while selected.contains(&j) { j = self.randbelow(n as u64) as usize; }
                selected.insert(j);
                out.push(j);
            }
        }
        out
    }
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }
    /// choices(population, weights, k): indices; weights None = uniform
    pub fn choices_indices(&mut self, n: usize, weights: Option<&[f64]>, k: usize) -> Vec<usize> {
        match weights {
            None => {
                let nf = n as f64;
                (0..k).map(|_| (self.random() * nf).floor() as usize).collect()
            }
            Some(w) => {
                let mut cum = Vec::with_capacity(w.len());
                let mut acc = 0.0f64;
                for &x in w { acc += x; cum.push(acc); }
                let total = cum[cum.len() - 1] + 0.0;
                let hi = n - 1;
                (0..k).map(|_| {
                    let x = self.random() * total;
                    // bisect_right(cum, x, 0, hi)
                    let (mut lo, mut h) = (0usize, hi);
                    while lo < h { let mid = (lo + h) / 2; if x < cum[mid] { h = mid } else { lo = mid + 1 } }
                    lo
                }).collect()
            }
        }
    }
}
