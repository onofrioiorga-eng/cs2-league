//! Bounded memo tables for the per-map caches (nav paths, smart paths, LOS bands).
//!
//! All cached functions are pure functions of the static map data, so whether a lookup hits or
//! misses never changes a result; only the time to produce it.  A long-lived runner (--serve)
//! must not grow without bound, so every table here has a byte budget:
//!
//! * two generations: new entries go to `cur`; once `cur` holds half the budget it becomes
//!   `old` (the previous `old` is dropped) and a fresh `cur` starts.  A hit in `old` moves the
//!   entry back to `cur`.  So recently used entries survive, and the table never holds more
//!   than `budget` accounted bytes (each entry is charged its key/value size, its heap
//!   allocations, malloc overhead and the hash-table slot overhead).
//! * the hasher is a fixed multiplicative hash (keys are small integers); iteration order is
//!   never used.

use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hash, Hasher};

/// FxHash (rustc's hasher): fast, deterministic, good enough for integer tuples.
#[derive(Default, Clone, Copy)]
pub struct Fx(u64);
impl Hasher for Fx {
    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.add(b as u64);
        }
    }
    #[inline]
    fn write_u8(&mut self, i: u8) {
        self.add(i as u64)
    }
    #[inline]
    fn write_u32(&mut self, i: u32) {
        self.add(i as u64)
    }
    #[inline]
    fn write_u64(&mut self, i: u64) {
        self.add(i)
    }
    #[inline]
    fn write_usize(&mut self, i: usize) {
        self.add(i as u64)
    }
    #[inline]
    fn write_i64(&mut self, i: i64) {
        self.add(i as u64)
    }
    #[inline]
    fn finish(&self) -> u64 {
        self.0
    }
}
impl Fx {
    #[inline]
    fn add(&mut self, w: u64) {
        self.0 = (self.0.rotate_left(5) ^ w).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
}
pub type FxMap<K, V> = HashMap<K, V, BuildHasherDefault<Fx>>;

/// Malloc bookkeeping charged per heap allocation.
pub const ALLOC_OVERHEAD: usize = 16;

#[derive(Default, Clone, Copy, Debug)]
pub struct MemoStats {
    pub entries: u64,
    pub bytes: u64,
    pub budget: u64,
    pub hits: u64,
    pub misses: u64,
    pub rotations: u64,
}

pub struct Memo<K, V> {
    cur: FxMap<K, (V, u32)>,
    old: FxMap<K, (V, u32)>,
    cur_bytes: usize,
    old_bytes: usize,
    budget: usize,
    hits: u64,
    misses: u64,
    rotations: u64,
}

impl<K: Hash + Eq + Copy, V: Clone> Memo<K, V> {
    pub fn new(budget: usize) -> Self {
        Memo { cur: FxMap::default(), old: FxMap::default(), cur_bytes: 0, old_bytes: 0, budget, hits: 0, misses: 0, rotations: 0 }
    }

    /// Bytes charged for an entry whose value owns `heap` bytes in its own allocations: the
    /// slot (key, value, size, 1 control byte) times 3 for hash-table slack (a table just grown
    /// has at most 2 * 8/7 slots per entry), plus `heap`.  Entries only leave `old` (its table
    /// never grows), so `old` never uses more than it was charged when it was rotated out, and
    /// the whole table stays within `budget`.
    #[inline]
    fn charge(heap: usize) -> usize {
        3 * (std::mem::size_of::<(K, (V, u32))>() + 1) + heap
    }

    pub fn get(&mut self, k: &K) -> Option<V> {
        if let Some((v, _)) = self.cur.get(k) {
            self.hits += 1;
            return Some(v.clone());
        }
        if let Some((v, c)) = self.old.remove(k) {
            self.hits += 1;
            self.old_bytes -= c as usize;
            let r = v.clone();
            self.put(*k, v, c as usize);
            return Some(r);
        }
        self.misses += 1;
        None
    }

    /// Insert `v` (owning `heap` bytes of allocations).  Entries larger than half the budget are
    /// not kept.
    pub fn insert(&mut self, k: K, v: V, heap: usize) {
        let c = Self::charge(heap);
        if c > self.budget / 2 {
            return;
        }
        self.put(k, v, c);
    }

    fn put(&mut self, k: K, v: V, c: usize) {
        if self.cur_bytes + c > self.budget / 2 {
            // rotate: drop the old generation (frees its table), current becomes old
            self.old = std::mem::take(&mut self.cur);
            self.old_bytes = self.cur_bytes;
            self.cur_bytes = 0;
            self.rotations += 1;
        }
        self.cur_bytes += c;
        self.cur.insert(k, (v, c as u32));
    }

    pub fn stats(&self) -> MemoStats {
        MemoStats {
            entries: (self.cur.len() + self.old.len()) as u64,
            bytes: (self.cur_bytes + self.old_bytes) as u64,
            budget: self.budget as u64,
            hits: self.hits,
            misses: self.misses,
            rotations: self.rotations,
        }
    }
}

/// Budget in bytes for one table kind: `EMSIM_MEMO_<NAME>_KB` overrides `default_kb`
/// (tuning/measurement only; results never depend on it).
pub fn budget(name: &str, default_kb: usize) -> usize {
    std::env::var(format!("EMSIM_MEMO_{name}_KB")).ok().and_then(|v| v.parse::<usize>().ok()).unwrap_or(default_kb) * 1024
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_and_transparent() {
        let mut m: Memo<u64, std::sync::Arc<Vec<u64>>> = Memo::new(64 * 1024);
        let mut charged_max = 0;
        for round in 0..3u64 {
            for k in 0..20_000u64 {
                // half the lookups from 100 hot keys, half from 5000 cold ones
                let key = if k % 2 == 0 { (k / 2) % 100 } else { 100 + (k * 7919 + round) % 5000 };
                let v = match m.get(&key) {
                    Some(v) => v,
                    None => {
                        let v = std::sync::Arc::new(vec![key; (key % 13) as usize]);
                        m.insert(key, v.clone(), 16 + v.len() * 8);
                        v
                    }
                };
                assert_eq!(*v, vec![key; (key % 13) as usize]);
                let s = m.stats();
                charged_max = charged_max.max(s.bytes);
                assert!(s.bytes <= s.budget);
            }
        }
        let s = m.stats();
        assert!(s.rotations > 0 && s.hits > 0 && s.misses > 0);
        assert!(charged_max > s.budget / 2);
    }

    #[test]
    fn oversized_entries_are_not_kept() {
        let mut m: Memo<u32, u32> = Memo::new(1024);
        m.insert(1, 1, 4096);
        assert!(m.get(&1).is_none());
    }
}
