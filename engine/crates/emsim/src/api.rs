//! Public match API (port of `emsim/match.py`; `match` is a Rust keyword).  OWNER: economy/api agent.
//!
//! Round flow per [`play_round`] (SimulationMod.DoNextRound -> StartNextRound -> SimManager):
//!   rngs   : h = sha256(f"{seed}|{map}|{round}"); simRng = Random(h[0:4]) plays the role of
//!            SimulationMod.isolatedSimRandom for this round (RoundData.seed = simRng.Next(0,1e7) first,
//!            then handicap rA/rD, then SetupBuyQueue); uiRng = Random(h[4:8]) replaces the unseeded
//!            UnityEngine.Random used for the 34% tactic re-draw.  The round itself runs on
//!            Random(RoundData.seed) inside `sim::run_round`.
//!   state  : JSON (`serde_json::Value`) with exactly the keys/types of the Python dict.
//!   frames : x/y are normalised with the same transform as [`map_layout`] (u,v in 0..1).

use crate::data as D;
use crate::economy::{self as E, truthy, BuyConfig, EcoPlayer, EcoTeam};
use crate::py;
use crate::rng::NetRandom;
use crate::sim::{self as S, PData, RoundParams, RoundTeamInput};
use anyhow::{anyhow, bail, Result};
use indexmap::IndexMap;
use once_cell::sync::Lazy;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap};
use std::sync::Mutex;

pub const VERSION: &str = "6.0.0";
pub const MAPS: [&str; 9] = D::MAPS;
pub const ATTR_NAMES: [&str; 20] = [
    "Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch", "Tactic", "Leader", "Teamwork", "Morale",
    "Conflict", "Productivity", "StressResistance", "Loyalty", "Reaction", "Eyesight", "Immunity", "Strength",
    "Endurance",
];
pub const MAP_ALIASES: [(&str, &str); 2] = [("dust2", "dust"), ("de_dust2", "dust")];

/// `sim.RESULT_NAMES`
pub const RESULT_NAMES: [&str; 8] = [
    "NotPlayed", "BombExploded", "BombDefused", "TimeUp", "AttackKilledAll", "DefenceKilledAll",
    "AttackKilledAllBombPlanted", "AttackKilledAllBombExploaded",
];

/// `RESULT_TO_WINNER_ATTACK[result]` (None = KeyError in Python).
pub fn result_to_winner_attack(result: i64) -> Option<bool> {
    match result {
        1 | 4 | 6 | 7 => Some(true),
        2 | 3 | 5 => Some(false),
        _ => None,
    }
}

// ---------------------------------------------------------------- Python value helpers

/// Python `str(v)` for the JSON scalar types (`f"{v}"`).
pub fn py_str(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => "None".into(),
        Value::Bool(b) => if *b { "True" } else { "False" }.into(),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i.to_string()
            } else if let Some(u) = n.as_u64() {
                u.to_string()
            } else {
                py::repr(n.as_f64().unwrap())
            }
        }
        // not reached by the engine (Python would print the repr of the container)
        other => other.to_string(),
    }
}

/// `float(v or 0.0)` for a dict lookup result (`None` = key missing).
fn float_or0(v: Option<&Value>) -> f64 {
    match v {
        None | Some(Value::Null) => 0.0,
        Some(Value::Bool(b)) => {
            if *b {
                1.0
            } else {
                0.0
            }
        }
        Some(Value::Number(n)) => {
            let f = n.as_f64().unwrap_or(0.0);
            if f == 0.0 {
                0.0 // falsy (incl. -0.0) -> the literal 0.0
            } else {
                f
            }
        }
        Some(Value::String(s)) => {
            if s.is_empty() {
                0.0
            } else {
                s.trim().parse::<f64>().unwrap_or(0.0)
            }
        }
        Some(_) => 0.0,
    }
}

/// `x` is `isinstance(x, (int, float))` (bool included, as in Python).
fn num_of(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        _ => None,
    }
}

#[inline]
fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

#[inline]
fn pmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// `a + b` with Python int/float semantics.
fn py_add(a: &Value, b: &Value) -> Value {
    match (a.as_i64(), b.as_i64()) {
        (Some(x), Some(y)) if a.is_i64() && b.is_i64() => json!(x + y),
        _ => json!(num_of(a).unwrap_or(0.0) + num_of(b).unwrap_or(0.0)),
    }
}

fn incr(v: &mut Value, by: &Value) {
    *v = py_add(v, by);
}

fn as_i(v: &Value) -> i64 {
    v.as_i64().unwrap_or(0)
}

// ---------------------------------------------------------------- map id

pub fn map_id(name: &str) -> Result<String> {
    let mut n = name.trim().to_lowercase();
    if let Some((_, to)) = MAP_ALIASES.iter().find(|(a, _)| *a == n) {
        n = to.to_string();
    }
    if let Some(rest) = n.strip_prefix("de_") {
        n = rest.to_string();
    }
    if !MAPS.contains(&n.as_str()) {
        bail!("unknown map {:?}", name);
    }
    Ok(n)
}

// ---------------------------------------------------------------- skills (C §1)

/// `_eff(attrs, name, mult)`
pub fn eff(attrs: &Value, name: &str, mult: f64) -> f64 {
    let v = float_or0(attrs.get(name));
    if mult == 1.0 {
        return v;
    }
    pmin(20.0, pmax(0.0, v * mult))
}

/// GetSkillFloat for the six sim skills (`skills()` dict).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Skills {
    pub reaction_time: f64,
    pub reaction_speed: f64,
    pub aim_accuracy: f64,
    pub pistol_mastery: f64,
    pub scoped_mastery: f64,
    pub clutch_mastery: f64,
}

impl Skills {
    pub fn to_json(&self) -> Value {
        json!({"reactionTime": self.reaction_time, "reactionSpeed": self.reaction_speed,
               "aimAccuracy": self.aim_accuracy, "pistolMastery": self.pistol_mastery,
               "scopedMastery": self.scoped_mastery, "clutchMastery": self.clutch_mastery})
    }
}

/// `skills(attrs, mult)`; `attrs = None` -> all zero.
pub fn skills(attrs: Option<&Value>, mult: f64) -> Skills {
    role_skills(attrs, mult, false)
}

fn role_skills(attrs: Option<&Value>, mult: f64, neutral_rifler_awp: bool) -> Skills {
    let (s_, awp, rif, pis, gre, cre, clu, tac, rea, eye) = match attrs {
        None => (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        Some(a) => (
            eff(a, "Skill", mult),
            eff(a, "Awp", mult),
            eff(a, "Rifle", mult),
            eff(a, "Pistol", mult),
            eff(a, "Grenades", mult),
            eff(a, "Creativity", mult),
            eff(a, "Clutch", mult),
            eff(a, "Tactic", mult),
            eff(a, "Reaction", mult),
            eff(a, "Eyesight", mult),
        ),
    };
    let avg = (s_ + awp + rif + pis + gre + cre + clu + tac + rea + eye) / 10.0;
    // Only the generic engagement skills use a common AWP value for non-snipers.
    // Keep the ordinary attribute average for scoped, pistol and clutch mastery.
    let generic_awp = if neutral_rifler_awp && attrs.is_some() {
        (10.0 * mult).clamp(0.0, 20.0)
    } else {
        awp
    };
    let generic_avg = (s_ + generic_awp + rif + pis + gre + cre + clu + tac + rea + eye) / 10.0;
    fn sq(x: f64) -> f64 {
        let x = if x < 0.0 {
            0.0
        } else if x > 1.0 {
            1.0
        } else {
            x
        };
        x * x
    }
    Skills {
        reaction_time: 0.85 - 0.65 * sq((rea + generic_avg + 2.0 * generic_awp + 0.5 * (eye + rif) + tac) / 120.0),
        reaction_speed: 3.0 + 8.0 * sq(((rif + generic_awp + eye) / 3.0 + rea + generic_avg) / 60.0),
        aim_accuracy: 0.70 + 0.33 * sq((2.0 * generic_avg + rif + generic_awp) / 80.0),
        pistol_mastery: 0.80 + 0.70 * sq((2.0 * pis + avg + cre) / 80.0),
        scoped_mastery: 0.70 + 0.90 * sq((3.0 * awp + avg + tac) / 100.0),
        clutch_mastery: 0.80 + 1.00 * sq((2.0 * clu + avg + cre + tac) / 100.0),
    }
}

fn norm_role(role: &str) -> &'static str {
    let r = role.trim().to_lowercase();
    let r = if r.is_empty() { "rifler".to_string() } else { r };
    if r == "sniper" || r == "awper" || r == "awp" {
        "sniper"
    } else {
        "rifler"
    }
}

fn team_reaction_adjustment(gap_milli: f64, amplitude: f64, close_strength: f64) -> f64 {
    let gap = gap_milli.abs();
    let main = ((gap - 100.0) / 150.0).clamp(0.0, 1.0) * amplitude;
    let ramp = ((gap - 50.0) / 25.0).clamp(0.0, 1.0);
    let transition = ((130.0 - gap) / 30.0).clamp(0.0, 1.0);
    let close = ramp * close_strength * transition;
    gap_milli.signum() * main.max(close)
}

#[cfg(test)]
mod rifler_awp_tests {
    use super::*;

    #[test]
    fn close_star_curve_is_symmetric_and_joins_main_curve() {
        for gap in [0., 49., 50., 51., 60., 74., 75., 99., 100., 101., 249., 250., 600.] {
            let adjusted=team_reaction_adjustment(gap,0.14,0.05);
            assert_eq!(adjusted,-team_reaction_adjustment(-gap,0.14,0.05));
            assert!(adjusted>=0. && adjusted<=0.14);
            if gap<=50. {assert_eq!(adjusted,0.);}
            if gap>=250. {assert_eq!(adjusted,0.14);}
        }
        assert_eq!(team_reaction_adjustment(60.,0.14,0.),0.);
        assert_eq!(team_reaction_adjustment(100.,0.14,0.05),0.05);
        assert_eq!(team_reaction_adjustment(101.,0.14,0.05),0.05*(29.0/30.0));
        assert_eq!(team_reaction_adjustment(130.,0.14,0.05),0.14*(30.0/150.0));
    }

    #[test]
    fn neutral_awp_only_applies_to_generic_engagement_skills() {
        let mut attrs = json!({"Rifle":18.3,"Reaction":16.75,"Eyesight":17.25,"Skill":18.0,
            "Pistol":14.0,"Grenades":12.5,"Creativity":12.3,"Clutch":11.5,"Tactic":12.0});
        for mult in [0.85, 1.0, 1.22] {
            attrs["Awp"] = json!(10.0);
            let neutral = skills(Some(&attrs), mult);
            for awp in [0.0, 4.25, 10.0, 17.75, 20.0] {
                attrs["Awp"] = json!(awp);
                let corrected = role_skills(Some(&attrs), mult, true);
                let original = skills(Some(&attrs), mult);
                assert_eq!(corrected.reaction_time, neutral.reaction_time);
                assert_eq!(corrected.reaction_speed, neutral.reaction_speed);
                assert_eq!(corrected.aim_accuracy, neutral.aim_accuracy);
                assert_eq!(corrected.pistol_mastery, original.pistol_mastery);
                assert_eq!(corrected.clutch_mastery, original.clutch_mastery);
                assert_eq!(corrected.scoped_mastery, original.scoped_mastery);
            }
        }
        assert_eq!(role_skills(None, 1.0, true), skills(None, 1.0));
    }
}

// DataPlayer.GetEffectiveAttribute @0xDE0CF0:
//   eff = clamp((Attributes.GetValue(a) [+ shop bonus, user team only]) * Mental.mult * Physical.mult, 0, 20)
pub const MENTAL_ENUM: [&str; 10] =
    ["crushed", "burnout", "irritated", "depressed", "nervous", "focused", "calm", "happy", "motivated", "charged"];
pub const MENTAL_MULT: [f64; 10] = [0.6, 0.7, 0.8, 0.75, 0.9, 1.0, 1.0, 1.03, 1.06, 1.1];
pub const PHYSICAL_ENUM: [&str; 5] = ["injured", "sick", "vacation", "onevent", "active"];
pub const PHYSICAL_MULT: [f64; 5] = [0.1, 0.25, 0.6, 0.8, 1.0];

/// Mental x physical performance multiplier.  Accepts enum names (case-insensitive) or the
/// save's int enum (`Value::Null` = None).
pub fn status_mult(mental: &Value, physical: &Value) -> f64 {
    fn look(v: &Value, names: &[&str], mults: &[f64]) -> f64 {
        match v {
            Value::Null => return 1.0,
            Value::String(s) if s.is_empty() => return 1.0,
            Value::Number(n) => {
                let iv: i64 = if let Some(i) = n.as_i64() { i } else { py::int(n.as_f64().unwrap_or(0.0)) };
                return if 0 <= iv && (iv as usize) < names.len() { mults[iv as usize] } else { 1.0 };
            }
            _ => {}
        }
        let s = py_str(v).trim().to_lowercase().replace(' ', "");
        names.iter().position(|n| *n == s).map_or(1.0, |k| mults[k])
    }
    look(mental, &MENTAL_ENUM, &MENTAL_MULT) * look(physical, &PHYSICAL_ENUM, &PHYSICAL_MULT)
}

/// GetEffectiveAttribute for all attributes (no shop bonus).
pub fn effective_attributes(attrs: &Value, perf: f64) -> Value {
    if perf == 1.0 {
        return attrs.clone();
    }
    let Some(obj) = attrs.as_object() else { return attrs.clone() };
    let mut out = Map::new();
    for (k, v) in obj {
        let nv = match num_of(v) {
            Some(x) => json!(pmin(20.0, pmax(0.0, x * perf))),
            None => v.clone(),
        };
        out.insert(k.clone(), nv);
    }
    Value::Object(out)
}

#[allow(clippy::too_many_arguments)]
pub fn new_player(
    pid: &str,
    nick: &str,
    attributes: &Value,
    role: Option<&str>,
    secondary_role: Option<&str>,
    is_igl: bool,
    mental_status: &Value,
    physical_status: &Value,
) -> Value {
    let mut attrs = Map::new();
    for k in ATTR_NAMES {
        attrs.insert(k.into(), json!(float_or0(attributes.get(k))));
    }
    let r = match role {
        Some(s) if !s.is_empty() => s,
        _ => "rifler",
    }
    .trim()
    .to_lowercase();
    let mut sec = secondary_role.unwrap_or("").trim().to_lowercase();
    if (r == "lurker" || r == "support") && sec.is_empty() {
        sec = r.clone();
    }
    let mut is_igl = is_igl;
    if r == "igl" {
        is_igl = true;
    }
    if sec == "awper" || sec == "awp" {
        sec = "sniper".into();
    }
    json!({"id": pid, "nick": nick, "attributes": Value::Object(attrs), "role": norm_role(&r), "role_raw": r,
           "secondary": sec, "is_igl": is_igl, "perf": status_mult(mental_status, physical_status)})
}

/// map_mastery -> TeamData.mapModifier.
pub fn map_modifier(v: f64) -> f64 {
    let v = if v == 0.0 { 0.0 } else { v }; // float(v or 0.0)
    if v.abs() <= 1.0 {
        return v;
    }
    (v - 75.0) / 100.0 * 0.5
}

pub fn new_match(
    map_name: &str,
    teams: &Value,
    seed: &str,
    first_attack: i64,
    home_mult: [f64; 2],
    map_mastery: [f64; 2],
    rules: &Value,
) -> Result<Value> {
    let m = map_id(map_name)?;
    let teams = teams.as_array().ok_or_else(|| anyhow!("need two teams"))?;
    if teams.len() != 2 {
        bail!("need two teams");
    }
    let mut st_teams = vec![];
    let mut tstate = vec![];
    let mut pstate = vec![];
    for (t, team) in teams.iter().enumerate() {
        let pl: Vec<Value> = team["players"].as_array().cloned().unwrap_or_default();
        if pl.len() != 5 {
            bail!("each team needs 5 players");
        }
        let id = team.get("id").map(py_str).unwrap_or_else(|| t.to_string());
        let name = team.get("name").map(py_str).unwrap_or_else(|| format!("team{t}"));
        let mult = home_mult[t];
        let mut igl = 0.0;
        for p in &pl {
            if p.get("is_igl").map_or(false, truthy) {
                let perf = p.get("perf").and_then(num_of).unwrap_or(1.0);
                let lead = eff(&effective_attributes(&p["attributes"], perf), "Leader", mult);
                igl = 0.3 * pmin(1.0, pmax(0.0, lead / 20.0));
            }
        }
        st_teams.push(json!({"id": id, "name": name, "players": pl}));
        tstate.push(json!({"handicap": 1.0, "loseBonus": 1, "igl": igl, "mapmod": map_modifier(map_mastery[t])}));
        let ps: Vec<Value> = (0..5)
            .map(|_| {
                json!({"money": 800, "weapon": "", "pistol": "", "items": [], "armor": 0, "hp": 100,
                       "timeUpSurvived": false})
            })
            .collect();
        pstate.push(Value::Array(ps));
    }
    let stats: Vec<Value> = (0..2)
        .map(|_| {
            Value::Array(
                (0..5)
                    .map(|_| {
                        json!({"kills": 0, "deaths": 0, "assists": 0, "flash_assists": 0, "damage": 0, "hs": 0,
                               "first_kills": 0, "first_deaths": 0, "plants": 0, "defuses": 0, "clutches": 0})
                    })
                    .collect(),
            )
        })
        .collect();
    // warm the per-process caches (static data)
    let _ = crate::nav::get_nav(&m);
    let _ = crate::geom::get_los(&m);
    let rules = match rules {
        Value::Object(o) => Value::Object(o.clone()),
        _ => Value::Object(Map::new()),
    };
    Ok(json!({"version": VERSION, "map": m, "seed": seed, "first_attack": first_attack, "rules": rules,
              "home_mult": [home_mult[0], home_mult[1]], "teams": st_teams, "tstate": tstate,
              "pstate": pstate, "round": 0, "score": [0, 0], "last_result": null, "last_attack": null,
              "last_winner": null, "history": [], "stats": stats, "winner": null}))
}

/// `_round_rngs(state, r)` -> (sim_rng, ui_rng)
pub fn round_rngs(state: &Value, r: i64) -> (NetRandom, NetRandom) {
    let s = format!("{}|{}|{}", py_str(&state["seed"]), py_str(&state["map"]), r);
    let h = Sha256::digest(s.as_bytes());
    let s1 = (u32::from_le_bytes([h[0], h[1], h[2], h[3]]) & 0x7FFF_FFFF) as i64;
    let s2 = (u32::from_le_bytes([h[4], h[5], h[6], h[7]]) & 0x7FFF_FFFF) as i64;
    (NetRandom::new(s1), NetRandom::new(s2))
}

pub fn attack_team_for_round(state: &Value, r: i64) -> i64 {
    let swaps = (2..=r).filter(|&k| E::half_number(k) != -1).count();
    let fa = as_i(&state["first_attack"]);
    if swaps % 2 == 0 {
        fa
    } else {
        1 - fa
    }
}

fn eco_team(ts: &Value, pstate: &Value) -> EcoTeam {
    EcoTeam {
        handicap: ts["handicap"].as_f64().unwrap_or(0.0),
        lose_bonus: as_i(&ts["loseBonus"]),
        players: pstate.as_array().map(|a| a.iter().map(EcoPlayer::from_json).collect()).unwrap_or_default(),
    }
}

fn eco_players(pstate: &Value) -> Vec<EcoPlayer> {
    pstate.as_array().map(|a| a.iter().map(EcoPlayer::from_json).collect()).unwrap_or_default()
}

/// Play the next round.  `orders`: `[order0|null, order1|null]` by team index (or null).
pub fn play_round(state: &mut Value, orders: &Value, record_frames: bool) -> Result<Value> {
    if !state["winner"].is_null() {
        bail!("map already finished");
    }
    let m = py_str(&state["map"]);
    let r = as_i(&state["round"]) + 1;
    let played = r - 1;
    let att_i = attack_team_for_round(state, r) as usize;
    let def_i = 1 - att_i;
    let (mut sim_rng, mut ui_rng) = round_rngs(state, r);
    let round_seed = sim_rng.next(0, 10_000_000);
    let (s0, s1) = (as_i(&state["score"][0]), as_i(&state["score"][1]));
    let decisive = E::is_decisive_round(played, s0, s1, att_i == 0);
    let last_result = state["last_result"].as_i64();
    // ---- DoNextRound: build the new round's TeamData
    let mut att = eco_team(&state["tstate"][att_i], &state["pstate"][att_i]);
    let mut dfn = eco_team(&state["tstate"][def_i], &state["pstate"][def_i]);
    let hn = E::half_number(r);
    if hn != -1 {
        state["tstate"][0]["loseBonus"] = json!(1);
        state["tstate"][1]["loseBonus"] = json!(1);
        if played > 2 * E::H {
            // original quirk: fixed teams[0] -> attack, teams[1] -> defence (economy §8.5)
            att.handicap = state["tstate"][0]["handicap"].as_f64().unwrap_or(0.0);
            dfn.handicap = state["tstate"][1]["handicap"].as_f64().unwrap_or(0.0);
        } else {
            state["tstate"][0]["handicap"] = json!(1.0);
            state["tstate"][1]["handicap"] = json!(1.0);
            att.handicap = 1.0;
            dfn.handicap = 1.0;
        }
        E::half_reset(&mut att, &mut dfn, played);
    } else {
        let r_a = sim_rng.range_f(0.03, 0.12);
        let r_d = sim_rng.range_f(0.06, 0.12);
        // py: match.py:214 -- `state["pstate"][state["last_attack"]]` raises when last_attack is None
        if state["last_attack"].as_i64().is_none() {
            bail!("last_attack is None");
        }
        // the players array belongs to the team, so map by team identity
        let la = eco_players(&state["pstate"][att_i]);
        let ld = eco_players(&state["pstate"][def_i]);
        E::settle_round(&mut att, &mut dfn, &la, &ld, last_result, played, r_a, r_d);
    }
    state["tstate"][att_i]["handicap"] = json!(att.handicap);
    state["tstate"][att_i]["loseBonus"] = json!(att.lose_bonus);
    state["tstate"][def_i]["handicap"] = json!(dfn.handicap);
    state["tstate"][def_i]["loseBonus"] = json!(dfn.lose_bonus);
    for team in [&mut att, &mut dfn] {
        for p in team.players.iter_mut() {
            p.hp = 100;
        }
    }
    // ---- buy type recommendation
    let rec = [E::recommend(&att, 0, played, last_result), E::recommend(&dfn, 1, played, last_result)];
    let mut ord: Vec<Value> = match orders {
        Value::Array(a) if !a.is_empty() => a.clone(),
        _ => vec![Value::Null, Value::Null],
    };
    while ord.len() < 2 {
        ord.push(Value::Null);
    }
    let ord_by_side = [ord[att_i].clone(), ord[def_i].clone()];
    let mut bts = [E::PISTOL_BT, E::PISTOL_BT];
    if !(hn != -1 && r <= 2 * E::H) {
        for side in 0..2 {
            let o = &ord_by_side[side];
            if truthy(o) && o.get("buy").map_or(false, truthy) {
                let name = &o["buy"];
                bts[side] = name
                    .as_str()
                    .and_then(E::bt_by_name)
                    .ok_or_else(|| anyhow!("unknown buy type {}", name))?;
            } else {
                let mut b = rec[side];
                let mut ai_dec = if side == 0 {
                    decisive == E::FOR_ATTACK || decisive == E::FOR_BOTH
                } else {
                    decisive == E::FOR_DEFENCE || decisive == E::FOR_BOTH
                };
                // Eco->Force on a decisive round is applied to the AI side only (match.py:244)
                if !o.is_null() {
                    ai_dec = false;
                }
                if ai_dec && b == E::ECO {
                    b = E::FORCE;
                }
                bts[side] = b;
            }
        }
    }
    // ---- tactics (UnityEngine.Random in the original -> ui_rng)
    let mut tacs: [Option<&'static Value>; 2] = [None, None];
    for side in 0..2 {
        let o = &ord_by_side[side];
        let tv = if truthy(o) { o.get("tactic").cloned().unwrap_or(Value::Null) } else { Value::Null };
        // `tid = ... or "default"`; a non-string tactic id never matches (tactic_by_id -> None)
        let mut tid: Option<String> = if truthy(&tv) { tv.as_str().map(str::to_string) } else { Some("default".into()) };
        if tid.as_deref() == Some("default") && ui_rng.f() > 0.66 {
            let l = D::get_tactics(&m, side as i64, bts[side], true);
            if !l.is_empty() {
                let k = ui_rng.next(0, l.len() as i64) as usize;
                tid = l[k]["id"].as_str().map(str::to_string);
            }
        }
        let mut tac = tid.as_deref().and_then(D::tactic_by_id);
        if let Some(t) = tac {
            if t.get("map").and_then(|x| x.as_str()) != Some(m.as_str())
                || (t.get("demoOpening").is_some() && t["teamSide"].as_u64() != Some(side as u64)) {
                tac = None;
            }
        }
        tacs[side] = tac;
    }
    // ---- SetupBuyQueue
    let sides = [(0usize, att_i), (1usize, def_i)];
    for (side, ti) in sides {
        let team = if side == 0 { &mut att } else { &mut dfn };
        for (j, p) in team.players.iter_mut().enumerate() {
            let sp = &state["teams"][ti]["players"][j];
            p.role = py_str_or_empty(&sp["role"]);
            p.secondary = sp.get("secondary").map(py_str_or_empty).unwrap_or_default();
            p.id = py_str_or_empty(&sp["id"]);
        }
    }
    let att_dec = decisive == E::FOR_ATTACK || decisive == E::FOR_BOTH;
    let def_dec = decisive == E::FOR_DEFENCE || decisive == E::FOR_BOTH;
    let nuke_dust = m == "nuke" || m == "dust";
    let mut cfgs: Vec<BuyConfig> = vec![];
    let mut cnull = [true, true];
    for side in 0..2 {
        let tac = tacs[side];
        let cb = tac.and_then(|t| t.get("customBuyConfig")).filter(|c| truthy(c));
        if let Some(cb) = cb {
            cfgs.push(BuyConfig::from_json(cb));
            cnull[side] = false;
        } else {
            let mut cfg=E::default_config(side as i64, bts[side], if side == 0 { att_dec } else { def_dec }, nuke_dust, tac);
            if state["rules"]["tactics"] == "mod" && matches!(bts[side], E::FULL | E::SEMI) {
                let enabled = |name: &str| state["rules"]["mod_on"].as_array()
                    .is_some_and(|v| v.iter().any(|flag| flag == name));
                cfg.distribute_utility = crate::map_profile::profile(&m).is_some() && enabled("pool_teamplay");
                cfg.smoke_first = cfg.distribute_utility || (m == "mirage" && enabled("mirage_teamplay"));
            }
            cfgs.push(cfg);
            cnull[side] = true;
        }
    }
    let second_round = E::half_number(r - 1) != -1;
    let prev_winner_side = state["last_winner"].as_i64().map(|w| if w == att_i as i64 { 0usize } else { 1 });
    let mut player_team_side: Option<usize> = None;
    for (side, ti) in sides {
        if !ord[ti].is_null() && player_team_side.is_none() {
            player_team_side = Some(side);
        }
    }
    E::setup_buy_queue(
        [&mut att.players, &mut dfn.players],
        bts,
        cnull,
        [&cfgs[0], &cfgs[1]],
        &mut sim_rng,
        second_round,
        nuke_dust,
        prev_winner_side,
        player_team_side,
        tacs,
    );
    let mut buy_events: Vec<Value> = vec![];
    for (side, ti) in sides {
        let team = if side == 0 { &mut att } else { &mut dfn };
        for (j, p) in team.players.iter().enumerate() {
            let mut bought = p.queued_buy_loadout.clone();
            bought.extend(p.queued_buy_drop.iter().map(|x| format!("{x}>drop")));
            if !bought.is_empty() || !p.queued_receive_drop.is_empty() {
                buy_events.push(json!({"t": 0.0, "kind": "buy", "actor": format!("{ti}:{j}"), "items": bought,
                                       "received": p.queued_receive_drop, "dropped": p.queued_drop}));
            }
        }
        E::execute_buys(&mut team.players);
    }
    let mut economy = vec![];
    for ti in 0..2usize {
        let team = if ti == att_i { &att } else { &dfn };
        for (j, p) in team.players.iter().enumerate() {
            economy.push(json!({"aid": format!("{ti}:{j}"), "money": p.money, "weapon": p.weapon,
                                "pistol": p.pistol, "items": p.items, "armor": p.armor}));
        }
    }
    // ---- build sim teams
    let correct_rifler_awp = state["rules"]["rifler_awp_neutral"].as_bool().unwrap_or(false);
    // Optional offline calibration. Gap is signed (team 0 minus team 1), using
    // the integer thousandths of a star recorded when the lineups were locked.
    let gap_milli = state["rules"]["team_star_gap_milli"].as_i64().unwrap_or(0) as f64;
    let max_adjust = state["rules"]["star_reaction_amplitude"].as_f64().unwrap_or(0.0).clamp(0.0, 0.35);
    let close_strength = state["rules"]["close_star_reaction"].as_f64().unwrap_or(0.0).clamp(0.0, 0.14);
    let reaction_adjust = team_reaction_adjustment(gap_milli, max_adjust, close_strength);
    let mut sim_teams: Vec<RoundTeamInput> = vec![];
    for (side, ti) in sides {
        let team = if side == 0 { &att } else { &dfn };
        let mult = state["home_mult"][ti].as_f64().unwrap_or(1.0);
        let mut players = vec![];
        for (j, p) in team.players.iter().enumerate() {
            let sp = &state["teams"][ti]["players"][j];
            let perf = sp.get("perf").and_then(num_of).unwrap_or(1.0);
            let ea = effective_attributes(&sp["attributes"], perf);
            let sk = role_skills(
                if ea.is_null() { None } else { Some(&ea) },
                mult,
                correct_rifler_awp,
            );
            // A saved series without roster-specific weights retains its linear team correction.
            let share = if let Some(weights) = state["rules"].get("star_reaction_weights") {
                let pid = sp["id"].as_str().ok_or_else(|| anyhow!("missing reaction-weight player id"))?;
                let weight = weights[ti][pid].as_f64().ok_or_else(|| anyhow!("missing reaction weight for {ti}/{pid}"))?;
                anyhow::ensure!((0.0..=1.0).contains(&weight), "invalid reaction weight for {ti}/{pid}");
                weight
            } else {
                1.0
            };
            players.push(PData {
                id: py_str_or_empty(&sp["id"]),
                nick: py_str_or_empty(&sp["nick"]),
                role: py_str_or_empty(&sp["role"]),
                secondary_role: sp.get("secondary").map(py_str_or_empty).unwrap_or_default(),
                current_role: p.current_role.clone(),
                reaction_time: sk.reaction_time * (1.0 + share * if ti == 0 { -reaction_adjust } else { reaction_adjust }),
                reaction_speed: sk.reaction_speed,
                aim: sk.aim_accuracy,
                pistol_mastery: sk.pistol_mastery,
                scoped_mastery: sk.scoped_mastery,
                clutch_mastery: sk.clutch_mastery,
                current_hp: 100,
                current_armor: p.armor,
                current_weapon: p.weapon.clone(),
                current_pistol: p.pistol.clone(),
                current_items: p.items.clone(),
                current_money: p.money,
                time_up_survived: p.time_up_survived,
                aid: format!("{ti}:{j}"),
                ..PData::default()
            });
        }
        let mut tac = tacs[side].cloned();
        if let Some(t) = tac.as_mut().filter(|t| t["id"] == "demo_mirage_b_split") {
            t["demoOpening"]["allowRotation"] = json!(ord_by_side[side]["split_fallback"] == "rotate_a");
        }
        sim_teams.push(RoundTeamInput {
            idx: ti,
            side,
            handicap: team.handicap,
            // [mod] phase 4: own loss bonus, round, score
            mod_ctx: (team.lose_bonus, r, as_i(&state["score"][ti]), as_i(&state["score"][1 - ti])),
            igl: state["tstate"][ti]["igl"].as_f64().unwrap_or(0.0),
            mapmod: state["tstate"][ti]["mapmod"].as_f64().unwrap_or(0.0),
            tac,
            players,
        });
    }
    let rules = state.get("rules").cloned().unwrap_or(Value::Null);
    let params = RoundParams {
        map_name: &m,
        seed: round_seed,
        decisive_type: decisive,
        pistol_round: bts[0] == E::PISTOL_BT && bts[1] == E::PISTOL_BT,
        picked_carrier_id: None,
        record_frames,
        rules: &rules,
    };
    let sim_in: [RoundTeamInput; 2] = [sim_teams.remove(0), sim_teams.remove(0)];
    let team_idx = [sim_in[0].idx, sim_in[1].idx];
    let out = S::run_round(&params, sim_in);
    // ---- RoundFinished: write back
    for (k, ti) in team_idx.into_iter().enumerate() {
        for (j, pd) in out.players[k].iter().enumerate() {
            state["pstate"][ti][j] = json!({"money": pd.current_money, "weapon": pd.current_weapon,
                                            "pistol": pd.current_pistol, "items": pd.current_items,
                                            "armor": pd.current_armor, "hp": pd.current_hp,
                                            "timeUpSurvived": pd.time_up_survived});
        }
    }
    let result = out.result;
    let attack_won = result_to_winner_attack(result).ok_or_else(|| anyhow!("bad round result {result}"))?;
    let winner = if attack_won { att_i } else { def_i };
    incr(&mut state["score"][winner], &json!(1));
    state["round"] = json!(r);
    state["last_result"] = json!(result);
    state["last_attack"] = json!(att_i);
    state["last_winner"] = json!(winner);
    let res_name = RESULT_NAMES[result as usize];
    let mut events = buy_events;
    events.extend(out.events.iter().cloned());
    events.push(json!({"t": py::round_n(out.total - out.freeze, 3), "kind": "round_end", "result": res_name,
                       "winner": winner}));
    update_stats(state, &events, winner as i64, att_i as i64);
    let duration = out.finish_total.unwrap_or(out.total) - out.freeze;
    let score = state["score"].clone();
    state["history"].as_array_mut().ok_or_else(|| anyhow!("history"))?.push(json!({
        "number": r, "attack": att_i, "result": res_name, "winner": winner, "score": score,
        "duration": py::round_n(duration, 3)}));
    let n = state["history"].as_array().map_or(0, |h| h.len()) as i64;
    let (s0, s1) = (as_i(&state["score"][0]), as_i(&state["score"][1]));
    if E::is_map_finished(n, s0, s1) {
        state["winner"] = json!(if s0 > s1 { 0 } else { 1 });
    }
    let mut frames = out.frames.clone();
    if truthy(&frames) && frames.get("x").map_or(false, truthy) {
        let tr = transform(&m);
        let norm = |rows: &Value, o: f64| -> Value {
            Value::Array(
                rows.as_array()
                    .map(|rs| {
                        rs.iter()
                            .map(|row| {
                                Value::Array(
                                    row.as_array()
                                        .map(|vs| {
                                            vs.iter()
                                                .map(|v| json!(py::round_n((v.as_f64().unwrap_or(0.0) - o) / tr.scale, 4)))
                                                .collect()
                                        })
                                        .unwrap_or_default(),
                                )
                            })
                            .collect()
                    })
                    .unwrap_or_default(),
            )
        };
        let nx = norm(&frames["x"], tr.x0);
        let ny = norm(&frames["y"], tr.y0);
        frames["x"] = nx;
        frames["y"] = ny;
    }
    let mut tac_ids = [Value::Null, Value::Null];
    let mut buy_names = [Value::Null, Value::Null];
    let mut hcp = [Value::Null, Value::Null];
    for (side, ti) in sides {
        tac_ids[ti] = match tacs[side] {
            Some(t) => t["id"].clone(),
            None => json!("default"),
        };
        buy_names[ti] = json!(E::BT_NAMES[bts[side] as usize]);
        hcp[ti] = json!(py::round_n(if side == 0 { att.handicap } else { dfn.handicap }, 6));
    }
    Ok(json!({"number": r, "attack": att_i, "result": res_name, "winner": winner, "score": state["score"].clone(),
              "duration": py::round_n(duration, 3), "buy": buy_names, "tactic": tac_ids, "handicap": hcp,
              "events": events, "frames": frames, "economy": economy, "decisive": decisive,
              "ticks": out.ticks, "shots": out.shots}))
}

/// String fields read from the team dicts (`sp["id"]` etc.): kept as-is when a string.
fn py_str_or_empty(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => py_str(other),
    }
}

/// `_update_stats(state, events, winner, att_i)` (py: match.py:383)
pub fn update_stats(state: &mut Value, events: &[Value], winner: i64, att_i: i64) {
    let _ = att_i;
    let st = &mut state["stats"];
    fn rf<'a>(st: &'a mut Value, aid: &str) -> &'a mut Value {
        let (t, j) = aid.split_once(':').expect("aid");
        &mut st[t.trim().parse::<usize>().expect("aid")][j.trim().parse::<usize>().expect("aid")]
    }
    let get = |e: &Value, k: &str| e.get(k).map_or(false, truthy);
    let one = json!(1);
    let mut alive: IndexMap<String, bool> = IndexMap::new();
    for t in 0..2 {
        for j in 0..5 {
            alive.insert(format!("{t}:{j}"), true);
        }
    }
    let mut clutch_cand: HashMap<i64, String> = HashMap::new();
    let mut first_done = false;
    for e in events {
        let k = e["kind"].as_str().unwrap_or("");
        if k == "damage" && get(e, "actor") && !get(e, "friendly") {
            let a = py_str(&e["actor"]);
            incr(&mut rf(st, &a)["damage"], &e["dmg"]);
        } else if k == "kill" {
            let tgt = py_str(&e["target"]);
            incr(&mut rf(st, &tgt)["deaths"], &one);
            alive.insert(tgt.clone(), false);
            if get(e, "actor") && !get(e, "teamkill") {
                let a = py_str(&e["actor"]);
                incr(&mut rf(st, &a)["kills"], &one);
                if get(e, "headshot") {
                    incr(&mut rf(st, &a)["hs"], &one);
                }
                if !first_done && !get(e, "post") {
                    incr(&mut rf(st, &a)["first_kills"], &one);
                    incr(&mut rf(st, &tgt)["first_deaths"], &one);
                    first_done = true;
                }
            }
            if get(e, "assist") {
                incr(&mut rf(st, &py_str(&e["assist"]))["assists"], &one);
            }
            if get(e, "flash_assist") {
                incr(&mut rf(st, &py_str(&e["flash_assist"]))["flash_assists"], &one);
            }
            if !get(e, "post") {
                for t in 0..2i64 {
                    let pre = format!("{t}:");
                    let opre = format!("{}:", 1 - t);
                    let al: Vec<&String> =
                        alive.iter().filter(|(a, v)| **v && a.starts_with(&pre)).map(|(a, _)| a).collect();
                    let n_opp = alive.iter().filter(|(a, v)| **v && a.starts_with(&opre)).count();
                    if al.len() == 1 && n_opp >= 1 && !clutch_cand.contains_key(&t) {
                        clutch_cand.insert(t, al[0].clone());
                    }
                }
            }
        } else if k == "plant" {
            incr(&mut rf(st, &py_str(&e["actor"]))["plants"], &one);
        } else if k == "defuse" {
            incr(&mut rf(st, &py_str(&e["actor"]))["defuses"], &one);
        }
    }
    // `alive.get(...) is not None` is always true
    if let Some(c) = clutch_cand.get(&winner) {
        incr(&mut rf(st, c)["clutches"], &one);
    }
}

pub fn summary(state: &Value) -> Value {
    let mut out = vec![];
    let rounds = std::cmp::max(1, as_i(&state["round"]));
    for t in 0..2usize {
        for j in 0..5usize {
            let s = &state["stats"][t][j];
            let p = &state["teams"][t]["players"][j];
            let mut d = s.as_object().cloned().unwrap_or_default();
            let dmg = num_of(&s["damage"]).unwrap_or(0.0);
            d.insert("aid".into(), json!(format!("{t}:{j}")));
            d.insert("team".into(), json!(t));
            d.insert("id".into(), p["id"].clone());
            d.insert("nick".into(), p["nick"].clone());
            d.insert("adr".into(), json!(py::round_n(dmg / rounds as f64, 1)));
            out.push(Value::Object(d));
        }
    }
    Value::Array(out)
}

#[derive(Clone, Copy, Debug)]
pub struct Transform {
    pub x0: f64,
    pub y0: f64,
    pub scale: f64,
}

static TR: Lazy<Mutex<HashMap<String, Transform>>> = Lazy::new(|| Mutex::new(HashMap::new()));

/// `_transform(m)`
pub fn transform(m: &str) -> Transform {
    if let Some(t) = TR.lock().unwrap().get(m) {
        return *t;
    }
    let nodes = D::map_json(m)["nodes"].as_array().cloned().unwrap_or_default();
    // Python min()/max() over a list: keep the first extreme
    let fold = |k: usize, less: bool| -> f64 {
        let mut it = nodes.iter().map(|p| p[k].as_f64().unwrap_or(0.0));
        let mut best = it.next().unwrap_or(0.0);
        for v in it {
            if (less && v < best) || (!less && v > best) {
                best = v;
            }
        }
        best
    };
    let (x0, x1, y0, y1) = (fold(0, true), fold(0, false), fold(1, true), fold(1, false));
    let s_ = pmax(x1 - x0, y1 - y0) * 1.04;
    let t = Transform { x0: x0 - (s_ - (x1 - x0)) / 2.0, y0: y0 - (s_ - (y1 - y0)) / 2.0, scale: s_ };
    TR.lock().unwrap().insert(m.to_string(), t);
    t
}

pub fn map_layout(map_name: &str) -> Result<Value> {
    let m = map_id(map_name)?;
    let mj = D::map_json(&m);
    let tr = transform(&m);
    let (ox, oy, s_) = (tr.x0, tr.y0, tr.scale);
    let nz = |p: &Value| -> Value {
        let x = p[0].as_f64().unwrap_or(0.0);
        let y = p[1].as_f64().unwrap_or(0.0);
        json!([py::round_n((x - ox) / s_, 4), py::round_n((y - oy) / s_, 4)])
    };
    let empty = vec![];
    let nodes = mj["nodes"].as_array().unwrap_or(&empty);
    let mut edges: BTreeSet<(i64, i64)> = BTreeSet::new();
    for (i, c) in mj["conn"].as_array().unwrap_or(&empty).iter().enumerate() {
        for k in c.as_array().unwrap_or(&empty) {
            let (i, k) = (i as i64, as_i(k));
            edges.insert((i.min(k), i.max(k)));
        }
    }
    let mut sites = Map::new();
    for tp in mj["tactical"]["T"].as_array().unwrap_or(&empty) {
        if tp["alert"].as_str() == Some("PlantSite") {
            let key = py_str(&tp["site"]);
            let e = sites.entry(key).or_insert_with(|| json!([]));
            e.as_array_mut().unwrap().push(nz(&tp["p"]));
        }
    }
    let z: Vec<Value> = nodes
        .iter()
        .map(|p| match &p[2] {
            v if v.is_i64() || v.is_u64() => v.clone(), // round(int, 2) stays an int
            v => json!(py::round_n(v.as_f64().unwrap_or(0.0), 2)),
        })
        .collect();
    let spawn = |k: &str| -> Value { Value::Array(mj["spawn"][k].as_array().unwrap_or(&empty).iter().map(nz).collect()) };
    Ok(json!({"map": m, "nodes": nodes.iter().map(nz).collect::<Vec<_>>(), "z": z,
              "edges": edges.into_iter().map(|(a, b)| json!([a, b])).collect::<Vec<_>>(),
              "sites": sites, "spawn": {"T": spawn("T"), "CT": spawn("CT")},
              "transform": {"x0": ox, "y0": oy, "scale": s_,
                            "note": "u=(x-x0)/scale, v=(y-y0)/scale (map x/y plane, top-down); frames use the same u/v"}}))
}
