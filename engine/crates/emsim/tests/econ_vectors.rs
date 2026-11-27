//! Differential vectors for economy.rs and api.rs (tools/gen_economy_vectors.py, Python reference).
use emsim::api as M;
use emsim::economy as E;
use emsim::rng::NetRandom;
use serde_json::{json, Value};

fn load(name: &str) -> Value {
    let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tools/vectors").join(name);
    let s = std::fs::read_to_string(&p).unwrap_or_else(|e| panic!("{}: {e} (run python tools/gen_economy_vectors.py)", p.display()));
    serde_json::from_str(&s).unwrap()
}
fn i(v: &Value) -> i64 { v.as_i64().unwrap() }
fn b(v: &Value) -> bool { v.as_bool().unwrap() }
fn f(v: &Value) -> f64 { v.as_f64().unwrap() }
fn opt_i(v: &Value) -> Option<i64> { v.as_i64() }
fn players(v: &Value) -> Vec<E::EcoPlayer> { v.as_array().unwrap().iter().map(E::EcoPlayer::from_json).collect() }
fn pjson(p: &[E::EcoPlayer]) -> Value { Value::Array(p.iter().map(|x| x.to_json()).collect()) }

/// First path where two JSON values differ (numbers: same kind and exact value; floats by bits).
fn diff(a: &Value, b: &Value, path: &str) -> Option<String> {
    match (a, b) {
        (Value::Object(x), Value::Object(y)) => {
            for (k, va) in x { match y.get(k) { None => return Some(format!("{path}.{k}: only in rust")), Some(vb) => if let Some(d) = diff(va, vb, &format!("{path}.{k}")) { return Some(d) } } }
            for k in y.keys() { if !x.contains_key(k) { return Some(format!("{path}.{k}: only in python")); } }
            None
        }
        (Value::Array(x), Value::Array(y)) => {
            if x.len() != y.len() { return Some(format!("{path}: len {} vs {}", x.len(), y.len())); }
            x.iter().zip(y).enumerate().find_map(|(k, (va, vb))| diff(va, vb, &format!("{path}[{k}]")))
        }
        (Value::Number(x), Value::Number(y)) => {
            let same = if x.is_f64() || y.is_f64() { x.is_f64() && y.is_f64() && x.as_f64().unwrap().to_bits() == y.as_f64().unwrap().to_bits() } else { x == y };
            if same { None } else { Some(format!("{path}: rust {x} vs python {y}")) }
        }
        _ => if a == b { None } else { Some(format!("{path}: rust {a} vs python {b}")) },
    }
}

struct Tally { name: &'static str, n: usize, bad: usize }
impl Tally {
    fn new(name: &'static str) -> Self { Tally { name, n: 0, bad: 0 } }
    fn ok(&mut self, ok: bool, msg: impl FnOnce() -> String) { self.n += 1; if !ok { self.bad += 1; if self.bad <= 3 { eprintln!("  MISMATCH {} #{}: {}", self.name, self.n - 1, msg()); } } }
    fn json(&mut self, got: &Value, want: &Value) { let d = diff(got, want, ""); self.ok(d.is_none(), || d.unwrap()); }
}
fn report(ts: &[Tally]) -> usize {
    for t in ts { eprintln!("{:<22} {:>5} cases  {}", t.name, t.n, if t.bad == 0 { "ok".to_string() } else { format!("{} BAD", t.bad) }); }
    ts.iter().map(|t| t.bad).sum()
}
fn cmp(a: i64, b: i64) -> i32 { if a < b { -1 } else if a > b { 1 } else { 0 } }

#[test]
fn economy_vectors() {
    let v = load("econ_economy.json");
    let mut ts = Vec::new();
    let mut t = Tally::new("half_number");
    for r in v["half_number"].as_array().unwrap() { let g = E::half_number(i(&r[0])); t.ok(g == i(&r[1]), || format!("{} -> {g}", r[0])); } ts.push(t);
    let mut t = Tally::new("is_decisive_round");
    for r in v["is_decisive_round"].as_array().unwrap() { let g = E::is_decisive_round(i(&r[0]), i(&r[1]), i(&r[2]), b(&r[3])); t.ok(g == i(&r[4]), || format!("{r} -> {g}")); } ts.push(t);
    let mut t = Tally::new("is_map_finished");
    for r in v["is_map_finished"].as_array().unwrap() { let g = E::is_map_finished(i(&r[0]), i(&r[1]), i(&r[2])); t.ok(g == b(&r[3]), || format!("{r} -> {g}")); } ts.push(t);

    let mut t = Tally::new("settle_round");
    for c in v["settle_round"].as_array().unwrap() {
        let (mut att, mut dfn) = (E::EcoTeam::from_json(&c["att"]), E::EcoTeam::from_json(&c["dfn"]));
        E::settle_round(&mut att, &mut dfn, &players(&c["last_att"]), &players(&c["last_def"]), opt_i(&c["last_result"]), i(&c["played"]), f(&c["rA"]), f(&c["rD"]));
        t.json(&json!([att.to_json(), dfn.to_json()]), &json!([c["out_att"], c["out_dfn"]]));
    } ts.push(t);

    let mut t = Tally::new("half_reset");
    for c in v["half_reset"].as_array().unwrap() {
        let (mut att, mut dfn) = (E::EcoTeam::from_json(&c["att"]), E::EcoTeam::from_json(&c["dfn"]));
        E::half_reset(&mut att, &mut dfn, i(&c["played"]));
        t.json(&json!([att.to_json(), dfn.to_json()]), &json!([c["out_att"], c["out_dfn"]]));
    } ts.push(t);

    let mut t = Tally::new("recommend");
    for c in v["recommend"].as_array().unwrap() {
        let g = E::recommend(&E::EcoTeam::from_json(&c["team"]), i(&c["k"]), i(&c["played"]), opt_i(&c["last_result"]));
        t.ok(g == i(&c["out"]), || format!("-> {g} expected {}", c["out"]));
    } ts.push(t);

    let mut t = Tally::new("default_config");
    for c in v["default_config"].as_array().unwrap() {
        let tac = if c["tac"].is_null() { None } else { Some(&c["tac"]) };
        let g = E::default_config(i(&c["side"]), i(&c["bt"]), b(&c["decisive"]), b(&c["nuke_dust"]), tac);
        t.json(&g.to_json(), &c["out"]);
    } ts.push(t);

    let mut t = Tally::new("setup_buy_queue");
    let mut tx = Tally::new("setup+execute_buys");
    for c in v["setup_buy_queue"].as_array().unwrap() {
        let mut t0 = players(&c["teams"][0]); let mut t1 = players(&c["teams"][1]);
        let cfgs: Vec<E::BuyConfig> = c["cfgs"].as_array().unwrap().iter().map(E::BuyConfig::from_json).collect();
        let tac = |k: usize| if c["tactics"][k].is_null() { None } else { Some(&c["tactics"][k]) };
        let mut rng = NetRandom::new(i(&c["seed"]));
        E::setup_buy_queue([&mut t0[..], &mut t1[..]], [i(&c["buy_types"][0]), i(&c["buy_types"][1])],
            [b(&c["configs_null"][0]), b(&c["configs_null"][1])], [&cfgs[0], &cfgs[1]], &mut rng,
            b(&c["second_round"]), b(&c["nuke_dust"]), c["prev_winner"].as_u64().map(|x| x as usize),
            c["player_team"].as_u64().map(|x| x as usize), [tac(0), tac(1)]);
        let after: Vec<i64> = (0..5).map(|_| rng.next(0, 1_000_000)).collect();
        t.json(&json!({"out": [pjson(&t0), pjson(&t1)], "rng_after": after}), &json!({"out": c["out"], "rng_after": c["rng_after"]}));
        E::execute_buys(&mut t0); E::execute_buys(&mut t1);
        tx.json(&json!([pjson(&t0), pjson(&t1)]), &c["out_exec"]);
    } ts.push(t); ts.push(tx);

    let mut t = Tally::new("execute_buys");
    for c in v["execute_buys"].as_array().unwrap() { let mut p = players(&c["players"]); E::execute_buys(&mut p); t.json(&pjson(&p), &c["out"]); } ts.push(t);

    let mut t = Tally::new("sort_items");
    for r in v["sort_items"].as_array().unwrap() {
        let inp: Vec<String> = r[0].as_array().unwrap().iter().map(|x| x.as_str().unwrap().to_string()).collect();
        t.json(&json!(E::sort_items(&inp)), &r[1]);
    } ts.push(t);

    let mut t = Tally::new("sort_unstable");
    for c in v["sort_unstable"].as_array().unwrap() {
        let keys: Vec<i64> = c["keys"].as_array().unwrap().iter().map(i).collect();
        let mut lst: Vec<usize> = c["in"].as_array().unwrap().iter().map(|x| x.as_u64().unwrap() as usize).collect();
        E::sort_unstable(&mut lst, |a, b| cmp(keys[a], keys[b]));
        t.json(&json!(lst), &c["out"]);
    } ts.push(t);
    assert_eq!(report(&ts), 0, "economy vector mismatches");
}

#[test]
fn api_vectors() {
    let v = load("econ_api.json");
    let mut ts = Vec::new();
    let mut t = Tally::new("skills");
    for c in v["skills"].as_array().unwrap() {
        let attrs = if c["attrs"].is_null() { None } else { Some(&c["attrs"]) };
        t.json(&M::skills(attrs, f(&c["mult"])).to_json(), &c["out"]);
    } ts.push(t);
    let mut t = Tally::new("status_mult");
    for r in v["status_mult"].as_array().unwrap() { let g = M::status_mult(&r[0], &r[1]); t.json(&json!(g), &r[2]); } ts.push(t);
    let mut t = Tally::new("effective_attributes");
    for c in v["effective_attributes"].as_array().unwrap() { t.json(&M::effective_attributes(&c["attrs"], f(&c["perf"])), &c["out"]); } ts.push(t);
    let mut t = Tally::new("new_player");
    for c in v["new_player"].as_array().unwrap() { let a = &c["args"];
        let g = M::new_player(a["pid"].as_str().unwrap(), a["nick"].as_str().unwrap(), &a["attributes"], a["role"].as_str(),
            a["secondary_role"].as_str(), b(&a["is_igl"]), &a["mental_status"], &a["physical_status"]);
        t.json(&g, &c["out"]);
    } ts.push(t);
    let mut t = Tally::new("new_match");
    for c in v["new_match"].as_array().unwrap() { let a = &c["args"];
        let g = M::new_match(a["map_name"].as_str().unwrap(), &a["teams"], a["seed"].as_str().unwrap(), i(&a["first_attack"]),
            [f(&a["home_mult"][0]), f(&a["home_mult"][1])], [f(&a["map_mastery"][0]), f(&a["map_mastery"][1])], &a["rules"]);
        match (g, c["out"].get("error").is_some()) {
            (Ok(s), false) => t.json(&s, &c["out"]),
            (Err(_), true) => t.ok(true, String::new),
            (Ok(_), true) => t.ok(false, || "rust Ok, python ValueError".into()),
            (Err(e), false) => t.ok(false, || format!("rust Err({e}), python Ok")),
        }
    } ts.push(t);
    let mut t = Tally::new("round_rngs");
    for c in v["round_rngs"].as_array().unwrap() {
        let (mut a, mut bb) = M::round_rngs(&c["state"], i(&c["r"]));
        let mut sim: Vec<Value> = (0..5).map(|_| json!(a.next(0, 10_000_000))).collect();
        sim.push(json!(a.range_f(0.03, 0.12)));
        let ui: Vec<Value> = (0..5).map(|_| json!(bb.f())).collect();
        t.json(&json!({"sim": sim, "ui": ui}), &json!({"sim": c["sim"], "ui": c["ui"]}));
    } ts.push(t);
    let mut t = Tally::new("attack_team_for_round");
    for r in v["attack_team_for_round"].as_array().unwrap() { let g = M::attack_team_for_round(&json!({"first_attack": r[0]}), i(&r[1])); t.ok(g == i(&r[2]), || format!("{r} -> {g}")); } ts.push(t);
    let mut t = Tally::new("summary");
    for c in v["summary"].as_array().unwrap() { t.json(&M::summary(&c["state"]), &c["out"]); } ts.push(t);
    let mut t = Tally::new("update_stats");
    for c in v["update_stats"].as_array().unwrap() {
        let mut st = json!({"stats": c["stats"].clone()});
        M::update_stats(&mut st, c["events"].as_array().unwrap(), i(&c["winner"]), i(&c["att_i"]));
        t.json(&st["stats"], &c["out"]);
    } ts.push(t);
    let lay = load("econ_layout.json");
    let mut t = Tally::new("map_layout");
    for (m, want) in lay.as_object().unwrap() { t.json(&M::map_layout(m).unwrap(), want); } ts.push(t);
    assert_eq!(report(&ts), 0, "api vector mismatches");
}
