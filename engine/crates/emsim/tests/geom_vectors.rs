//! Differential vectors for geom.rs / nav.rs / data.rs (tools/gen_geom_vectors.py, Python reference).
//! Floats in the vectors are IEEE-754 bit patterns, so every comparison is bit-exact.
use emsim::{data, geom, nav};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::sync::atomic::Ordering;

fn load(name: &str) -> Value {
    let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tools/vectors").join(name);
    let s = std::fs::read_to_string(&p).unwrap_or_else(|e| panic!("{}: {e} (run python tools/gen_geom_vectors.py)", p.display()));
    serde_json::from_str(&s).unwrap()
}
fn f(v: &Value) -> f64 { v.as_f64().unwrap() }
fn bits(v: &Value) -> u64 { v.as_u64().unwrap_or_else(|| panic!("not a u64 bit pattern: {v}")) }
fn b(v: &Value) -> bool { v.as_bool().unwrap() }
fn i(v: &Value) -> i64 { v.as_i64().unwrap() }
fn v3(v: &Value) -> [f64; 3] { [f(&v[0]), f(&v[1]), f(&v[2])] }
fn seg(r: &[Value]) -> [f64; 6] { [f(&r[0]), f(&r[1]), f(&r[2]), f(&r[3]), f(&r[4]), f(&r[5])] }
fn ulist(v: &Value) -> Vec<usize> {
    // Python returns index -1 when no node is found (far off-map points); the Rust port returns `-1 as usize`.
    v.as_array().unwrap_or_else(|| panic!("not a list: {v}")).iter()
        .map(|x| x.as_i64().unwrap_or_else(|| panic!("not an index: {x}")) as usize).collect()
}
fn sha(a: &[f64]) -> String {
    let mut h = Sha256::new();
    for x in a { h.update(x.to_le_bytes()); }
    h.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

struct Tally { name: String, n: usize, bad: usize, shown: usize }
impl Tally {
    fn new(name: &str) -> Self { Tally { name: name.into(), n: 0, bad: 0, shown: 0 } }
    fn check(&mut self, ok: bool, msg: impl FnOnce() -> String) {
        self.n += 1;
        if !ok { self.bad += 1; if self.shown < 3 { self.shown += 1; eprintln!("  MISMATCH {}: {}", self.name, msg()); } }
    }
}

fn check_map(name: &str) -> Vec<Tally> {
    let v = load(&format!("geom_{name}.json"));
    let los = geom::get_los(name);
    let nv = nav::get_nav(name);
    let mut out = Vec::new();
    let mut t = Tally::new("shape");
    t.check(nv.n as i64 == i(&v["n_nodes"]), || format!("n_nodes {} vs {}", nv.n, v["n_nodes"]));
    t.check(los.n_tris() as i64 == i(&v["n_tris"]), || format!("n_tris {} vs {}", los.n_tris(), v["n_tris"]));
    let tabs = los.tables();
    for (k, key) in ["uplanes", "bary", "heights", "bbxy", "tmin", "tmax"].iter().enumerate() {
        let got = sha(&tabs[k]);
        let want = v["tables_sha256"][*key].as_str().unwrap().to_string();
        t.check(got == want, || format!("table {key} sha {got} vs {want}"));
    }
    out.push(t);

    let mut t = Tally::new("linecast");
    for r in v["linecast"].as_array().unwrap() { let r = r.as_array().unwrap(); let s = seg(r);
        let got = los.linecast(s[0], s[1], s[2], s[3], s[4], s[5]);
        t.check(got == b(&r[6]), || format!("{s:?} -> {got}")); }
    out.push(t);

    let mut t = Tally::new("linecast_mu");
    for r in v["linecast_mu"].as_array().unwrap() { let r = r.as_array().unwrap(); let s = seg(r);
        let g = los.linecast_mu(s[0], s[1], s[2], s[3], s[4], s[5], b(&r[6]));
        let ok = g.0 == b(&r[7]) && g.1.to_bits() == bits(&r[8]) && g.2 == i(&r[9]) && g.3 == i(&r[10]);
        t.check(ok, || format!("{s:?} want={} -> {g:?} expected {:?}", r[6], &r[7..])); }
    out.push(t);

    let mut t = Tally::new("linecast_pair");
    for r in v["linecast_pair"].as_array().unwrap() { let r = r.as_array().unwrap(); let s = seg(r);
        let g = los.linecast_pair(s[0], s[1], s[2], s[3], s[4], s[5]);
        let ok = g.0 == b(&r[6]) && g.1.to_bits() == bits(&r[7]) && g.2 == b(&r[8]) && g.3.to_bits() == bits(&r[9])
            && g.4 == i(&r[10]) && g.5 == i(&r[11]) && g.6 == i(&r[12]) && g.7 == i(&r[13]);
        t.check(ok, || format!("{s:?} -> {g:?} expected {:?}", &r[6..])); }
    out.push(t);

    let mut t = Tally::new("tri_blocks");
    for r in v["tri_blocks"].as_array().unwrap() { let r = r.as_array().unwrap(); let k = i(&r[0]) as usize; let s = seg(&r[1..]);
        let g = los.tri_blocks(k, s[0], s[1], s[2], s[3], s[4], s[5]);
        t.check(g == b(&r[7]), || format!("tri {k} {s:?} -> {g}")); }
    out.push(t);

    let mut t = Tally::new("check_sphere");
    for r in v["check_sphere"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = los.check_sphere(f(&r[0]), f(&r[1]), f(&r[2]));
        t.check(g.0 == b(&r[3]) && g.1.to_bits() == bits(&r[4]), || format!("{:?} -> {g:?} expected {} {}", &r[..3], r[3], f64::from_bits(bits(&r[4])))); }
    out.push(t);

    let mut t = Tally::new("clear_between");
    for r in v["clear_between"].as_array().unwrap() { let r = r.as_array().unwrap();
        let e0 = los.n_exact.load(Ordering::SeqCst);
        let g = los.clear_between(i(&r[0]) as usize, i(&r[1]) as usize, &v3(&r[2]), &v3(&r[3]));
        let de = los.n_exact.load(Ordering::SeqCst) - e0;
        t.check(g == b(&r[4]) && de as i64 == i(&r[5]), || format!("{} {} -> {g} (exact +{de}) expected {} +{}", r[0], r[1], r[4], r[5])); }
    out.push(t);

    let mut t = Tally::new("nearest");
    for r in v["nearest"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.nearest(f(&r[0]), f(&r[1]), f(&r[2]));
        t.check(g as i64 == i(&r[3]), || format!("{:?} -> {g} expected {}", &r[..3], r[3])); }
    out.push(t);

    let mut t = Tally::new("nearest2");
    for r in v["nearest2"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.nearest2(f(&r[0]), f(&r[1]), f(&r[2]));
        t.check(g.0 as i64 == i(&r[3]) && g.1.to_bits() == bits(&r[4]) && g.2.to_bits() == bits(&r[5]), || format!("{:?} -> {g:?}", &r[..3])); }
    out.push(t);

    let mut t = Tally::new("nodes_within");
    for r in v["nodes_within"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.nodes_within(f(&r[0]), f(&r[1]), f(&r[2]), f(&r[3]));
        t.check(g == ulist(&r[4]), || format!("{:?} r={} -> {} nodes, expected {}", &r[..3], r[3], g.len(), r[4].as_array().unwrap().len())); }
    out.push(t);

    let mut t = Tally::new("nearest_nodes");
    for r in v["nearest_nodes"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.nearest_nodes(&[f(&r[0]), f(&r[1]), f(&r[2])], f(&r[3]));
        t.check(g == ulist(&r[4]), || format!("{:?} r={} -> {g:?} expected {}", &r[..3], r[3], r[4])); }
    out.push(t);

    let mut t = Tally::new("escape_nodes");
    for r in v["escape_nodes"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.escape_nodes(&v3(&r[0]), f(&r[1]), &v3(&r[2]), f(&r[3]));
        t.check(g == ulist(&r[4]), || format!("cur {} -> {g:?} expected {}", r[0], r[4])); }
    out.push(t);

    let mut t = Tally::new("generate_path");
    for r in v["generate_path"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.generate_path(i(&r[0]) as usize, i(&r[1]) as usize, b(&r[2]), b(&r[3]));
        let want = if r[4].is_null() { None } else { Some(ulist(&r[4])) };
        t.check(g == want, || format!("{} -> {} ao={} af={}: {:?} expected {}", r[0], r[1], r[2], r[3], g.as_ref().map(|p| p.len()), r[4])); }
    out.push(t);

    let mut t = Tally::new("smart_paths");
    for r in v["smart_paths"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.smart_paths(i(&r[0]) as usize, i(&r[1]) as usize, b(&r[2]), b(&r[3]));
        let ok = match (&g, r[4].is_null()) {
            (None, true) => true,
            (Some(sp), false) => {
                let wp: Vec<Vec<usize>> = r[4].as_array().unwrap().iter().map(ulist).collect();
                let wl: Vec<u64> = r[5].as_array().unwrap().iter().map(bits).collect();
                sp.paths().map(|q| q.iter().map(|&x| x as usize).collect::<Vec<_>>()).collect::<Vec<_>>() == wp && sp.lens().iter().map(|x| x.to_bits()).collect::<Vec<_>>() == wl
            }
            _ => false,
        };
        t.check(ok, || format!("{} -> {}: {} paths vs {}", r[0], r[1], g.as_ref().map(|s| s.len()).unwrap_or(0), r[4].as_array().map(|a| a.len()).unwrap_or(0))); }
    out.push(t);

    let mut t = Tally::new("path_length");
    for r in v["path_length"].as_array().unwrap() { let r = r.as_array().unwrap();
        let g = nv.path_length(&ulist(&r[0]));
        t.check(g.to_bits() == bits(&r[1]), || format!("len {} -> {g} expected {}", r[0].as_array().unwrap().len(), f64::from_bits(bits(&r[1])))); }
    out.push(t);
    out
}

#[test]
fn geom_nav_vectors_all_maps() {
    let mut fails = 0;
    for m in data::MAPS {
        let ts = check_map(m);
        let line: Vec<String> = ts.iter().map(|t| if t.bad == 0 { format!("{}:{}", t.name, t.n) } else { format!("{}:{}/{} BAD", t.name, t.bad, t.n) }).collect();
        eprintln!("[{m}] {}", line.join(" "));
        fails += ts.iter().map(|t| t.bad).sum::<usize>();
    }
    assert_eq!(fails, 0, "geom/nav vector mismatches");
}

#[test]
fn data_vectors() {
    let v = load("geom_data.json");
    let mut t = Tally::new("items");
    for r in v["items"].as_array().unwrap() { let r = r.as_array().unwrap(); let id = r[0].as_str().unwrap();
        t.check(data::cost(id) == i(&r[1]) && data::itype(id) == r[2].as_str(), || format!("{id}: {} {:?} expected {} {}", data::cost(id), data::itype(id), r[1], r[2])); }
    let mut g = Tally::new("get_tactics");
    for r in v["get_tactics"].as_array().unwrap() { let r = r.as_array().unwrap();
        let got: Vec<&str> = data::get_tactics(r[0].as_str().unwrap(), i(&r[1]), i(&r[2]), b(&r[3])).iter().map(|t| t["id"].as_str().unwrap()).collect();
        let want: Vec<&str> = r[4].as_array().unwrap().iter().map(|x| x.as_str().unwrap()).collect();
        g.check(got == want, || format!("{:?} -> {} vs {}", &r[..4], got.len(), want.len())); }
    let mut tb = Tally::new("tactic_by_id");
    for r in v["tactic_by_id"].as_array().unwrap() { let r = r.as_array().unwrap(); let id = r[0].as_str().unwrap();
        let got = data::tactic_by_id(id).map(|t| data::tactics().iter().position(|x| std::ptr::eq(x, t)).unwrap() as i64);
        tb.check(got == r[1].as_i64(), || format!("{id} -> {got:?} expected {}", r[1])); }
    for x in [&t, &g, &tb] { eprintln!("{}: {}/{} bad", x.name, x.bad, x.n); }
    assert_eq!(t.bad + g.bad + tb.bad, 0);
}



