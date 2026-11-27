//! Views a manager may use before and after a round.
use emsim::{
    api, data, economy as e, geom, nav, py,
    sim::{
        consts::{SMOKE_R, VDZ},
        player::pyidx,
    },
};
use pyrand::Random;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    sync::Arc,
};

const FRAME_DT: f64 = 0.25;
fn arr(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn num(v: &Value) -> f64 {
    v.as_f64().unwrap_or_default()
}
fn team(v: &Value) -> Option<usize> {
    v.as_str()?.split(':').next()?.parse().ok()
}
fn truth(v: &Value) -> bool {
    e::truthy(v)
}
fn push(v: &mut Value, x: Value) {
    v.as_array_mut().unwrap().push(x);
}
fn public_event(e: &Value, keys: &[&str], t: f64) -> Value {
    let mut v = json!({"t":py::round_n(t,2)});
    for &k in keys {
        v[k] = e[k].clone();
    }
    v
}
pub fn pre_round_view(s: &Value, team: usize) -> Value {
    let played = s["round"].as_i64().unwrap_or(0);
    let r = played + 1;
    let att = api::attack_team_for_round(s, r) as usize;
    let side = i64::from(team != att);
    let score = &s["score"];
    let half_start = e::half_number(r) != -1;
    let pistol = half_start && r <= 2 * e::H;
    let dec = e::is_decisive_round(
        played,
        score[0].as_i64().unwrap_or(0),
        score[1].as_i64().unwrap_or(0),
        att == 0,
    );
    let ours = if side == 0 {
        e::FOR_ATTACK
    } else {
        e::FOR_DEFENCE
    };
    let theirs = if side == 0 {
        e::FOR_DEFENCE
    } else {
        e::FOR_ATTACK
    };
    let last = s["last_result"].as_i64();
    let result = s["last_result_name"]
        .as_str()
        .or_else(|| last.and_then(|i| api::RESULT_NAMES.get(i as usize).copied()));
    let mut v = json!({"v":1,"team":team,"map":s["map"],"round":r,"side":if side==0 {"T"}else{"CT"},"score":[score[team],score[1-team]],"half_rounds":e::H,"last_result":result,"last_won":s["last_winner"].as_u64().map(|x| x as usize==team),"pistol":pistol,"half_start":half_start,"half_last":e::half_number(r+1)!=-1,"overtime":r>2*e::H,"decisive_me":dec==ours||dec==e::FOR_BOTH,"decisive_opp":dec==theirs||dec==e::FOR_BOTH});
    if s["rules"]["tactics"] == "mod"
        && s["rules"]["mod_on"].as_array().is_some_and(|v| v.iter().any(|x| x == "pool_teamplay"))
        && emsim::map_profile::profile(s["map"].as_str().unwrap_or("")).is_some()
    {
        v["pool_teamplay"] = json!(true);
    }
    if !s["winner"].is_null() {
        v["finished"] = json!(true);
        return v;
    }
    let econ = |i: usize| {
        let mut t = s["tstate"][i].clone();
        t["players"] = s["pstate"][i].clone();
        e::EcoTeam::from_json(&t)
    };
    let mut a = econ(att);
    let mut d = econ(1 - att);
    let paid = if half_start {
        1
    } else if side == 0 {
        a.lose_bonus
    } else {
        d.lose_bonus
    };
    if half_start {
        e::half_reset(&mut a, &mut d, played);
    } else {
        let pa = a.players.clone();
        let pd = d.players.clone();
        e::settle_round(&mut a, &mut d, &pa, &pd, last, played, 0.075, 0.09);
    }
    let mine = if side == 0 { &a } else { &d };
    v["players"]=Value::Array(mine.players.iter().enumerate().map(|(j,p)|json!({"aid":format!("{team}:{j}"),"money":p.money,"weapon":p.weapon,"pistol":p.pistol,"items":p.items,"armor":p.armor})).collect());
    v["team_money"] = json!(mine.players.iter().map(|p| p.money).sum::<i64>());
    v["equip_value"] = json!(mine.players.iter().map(e::equip_value).sum::<i64>());
    v["lose_bonus"] = json!(mine.lose_bonus);
    v["lose_bonus_paid"] = json!(paid);
    let rec = if pistol {
        "Pistol"
    } else {
        e::BT_NAMES[e::recommend(mine, side, played, last) as usize]
    };
    v["recommended"] = json!(rec);
    v["recommended_ai"] = json!(if rec == "Eco" && v["decisive_me"] == true {
        "Force"
    } else {
        rec
    });
    v
}

#[derive(Clone, Copy)]
struct Sample {
    x: f64,
    y: f64,
    z: f64,
    node: usize,
    hp: f64,
}
struct MapGeo {
    tr: api::Transform,
    nav: Arc<nav::Nav>,
    los: Arc<geom::Los>,
    sites: Vec<(String, [f64; 2])>,
    spawn_z: [f64; 2],
}
impl MapGeo {
    fn new(map: &str) -> Self {
        let mj = data::map_json(map);
        let mut sites: Vec<(String, Vec<[f64; 2]>)> = vec![];
        for tp in arr(&mj["tactical"]["T"]) {
            if tp["alert"] != "PlantSite" {
                continue;
            }
            if let Some(k @ ("A" | "B")) = tp["site"].as_str() {
                if !sites.iter().any(|(s, _)| s == k) {
                    sites.push((k.into(), vec![]));
                }
                sites
                    .iter_mut()
                    .find(|(s, _)| s == k)
                    .unwrap()
                    .1
                    .push([num(&tp["p"][0]), num(&tp["p"][1])]);
            }
        }
        let sites = sites
            .into_iter()
            .map(|(s, rows)| {
                let mean = |i: usize| rows.iter().map(|p| p[i]).sum::<f64>() / rows.len() as f64;
                (s, [mean(0), mean(1)])
            })
            .collect();
        let spawn_z = ["T", "CT"].map(|k| {
            let sp = arr(&mj["spawn"][k]);
            sp.iter().map(|p| num(&p[2])).sum::<f64>() / sp.len() as f64
        });
        Self {
            tr: api::transform(map),
            nav: nav::get_nav(map),
            los: geom::get_los(map),
            sites,
            spawn_z,
        }
    }
    fn sample(&self, x: f64, y: f64, z: f64, hp: f64) -> Sample {
        let node = pyidx(self.nav.nearest(x, y, z), self.nav.n);
        Sample {
            x,
            y,
            z: self.nav.p[node][2],
            node,
            hp,
        }
    }
    fn zone(&self, x: f64, y: f64) -> &str {
        let mut zone = "mid";
        let mut best = 16.0;
        for (name, p) in &self.sites {
            let d = (x - p[0]).hypot(y - p[1]);
            if d < best {
                best = d;
                zone = name;
            }
        }
        zone
    }
    fn location(&self, x: f64, y: f64) -> Value {
        let dist = |s: &str| {
            self.sites
                .iter()
                .find(|(k, _)| k == s)
                .map(|(_, p)| (x - p[0]).hypot(y - p[1]))
        };
        let lean = match (dist("A"), dist("B")) {
            (Some(a), Some(b)) => py::round_n((b - a) / (a + b).max(1e-6), 3),
            _ => 0.0,
        };
        json!({"x":py::round_n((x-self.tr.x0)/self.tr.scale,4),"y":py::round_n((y-self.tr.y0)/self.tr.scale,4),"zone":self.zone(x,y),"lean":lean})
    }
    fn visible(&self, a: Sample, b: Sample) -> bool {
        match self.los.cls[a.node][b.node] {
            0 => false,
            2 => true,
            _ => !self.los.linecast(a.x, a.y, a.z + VDZ, b.x, b.y, b.z + VDZ),
        }
    }
}
fn blocked(smokes: &[(f64, f64, f64)], time: f64, a: Sample, b: Sample) -> bool {
    let r2 = SMOKE_R * SMOKE_R;
    smokes.iter().any(|&(t, x, y)| {
        if time < t || time > t + 17.0 {
            return false;
        }
        let (ax, ay, dx, dy) = (a.x - x, a.y - y, b.x - a.x, b.y - a.y);
        let len = dx * dx + dy * dy;
        if ax * ax + ay * ay <= r2 || len == 0.0 {
            return false;
        }
        let f = (-(ax * dx + ay * dy) / len).clamp(0.0, 1.0);
        (ax + f * dx).powi(2) + (ay + f * dy).powi(2) <= r2
    })
}
pub fn observe_round(report: &Value, me: usize, map: &str, seed: &str) -> Value {
    let opp = 1 - me;
    let attack = report["attack"].as_u64().unwrap_or(0) as usize;
    let duration = num(&report["duration"]);
    let rnd = &report["number"];
    let events = arr(&report["events"]);
    let economy: Vec<_> = arr(&report["economy"])
        .iter()
        .filter(|r| team(&r["aid"]) == Some(me))
        .collect();
    let mut obs = json!({"v":1,"team":me,"map":map,"round":rnd,"side":if me==attack{"T"}else{"CT"},"result":report["result"],"winner":report["winner"],"won":report["winner"]==me,"score":[report["score"][me],report["score"][opp]],"duration":py::round_n(duration,2),"plant":null,"defuse_t":null,"explode_t":null,"kills":[],"seen":[],"heard":[],"deaths":[],"enemy_grenades":[],"own":{"buy":report["buy"][me],"tactic":report["tactic"][me],"economy":economy,"buys":[],"calls":[],"damage_dealt":[],"damage_taken":[],"blinded":[],"frames":null}});
    let mut alive = [5, 5];
    for ev in events {
        let t = num(&ev["t"]);
        match ev["kind"].as_str() {
            Some("kill") => {
                let mut rec = public_event(ev, &["actor", "target", "weapon"], t);
                for k in ["headshot", "wallbang", "flash", "post"] {
                    rec[k] = json!(truth(&ev[k]));
                }
                if let Some(s) = team(&ev["target"]) {
                    alive[usize::from(s != me)] -= 1;
                }
                push(&mut obs["kills"], rec);
            }
            Some("plant") => obs["plant"] = public_event(ev, &["site"], t),
            Some("defuse") => obs["defuse_t"] = json!(py::round_n(t, 2)),
            Some("explode") => obs["explode_t"] = json!(py::round_n(t, 2)),
            Some("buy") if team(&ev["actor"]) == Some(me) => {
                let mut r = ev.clone();
                r.as_object_mut().unwrap().remove("kind");
                push(&mut obs["own"]["buys"], r);
            }
            Some("call") if ev["team"] == me => {
                push(&mut obs["own"]["calls"], public_event(ev, &["call"], t))
            }
            Some("damage") if team(&ev["actor"]) == Some(me) && !truth(&ev["friendly"]) => push(
                &mut obs["own"]["damage_dealt"],
                public_event(ev, &["actor", "target", "dmg", "weapon", "part"], t),
            ),
            Some("damage") if team(&ev["target"]) == Some(me) => push(
                &mut obs["own"]["damage_taken"],
                public_event(ev, &["target", "dmg", "part"], t),
            ),
            Some("blind") if team(&ev["target"]) == Some(me) => push(
                &mut obs["own"]["blinded"],
                public_event(ev, &["target", "sec"], t),
            ),
            _ => {}
        }
    }
    obs["alive_end"] = json!(alive);
    let fr = &report["frames"];
    let nfr = arr(&fr["x"]).len();
    if nfr == 0 {
        return obs;
    }
    let last = ((duration / FRAME_DT).round_ties_even() as usize).min(nfr - 1);
    let geo = MapGeo::new(map);
    let players = arr(&fr["players"]);
    let ix: HashMap<_, _> = players
        .iter()
        .enumerate()
        .map(|(i, v)| (v.as_str().unwrap(), i))
        .collect();
    let own: Vec<_> = (0..players.len())
        .filter(|&i| team(&players[i]) == Some(me))
        .collect();
    let enemy: Vec<_> = (0..players.len())
        .filter(|&i| team(&players[i]) == Some(opp))
        .collect();
    let tracks: Vec<Vec<_>> = players
        .iter()
        .enumerate()
        .map(|(j, id)| {
            let mut z = geo.spawn_z[usize::from(team(id) != Some(attack))];
            (0..=last)
                .map(|i| {
                    let p = geo.sample(
                        num(&fr["x"][i][j]) * geo.tr.scale + geo.tr.x0,
                        num(&fr["y"][i][j]) * geo.tr.scale + geo.tr.y0,
                        z,
                        num(&fr["hp"][i][j]),
                    );
                    z = p.z;
                    p
                })
                .collect()
        })
        .collect();
    let mut own_frames =
        json!({"dt":FRAME_DT,"players":own.iter().map(|&j|&players[j]).collect::<Vec<_>>()});
    for k in ["x", "y", "hp"] {
        own_frames[k] = Value::Array(
            (0..=last)
                .map(|i| Value::Array(own.iter().map(|&j| fr[k][i][j].clone()).collect()))
                .collect(),
        );
    }
    obs["own"]["frames"] = own_frames;
    let smokes: Vec<_> = events
        .iter()
        .filter(|e| e["kind"] == "grenade" && e["type"] == "smokegrenade")
        .map(|e| (num(&e["t"]), num(&e["x"]), num(&e["y"])))
        .collect();
    let mut weapons = vec![vec![]; players.len()];
    for e in arr(&report["economy"]) {
        if let Some(&j) = e["aid"].as_str().and_then(|id| ix.get(id)) {
            let w = e["weapon"]
                .as_str()
                .filter(|s| !s.is_empty())
                .or(e["pistol"].as_str())
                .unwrap_or("");
            weapons[j].push((0.0, w));
        }
    }
    for e in events
        .iter()
        .filter(|e| e["kind"] == "pickup" && !matches!(e["item"].as_str(), Some("c4" | "defuser")))
    {
        if let Some(&j) = e["actor"].as_str().and_then(|id| ix.get(id)) {
            weapons[j].push((num(&e["t"]), e["item"].as_str().unwrap_or("")));
        }
    }
    let seen_rec = |j: usize, i: usize, watch: usize| {
        let p = tracks[j][i];
        let t = i as f64 * FRAME_DT;
        let mut r = geo.location(p.x, p.y);
        r["t"] = json!(t);
        r["aid"] = players[j].clone();
        r["by"] = players[watch].clone();
        r["weapon"] = json!(weapons[j]
            .iter()
            .rev()
            .find(|(ts, _)| *ts <= t)
            .map(|(_, w)| *w)
            .unwrap_or(""));
        r
    };
    let mut seen = vec![];
    let mut at = HashSet::new();
    for i in (0..=last).step_by(2) {
        for &j in &enemy {
            let p = tracks[j][i];
            if p.hp <= 0.0 {
                continue;
            }
            if let Some(&w) = own.iter().find(|&&w| {
                let q = tracks[w][i];
                q.hp > 0.0 && geo.visible(q, p) && !blocked(&smokes, i as f64 * FRAME_DT, q, p)
            }) {
                seen.push(seen_rec(j, i, w));
                at.insert((j, i));
            }
        }
    }
    let frame_of = |t: f64| ((t / FRAME_DT).round_ties_even() as usize).min(last);
    for e in events.iter().filter(|e| {
        e["kind"] == "spot" && team(&e["actor"]) == Some(me) && team(&e["target"]) == Some(opp)
    }) {
        let i = frame_of(num(&e["t"]));
        let j = ix[e["target"].as_str().unwrap()];
        if tracks[j][i].hp > 0.0 && at.insert((j, i)) {
            seen.push(seen_rec(j, i, ix[e["actor"].as_str().unwrap()]));
        }
    }
    seen.sort_by(|a, b| {
        num(&a["t"])
            .total_cmp(&num(&b["t"]))
            .then_with(|| a["aid"].as_str().cmp(&b["aid"].as_str()))
    });
    let hash = Sha256::digest(format!("obs|{seed}|{rnd}|{me}|hear"));
    let mut rng = Random::from_int_bytes_be(&hash[..8]);
    for i in (4..=last).step_by(4) {
        for &j in &enemy {
            let p = tracks[j][i];
            let q = tracks[j][i - 4];
            if p.hp <= 0.0
                || at.contains(&(j, i))
                || at.contains(&(j, i - 1))
                || (p.x - q.x).hypot(p.y - q.y) < 1.5
            {
                continue;
            }
            let d = own
                .iter()
                .map(|&w| tracks[w][i])
                .filter(|l| l.hp > 0.0)
                .map(|l| ((p.x - l.x).powi(2) + (p.y - l.y).powi(2) + (p.z - l.z).powi(2)).sqrt())
                .fold(f64::INFINITY, f64::min);
            if d > 20.0 {
                continue;
            }
            let sig = 1.5 + 0.12 * d;
            let mut rec = geo.location(p.x + rng.gauss(0.0, sig), p.y + rng.gauss(0.0, sig));
            rec["t"] = json!(i as f64 * FRAME_DT);
            rec["sigma"] = json!(py::round_n(sig, 2));
            push(&mut obs["heard"], rec);
        }
    }
    let mut deaths = vec![];
    for k in arr(&obs["kills"])
        .iter()
        .filter(|k| k["post"] != true && team(&k["target"]) == Some(me))
    {
        let t = num(&k["t"]);
        let i = frame_of(t).saturating_sub(1);
        let p = tracks[ix[k["target"].as_str().unwrap()]][i];
        let mut r = geo.location(p.x, p.y);
        r["t"] = k["t"].clone();
        r["aid"] = k["target"].clone();
        r["killer"] = k["actor"].clone();
        r["weapon"] = k["weapon"].clone();
        r["killer_seen"] = json!(false);
        if team(&k["actor"]) == Some(opp) {
            if let Some(s) = seen
                .iter()
                .filter(|s| s["aid"] == k["actor"] && (num(&s["t"]) - t).abs() <= 1.0 + 1e-9)
                .min_by(|a, b| {
                    (num(&a["t"]) - t)
                        .abs()
                        .total_cmp(&(num(&b["t"]) - t).abs())
                })
            {
                r["killer_seen"] = json!(true);
                r["kx"] = s["x"].clone();
                r["ky"] = s["y"].clone();
                r["kzone"] = s["zone"].clone();
            } else {
                let q = tracks[ix[k["actor"].as_str().unwrap()]][i];
                let (dx, dy) = (q.x - p.x, q.y - p.y);
                let d = dx.hypot(dy);
                r["bearing"] = json!(
                    ["E", "NE", "N", "NW", "W", "SW", "S", "SE"][((dy
                        .atan2(dx)
                        .to_degrees()
                        .rem_euclid(360.0)
                        + 22.5)
                        .rem_euclid(360.0)
                        / 45.0)
                        as usize]
                );
                r["dist"] = json!(if d < 8.0 {
                    "near"
                } else if d < 20.0 {
                    "mid"
                } else {
                    "far"
                });
            }
        }
        deaths.push(r);
    }
    obs["deaths"] = Value::Array(deaths);
    obs["seen"] = Value::Array(seen);
    for e in events
        .iter()
        .filter(|e| e["kind"] == "grenade" && team(&e["actor"]) == Some(opp))
    {
        let t = num(&e["t"]);
        let i = frame_of(t);
        let x = num(&e["x"]);
        let y = num(&e["y"]);
        let g = geo.sample(x, y, tracks[ix[e["actor"].as_str().unwrap()]][i].z, 1.0);
        if own.iter().any(|&w| {
            let p = tracks[w][i];
            p.hp > 0.0 && ((p.x - x).hypot(p.y - y) <= 20.0 || geo.visible(p, g))
        }) {
            let mut r = geo.location(x, y);
            r["t"] = json!(py::round_n(t, 2));
            r["type"] = e["type"].clone();
            push(&mut obs["enemy_grenades"], r);
        }
    }
    let mut zones = json!({});
    for i in (0..=last).step_by(2) {
        for &w in &own {
            let p = tracks[w][i];
            if p.hp > 0.0 {
                let z = geo.zone(p.x, p.y);
                if z != "mid" && zones.get(z).is_none() {
                    zones[z] = json!(i as f64 * FRAME_DT);
                }
            }
        }
    }
    obs["own"]["zones"] = zones;
    obs
}
