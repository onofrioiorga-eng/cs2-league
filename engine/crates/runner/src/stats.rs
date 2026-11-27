//! Measurement only (feature "stats"): live-heap counter around the system allocator, process
//! memory from /proc, and the engine's cache sizes.  Appends one JSON line per sampled request.
use serde_json::{json, Value};
use std::alloc::{GlobalAlloc, Layout};
#[cfg(feature = "mimalloc")]
use mimalloc::MiMalloc as System;
#[cfg(not(feature = "mimalloc"))]
use std::alloc::System;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

pub struct Counting;
pub static LIVE: AtomicU64 = AtomicU64::new(0);
pub static PEAK: AtomicU64 = AtomicU64::new(0);
pub static NALLOC: AtomicU64 = AtomicU64::new(0);

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        let p = System.alloc(l);
        if !p.is_null() {
            let v = LIVE.fetch_add(l.size() as u64, Relaxed) + l.size() as u64;
            PEAK.fetch_max(v, Relaxed);
            NALLOC.fetch_add(1, Relaxed);
        }
        p
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        System.dealloc(p, l);
        LIVE.fetch_sub(l.size() as u64, Relaxed);
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        let q = System.realloc(p, l, n);
        if !q.is_null() {
            if n >= l.size() {
                let v = LIVE.fetch_add((n - l.size()) as u64, Relaxed) + (n - l.size()) as u64;
                PEAK.fetch_max(v, Relaxed);
            } else {
                LIVE.fetch_sub((l.size() - n) as u64, Relaxed);
            }
        }
        q
    }
}

fn proc_status() -> Value {
    let s = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    let mut o = serde_json::Map::new();
    for line in s.lines() {
        for k in ["VmRSS", "RssAnon", "VmHWM", "VmData"] {
            if let Some(r) = line.strip_prefix(k).and_then(|r| r.strip_prefix(':')) {
                let kb: u64 = r.trim().trim_end_matches("kB").trim().parse().unwrap_or(0);
                o.insert(k.to_string(), json!(kb * 1024));
            }
        }
    }
    Value::Object(o)
}

pub fn sample(n: u64, op: &str, us: u128, bytes_in: usize, bytes_out: usize, full: bool) -> Value {
    let mut v = json!({"n": n, "op": op, "us": us as u64, "in": bytes_in, "out": bytes_out,
                       "live": LIVE.load(Relaxed), "peak": PEAK.load(Relaxed), "nalloc": NALLOC.load(Relaxed),
                       "proc": proc_status()});
    if full {
        let st = |m: &emsim::memo::MemoStats| json!([m.entries, m.bytes, m.hits, m.misses, m.rotations]);
        let mut maps = serde_json::Map::new();
        for (m, nodes, a, b) in emsim::nav::all_memo_stats() {
            maps.insert(m, json!({"nodes": nodes, "path": st(&a), "smart": st(&b)}));
        }
        for (m, s) in emsim::geom::all_memo_stats() {
            let e = maps.entry(m).or_insert_with(|| json!({}));
            e["band"] = st(&s);
        }
        v["maps"] = Value::Object(maps);
    }
    v
}
