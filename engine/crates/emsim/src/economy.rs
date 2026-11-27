//! Round economy and buy queue (port of `emsim/economy.py`).  OWNER: economy/api agent.
//!
//! Python keeps player money/equipment in plain dicts inside the match state; here the dicts are
//! typed ([`EcoPlayer`], [`EcoTeam`], [`BuyConfig`]).  None of these intermediate dicts escape into
//! the match state or the round report (match.py only copies selected fields out of them), so the
//! typed form is observationally identical.  `from_json`/`to_json` convert to/from the Python
//! dict shapes (used by the api for the state and by the differential tests).

use crate::data as D;
use crate::py;
use crate::rng::NetRandom;
use serde_json::{json, Map, Value};

pub const PISTOL_BT: i64 = 0;
pub const FULL: i64 = 1;
pub const SEMI: i64 = 2;
pub const FORCE: i64 = 3;
pub const ECO: i64 = 4;
pub const BT_NAMES: [&str; 5] = ["Pistol", "FullBuy", "SemiBuy", "Force", "Eco"];
pub const H: i64 = 12;

pub const NOT_DECISIVE: i64 = 0;
pub const FOR_ATTACK: i64 = 1;
pub const FOR_DEFENCE: i64 = 2;
pub const FOR_BOTH: i64 = 3;
pub const EXTRA: i64 = 4;
pub const INT_MAX: i64 = 0x7FFF_FFFF;

pub const R5: [&str; 5] = ["ak47", "m4a1_silencer", "m4a1", "galilar", "famas"];
pub const RIFLES: [&str; 2] = ["ak47", "m4a1_silencer"];
pub const SMGS: [&str; 3] = ["mp7", "mp9", "mac10"];
pub const AWP: &str = "awp";

/// `BT_BY_NAME[name]`
pub fn bt_by_name(name: &str) -> Option<i64> {
    BT_NAMES.iter().position(|n| *n == name).map(|i| i as i64)
}

// ---------------------------------------------------------------- small helpers

/// Python truthiness of a JSON value.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map_or(true, |f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Python `max(a, b)` for floats (first argument wins ties).
#[inline]
fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// Python `min(a, b)` for floats (first argument wins ties).
#[inline]
fn pmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

#[inline]
fn contains(list: &[String], x: &str) -> bool {
    list.iter().any(|s| s == x)
}

/// `list.remove(x)` (first occurrence; Python raises when absent -- callers check first).
#[inline]
fn remove_first(list: &mut Vec<String>, x: &str) {
    if let Some(k) = list.iter().position(|s| s == x) {
        list.remove(k);
    }
}

fn str_list(v: &Value) -> Vec<String> {
    v.as_array()
        .map(|a| a.iter().map(|x| x.as_str().unwrap_or("").to_string()).collect())
        .unwrap_or_default()
}

fn str_of(v: &Value) -> String {
    v.as_str().unwrap_or("").to_string()
}

// ---------------------------------------------------------------- typed dicts

/// The player economy dict of match.py / economy.py (`dict(pstate entry)` plus the keys
/// settle_round / setup_buy_queue add).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct EcoPlayer {
    pub money: i64,
    pub weapon: String,
    pub pistol: String,
    pub items: Vec<String>,
    pub armor: i64,
    pub hp: i64,
    pub time_up_survived: bool,
    pub start_round_money: i64,
    pub bonus: i64,
    pub role: String,
    pub secondary: String,
    pub id: String,
    pub current_role: String,
    pub queued_drop: Vec<String>,
    pub queued_buy_drop: Vec<String>,
    pub queued_buy_loadout: Vec<String>,
    pub queued_receive_drop: Vec<String>,
}

impl EcoPlayer {
    /// From a Python player dict (missing keys -> defaults).
    pub fn from_json(v: &Value) -> Self {
        let i = |k: &str| v.get(k).and_then(|x| x.as_i64()).unwrap_or(0);
        let s = |k: &str| v.get(k).map(str_of).unwrap_or_default();
        let l = |k: &str| v.get(k).map(str_list).unwrap_or_default();
        EcoPlayer {
            money: i("money"),
            weapon: s("weapon"),
            pistol: s("pistol"),
            items: l("items"),
            armor: i("armor"),
            hp: i("hp"),
            time_up_survived: v.get("timeUpSurvived").map_or(false, truthy),
            start_round_money: i("startRoundMoney"),
            bonus: i("bonus"),
            role: s("role"),
            secondary: s("secondary"),
            id: s("id"),
            current_role: s("currentRole"),
            queued_drop: l("queuedDrop"),
            queued_buy_drop: l("queuedBuyDrop"),
            queued_buy_loadout: l("queuedBuyLoadout"),
            queued_receive_drop: l("queuedReceiveDrop"),
        }
    }

    /// Canonical dict with every field (key order fixed; used by the vector tests).
    pub fn to_json(&self) -> Value {
        json!({
            "money": self.money, "weapon": self.weapon, "pistol": self.pistol, "items": self.items,
            "armor": self.armor, "hp": self.hp, "timeUpSurvived": self.time_up_survived,
            "startRoundMoney": self.start_round_money, "bonus": self.bonus, "role": self.role,
            "secondary": self.secondary, "id": self.id, "currentRole": self.current_role,
            "queuedDrop": self.queued_drop, "queuedBuyDrop": self.queued_buy_drop,
            "queuedBuyLoadout": self.queued_buy_loadout, "queuedReceiveDrop": self.queued_receive_drop,
        })
    }
}

/// `{"handicap", "loseBonus", "players": [pdict]}` (TeamData of the new round).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct EcoTeam {
    pub handicap: f64,
    pub lose_bonus: i64,
    pub players: Vec<EcoPlayer>,
}

impl EcoTeam {
    pub fn from_json(v: &Value) -> Self {
        EcoTeam {
            handicap: v["handicap"].as_f64().unwrap_or(0.0),
            lose_bonus: v["loseBonus"].as_i64().unwrap_or(0),
            players: v["players"].as_array().map(|a| a.iter().map(EcoPlayer::from_json).collect()).unwrap_or_default(),
        }
    }

    pub fn to_json(&self) -> Value {
        json!({"handicap": self.handicap, "loseBonus": self.lose_bonus,
               "players": self.players.iter().map(EcoPlayer::to_json).collect::<Vec<_>>()})
    }
}

// ---------------------------------------------------------------- round number helpers (M §8.5)

/// IsNowShouldBeHalfTimeNumber(r) for 1-based round number r.
pub fn half_number(r: i64) -> i64 {
    if r == 1 {
        return 0;
    }
    if r == H + 1 {
        return 1;
    }
    if r > 2 * H && py::imod(r - 2 * H, 3) == 1 {
        return py::ifloordiv(r - 2 * H, 3) + 2;
    }
    -1
}

pub fn is_decisive_round(played: i64, s0: i64, s1: i64, first_team_attacking: bool) -> i64 {
    let n = played + 2;
    if half_number(n) != -1 {
        return FOR_BOTH;
    }
    if played > 2 * H - 1 {
        return EXTRA;
    }
    if s0 == H || s1 == H {
        if first_team_attacking {
            return if s0 == H { FOR_DEFENCE } else { FOR_ATTACK };
        }
        return if s1 == H { FOR_DEFENCE } else { FOR_ATTACK };
    }
    NOT_DECISIVE
}

pub fn is_map_finished(n: i64, s0: i64, s1: i64) -> bool {
    if n > 2 * H {
        let k = py::ifloordiv((n - 2 * H - 1).abs(), 6);
        return s0 == H + 3 * k + 4 || s1 == H + 3 * k + 4;
    }
    s0 == H + 1 || s1 == H + 1
}

// ---------------------------------------------------------------- settlement (economy §1.2/§1.4/§2)

fn clamp_money(v: i64) -> i64 {
    0.max(16000.min(v))
}

/// att/dfn: TeamData of the NEW round (copied from the previous round's end state);
/// last_*: player dicts at the end of the previous round.
#[allow(clippy::too_many_arguments)]
pub fn settle_round(
    att: &mut EcoTeam,
    dfn: &mut EcoTeam,
    last_att: &[EcoPlayer],
    last_def: &[EcoPlayer],
    last_result: Option<i64>,
    played: i64,
    r_a: f64,
    r_d: f64,
) {
    for (side, team, last) in [(0, &mut *att, last_att), (1, &mut *dfn, last_def)] {
        for (p, lp) in team.players.iter_mut().zip(last.iter()) {
            p.start_round_money = lp.money;
            p.bonus = 0;
            if lp.hp > 0 {
                p.weapon = lp.weapon.clone();
                p.pistol = lp.pistol.clone();
                let mut items = lp.items.clone();
                if contains(&items, "c4") {
                    remove_first(&mut items, "c4");
                }
                p.items = items;
                p.armor = lp.armor;
            } else {
                p.weapon = String::new();
                p.pistol = if side == 0 { "glock" } else { "usp_silencer" }.to_string();
                p.items = Vec::new();
                p.armor = 0;
            }
        }
    }
    let res = last_result;
    let attack_won = matches!(res, Some(1 | 4 | 6 | 7));
    let dead_t = last_att.iter().filter(|lp| lp.hp <= 0).count() as i64;

    fn settle(p: &mut EcoPlayer) {
        p.money = clamp_money(p.start_round_money + p.bonus);
    }
    let h_win = |team: &mut EcoTeam, floor: f64, r: f64| {
        if played <= 2 * H && team.handicap > floor {
            team.handicap = pmax(floor, team.handicap - 0.66 * r);
        }
        team.lose_bonus -= 1;
        if team.lose_bonus <= 0 {
            team.lose_bonus = 0;
            if played <= 2 * H {
                team.handicap = pmax(0.75, team.handicap - 0.66 * r);
            }
        }
    };
    let h_lose = |team: &mut EcoTeam, floor: f64, cap: f64, r: f64| {
        if played <= 2 * H && team.handicap < floor {
            team.handicap = floor;
        }
        team.lose_bonus += 1;
        if team.lose_bonus >= 4 {
            team.lose_bonus = 4;
            if played <= 2 * H {
                team.handicap = pmin(cap, team.handicap + r);
            }
        }
    };

    if !attack_won {
        for p in dfn.players.iter_mut() {
            p.bonus += 3250 + 50 * dead_t;
            if res == Some(2) {
                p.bonus += 250;
            }
            settle(p);
        }
        h_win(dfn, 1.1, r_d);
        let lb = att.lose_bonus;
        for p in att.players.iter_mut() {
            p.bonus += 1400 + 500 * lb;
            if res == Some(2) {
                p.bonus += 600;
            }
            if res == Some(3) && p.time_up_survived {
                p.bonus += -1400 - 500 * lb;
            }
            settle(p);
        }
        h_lose(att, 1.0, 1.25, r_a);
    } else {
        for p in att.players.iter_mut() {
            p.bonus += 3250;
            if matches!(res, Some(1 | 7)) {
                p.bonus += 250;
            }
            settle(p);
        }
        h_win(att, 1.0, r_a);
        let lb = dfn.lose_bonus;
        for p in dfn.players.iter_mut() {
            p.bonus += 1400 + 500 * lb + 50 * dead_t;
            settle(p);
        }
        h_lose(dfn, 1.1, 1.35, r_d);
    }
}

pub fn half_reset(att: &mut EcoTeam, dfn: &mut EcoTeam, played: i64) {
    let money = if played == 0 || played == H { 800 } else { 10000 };
    for (side, team) in [(0, &mut *att), (1, &mut *dfn)] {
        team.lose_bonus = 1;
        for p in team.players.iter_mut() {
            p.money = money;
            p.start_round_money = money;
            p.weapon = String::new();
            p.pistol = if side == 0 { "glock" } else { "usp_silencer" }.to_string();
            p.items = Vec::new();
            p.armor = 0;
        }
    }
}

pub fn equip_value(p: &EcoPlayer) -> i64 {
    D::cost(&p.weapon) + D::cost(&p.pistol) + p.items.iter().map(|i| D::cost(i)).sum::<i64>()
}

pub fn recommend(team: &EcoTeam, k: i64, played: i64, last_result: Option<i64>) -> i64 {
    let total: i64 = team.players.iter().map(|p| equip_value(p) + p.money).sum();
    let last_half_next = half_number(played + 2) != -1;
    if total >= 32500 {
        return FULL;
    }
    if total >= 25000 {
        return FULL;
    }
    if total >= 17500 {
        return SEMI;
    }
    if total >= 7500 {
        let mut rec = if last_half_next { FORCE } else { ECO };
        if total >= 15000 {
            rec = FORCE;
            let def_won = matches!(last_result, Some(2 | 3 | 5));
            let won = if k == 1 { def_won } else { !def_won };
            if won {
                rec = SEMI;
            }
        }
        return rec;
    }
    if last_half_next {
        FORCE
    } else {
        ECO
    }
}

// ---------------------------------------------------------------- default BuyConfig (buyconfig_defaults §2)

/// The BuyConfig dict (`default_config` result, or a tactic's `customBuyConfig`).
#[derive(Clone, Debug, PartialEq)]
pub struct BuyConfig {
    /// Normal managed gun buys reserve the first utility slot for a smoke.
    pub smoke_first: bool,
    pub distribute_utility: bool,
    pub left_money_cap: i64,
    pub mandatory_buy_number: Vec<(String, i64)>,
    pub mandatory_buy_chance: Vec<(String, f64)>,
    pub sniper_to_pick: Vec<String>,
    pub sniper_chance: (Vec<String>, f64),
    pub sniper_random: Vec<String>,
    pub rifler_to_pick: Vec<String>,
    pub rifler_chance: (Vec<String>, f64),
    pub rifler_random: Vec<String>,
    pub items_buy_number: Vec<(String, i64)>,
    pub items_buy_chance: Vec<(String, f64)>,
    pub consumables_first: bool,
    pub side: i64,
    pub other_posible_items: Vec<String>,
}

fn sv(xs: &[&str]) -> Vec<String> {
    xs.iter().map(|s| s.to_string()).collect()
}

fn pairs_i(v: &Value) -> Vec<(String, i64)> {
    v.as_array()
        .map(|a| a.iter().map(|p| (str_of(&p[0]), p[1].as_i64().unwrap_or(0))).collect())
        .unwrap_or_default()
}

fn pairs_f(v: &Value) -> Vec<(String, f64)> {
    v.as_array()
        .map(|a| a.iter().map(|p| (str_of(&p[0]), p[1].as_f64().unwrap_or(0.0))).collect())
        .unwrap_or_default()
}

fn chance(v: &Value) -> (Vec<String>, f64) {
    (str_list(&v[0]), v[1].as_f64().unwrap_or(0.0))
}

impl BuyConfig {
    /// From the Python dict shape (tuples as 2-element arrays).  Used for a tactic's
    /// `customBuyConfig` (none of the shipped tactics has one) and by the tests.
    pub fn from_json(v: &Value) -> Self {
        BuyConfig {
            smoke_first: false,
            distribute_utility: false,
            left_money_cap: v["leftMoneyCap"].as_i64().unwrap_or(0),
            mandatory_buy_number: pairs_i(&v["mandatoryBuyNumber"]),
            mandatory_buy_chance: pairs_f(&v["mandatoryBuyChance"]),
            sniper_to_pick: str_list(&v["sniperToPick"]),
            sniper_chance: chance(&v["sniperChance"]),
            sniper_random: str_list(&v["sniperRandom"]),
            rifler_to_pick: str_list(&v["riflerToPick"]),
            rifler_chance: chance(&v["riflerChance"]),
            rifler_random: str_list(&v["riflerRandom"]),
            items_buy_number: pairs_i(&v["itemsBuyNumber"]),
            items_buy_chance: pairs_f(&v["itemsBuyChance"]),
            consumables_first: truthy(&v["consumablesFirst"]),
            side: v["side"].as_i64().unwrap_or(0),
            other_posible_items: str_list(&v["otherPosibleItems"]),
        }
    }

    /// The Python dict, same key order as `default_config` builds it.
    pub fn to_json(&self) -> Value {
        let pi = |v: &Vec<(String, i64)>| Value::Array(v.iter().map(|(a, b)| json!([a, b])).collect());
        let pf = |v: &Vec<(String, f64)>| Value::Array(v.iter().map(|(a, b)| json!([a, b])).collect());
        let mut m = Map::new();
        m.insert("leftMoneyCap".into(), json!(self.left_money_cap));
        m.insert("mandatoryBuyNumber".into(), pi(&self.mandatory_buy_number));
        m.insert("mandatoryBuyChance".into(), pf(&self.mandatory_buy_chance));
        m.insert("sniperToPick".into(), json!(self.sniper_to_pick));
        m.insert("sniperChance".into(), json!([self.sniper_chance.0, self.sniper_chance.1]));
        m.insert("sniperRandom".into(), json!(self.sniper_random));
        m.insert("riflerToPick".into(), json!(self.rifler_to_pick));
        m.insert("riflerChance".into(), json!([self.rifler_chance.0, self.rifler_chance.1]));
        m.insert("riflerRandom".into(), json!(self.rifler_random));
        m.insert("itemsBuyNumber".into(), pi(&self.items_buy_number));
        m.insert("itemsBuyChance".into(), pf(&self.items_buy_chance));
        m.insert("consumablesFirst".into(), json!(self.consumables_first));
        m.insert("side".into(), json!(self.side));
        m.insert("otherPosibleItems".into(), json!(self.other_posible_items));
        Value::Object(m)
    }
}

fn basic_rules(tac: Option<&Value>) -> Vec<&str> {
    tac.and_then(|t| t.get("basicRules"))
        .and_then(|r| r.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str()).collect())
        .unwrap_or_default()
}

pub fn default_config(side: i64, bt: i64, decisive: bool, nuke_dust: bool, tac: Option<&Value>) -> BuyConfig {
    let mut c = BuyConfig {
        smoke_first: false,
        distribute_utility: false,
        left_money_cap: 0,
        mandatory_buy_number: vec![],
        mandatory_buy_chance: vec![],
        sniper_to_pick: vec![],
        sniper_chance: (sv(&[""]), 0.0),
        sniper_random: vec![],
        rifler_to_pick: vec![],
        rifler_chance: (sv(&[""]), 0.0),
        rifler_random: vec![],
        items_buy_number: vec![],
        items_buy_chance: vec![],
        consumables_first: false,
        side,
        other_posible_items: vec![],
    };
    let r5 = || sv(&R5);
    let ib = |xs: &[(&str, f64)]| xs.iter().map(|(a, b)| (a.to_string(), *b)).collect::<Vec<_>>();
    if side == 0 {
        if bt == ECO {
            c.left_money_cap = if decisive { 0 } else { 1650 };
            c.sniper_to_pick = r5();
            c.sniper_chance = (vec![], 0.0);
            c.sniper_random = sv(&["deagle", "tec9", "p250", "elite"]);
            c.rifler_to_pick = r5();
            c.rifler_chance = (vec![], 0.0);
            c.rifler_random = sv(&["deagle", "tec9", "p250", "elite"]);
        } else if bt == FORCE {
            c.left_money_cap = 0;
            c.sniper_to_pick = r5();
            c.sniper_chance = (vec![], 0.0);
            c.sniper_random = if nuke_dust { sv(&["ssg08", "deagle", "galilar"]) } else { sv(&["deagle", "galilar"]) };
            c.rifler_to_pick = r5();
            c.rifler_chance = (vec![], 0.0);
            c.rifler_random = sv(&["galilar", "deagle", "mac10", "mp7"]);
            c.items_buy_chance = ib(&[("armor", 1.0)]);
        } else if bt == SEMI {
            c.left_money_cap = if decisive { 0 } else { 1000 };
            c.sniper_to_pick = r5();
            c.sniper_chance = (sv(&["ak47", "galilar"]), 1.0);
            c.rifler_to_pick = r5();
            c.rifler_chance = (sv(&["ak47", "galilar"]), 1.0);
            c.items_buy_chance = ib(&[("armor", 1.0)]);
        } else if bt == FULL {
            c.left_money_cap = 0;
            c.sniper_to_pick = r5();
            c.sniper_chance = (sv(&["ak47", "galilar"]), 1.0);
            c.rifler_to_pick = r5();
            c.rifler_chance = (sv(&["ak47", "galilar"]), 1.0);
            c.items_buy_chance = ib(&[("armor_helmet", 1.0), ("armor", 1.0)]);
        } else {
            c.left_money_cap = 0;
            c.mandatory_buy_chance = ib(&[("armor", 0.66)]);
            c.sniper_chance = (sv(&["p250"]), 0.5);
            c.rifler_chance = (sv(&["p250"]), 0.5);
        }
        c.other_posible_items = sv(&["flashbang", "flashbang", "smokegrenade", "molotov", "hegrenade"]);
    } else {
        if bt == ECO {
            c.left_money_cap = if decisive { 0 } else { 1650 };
            c.sniper_to_pick = r5();
            c.sniper_chance = (vec![], 0.0);
            c.sniper_random = sv(&["deagle", "fiveseven", "p250", "elite"]);
            c.rifler_to_pick = r5();
            c.rifler_chance = (vec![], 0.0);
            c.rifler_random = sv(&["deagle", "fiveseven", "p250", "elite"]);
        } else if bt == FORCE {
            c.left_money_cap = 0;
            c.mandatory_buy_number = vec![("defuser".to_string(), 1)];
            c.sniper_to_pick = r5();
            c.sniper_chance = (vec![], 0.0);
            c.sniper_random = if nuke_dust { sv(&["ssg08", "deagle", "famas"]) } else { sv(&["deagle", "famas"]) };
            c.rifler_to_pick = r5();
            c.rifler_chance = (vec![], 0.0);
            c.rifler_random = sv(&["deagle", "mp9", "mp7", "famas"]);
            c.items_buy_chance = ib(&[("armor", 1.0)]);
        } else if bt == SEMI {
            c.left_money_cap = if decisive { 0 } else { 1000 };
            c.mandatory_buy_number = vec![("defuser".to_string(), 2)];
            c.sniper_to_pick = r5();
            c.sniper_chance = (sv(&["m4a1_silencer", "famas"]), 1.0);
            c.rifler_to_pick = r5();
            c.rifler_chance = (sv(&["m4a1_silencer", "famas"]), 1.0);
            c.items_buy_chance = ib(&[("armor", 1.0)]);
        } else if bt == FULL {
            c.left_money_cap = 0;
            c.sniper_to_pick = r5();
            c.sniper_chance = (sv(&["m4a1_silencer", "famas"]), 1.0);
            c.rifler_to_pick = r5();
            c.rifler_chance = (sv(&["m4a1_silencer", "famas"]), 1.0);
            c.items_buy_chance = ib(&[("armor_helmet", 1.0), ("armor", 1.0), ("defuser", 1.0)]);
        } else {
            c.left_money_cap = 0;
            c.mandatory_buy_number = vec![("defuser".to_string(), 1)];
            c.mandatory_buy_chance = ib(&[("armor", 0.66)]);
            c.sniper_chance = (sv(&["p250"]), 0.5);
            c.rifler_chance = (sv(&["p250"]), 0.5);
        }
        c.other_posible_items = sv(&["flashbang", "flashbang", "smokegrenade", "incgrenade", "hegrenade"]);
    }
    if tac.is_some() {
        let rules = basic_rules(tac);
        if rules.contains(&"basic_t_zeroBuy") || rules.contains(&"basic_ct_zeroBuy") {
            c.left_money_cap = INT_MAX;
        }
    }
    c
}

/// `List<int>.Sort(Comparison)` for small n (.NET ArraySortHelper IntroSort small cases):
/// n==2 SwapIfGreater(0,1); n==3 (0,1),(0,2),(1,2); otherwise insertion sort.  Ported literally
/// (py: economy.py:226); NOT a stable sort.
pub fn sort_unstable<T: Copy, F: FnMut(T, T) -> i32>(lst: &mut [T], mut key_cmp: F) {
    let n = lst.len();
    let mut swap_if_greater = |lst: &mut [T], i: usize, j: usize| {
        if key_cmp(lst[i], lst[j]) > 0 {
            lst.swap(i, j);
        }
    };
    if n < 2 {
        return;
    }
    if n == 2 {
        swap_if_greater(lst, 0, 1);
        return;
    }
    if n == 3 {
        swap_if_greater(lst, 0, 1);
        swap_if_greater(lst, 0, 2);
        swap_if_greater(lst, 1, 2);
        return;
    }
    for i in 0..n - 1 {
        let t = lst[i + 1];
        let mut j = i as isize;
        while j >= 0 && key_cmp(t, lst[j as usize]) < 0 {
            lst[(j + 1) as usize] = lst[j as usize];
            j -= 1;
        }
        lst[(j + 1) as usize] = t;
    }
}

#[inline]
fn cmp_i(a: i64, b: i64) -> i32 {
    (a > b) as i32 - (a < b) as i32
}

// ---------------------------------------------------------------- SetupBuyQueue (economy_setupbuyqueue §3)

/// Per-side working state of `setup_buy_queue` (the Python closures' captured locals).
struct SideBuy<'a> {
    p: &'a mut [EcoPlayer],
    money: Vec<i64>,
    weapons: Vec<String>,
    pistols: Vec<String>,
    dropped: Vec<String>,
    plan: bool,
    cheapest: i64,
}

impl SideBuy<'_> {
    fn has_helmet(&self, i: usize) -> bool {
        contains(&self.p[i].items, "armor_helmet")
    }

    fn helmet_covers_vest(&self, i: usize, key: &str) -> bool {
        if (key == "armor" || key == "helmet") && self.p[i].armor >= 80 {
            return self.has_helmet(i);
        }
        false
    }

    fn armour_to_queue(&self, i: usize, key: &str) -> String {
        if key == "armor_helmet" && self.has_helmet(i) {
            return "armor".into();
        }
        key.to_string()
    }

    fn needed_armour(&self, i: usize, wh: bool) -> &'static str {
        let hh = if wh { self.has_helmet(i) } else { false };
        if self.p[i].armor >= 80 {
            return if wh && !hh { "helmet" } else { "" };
        }
        if wh && !hh {
            "armor_helmet"
        } else {
            "armor"
        }
    }

    fn kit_reserve(&self, i: usize, gun_after: &str) -> i64 {
        let wh = self.plan || !SMGS.contains(&gun_after);
        let a = self.needed_armour(i, wh);
        (if a.is_empty() { 0 } else { D::cost(a) }) + 2 * self.cheapest
    }

    /// `P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])`
    fn drop_current(&mut self, i: usize) {
        let w = self.weapons[i].clone();
        self.p[i].queued_drop.push(w.clone());
        self.dropped.push(w);
    }

    fn try_gun_armour(&mut self, i: usize, gun: &str, wh: bool) -> bool {
        let gc = if gun.is_empty() { 0 } else { D::cost(gun) };
        let arm = self.needed_armour(i, wh);
        let ac = if arm.is_empty() { 0 } else { D::cost(arm) };
        if self.money[i] < ac + gc {
            return false;
        }
        if !arm.is_empty() {
            self.p[i].queued_buy_loadout.push(arm.to_string());
            self.money[i] -= ac;
        }
        if !gun.is_empty() {
            if !self.weapons[i].is_empty() {
                self.drop_current(i);
            }
            self.p[i].queued_buy_loadout.push(gun.to_string());
            self.money[i] -= gc;
            self.weapons[i] = gun.to_string();
        }
        true
    }

    fn buy_item(&mut self, i: usize, item: &str, armour_check_plain: bool) {
        if contains(&self.p[i].items, item) || self.helmet_covers_vest(i, item) {
            if !item.contains("armor") {
                return;
            }
            if self.p[i].armor >= 80 {
                return;
            }
            let q = self.armour_to_queue(i, item);
            if self.money[i] < D::cost(&q) {
                return;
            }
            self.money[i] -= D::cost(&q);
            self.p[i].queued_buy_loadout.push(q);
            return;
        }
        if item == "armor_helmet" && self.p[i].armor == 100 && self.money[i] >= D::cost("helmet") {
            self.p[i].queued_buy_loadout.push("helmet".into());
            self.money[i] -= D::cost("helmet");
            return;
        }
        if self.money[i] < D::cost(item) {
            return;
        }
        if armour_check_plain && item.contains("armor") && self.p[i].armor >= 80 {
            return;
        }
        self.p[i].queued_buy_loadout.push(item.to_string());
        self.money[i] -= D::cost(item);
    }

    fn armour_prefilter(&self, i: usize, item: &str) -> bool {
        if item.contains("armor") {
            if self.p[i].queued_buy_loadout.iter().any(|q| q.contains("armor")) {
                return false;
            }
            if self.p[i].queued_buy_loadout.iter().any(|q| q.contains("helmet")) {
                return false;
            }
        }
        true
    }

    fn consumables<F: Fn(usize) -> i64>(&mut self, cfg: &BuyConfig, rng: &mut NetRandom, limit_of: F) {
        for i in 0..self.p.len() {
            let mut gcount = 0i64;
            let mut pool = cfg.other_posible_items.clone();
            for it in &self.p[i].items {
                if D::itype(it) == Some(D::GRENADE) {
                    gcount += 1;
                }
                if contains(&pool, it) {
                    remove_first(&mut pool, it);
                }
            }
            let lim = limit_of(i);
            if gcount < lim {
                for _ in 0..(lim - gcount) {
                    if pool.is_empty() {
                        break;
                    }
                    let fire = if cfg.other_posible_items.iter().any(|v| v == "incgrenade") { "incgrenade" } else { "molotov" };
                    let preferred = match i { 0 | 3 => "hegrenade", 1 => "flashbang", _ => fire };
                    // Two players carry lane denial before a smoke. The other
                    // three can provide the first screen even on a limited buy.
                    let reserve_fire = cfg.distribute_utility && preferred == fire
                        && pool.iter().any(|v| v == fire) && self.money[i] >= D::cost(fire);
                    let smoke = cfg.smoke_first && !reserve_fire && self.money[i] >= D::cost("smokegrenade");
                    let r = if let Some(j) = pool.iter().position(|s| smoke && s == "smokegrenade") {
                        j
                    } else if let Some(j) = pool.iter().position(|s| {
                        cfg.distribute_utility && s == preferred && self.money[i] >= D::cost(s)
                    }) {
                        j
                    } else {
                        rng.next(0, pool.len() as i64) as usize
                    };
                    let it = pool[r].clone();
                    if self.money[i] >= D::cost(&it) {
                        self.money[i] -= D::cost(&it);
                        self.p[i].queued_buy_loadout.push(it);
                        pool.remove(r);
                    }
                }
            }
        }
    }

    /// `if w != "": drop w; dropped.remove(r); P[i].queuedReceiveDrop.append(r); weapons[i] = r`
    fn take_dropped(&mut self, i: usize, r: &str) {
        let w = self.weapons[i].clone();
        if !w.is_empty() {
            self.p[i].queued_drop.push(w.clone());
            self.dropped.push(w);
        }
        remove_first(&mut self.dropped, r);
        self.p[i].queued_receive_drop.push(r.to_string());
        self.weapons[i] = r.to_string();
    }

    fn buy_alt(&mut self, i: usize, w: &str) {
        if D::itype(w) != Some(D::PISTOL) {
            if !self.weapons[i].is_empty() {
                self.drop_current(i);
            }
            self.weapons[i] = w.to_string();
        } else {
            self.pistols[i] = w.to_string();
        }
        self.money[i] -= D::cost(w);
        self.p[i].queued_buy_loadout.push(w.to_string());
    }
}

/// teams_pd: [attack players, defence players]; sets the queues (and `currentRole`) on each
/// player.  rng: SimulationMod.isolatedSimRandom.  prev_winner / player_team: side indices
/// (0 attack, 1 defence of THIS round) or None.  py: economy.py:254
#[allow(clippy::too_many_arguments)]
pub fn setup_buy_queue(
    teams_pd: [&mut [EcoPlayer]; 2],
    buy_types: [i64; 2],
    configs_null: [bool; 2],
    cfgs: [&BuyConfig; 2],
    rng: &mut NetRandom,
    second_round_of_half: bool,
    nuke_dust: bool,
    prev_winner: Option<usize>,
    player_team: Option<usize>,
    tactics: [Option<&Value>; 2],
) {
    let teams: [&mut [EcoPlayer]; 2] = teams_pd;
    // role normalisation (economy §5.1)
    for side in 0..2 {
        let pl = &mut *teams[side];
        // `tac.get("basicRules", []) if tac else []` (a TacticsData dict is never empty)
        let tac = tactics[side].filter(|t| truthy(t));
        let rules = basic_rules(tac);
        let mut max_snipers = 1;
        if rules.contains(&"basic_t_2Snipers") || rules.contains(&"basic_ct_2Snipers") {
            max_snipers = 2;
        }
        if rules.contains(&"basic_t_noSnipers") || rules.contains(&"basic_ct_noSnipers") {
            max_snipers = 0;
        }
        let mut n_sn = 0;
        for p in pl.iter_mut() {
            p.current_role = p.role.clone();
            if p.current_role == "sniper" {
                if n_sn >= max_snipers {
                    p.current_role = "rifler".into();
                } else {
                    n_sn += 1;
                }
            }
        }
        if n_sn < max_snipers {
            for p in pl.iter_mut() {
                if n_sn >= max_snipers {
                    break;
                }
                if p.current_role != "sniper" && p.secondary == "sniper" {
                    p.current_role = "sniper".into();
                    n_sn += 1;
                }
            }
            for p in pl.iter_mut() {
                if n_sn >= max_snipers {
                    break;
                }
                if p.current_role != "sniper" {
                    p.current_role = "sniper".into();
                    n_sn += 1;
                }
            }
        }
        for p in pl.iter_mut() {
            p.queued_drop = vec![];
            p.queued_buy_drop = vec![];
            p.queued_buy_loadout = vec![];
            p.queued_receive_drop = vec![];
        }
    }

    for side in 0..2 {
        let cfg = cfgs[side];
        let n = teams[side].len();
        let bt = buy_types[side];
        let cnull = configs_null[side];
        let plan = if second_round_of_half
            && cnull
            && bt != PISTOL_BT
            && cfg.left_money_cap != INT_MAX
            && prev_winner == Some(side)
        {
            if bt == ECO {
                player_team != Some(side)
            } else {
                true
            }
        } else {
            false
        };
        let plan_full = cnull && bt != PISTOL_BT && (bt != ECO || plan);
        let reserve = if plan { 0 } else { cfg.left_money_cap };
        let mut upgraded = vec![false; n];
        let mut glimit = vec![4i64; n];
        let pl = &mut *teams[side];
        let mut s = SideBuy {
            money: pl.iter().map(|p| p.money - reserve).collect(),
            weapons: pl.iter().map(|p| p.weapon.clone()).collect(),
            pistols: pl.iter().map(|p| p.pistol.clone()).collect(),
            p: pl,
            dropped: vec![],
            plan,
            cheapest: 200,
        };
        let cside = cfg.side as usize;

        // 3.2 mandatoryBuyNumber
        for (item, number) in &cfg.mandatory_buy_number {
            let mut lst: Vec<usize> = (0..n).collect();
            let mut k = 0i64;
            while k < n as i64 - number {
                let r = rng.next(0, lst.len() as i64) as usize;
                lst.remove(r);
                k += 1;
            }
            for i in 0..n {
                if lst.contains(&i) {
                    s.buy_item(i, item, true);
                }
            }
        }
        // 3.3 mandatoryBuyChance
        for i in 0..n {
            for (item, ch) in &cfg.mandatory_buy_chance {
                let r = rng.f();
                if *ch > r {
                    s.buy_item(i, item, false);
                }
            }
        }
        // 3.4 consumables first
        if cfg.consumables_first {
            s.consumables(cfg, rng, |_| 4);
        }
        // 3.5 AWP handling
        for i in 0..n {
            if s.p[i].current_role != "sniper" && s.weapons[i] == AWP {
                s.p[i].queued_drop.push(AWP.into());
                s.dropped.push(AWP.into());
                s.weapons[i] = String::new();
            }
        }
        for i in 0..n {
            if s.p[i].current_role == "sniper" && s.weapons[i] != AWP && contains(&s.dropped, AWP) {
                s.take_dropped(i, AWP);
                break;
            }
        }
        let mut ch = INT_MAX;
        for it in &cfg.other_posible_items {
            ch = ch.min(D::cost(it));
        }
        s.cheapest = if ch == INT_MAX { 200 } else { ch };
        let mut missing = 0i64;
        let awp_cost = D::cost(AWP);
        for i in 0..n {
            if s.p[i].current_role == "sniper" && s.weapons[i] != AWP {
                if s.money[i] < awp_cost + s.kit_reserve(i, AWP) {
                    missing += 1;
                    continue;
                }
                if !s.weapons[i].is_empty() {
                    s.drop_current(i);
                }
                s.money[i] -= awp_cost;
                s.p[i].queued_buy_loadout.push(AWP.into());
                s.weapons[i] = AWP.into();
            }
        }
        if missing > 0 {
            let mut donors: Vec<usize> = vec![];
            for i in 0..n {
                let gun = if !s.weapons[i].is_empty() { s.weapons[i].clone() } else { RIFLES[cside].to_string() };
                let gc = if !s.weapons[i].is_empty() { 0 } else { D::cost(&gun) };
                if s.money[i] >= s.kit_reserve(i, &gun) + gc + awp_cost {
                    donors.push(i);
                }
            }
            {
                let money = &s.money;
                let pp = &*s.p;
                sort_unstable(&mut donors, |a, b| {
                    let a_s = pp[a].current_role == "sniper";
                    let b_s = pp[b].current_role == "sniper";
                    if a_s == b_s {
                        return cmp_i(money[a], money[b]);
                    }
                    if a_s {
                        1
                    } else {
                        -1
                    }
                });
            }
            for &d in &donors {
                s.money[d] -= awp_cost;
                s.p[d].queued_buy_drop.push(AWP.into());
                s.dropped.push(AWP.into());
                missing -= 1;
                if missing == 0 {
                    break;
                }
            }
            if missing > 0 {
                for i in 0..n {
                    if s.p[i].current_role == "sniper" && s.weapons[i] != AWP && s.money[i] >= awp_cost {
                        if !s.weapons[i].is_empty() {
                            s.drop_current(i);
                        }
                        s.money[i] -= awp_cost;
                        s.p[i].queued_buy_loadout.push(AWP.into());
                        s.weapons[i] = AWP.into();
                        missing -= 1;
                        if missing == 0 {
                            break;
                        }
                    }
                }
            }
        }
        // 3.6 distribute dropped AWPs / rifles
        for i in 0..n {
            let w = s.weapons[i].clone();
            if s.p[i].current_role != "sniper" {
                if RIFLES.contains(&w.as_str()) {
                    continue;
                }
                for r in RIFLES {
                    if contains(&s.dropped, r) {
                        s.take_dropped(i, r);
                        break;
                    }
                }
            } else {
                if w == AWP {
                    continue;
                }
                if contains(&s.dropped, AWP) {
                    s.take_dropped(i, AWP);
                } else {
                    for r in RIFLES {
                        if contains(&s.dropped, r) {
                            s.take_dropped(i, r);
                            s.p[i].current_role = "rifler".into();
                            break;
                        }
                    }
                }
            }
        }
        // 3.7 main gun plan
        if plan_full {
            let ladder: [&str; 4] =
                if cside == 0 { ["ak47", "galilar", "mp7", "mac10"] } else { ["m4a1_silencer", "famas", "mp7", "mp9"] };
            let start_idx = if bt == FORCE && !plan { 1 } else { 0 };
            let mut poorest2: Vec<usize> = vec![];
            if plan {
                let mut riflers: Vec<usize> = (0..n).filter(|&i| s.p[i].current_role != "sniper").collect();
                {
                    let money = &s.money;
                    sort_unstable(&mut riflers, |a, b| cmp_i(money[a], money[b]));
                }
                poorest2 = riflers.into_iter().take(2).collect();
            }
            for i in 0..n {
                let sniper_no_awp = s.p[i].current_role == "sniper" && s.weapons[i] != AWP;
                upgraded[i] = true;
                let mut start = start_idx;
                if sniper_no_awp || (plan && !poorest2.contains(&i)) {
                    start = 2;
                }
                let mut bought = false;
                if !s.weapons[i].is_empty() {
                    let cur = D::cost(&s.weapons[i]);
                    let mut k = start;
                    while k < 4 && !bought {
                        let g = ladder[k];
                        if D::cost(g) <= cur {
                            break;
                        }
                        if k < 2 || plan {
                            bought = s.try_gun_armour(i, g, true) || s.try_gun_armour(i, g, false);
                        } else {
                            bought = s.try_gun_armour(i, g, false);
                        }
                        k += 1;
                    }
                    if !bought {
                        let wh = if plan {
                            true
                        } else if sniper_no_awp {
                            false
                        } else {
                            !SMGS.contains(&s.weapons[i].as_str())
                        };
                        if !s.try_gun_armour(i, "", wh) {
                            s.try_gun_armour(i, "", false);
                        }
                    }
                } else {
                    if nuke_dust && sniper_no_awp {
                        if plan {
                            bought = s.try_gun_armour(i, "ssg08", true) || s.try_gun_armour(i, "ssg08", false);
                        } else {
                            bought = s.try_gun_armour(i, "ssg08", false);
                        }
                    }
                    let mut k = start;
                    while k < 4 && !bought {
                        let g = ladder[k];
                        if k < 2 || plan {
                            bought = s.try_gun_armour(i, g, true) || s.try_gun_armour(i, g, false);
                        } else {
                            bought = s.try_gun_armour(i, g, false);
                        }
                        k += 1;
                    }
                    if !bought {
                        s.try_gun_armour(i, "", false);
                    }
                }
                if sniper_no_awp && (s.weapons[i].is_empty() || SMGS.contains(&s.weapons[i].as_str())) {
                    glimit[i] = 2;
                    s.money[i] += -1500;
                }
            }
        }
        // 3.8 riflers without rifle
        let mut cnt = 0i64;
        for i in 0..n {
            if s.p[i].current_role == "rifler" {
                if upgraded[i] {
                    if s.weapons[i].is_empty() {
                        cnt += 1;
                    }
                    continue;
                }
                if RIFLES.contains(&s.weapons[i].as_str()) {
                    continue;
                }
                let rifle = RIFLES[cside];
                if s.money[i] < D::cost(rifle) {
                    cnt += 1;
                    continue;
                }
                if !s.weapons[i].is_empty() {
                    s.drop_current(i);
                }
                s.money[i] -= D::cost(rifle);
                s.p[i].queued_buy_loadout.push(rifle.into());
                s.weapons[i] = rifle.into();
            }
        }
        if cnt > 0 {
            for i in 0..n {
                let rifle = RIFLES[cside];
                if s.money[i] < D::cost(rifle) {
                    continue;
                }
                s.money[i] -= D::cost(rifle);
                s.p[i].queued_buy_drop.push(rifle.into());
                s.dropped.push(rifle.into());
                cnt -= 1;
                if cnt == 0 {
                    break;
                }
            }
        }
        // 3.9 second distribution
        for i in 0..n {
            let w = s.weapons[i].clone();
            if w != AWP && !RIFLES.contains(&w.as_str()) {
                for r in RIFLES {
                    if contains(&s.dropped, r) {
                        s.take_dropped(i, r);
                        s.p[i].current_role = "rifler".into();
                        break;
                    }
                }
            }
        }
        // 3.10 alternative weapons
        for i in 0..n {
            let (to_pick, chance_kv, rnd_list) = if s.p[i].current_role != "sniper" {
                if RIFLES.contains(&s.weapons[i].as_str()) {
                    continue;
                }
                (&cfg.rifler_to_pick, &cfg.rifler_chance, &cfg.rifler_random)
            } else {
                if s.weapons[i] == AWP {
                    continue;
                }
                (&cfg.sniper_to_pick, &cfg.sniper_chance, &cfg.sniper_random)
            };
            if !upgraded[i] {
                let mut done = false;
                for w in to_pick {
                    if contains(&s.dropped, w) {
                        s.take_dropped(i, w);
                        done = true;
                        break;
                    }
                }
                if !done {
                    let r = rng.f();
                    if chance_kv.1 > r {
                        for w in &chance_kv.0 {
                            if !w.is_empty() && s.money[i] >= D::cost(w) {
                                s.buy_alt(i, w);
                                done = true;
                                break;
                            }
                        }
                    }
                    if !done {
                        let mut lst = rnd_list.clone();
                        let mut k = lst.len() as i64 - 1;
                        while k > 0 {
                            let j = rng.next(0, k + 1) as usize;
                            lst.swap(j, k as usize);
                            k -= 1;
                        }
                        for w in &lst {
                            if s.money[i] >= D::cost(w) {
                                s.buy_alt(i, w);
                                break;
                            }
                        }
                    }
                }
            }
            if s.weapons[i].is_empty() && !s.dropped.is_empty() {
                let r = rng.next(0, s.dropped.len() as i64) as usize;
                let w = s.dropped[r].clone();
                remove_first(&mut s.dropped, &w); // py: `dropped.remove(w)` -- first occurrence, not index r
                s.p[i].queued_receive_drop.push(w.clone());
                s.weapons[i] = w;
            }
        }
        // 3.11 pistol upgrade
        if plan_full {
            let pl_list = ["deagle", if cside == 0 { "tec9" } else { "fiveseven" }, "p250", "elite"];
            for i in 0..n {
                if !upgraded[i] || !s.weapons[i].is_empty() {
                    continue;
                }
                let cur = if s.pistols[i].is_empty() { 0 } else { D::cost(&s.pistols[i]) };
                for p_ in pl_list {
                    let c = D::cost(p_);
                    if c <= cur {
                        break;
                    }
                    if s.money[i] < c {
                        continue;
                    }
                    s.p[i].queued_buy_loadout.push(p_.into());
                    s.money[i] -= c;
                    s.pistols[i] = p_.into();
                    break;
                }
            }
        }
        // 3.12 itemsBuyNumber
        for (item, number) in &cfg.items_buy_number {
            let mut lst: Vec<usize> = (0..n).collect();
            let mut k = 0i64;
            while k < n as i64 - number {
                let r = rng.next(0, lst.len() as i64) as usize;
                lst.remove(r);
                k += 1;
            }
            for i in 0..n {
                if lst.contains(&i) && s.armour_prefilter(i, item) {
                    s.buy_item(i, item, false);
                }
            }
        }
        // 3.13 itemsBuyChance
        for i in 0..n {
            for (item, chance) in &cfg.items_buy_chance {
                let r = rng.f();
                if *chance > r && s.armour_prefilter(i, item) {
                    s.buy_item(i, item, false);
                }
            }
        }
        // 3.14 late consumables
        if !cfg.consumables_first {
            let gl = glimit.clone();
            s.consumables(cfg, rng, |i| gl[i]);
        }
    }
}

fn prio(x: &str) -> i64 {
    match x {
        "armor_helmet" | "armor" => 0,
        "c4" => 1,
        "defuser" => 2,
        "hegrenade" => 3,
        "flashbang" => 4,
        "smokegrenade" => 5,
        "molotov" | "incgrenade" => 6,
        "decoy" => 7,
        _ => 9,
    }
}

/// SortItemsByPriority (stable).
pub fn sort_items(items: &[String]) -> Vec<String> {
    let mut v = items.to_vec();
    v.sort_by_key(|x| prio(x)); // stable
    v
}

/// SimulateBuys / BuyWithDelay, executed synchronously in the order
/// drop -> buyAndDrop -> buy -> takeDrop (economy §6).
pub fn execute_buys(players: &mut [EcoPlayer]) {
    for p in players.iter_mut() {
        for it in p.queued_drop.clone() {
            if p.weapon == it {
                p.weapon = String::new();
            }
            if p.pistol == it {
                p.pistol = String::new();
            }
            if contains(&p.items, &it) {
                remove_first(&mut p.items, &it);
            }
        }
    }
    for p in players.iter_mut() {
        for it in &p.queued_buy_drop {
            p.money -= D::cost(it);
        }
    }
    for p in players.iter_mut() {
        for it in p.queued_buy_loadout.clone() {
            p.money -= D::cost(&it);
            receive(p, &it);
        }
    }
    for p in players.iter_mut() {
        for it in p.queued_receive_drop.clone() {
            receive(p, &it);
        }
    }
}

fn receive(p: &mut EcoPlayer, it: &str) {
    let t = D::itype(it);
    if t == Some(D::RIFLE) || t == Some(D::SCOPED) {
        p.weapon = it.to_string();
    } else if t == Some(D::PISTOL) {
        p.pistol = it.to_string();
    } else {
        let mut had_ah = false;
        if t == Some(D::ARMOR) {
            if it == "armor" {
                had_ah = contains(&p.items, "armor_helmet");
            }
            if contains(&p.items, "armor") {
                remove_first(&mut p.items, "armor");
            }
            if contains(&p.items, "armor_helmet") {
                remove_first(&mut p.items, "armor_helmet");
            }
            if it != "helmet" {
                p.armor = 100;
            }
        }
        if it == "helmet" || had_ah {
            p.items.insert(0, "armor_helmet".into());
        } else {
            p.items.insert(0, it.to_string());
        }
    }
    p.items = sort_items(&p.items);
}
