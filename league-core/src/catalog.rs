//! Card catalog grading (economy.build_grades + card_overrides.init/_regrade + mod_ratings.stars/calling_stars +
//! emquick.players.stars_of/as_igl), from players.json, mod-ratings.json, coaches.json and the card_overrides table.
//! Compared with the AstrBot start-up state (LeagueStore + card_overrides.init) field by field.
use crate::py::round_n;
use anyhow::{Context, Result};
use rusqlite::Connection;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;
use crate::py::truthy as py_truthy;

pub const ATTR_NAMES: [&str; 20] = ["Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch", "Tactic", "Leader",
    "Teamwork", "Morale", "Conflict", "Productivity", "StressResistance", "Loyalty", "Reaction", "Eyesight", "Immunity",
    "Strength", "Endurance"];
/// Growth.W: role 0 IGL, 1 AWPer, 2 Support, 3 Lurker, 4 Rifler, 5 Entry
const W: [[u32; 20]; 6] = [
    [0, 0, 0, 0, 10, 15, 0, 30, 30, 15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    [0, 35, 10, 5, 0, 0, 10, 0, 0, 5, 0, 0, 0, 0, 0, 15, 15, 0, 2, 3],
    [0, 0, 20, 0, 25, 5, 5, 0, 0, 20, 0, 0, 0, 0, 0, 10, 10, 0, 2, 3],
    [0, 0, 25, 5, 0, 15, 20, 0, 0, 5, 0, 0, 0, 0, 0, 10, 15, 0, 2, 3],
    [0, 0, 30, 5, 5, 10, 10, 0, 0, 10, 0, 0, 0, 0, 0, 15, 10, 0, 2, 3],
    [0, 0, 30, 5, 0, 15, 5, 0, 0, 5, 0, 0, 0, 0, 0, 20, 15, 0, 2, 3],
];
pub const POSITIONS: [&str; 5] = ["IGL", "AWPer", "Entry", "Lurker", "Support"];
const TIER_SHARE: [(&str, f64); 3] = [("S", 0.015), ("A", 0.05), ("B", 0.20)];

/// emquick card flags (main_awp, sec_flags, is_igl, is_entry)
#[derive(Clone, Copy)]
struct Card { main_awp: bool, flags: u32, igl: bool, entry: bool }

fn roles(role: &str, secondary: &str, is_igl: bool, is_entry: Option<bool>) -> Card {
    let r = { let t = role.trim().to_lowercase(); if t.is_empty() { "rifler".to_string() } else { t } };
    let s = secondary.trim().to_lowercase();
    let main_awp = matches!(r.as_str(), "sniper" | "awper" | "awp");
    let igl = is_igl || r == "igl";
    let mut flags = 0;
    let mut entry = r == "entry";
    for x in [r.as_str(), s.as_str()] {
        match x { "support" => flags |= 1, "lurker" => flags |= 2, "entry" => entry = true, _ => {} }
    }
    if matches!(s.as_str(), "sniper" | "awper" | "awp") { flags |= 8; }
    if let Some(e) = is_entry { entry = e; }
    Card { main_awp, flags, igl, entry }
}

fn of_role(attrs: &[f64; 20], r: usize) -> f64 {
    let mut s = 0.0f64;
    for (i, &w) in W[r].iter().enumerate() {
        if w > 0 { s += w as f64 * attrs[i]; }
    }
    s / W[r].iter().sum::<u32>() as f64
}
fn play_role(c: Card) -> usize {
    if c.main_awp { return 1; }
    if c.flags & 1 != 0 { return 2; }
    if c.flags & 2 != 0 { return 3; }
    if c.entry { 5 } else { 4 }
}
fn as_igl(c: Card, a: &[f64; 20]) -> f64 {
    let g = of_role(a, play_role(c)) - 11.2;
    (of_role(a, 0) + if g < 0.0 { 0.5 * g } else { 0.25 * g }).max(0.0).min(20.0)
}
fn stars_of(c: Card, a: &[f64; 20]) -> f64 {
    let r = if c.igl { 0 } else { play_role(c) };
    if r == 0 { as_igl(c, a).max(of_role(a, play_role(c))) } else { of_role(a, r) }
}
fn position_card(pos: &str) -> Card {
    match pos {
        "IGL" => roles("rifler", "", true, None),
        "AWPer" => roles("sniper", "", false, None),
        "Entry" => roles("rifler", "entry", false, None),
        "Lurker" => roles("rifler", "lurker", false, None),
        "Support" => roles("rifler", "support", false, None),
        _ => roles("rifler", "", false, None),
    }
}

/// One mod row: attributes and the fields grading reads.
#[derive(Clone)]
pub struct ModRow { pub attrs: [f64; 20], pub raw: Value }

impl ModRow {
    fn from(v: &Value) -> ModRow {
        let mut attrs = [10.0f64; 20];
        for (i, n) in ATTR_NAMES.iter().enumerate() {
            if let Some(x) = v["attributes"].get(*n).and_then(Value::as_f64) { attrs[i] = x; }
        }
        ModRow { attrs, raw: v.clone() }
    }
}

/// mod_ratings.stars(row, position): RoleStars.Of /4, rounded to 2 decimals
pub fn stars(row: Option<&ModRow>, position: Option<&str>) -> f64 {
    let attrs = row.map(|r| r.attrs).unwrap_or([10.0; 20]);
    let card = match position {
        Some(p) => position_card(p),
        None => {
            let r = &row.unwrap().raw;
            roles(r["role"].as_str().unwrap_or(""), r["secondary"].as_str().unwrap_or(""), crate::py::truthy(&r["is_igl"]),
                  Some(r["pot_role"].as_str() == Some("Entry")))
        }
    };
    round_n(stars_of(card, &attrs) / 4.0, 2)
}
/// mod_ratings.calling_stars(row)
pub fn calling_stars(row: Option<&ModRow>) -> f64 {
    let attrs = row.map(|r| r.attrs).unwrap_or([10.0; 20]);
    round_n(as_igl(position_card("IGL"), &attrs) / 4.0, 2)
}

/// economy.main_position
fn main_position(row: Option<&ModRow>, fit: &BTreeMap<&'static str, f64>) -> String {
    if let Some(r) = row.map(|r| &r.raw) {
        if crate::py::truthy(&r["is_igl"]) { return "IGL".into(); }
        if let Some(p) = r["pot_role"].as_str().filter(|p| POSITIONS.contains(p)) { return p.into(); }
        if r["role"].as_str() == Some("sniper") { return "AWPer".into(); }
    }
    let mut best = ("Entry", fit.get("Entry").copied().unwrap_or(0.0));
    for r in ["Lurker", "Support"] {
        let v = fit.get(r).copied().unwrap_or(0.0);
        if v > best.1 { best = (r, v); }
    }
    best.0.into()
}
fn grade_at(stars: f64, cuts: &BTreeMap<&'static str, Value>) -> String {
    for t in ["S", "A", "B"] {
        if stars >= cuts[t].as_f64().unwrap() { return t.into(); }
    }
    "C".into()
}

pub struct Catalog {
    pub order: Vec<String>,                                   // players.json order
    pub players: HashMap<String, Value>,
    pub mod_rows: HashMap<String, ModRow>,                   // with approved attribute overrides
    pub tiers: HashMap<String, String>,
    pub positions: HashMap<String, String>,
    pub fit: HashMap<String, BTreeMap<&'static str, f64>>,
    pub cuts: BTreeMap<&'static str, BTreeMap<&'static str, Value>>,
    pub legend: HashSet<String>,
    pub overridden: HashSet<String>,
    plugin: std::path::PathBuf,
    coaches: Vec<Value>,                                      // coaches.json rows (valid tier), tier = current
    coach_base: HashMap<String, String>,
    coach_updated: HashMap<String, Value>,
    base_tiers: HashMap<String, String>,
    base_positions: HashMap<String, String>,
    base_rows: HashMap<String, ModRow>,
    o_attrs: HashMap<String, Map<String, Value>>,
    o_updated: HashMap<String, Value>,
}

impl Catalog {
    /// LeagueStore grading at start-up, then card_overrides.init (rows of card_overrides).
    pub fn build(plugin: &Path, db: &Connection) -> Result<Catalog> {
        let players: Vec<Value> = serde_json::from_slice(&std::fs::read(plugin.join("players.json")).context("players.json")?)?;
        let doc: Value = serde_json::from_slice(&std::fs::read(plugin.join("mod-ratings.json")).context("mod-ratings.json")?)?;
        let coaches: Value = serde_json::from_slice(&std::fs::read(plugin.join("coaches.json")).context("coaches.json")?)?;
        // coaches._load: dict rows with an id and a tier of PENALTY (S/A/B/C/None -> tier key present and valid)
        let mut coach_rows: Vec<Value> = coaches.as_array().cloned().unwrap_or_default().into_iter()
            .filter(|c| c.is_object() && py_truthy(&c["id"]) && matches!(c.get("tier"), Some(Value::Null) | Some(Value::String(_)))
                    && matches!(c["tier"].as_str(), None | Some("S") | Some("A") | Some("B") | Some("C"))).collect();
        let coach_ids: HashSet<String> = coach_rows.iter().filter_map(|c| c["id"].as_str().map(str::to_string)).collect();
        let coach_base: HashMap<String, String> = coach_rows.iter().filter_map(|c| Some((c["id"].as_str()?.to_string(), c["tier"].as_str().unwrap_or("").to_string()))).collect();
        let base_rows: HashMap<String, ModRow> = doc["players"].as_object().context("mod players")?
            .iter().map(|(k, v)| (k.clone(), ModRow::from(v))).collect();
        let order: Vec<String> = players.iter().map(|p| p["id"].as_str().unwrap_or("").to_string()).collect();
        let legend: HashSet<String> = players.iter().filter(|p| p["pool"].as_str() == Some("legend"))
            .map(|p| p["id"].as_str().unwrap_or("").to_string()).collect();
        // economy.build_grades on the rows without overrides
        let mut fit: HashMap<String, BTreeMap<&'static str, f64>> = HashMap::new();
        let mut position: HashMap<String, String> = HashMap::new();
        let mut pr: HashMap<String, f64> = HashMap::new();
        for pid in &order {
            let row = base_rows.get(pid);
            let f: BTreeMap<&'static str, f64> = POSITIONS.iter().map(|r| (*r, stars(row, Some(r)))).collect();
            position.insert(pid.clone(), main_position(row, &f));
            pr.insert(pid.clone(), row.and_then(|r| r.raw["pr"].as_f64()).filter(|x| *x != 0.0).unwrap_or(0.0));
            fit.insert(pid.clone(), f);
        }
        let mut tiers: HashMap<String, String> = HashMap::new();
        let mut cuts = BTreeMap::new();
        for pos in POSITIONS {
            let mut ids: Vec<&String> = order.iter().filter(|p| position[*p] == pos && !legend.contains(*p)).collect();
            ids.sort_by(|a, b| (-fit[*a][pos]).partial_cmp(&-fit[*b][pos]).unwrap()
                .then((-pr[*a]).partial_cmp(&-pr[*b]).unwrap()).then(a.cmp(b)));
            ids.dedup();
            let mut bounds = BTreeMap::new();
            let mut total = 0usize;
            for (t, share) in TIER_SHARE {
                total += 1usize.max((share * ids.len() as f64).ceil() as usize);
                bounds.insert(t, total);
            }
            for (i, pid) in ids.iter().enumerate() {
                let t = ["S", "A", "B"].into_iter().find(|t| i < bounds[t]).unwrap_or("C");
                tiers.insert((*pid).clone(), t.into());
            }
            let c: BTreeMap<&'static str, Value> = ["S", "A", "B"].into_iter().map(|t| (t, if ids.is_empty() { json!(9) }
                else { crate::py::float(fit[ids[bounds[t].min(ids.len()) - 1]][pos]) })).collect();
            cuts.insert(pos, c);
        }
        for pid in &legend { tiers.insert(pid.clone(), "L".into()); }
        let (base_tiers, base_positions) = (tiers.clone(), position.clone());
        // card_overrides.init
        let mut q = db.prepare("SELECT pid,tier,attrs,pos,updated FROM card_overrides")?;
        let rows5: Vec<(String, Option<String>, Option<String>, Option<String>, Value)> =
            q.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, crate::py::sql(r.get_ref(4)?))))?.collect::<rusqlite::Result<_>>()?;
        let mut coach_updated = HashMap::new();
        for (pid, tier, _, _, updated) in &rows5 {
            if coach_ids.contains(pid) && matches!(tier.as_deref(), Some("S") | Some("A") | Some("B") | Some("C")) {
                for c in coach_rows.iter_mut() { if c["id"].as_str() == Some(pid) { c["tier"] = json!(tier); } }
                coach_updated.insert(pid.clone(), updated.clone());
            }
        }
        let o_updated: HashMap<String, Value> = rows5.iter().map(|r| (r.0.clone(), r.4.clone())).collect();
        let rows: Vec<(String, Option<String>, Option<String>, Option<String>)> = rows5.into_iter().map(|(a, b, c, d, _)| (a, b, c, d)).collect();
        let known: HashSet<&String> = order.iter().collect();
        let (mut o_attrs, mut o_tier, mut o_pos) = (HashMap::new(), HashMap::new(), HashMap::new());
        for (pid, tier, attrs, pos) in &rows {
            if coach_ids.contains(pid) || !known.contains(pid) { continue; }
            if let Some(a) = attrs.as_deref().filter(|s| !s.is_empty()) { o_attrs.insert(pid.clone(), serde_json::from_str::<Map<String, Value>>(a)?); }
            if let Some(t) = tier.as_deref().filter(|s| !s.is_empty()) { o_tier.insert(pid.clone(), t.to_string()); }
            if let Some(p) = pos.as_deref().filter(|p| POSITIONS.contains(p)) { o_pos.insert(pid.clone(), p.to_string()); }
        }
        let mut mod_rows = base_rows.clone();
        let base_rows_kept = base_rows.clone();
        for (pid, a) in &o_attrs {
            if let Some(row) = mod_rows.get_mut(pid) {
                if let Some(obj) = row.raw["attributes"].as_object_mut() { for (k, v) in a { obj.insert(k.clone(), v.clone()); } }
                *row = ModRow::from(&row.raw);
            }
        }
        let mut overridden = HashSet::new();
        for (pid, ..) in &rows {
            if !known.contains(pid) || coach_ids.contains(pid) { continue; }
            if !(o_attrs.contains_key(pid) || o_tier.contains_key(pid) || o_pos.contains_key(pid)) { continue; }
            overridden.insert(pid.clone());
            let row = mod_rows.get(pid);
            let f: BTreeMap<&'static str, f64> = POSITIONS.iter().map(|r| (*r, stars(row, Some(r)))).collect();
            let pos = o_pos.get(pid).cloned().unwrap_or_else(|| main_position(row, &f));
            let tier = if legend.contains(pid) { "L".to_string() } else if let Some(t) = o_tier.get(pid) { t.clone() }
                       else { grade_at(f[pos.as_str()], &cuts[POSITIONS.iter().find(|p| **p == pos).unwrap()]) };
            tiers.insert(pid.clone(), tier);
            position.insert(pid.clone(), pos);
            fit.insert(pid.clone(), f);
        }
        let players = players.into_iter().map(|p| (p["id"].as_str().unwrap_or("").to_string(), p)).collect();
        Ok(Catalog { order, players, mod_rows, tiers, positions: position, fit, cuts, legend, overridden,
                     plugin: plugin.to_path_buf(), coaches: coach_rows, coach_base, coach_updated,
                     base_tiers, base_positions, base_rows: base_rows_kept, o_attrs, o_updated })
    }

    /// LeagueStore.lineup_fit(pid)
    pub fn lineup_fit(&self, pid: &str) -> Value {
        match self.fit.get(pid) {
            None => json!({}),
            Some(f) => {
                let mut m = Map::new();
                for (k, v) in f { m.insert(k.to_string(), crate::py::float(*v)); }
                m.insert("IGL".into(), crate::py::float(calling_stars(self.mod_rows.get(pid))));
                Value::Object(m)
            }
        }
    }

    /// The comparison dump: tiers, positions, fit, cuts, lineup_fit of every card.
    pub fn dump(&self) -> Value {
        let mut o = Map::new();
        let map = |m: &HashMap<String, String>| Value::Object(m.iter().map(|(k, v)| (k.clone(), json!(v))).collect());
        o.insert("tiers".into(), map(&self.tiers));
        o.insert("positions".into(), map(&self.positions));
        o.insert("fit".into(), Value::Object(self.fit.iter().map(|(k, f)| (k.clone(),
            Value::Object(f.iter().map(|(r, v)| (r.to_string(), crate::py::float(*v))).collect()))).collect()));
        o.insert("cuts".into(), Value::Object(self.cuts.iter().map(|(p, c)| (p.to_string(),
            Value::Object(c.iter().map(|(t, v)| (t.to_string(), v.clone())).collect()))).collect()));
        o.insert("lineup_fit".into(), Value::Object(self.order.iter().map(|p| (p.clone(), self.lineup_fit(p))).collect()));
        Value::Object(o)
    }
}

fn consts() -> &'static Value {
    static C: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    C.get_or_init(|| serde_json::from_str(crate::catalog_consts::CONSTS).unwrap())
}

/// mod_ratings.dimension_values: weighted means of the radar dimensions, rounded to 2 decimals (dict order of DIMENSIONS)
fn dimension_values(attrs: &Map<String, Value>) -> Vec<(String, f64)> {
    consts()["dimension_weights"].as_array().unwrap().iter().map(|d| {
        let key = d[0].as_str().unwrap().to_string();
        let mut sum = 0.0f64;
        let mut wsum = 0i64;
        for pair in d[1].as_array().unwrap() {
            let (a, w) = (pair[0].as_str().unwrap(), pair[1].as_i64().unwrap());
            let v = attrs.get(a).and_then(Value::as_f64).unwrap_or(10.0);
            sum += w as f64 * v;
            wsum += w;
        }
        (key, round_n(sum / wsum as f64, 2))
    }).collect()
}

/// mod_players: in-team baseline of the mod database (count, sorted dims, per-role averages and counts)
struct Baseline { count: usize, sorted: HashMap<String, Vec<f64>>, role_avg: Vec<(String, Vec<(String, f64)>)>, role_count: Vec<(String, usize)>,
                  in_team_card: HashMap<String, bool> }

fn baseline(plugin: &Path) -> Result<Baseline> {
    let doc: Value = serde_json::from_slice(&std::fs::read(plugin.join("mod-players-db.json")).context("mod-players-db.json")?)?;
    let fields: Vec<&str> = doc["fields"].as_array().unwrap().iter().map(|f| f.as_str().unwrap()).collect();
    let names: Vec<&str> = doc["attributes"].as_array().unwrap().iter().map(|f| f.as_str().unwrap()).collect();
    let idx = |n: &str| fields.iter().position(|f| *f == n).unwrap();
    let (ia, it, ir, ic) = (idx("attrs"), idx("in_team"), idx("role"), idx("card"));
    let mut pool: Vec<(String, Vec<(String, f64)>)> = Vec::new();
    let mut in_team_card = HashMap::new();
    for raw in doc["players"].as_array().unwrap() {
        let in_team = py_truthy(&raw[it]);
        if let Some(c) = raw[ic].as_str().filter(|c| !c.is_empty()) { in_team_card.insert(c.to_string(), in_team); }
        if !in_team { continue; }
        let attrs: Map<String, Value> = names.iter().zip(raw[ia].as_array().unwrap()).map(|(n, v)| (n.to_string(), json!(v.as_f64().unwrap()))).collect();
        pool.push((raw[ir].as_str().unwrap_or("").to_string(), dimension_values(&attrs)));
    }
    let keys: Vec<String> = pool.first().map(|p| p.1.iter().map(|d| d.0.clone()).collect()).unwrap_or_default();
    let mut sorted = HashMap::new();
    for (i, k) in keys.iter().enumerate() {
        let mut v: Vec<f64> = pool.iter().map(|p| p.1[i].1).collect();
        v.sort_by(|a, b| a.partial_cmp(b).unwrap());
        sorted.insert(k.clone(), v);
    }
    let mut roles: Vec<String> = Vec::new();
    for p in &pool { if !roles.contains(&p.0) { roles.push(p.0.clone()); } }
    let role_avg = roles.iter().map(|r| {
        let ds: Vec<&Vec<(String, f64)>> = pool.iter().filter(|p| &p.0 == r).map(|p| &p.1).collect();
        (r.clone(), keys.iter().enumerate().map(|(i, k)| {
            let mut s = 0.0f64; for d in &ds { s += d[i].1; }
            (k.clone(), round_n(s / ds.len() as f64, 2))
        }).collect())
    }).collect();
    let role_count = roles.iter().map(|r| (r.clone(), pool.iter().filter(|p| &p.0 == r).count())).collect();
    Ok(Baseline { count: pool.len(), sorted, role_avg, role_count, in_team_card })
}

/// league_web._file_ver: hex mtime (int) + hex size, '' when the file is missing
fn file_ver(p: &Path) -> String {
    match std::fs::metadata(p) {
        Ok(m) => {
            let mtime = m.modified().ok().and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok()).map(|d| d.as_secs_f64()).unwrap_or(0.0);
            format!("{:x}{:x}", mtime as i64, m.len())
        }
        Err(_) => String::new(),
    }
}

impl Catalog {
    /// league_web.photo_url (version of the file as it is now; Python fixes it when the web server starts)
    pub fn photo_url(&self, pid: &str) -> String {
        let p = &self.players[pid];
        let path = match p["photo"].as_str().filter(|s| !s.is_empty()) {
            Some(rel) => std::fs::canonicalize(self.plugin.join(rel)).unwrap_or_else(|_| self.plugin.join(rel)),
            None => self.plugin.join("web/silhouette.svg"),
        };
        let v = file_ver(&path);
        if v.is_empty() { format!("/cs-league/photo/{pid}") } else { format!("/cs-league/photo/{pid}?v={v}") }
    }

    /// GET /cs-league/cards body (league_web.card_list)
    pub fn card_list(&self) -> Result<Value> {
        let c = consts();
        let base = baseline(&self.plugin)?;
        let draw_pool = c["draw_pool"].as_u64().unwrap() as usize;
        let draw: HashSet<&String> = self.order.iter().take(draw_pool).chain(self.order.iter().filter(|p| self.legend.contains(*p))).collect();
        let mut rows = Vec::new();
        for pid in &self.order {
            let p = &self.players[pid];
            let row = self.mod_rows.get(pid);
            let (stars_v, role_zh) = match row {
                Some(r) => {
                    let natural = r.raw["pot_role"].as_str().filter(|s| !s.is_empty()).map(str::to_string)
                        .unwrap_or_else(|| if r.raw["role"].as_str() == Some("sniper") { "AWPer".into() } else { "Rifler".into() });
                    let zh = c["role_zh"].get(&natural).cloned().unwrap_or(json!(natural));
                    (crate::py::float(stars(Some(r), None)), zh)
                }
                None => (Value::Null, json!("")),
            };
            let s = |k: &str| p.get(k).cloned().filter(|v| !v.is_null()).unwrap_or(json!(""));
            rows.push(json!({"id": pid, "name": p["name"], "team": s("team"), "country": s("country"), "photo": self.photo_url(pid),
                "tier": self.tiers.get(pid).cloned().unwrap_or_else(|| "C".into()), "pos": self.positions.get(pid).cloned().unwrap_or_default(),
                "stars": stars_v, "role_zh": role_zh, "legend": p["pool"].as_str() == Some("legend"), "era": s("era"),
                "draw": draw.contains(pid), "adjusted": self.overridden.contains(pid), "fit": self.lineup_fit(pid)}));
        }
        let obj = |v: &Vec<(String, f64)>| Value::Object(v.iter().map(|(k, x)| (k.clone(), crate::py::float(*x))).collect());
        let mod_radar = json!({"source": c["source"], "dimensions": c["dimensions"],
            "role_avg": Value::Object(base.role_avg.iter().map(|(r, v)| (r.clone(), obj(v))).collect()),
            "role_count": Value::Object(base.role_count.iter().map(|(r, n)| (r.clone(), json!(n))).collect()),
            "role_zh": c["role_zh"], "attr_zh": c["attr_zh"], "attr_groups": c["attr_groups"], "count": base.count});
        let _ = &base.sorted; let _ = &base.in_team_card;
        let coaches: Vec<Value> = self.coaches.iter().map(|co| {
            let cid = co["id"].as_str().unwrap();
            let tier = co["tier"].as_str().map(str::to_string);
            let key = tier.clone().unwrap_or_else(|| "none".into());
            let story = co["story"].as_str().filter(|s| !s.is_empty());
            let base_t = self.coach_base.get(cid).cloned().unwrap_or_default();
            let ov = if self.coach_updated.contains_key(cid) && Some(base_t.clone()) != tier {
                json!({"tier": [base_t, tier], "attrs": {}, "updated": self.coach_updated[cid]})
            } else { Value::Null };
            json!({"cid": cid, "name": co["name"], "team": co["team"].as_str().filter(|s| !s.is_empty()).unwrap_or(""), "tier": tier,
                   "penalty": c["coach_penalty"][key.as_str()], "photo": format!("/cs-league/coach-photo/{cid}"),
                   "story": story.unwrap_or(""), "source": if story.is_some() { c["coach_source"].clone() } else { json!("") },
                   "score": co.get("score").cloned().unwrap_or(json!(0)),
                   "honors": co.get("honors").cloned().filter(|h| !h.is_null()).unwrap_or(json!({})), "override": ov})
        }).collect();
        let cuts = Value::Object(self.cuts.iter().map(|(p, c)| (p.to_string(), Value::Object(c.iter().map(|(t, v)| (t.to_string(), v.clone())).collect()))).collect());
        Ok(json!({"cards": rows, "tier_zh": c["tier_zh"], "position_zh": c["position_zh"], "mod_radar": mod_radar, "cuts": cuts,
                  "coaches": coaches, "coach_meta": {"rate": c["coach_rate"], "pool": self.coaches.len(), "penalties": c["coach_penalty"]}}))
    }
}

/// mod_players.percentiles(dims, member)
fn percentiles(base: &Baseline, dims: &[(String, f64)], member: bool) -> Value {
    Value::Object(dims.iter().map(|(k, v)| {
        let xs = &base.sorted[k];
        let below = xs.partition_point(|x| x < v);
        let mut equal = xs.partition_point(|x| x <= v) as i64 - below as i64;
        let mut n = xs.len() as i64;
        if member { equal -= 1; n -= 1; }
        let pct = round_n(100.0 * (below as f64 + 0.5 * equal.max(0) as f64) / n.max(1) as f64, 1);
        (k.clone(), crate::py::float(pct))
    }).collect())
}

fn num_eq(a: Option<&Value>, b: &Value) -> bool {
    match (a, b) {
        (Some(Value::Number(x)), Value::Number(y)) => x.as_f64() == y.as_f64(),
        (Some(x), y) => *x == *y,
        (None, _) => false,
    }
}

impl Catalog {
    /// mod_ratings.public(pid)
    fn mod_public(&self, base: &Baseline, pid: &str) -> Value {
        let Some(row) = self.mod_rows.get(pid) else { return Value::Null };
        let c = consts();
        let r = &row.raw;
        let attrs = r["attributes"].as_object().cloned().unwrap_or_default();
        let dims = dimension_values(&attrs);
        let member = base.in_team_card.get(pid).copied().unwrap_or(false);
        let role = r["pot_role"].as_str().filter(|s| !s.is_empty()).map(str::to_string)
            .unwrap_or_else(|| if r["role"].as_str() == Some("sniper") { "AWPer".into() } else { "Rifler".into() });
        let role_avg = base.role_avg.iter().find(|(k, _)| *k == role)
            .map(|(_, v)| Value::Object(v.iter().map(|(k, x)| (k.clone(), crate::py::float(*x))).collect())).unwrap_or(Value::Null);
        let country = r.get("country_zh").filter(|v| py_truthy(v)).cloned().unwrap_or_else(|| r["country"].clone());
        json!({"source": c["source"], "db_nick": r["db_nick"], "name": r["name"], "birth": r["birth_iso"], "country": country,
               "mod_team": r["mod_team"], "attributes": attrs, "role": role, "role_zh": c["role_zh"].get(&role).cloned().unwrap_or(json!(role)),
               "is_igl": py_truthy(&r["is_igl"]), "stars": crate::py::float(stars(Some(row), None)),
               "calling_stars": crate::py::float(calling_stars(Some(row))), "potential": r.get("potential").cloned().unwrap_or(Value::Null),
               "dims": Value::Object(dims.iter().map(|(k, x)| (k.clone(), crate::py::float(*x))).collect()),
               "pct": percentiles(base, &dims, member), "role_avg": role_avg, "low_confidence": py_truthy(&r["low_confidence"])})
    }

    /// card_overrides.public(pid) for a player card
    fn override_public(&self, pid: &str) -> Value {
        if !self.overridden.contains(pid) { return Value::Null; }
        let base = self.base_rows.get(pid).map(|r| r.raw["attributes"].clone()).unwrap_or(json!({}));
        let mut attrs = Map::new();
        if let Some(a) = self.o_attrs.get(pid) {
            for (k, v) in a {
                if !num_eq(base.get(k), v) { attrs.insert(k.clone(), json!([base.get(k).cloned().unwrap_or(Value::Null), v])); }
            }
        }
        let mut out = Map::new();
        out.insert("attrs".into(), Value::Object(attrs));
        out.insert("updated".into(), self.o_updated.get(pid).cloned().unwrap_or(Value::Null));
        let (bt, nt) = (self.base_tiers.get(pid), self.tiers.get(pid));
        if bt != nt { out.insert("tier".into(), json!([bt, nt])); }
        let (bp, np) = (self.base_positions.get(pid), self.positions.get(pid));
        if bp != np { out.insert("pos".into(), json!([bp, np])); }
        Value::Object(out)
    }

    /// GET /cs-league/card/{pid} bodies of every card (league_web public_players)
    pub fn card_details(&self) -> Result<Value> {
        let base = baseline(&self.plugin)?;
        let radar: Value = serde_json::from_slice(&std::fs::read(self.plugin.join("radar-data.json")).context("radar-data.json")?)?;
        let ratings: Value = serde_json::from_slice(&std::fs::read(self.plugin.join("manager-ratings.json")).context("manager-ratings.json")?)?;
        const RADAR_KEYS: [&str; 12] = ["raw", "adjusted", "raw_percentiles", "opposition", "percentiles", "matches", "rounds", "first_match",
                                        "last_match", "period_start", "period_end", "reference_count"];
        let mut out = Map::new();
        for pid in &self.order {
            let p = &self.players[pid];
            let s = |k: &str| p.get(k).cloned().filter(|v| !v.is_null()).unwrap_or(json!(""));
            let r = radar["players"].get(pid.as_str()).and_then(Value::as_object).cloned().unwrap_or_default();
            let radar_row: Map<String, Value> = r.into_iter().filter(|(k, _)| RADAR_KEYS.contains(&k.as_str()) || k == "source").collect();
            let mut row = json!({"id": pid, "name": p["name"], "team": s("team"), "country": s("country"), "photo": self.photo_url(pid),
                "radar": radar_row, "manager_rating": ratings["players"].get(pid.as_str()).cloned().unwrap_or(Value::Null),
                "mod_rating": self.mod_public(&base, pid)});
            let o = row.as_object_mut().unwrap();
            for k in ["pool", "era", "person", "photo_credit"] {
                if let Some(v) = p.get(k).filter(|v| py_truthy(v)) { o.insert(k.into(), v.clone()); }
            }
            if py_truthy(&p["photo_credit"]) && py_truthy(&p["photo_source"]) { o.insert("photo_source".into(), p["photo_source"].clone()); }
            let ov = self.override_public(pid);
            if py_truthy(&ov) { o.insert("override".into(), ov); }
            out.insert(pid.clone(), row);
        }
        Ok(Value::Object(out))
    }
}
