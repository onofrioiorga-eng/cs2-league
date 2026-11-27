//! Human-manager automation using public results and each team's own observations.
use anyhow::{ensure, Context, Result};
use emsim::{data, py};
use once_cell::sync::Lazy;
use pyrand::Random;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, Mutex};

const EWMA: f64 = 0.35;
// The measured priors and CT deployments are part of the coach's model.
static MODEL: Lazy<Value> = Lazy::new(|| {
    serde_json::from_str(include_str!("../../../data/plugin/smart_coach.json"))
        .expect("invalid coach priors")
});
fn arr(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn num(v: &Value) -> f64 {
    v.as_f64().unwrap_or_default()
}
fn n(v: &Value) -> i64 {
    v.as_i64().unwrap_or_default()
}
fn s(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}
fn team(v: &Value) -> Option<i64> {
    v.as_str()?.split(':').next()?.parse().ok()
}
fn inc(v: &mut Value, i: i64) {
    *v = json!(n(v) + i);
}
fn ewma(v: &mut Value, next: f64) {
    *v = json!((1.0 - EWMA) * num(v) + EWMA * next);
}
fn half(r: i64) -> i64 {
    if r <= 24 {
        (r - 1).div_euclid(12)
    } else {
        2 + (r - 25) / 3
    }
}

#[derive(Clone, Copy)]
struct Feature {
    attack: bool,
    zero: bool,
    wa: f64,
    full_only: bool,
}
type Features = BTreeMap<String, Feature>;
// Relative opening preferences measured at 12 s, conditional on five alive and both sides on rifles.
static OPENING_BIAS: Lazy<HashMap<String, f64>> = Lazy::new(|| {
    serde_json::from_str(include_str!("../../../data/emsim/pool_opening_bias.json"))
        .expect("invalid opening preferences")
});
// Paired simulated gun rounds with a fixed opposing order and economy.
static DEFENCE_BIAS: Lazy<HashMap<String, f64>> = Lazy::new(|| {
    serde_json::from_str(include_str!("../../../data/emsim/pool_defence_bias.json"))
        .expect("invalid defence preferences")
});
static FEATURES: Lazy<Mutex<HashMap<String, Arc<Features>>>> = Lazy::new(Default::default);
fn features(map: &str) -> Arc<Features> {
    let mut cache = FEATURES.lock().unwrap();
    cache
        .entry(map.to_owned())
        .or_insert_with(|| {
            let mj = data::map_json(map);
            let centers = ["A", "B"].map(|z| {
                let points: Vec<_> = arr(&mj["tactical"]["T"])
                    .iter()
                    .filter(|p| p["alert"] == "PlantSite" && p["site"] == z)
                    .collect();
                let avg = |i: usize| {
                    points.iter().map(|p| num(&p["p"][i])).sum::<f64>() / points.len() as f64
                };
                [avg(0), avg(1)]
            });
            let mut out = Features::new();
            for t in data::tactics().iter().filter(|t| t["map"] == map) {
                let early = arr(&t["earlyTimingRules"]);
                let mid = arr(&t["midTimingRules"]);
                let late = arr(&t["lateTimingRules"]);
                let start = arr(&t["startPoints"]);
                let contains = |k: &str| start.iter().any(|v| v == k);
                let share = |rows: &[Value], keys: &[&str]| {
                    rows.iter().filter(|v| keys.contains(&s(v))).count() as f64
                        / rows.len().max(1) as f64
                };
                let attack = t["teamSide"] == 0;
                let wa = if attack {
                    let ra = share(early, &["early_t_rushA"]);
                    let rb = share(early, &["early_t_rushB"]);
                    let qa = share(mid, &["mid_t_splitA", "mid_t_fakeA"]);
                    let qb = share(mid, &["mid_t_splitB", "mid_t_fakeB"]);
                    let mut la = if late.is_empty() {
                        0.5
                    } else {
                        late.iter()
                            .map(|r| match s(r) {
                                "late_t_engageA" => 1.0,
                                "late_t_engageB" => 0.0,
                                _ => 0.5,
                            })
                            .sum::<f64>()
                            / late.len() as f64
                    };
                    if contains("toA") && !contains("toB") {
                        la = 0.5 * la + 0.5;
                    } else if contains("toB") && !contains("toA") {
                        la *= 0.5;
                    }
                    ra + (1.0 - ra - rb) * (qa + (1.0 - qa - qb) * la)
                } else {
                    let (mut na, mut nb) = (0.0, 0.0);
                    let custom = arr(&t["customStartPoints"]);
                    if contains("customStart") && !custom.is_empty() {
                        for p in custom {
                            let [a, b] =
                                centers.map(|c| (num(&p[0]) - c[0]).hypot(num(&p[1]) - c[1]));
                            let lean = (b - a) / (a + b).max(1e-6);
                            na += f64::from(lean > 0.25);
                            nb += f64::from(lean < -0.25);
                        }
                    } else {
                        na = 5.0 * f64::from(contains("toA"));
                        nb = 5.0 * f64::from(contains("toB"));
                    }
                    let wa = (na + 0.5) / (na + nb + 1.0);
                    let sa = share(mid, &["mid_ct_stackA"]);
                    let sb = share(mid, &["mid_ct_stackB"]);
                    wa * (1.0 - sa - sb) + sa
                };
                let zero = arr(&t["basicRules"])
                    .iter()
                    .any(|v| s(v).ends_with("_zeroBuy"));
                out.insert(
                    s(&t["id"]).into(),
                    Feature {
                        attack,
                        zero,
                        wa: py::round_n(wa, 3),
                        full_only: false,
                    },
                );
            }
            for t in data::demo_tactics().iter().filter(|t| t["map"] == map) {
                let routes = arr(&t["demoOpening"]["routes"]);
                // Mid and uncommitted lanes count equally towards either site.
                let wa = routes.iter().map(|r| match s(&r["lane"]) {
                    "A" | "P" | "R" => 1.0,
                    "B" => 0.0,
                    _ => 0.5,
                }).sum::<f64>() / routes.len().max(1) as f64;
                out.insert(s(&t["id"]).into(), Feature {
                    attack: t["teamSide"] == 0, zero: false, wa, full_only: true,
                });
            }
            Arc::new(out)
        })
        .clone()
}

pub fn new_memory(team: usize, map: &str, seed: &str) -> Value {
    json!({"v":1,"coach":1,"team":team,"map":map,"seed":seed,"rounds":0,"arms":{},"site":{"T":{"A":[0,0],"B":[0,0]},"CT":{"A":[0,0],"B":[0,0]}},"opp_ct":{"def_A":2.0,"def_B":2.0,"n_A":0,"n_B":0},"opp_t":{"pA":0.5,"rush":0.3,"n":0},"deaths":{"T":{"A":0,"B":0,"mid":0},"CT":{"A":0,"B":0,"mid":0}},"opp_econ":{"money":800.0,"lb":1,"equip":0.0,"last_class":"pistol"},"recent":[],"pending":null})
}
pub fn predict_opp_buy(m: &Value, v: &Value) -> &'static str {
    let o = &m["opp_econ"];
    let total = 5.0 * num(&o["money"]) + num(&o["equip"]);
    if v["pistol"] == true {
        "pistol"
    } else if (v["half_start"] == true && n(&v["round"]) > 24) || total >= 25000.0 {
        "gun"
    } else if total >= 17500.0 {
        "semi"
    } else if v["half_last"] == true || v["decisive_opp"] == true {
        "force"
    } else if total >= 15000.0 && v["last_won"] == false {
        "semi"
    } else {
        "eco"
    }
}
fn weapon_class(w: &str) -> i64 {
    let it = &data::items()[w];
    if w == "awp"
        || matches!(s(&it["type"]), "Rifle" | "Scoped")
            && n(&it["cost"]) >= 1700
            && !matches!(w, "negev" | "m249" | "ssg08")
    {
        2
    } else if matches!(s(&it["type"]), "Rifle" | "Scoped") {
        1
    } else {
        0
    }
}
fn update_opp_econ(m: &mut Value, obs: &Value) {
    let me = n(&obs["team"]);
    let opp_t = obs["side"] == "CT";
    let kills = arr(&obs["kills"]);
    let mut best: HashMap<&str, i64> = HashMap::new();
    for (row, key) in kills
        .iter()
        .filter(|k| team(&k["actor"]).is_some_and(|t| t != me))
        .map(|x| (x, "actor"))
        .chain(arr(&obs["seen"]).iter().map(|x| (x, "aid")))
    {
        let b = best.entry(s(&row[key])).or_default();
        *b = (*b).max(weapon_class(s(&row["weapon"])));
    }
    let guns = best.values().filter(|&&b| b == 2).count();
    let smgs = best.values().filter(|&&b| b == 1).count();
    let cls = if matches!(n(&obs["round"]), 1 | 13) {
        "pistol"
    } else if guns as f64 >= (0.6 * best.len().max(1) as f64).max(2.0) {
        "gun"
    } else if guns + smgs >= 2 {
        "force"
    } else {
        "eco"
    };
    let oe = &mut m["opp_econ"];
    let mut cash = num(&oe["money"]);
    let carried = num(&oe["equip"]) / 5.0;
    cash -= match cls {
        "pistol" => cash.min(650.0),
        "gun" => cash.min(((if opp_t { 4300.0 } else { 4800.0 }) - carried).max(0.0)),
        "force" => (cash - 300.0).max(0.0),
        _ => (cash - 1650.0).clamp(0.0, 700.0),
    };
    for k in kills.iter().filter(|k| {
        team(&k["actor"]).is_some_and(|t| t != me)
            && team(&k["target"]) == Some(me)
            && k["post"] != true
    }) {
        cash += num(&data::items()[s(&k["weapon"])]["bonus"]) / 5.0;
    }
    if !obs["plant"].is_null() && opp_t {
        cash += 60.0;
    }
    if !obs["defuse_t"].is_null() && !opp_t {
        cash += 60.0;
    }
    let res = s(&obs["result"]);
    let alive = num(&obs["alive_end"][1]);
    let dead_t = 5.0 - num(&obs["alive_end"][usize::from(opp_t)]);
    let lb = n(&oe["lb"]);
    if obs["won"] != true {
        let result_bonus = if (opp_t
            && matches!(res, "BombExploded" | "AttackKilledAllBombExploaded"))
            || res == "BombDefused"
        {
            250.0
        } else {
            0.0
        };
        cash += 3250.0 + result_bonus + if opp_t { 0.0 } else { 50.0 * dead_t };
        oe["lb"] = json!((lb - 1).max(0));
    } else {
        let mut bonus = 1400.0 + 500.0 * lb as f64;
        if res == "BombDefused" && opp_t {
            bonus += 600.0;
        }
        if res == "TimeUp" && opp_t {
            bonus *= (5.0 - alive) / 5.0;
        }
        cash += bonus + if opp_t { 0.0 } else { 50.0 * dead_t };
        oe["lb"] = json!((lb + 1).min(4));
    }
    oe["money"] = json!(cash.clamp(0.0, 16000.0));
    oe["equip"] = json!(
        alive
            * match cls {
                "gun" => 3700.0,
                "force" => 2000.0,
                "eco" => 600.0,
                _ => 400.0,
            }
    );
    oe["last_class"] = json!(cls);
}
fn target(obs: &Value) -> Option<&str> {
    if let Some(site) = obs["plant"]["site"].as_str() {
        return Some(site);
    }
    let mut score = [0.0, 0.0];
    for (key, weight) in [("seen", 1.0), ("heard", 0.5), ("deaths", 1.0)] {
        for r in arr(&obs[key]) {
            let z = r["kzone"].as_str().or(r["zone"].as_str());
            match z {
                Some("A") => score[0] += weight,
                Some("B") => score[1] += weight,
                _ => {}
            }
        }
    }
    if score[0] > score[1] {
        Some("A")
    } else if score[1] > score[0] {
        Some("B")
    } else {
        None
    }
}
fn tally(v: &mut Value, won: bool) {
    if !v.is_array() {
        *v = json!([0, 0]);
    }
    inc(&mut v[0], i64::from(won));
    inc(&mut v[1], 1);
}
pub fn observe(m: &mut Value, obs: &Value) -> Result<()> {
    ensure!(obs["team"] == m["team"], "observation of another team");
    let side = s(&obs["side"]);
    let won = obs["won"] == true;
    let tid = m["pending"]["tactic_id"]
        .as_str()
        .or(obs["own"]["tactic"].as_str())
        .unwrap_or("")
        .to_owned();
    if !tid.is_empty() {
        tally(&mut m["arms"][&tid], won);
    }
    let feats = features(s(&m["map"]));
    let site = if side == "CT" {
        target(obs)
    } else {
        obs["plant"]["site"].as_str().or_else(|| {
            feats.get(&tid).and_then(|f| {
                if f.wa >= 0.65 {
                    Some("A")
                } else if f.wa <= 0.35 {
                    Some("B")
                } else {
                    None
                }
            })
        })
    };
    if let Some(z @ ("A" | "B")) = site {
        tally(&mut m["site"][side][z], won);
    }
    for d in arr(&obs["deaths"]) {
        inc(&mut m["deaths"][side][s(&d["zone"])], 1);
    }
    if side == "T" {
        let stop = obs["plant"]["t"].as_f64().unwrap_or(num(&obs["duration"]));
        for z in ["A", "B"] {
            if !obs["own"]["zones"][z].as_f64().is_some_and(|t| t <= stop) {
                continue;
            }
            let relevant = |r: &&Value| r["zone"] == z && num(&r["t"]) <= stop;
            let seen: HashSet<_> = arr(&obs["seen"])
                .iter()
                .filter(relevant)
                .filter_map(|r| r["aid"].as_str())
                .chain(
                    arr(&obs["deaths"])
                        .iter()
                        .filter(relevant)
                        .filter_map(|r| r["killer"].as_str()),
                )
                .collect();
            let heard = arr(&obs["heard"]).iter().filter(relevant).count() > 0;
            let ct = &mut m["opp_ct"];
            ewma(
                &mut ct[format!("def_{z}")],
                seen.len().max(usize::from(heard)) as f64,
            );
            inc(&mut ct[format!("n_{z}")], 1);
        }
    } else {
        let ot = &mut m["opp_t"];
        if let Some(z @ ("A" | "B")) = site {
            ewma(&mut ot["pA"], f64::from(z == "A"));
            inc(&mut ot["n"], 1);
        }
        let first = arr(&obs["seen"])
            .iter()
            .chain(arr(&obs["heard"]))
            .filter(|r| matches!(s(&r["zone"]), "A" | "B"))
            .map(|r| num(&r["t"]))
            .chain(obs["plant"]["t"].as_f64())
            .min_by(f64::total_cmp);
        if let Some(t) = first {
            ewma(&mut ot["rush"], f64::from(t < 25.0));
        }
    }
    update_opp_econ(m, obs);
    if side == "CT"
        && matches!(s(&m["map"]), "anubis" | "dust")
        && m["opp_econ"]["last_class"] == "gun"
    {
        if let Some(z @ ("A" | "B")) = site {
            if m["lean"].is_null() {
                m["lean"] = json!([]);
            }
            m["lean"]
                .as_array_mut()
                .unwrap()
                .push(json!([half(n(&obs["round"])), z]));
        }
    }
    if !tid.is_empty() {
        let r = m["recent"]
            .as_array_mut()
            .context("invalid recent coach tactics")?;
        r.push(json!(tid));
        if r.len() > 6 {
            r.remove(0);
        }
    }
    inc(&mut m["rounds"], 1);
    m["pending"] = Value::Null;
    Ok(())
}
fn buy_decision(m: &Value, v: &Value) -> (&'static str, bool, &'static str) {
    let money = n(&v["team_money"]);
    let equip = n(&v["equip_value"]);
    let total = money + equip;
    let opp = predict_opp_buy(m, v);
    if v["pistol"] == true {
        return ("Pistol", false, "手枪局");
    }
    if v["overtime"] == true && v["half_start"] == true {
        return ("FullBuy", false, "加时开局全装");
    }
    if total >= 25000 {
        return ("FullBuy", false, "资金充足全装");
    }
    if v["decisive_me"] == true || v["half_last"] == true {
        return (
            if total >= 20000 { "FullBuy" } else { "Force" },
            false,
            "决胜/半场末回合，全力起",
        );
    }
    if total >= 17500 {
        if opp == "eco" {
            return ("SemiBuy", false, "对手经济局，半起反经济");
        }
        return (
            if v["recommended"] == "FullBuy" {
                "FullBuy"
            } else {
                "SemiBuy"
            },
            false,
            "原版推荐",
        );
    }
    let lb = v["lose_bonus"]
        .as_i64()
        .or(v["lose_bonus_paid"].as_i64())
        .unwrap_or(1);
    let next_loss = 5 * (1400 + 500 * lb.clamp(0, 4));
    if opp == "eco" && money >= 9000 {
        return ("Force", false, "双方都穷，对手经济局时强起");
    }
    if total >= 15000 && v["last_won"] == true {
        return ("SemiBuy", false, "赢下上回合，补半起");
    }
    let kept = money.min(8250);
    let eco = kept as f64 + 0.6 * (money - kept) as f64;
    if eco + (equip + next_loss) as f64 >= 25000.0 {
        return ("Eco", false, "经济局，下回合可全装");
    }
    if total + next_loss >= 25000 {
        return ("Eco", true, "保枪（全队不买）以保证下回合全装");
    }
    if n(&v["score"][1]) >= 11 && n(&v["score"][0]) < n(&v["score"][1]) {
        return ("Force", false, "对手临近赛点，强起");
    }
    ("Eco", false, "经济局")
}
fn choose(
    m: &Value,
    v: &Value,
    buy: &str,
    hard: bool,
    rng: &mut Random,
) -> (Option<String>, Option<f64>, Option<f64>) {
    let map = s(&m["map"]);
    let side = s(&v["side"]);
    let attack = side == "T";
    let feats = features(map);
    let mut cands: Vec<_> = feats
        .iter()
        .filter(|(_, f)| f.attack == attack && f.zero == hard && (!f.full_only || buy == "FullBuy"))
        .collect();
    if !attack && matches!(buy, "FullBuy" | "SemiBuy") {
        let mut keep: Vec<_> = cands
            .iter()
            .copied()
            .filter(|(id, _)| {
                !arr(&MODEL["ct_stack_tactics"])
                    .iter()
                    .any(|r| s(r) == id.as_str())
            })
            .collect();
        if !keep.is_empty() {
            cands = keep;
        }
        if matches!(map, "anubis" | "dust") {
            let h = half(n(&v["round"]));
            let hist: Vec<_> = arr(&m["lean"])
                .iter()
                .filter(|r| r[0] == h)
                .map(|r| s(&r[1]))
                .collect();
            if hist.len() >= 3 {
                for (i, z) in ["A", "B"].into_iter().enumerate() {
                    if hist.iter().filter(|&&k| k == z).count() as f64
                        >= 2.0 / 3.0 * hist.len() as f64
                    {
                        keep = cands
                            .iter()
                            .copied()
                            .filter(|(id, _)| n(&MODEL["ct_lean_table"][map][id.as_str()][i]) >= 2)
                            .collect();
                        if !keep.is_empty() {
                            cands = keep;
                        }
                        break;
                    }
                }
            }
        }
    }
    let bucket = match buy {
        "Pistol" => "pistol",
        "FullBuy" | "SemiBuy" => "gun",
        _ => "low",
    };
    let prior = &MODEL["tactic_prior"][map][side][bucket];
    let rate = |z: &str| {
        let x = &m["site"][side][z];
        (num(&x[0]) + 2.0) / (num(&x[1]) + 4.0)
    };
    let own = (2.0 * (rate("A") - rate("B"))).clamp(-1.0, 1.0);
    let pref = if attack {
        ((num(&m["opp_ct"]["def_B"]) - num(&m["opp_ct"]["def_A"])) / 2.0).clamp(-1.0, 1.0)
    } else {
        2.0 * (num(&m["opp_t"]["pA"]) - 0.5) * (num(&m["opp_t"]["n"]) / 3.0).min(1.0)
    };
    let mut best = -1.0;
    let mut result = (None, None, None);
    let profiled = v["pool_teamplay"] == true;
    let rifle_opening = profiled && buy == "FullBuy" && predict_opp_buy(m, v) == "gun";
    let gun_defence = profiled && !attack && matches!(buy, "FullBuy" | "SemiBuy");
    for (id, f) in cands {
        let lean = 2.0 * (f.wa - 0.5);
        let bonus = 0.06 * lean * pref
            + if attack {
                0.03 * lean * own
            } else {
                -0.03 * lean * own
            };
        let rep = arr(&m["recent"])
            .iter()
            .rev()
            .take_while(|v| s(v) == id)
            .count() as f64;
        let opening = if rifle_opening {
            OPENING_BIAS.get(id.as_str()).copied().unwrap_or(0.0)
        } else { 0.0 };
        let defence = if gun_defence {
            DEFENCE_BIAS.get(id.as_str()).copied().unwrap_or(0.0)
        } else { 0.0 };
        let mu = (0.5 + num(&prior[id][0]) + bonus + opening + defence - 0.015 * rep).clamp(0.05, 0.95);
        let arm = &m["arms"][id];
        let w = num(&arm[0]);
        let plays = num(&arm[1]);
        let val = rng.betavariate(1.0 + 60.0 * mu + w, 1.0 + 60.0 * (1.0 - mu) + (plays - w));
        if val > best {
            best = val;
            result = (Some(id.clone()), Some(f.wa), Some(py::round_n(mu, 3)));
        }
    }
    result
}
pub fn decide(m: &mut Value, v: &Value) -> Result<Value> {
    ensure!(m["team"] == v["team"], "view of another team");
    let rnd = n(&v["round"]);
    if v["half_start"] == true {
        m["opp_econ"] = json!({"money":if rnd<=24 {800.0}else{10000.0},"lb":1,"equip":0.0,"last_class":"pistol"});
    }
    let hash = Sha256::digest(format!(
        "coach|{}|{}|{}|{rnd}|decide",
        s(&m["seed"]),
        s(&m["map"]),
        n(&m["team"])
    ));
    let mut rng = Random::from_int_bytes_be(&hash[..8]);
    let (buy, hard, reason) = buy_decision(m, v);
    let (tid, lean, mu) = choose(m, v, buy, hard, &mut rng);
    let decision = json!({"buy":buy,"tactic_id":tid,"hard_save":hard,"reason":{"buy":reason,"opp_buy":predict_opp_buy(m,v),"site_lean":lean,"mu":mu,"opp_ct":m["opp_ct"],"opp_t":m["opp_t"]}});
    m["pending"] = json!({"round":rnd,"tactic_id":tid,"buy":buy});
    Ok(decision)
}
pub fn explain(dec: &Value, tactic_name: &str) -> String {
    let buy = match s(&dec["buy"]) {
        "Pistol" => "手枪局",
        "FullBuy" => "全装",
        "SemiBuy" => "半起",
        "Force" => "强起",
        "Eco" => "经济局",
        other => other,
    };
    let reason = &dec["reason"];
    let opp = match s(&reason["opp_buy"]) {
        "pistol" => "手枪局",
        "gun" => "长枪局",
        "semi" => "半起",
        "force" => "强起",
        "eco" => "经济局",
        _ => "未知",
    };
    let lean = match reason["site_lean"].as_f64() {
        None => "",
        Some(w) if w >= 0.65 => "，偏 A",
        Some(w) if w <= 0.35 => "，偏 B",
        _ => "，两点兼顾",
    };
    format!(
        "智能托管：{buy}（{}；估计对手{opp}），战术 {tactic_name}{lean}。",
        s(&reason["buy"])
    )
}
