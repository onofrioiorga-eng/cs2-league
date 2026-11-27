//! Static data loading (port of `emsim/data.py`).  OWNER: geom/nav agent.
//!
//! Everything is loaded lazily once per process and handed out as `&'static` references
//! (`serde_json` is built with `preserve_order`, so objects keep the file's key order like Python
//! dicts).  Missing / malformed data files panic (Python raises).

use once_cell::sync::Lazy;
use serde_json::Value;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// Root of the engine data (`items.json`, `tactics.json`, `maps/`).
/// `EMSIM_DATA` overrides; default is `<workspace>/data/emsim`.
pub fn root() -> PathBuf {
    if let Ok(p) = std::env::var("EMSIM_DATA") {
        return PathBuf::from(p);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let bundled = dir.join("data/emsim");
            if bundled.join("items.json").is_file() { return bundled; }
        }
    }
    let local = PathBuf::from("data/emsim");
    if local.join("items.json").is_file() { return local; }
    PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../data/emsim"))
}

pub const MAPS: [&str; 9] = ["dust", "mirage", "inferno", "nuke", "ancient", "anubis", "overpass", "cache", "train"];

// SimItemsData item types (string in items.json)
pub const PISTOL: &str = "Pistol";
pub const RIFLE: &str = "Rifle";
pub const SCOPED: &str = "Scoped";
pub const GRENADE: &str = "Grenade";
pub const ARMOR: &str = "Armor";
pub const KNIFE: &str = "Knife";
pub const SPECIAL: &str = "Special";

fn load_json(p: &Path) -> Value {
    let s = std::fs::read_to_string(p).unwrap_or_else(|e| panic!("emsim data: cannot read {}: {e}", p.display()));
    serde_json::from_str(&s).unwrap_or_else(|e| panic!("emsim data: bad JSON in {}: {e}", p.display()))
}

/// Python truthiness of an optional JSON value (`None`/missing, false, 0, "", [], {} are false).
pub fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map_or(true, |x| x != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

static ITEMS: Lazy<Value> = Lazy::new(|| load_json(&root().join("items.json")));

/// `items()`: the items.json object (id -> item dict).
pub fn items() -> &'static Value {
    &ITEMS
}

/// `item(iid)`
pub fn item(id: &str) -> Option<&'static Value> {
    items().get(id)
}

/// `cost(iid)`: GetItemCostById; unknown / "" -> 0.
pub fn cost(id: &str) -> i64 {
    if id.is_empty() {
        return 0;
    }
    match item(id) {
        Some(it) if truthy(Some(it)) => {
            let c = &it["cost"];
            c.as_i64().unwrap_or_else(|| c.as_f64().expect("item cost") as i64)
        }
        _ => 0,
    }
}

/// `itype(iid)`: the item's type string, `None` for unknown ids.
pub fn itype(id: &str) -> Option<&'static str> {
    match item(id) {
        Some(it) if truthy(Some(it)) => it["type"].as_str(),
        _ => None,
    }
}

struct Tactics {
    list: Vec<Value>,
    by_id: HashMap<String, usize>,
}

static TACTICS: Lazy<Tactics> = Lazy::new(|| {
    let v = load_json(&root().join("tactics.json"));
    let list = match v {
        Value::Array(a) => a,
        _ => panic!("tactics.json is not a list"),
    };
    let mut by_id = HashMap::new();
    for (i, t) in list.iter().enumerate() {
        // py: data.py:47 _tac_by_id.setdefault(t["id"], t)  (first wins; ids are strings)
        let key = match &t["id"] {
            Value::String(s) => s.clone(),
            other => other.to_string(),
        };
        by_id.entry(key).or_insert(i);
    }
    Tactics { list, by_id }
});

/// `tactics()`: tactics.json (list, file order).
pub fn tactics() -> &'static Vec<Value> {
    &TACTICS.list
}

/// `tactic_by_id(tid)`: first tactic with that id.  (Python's `tid is None -> None` is the
/// caller's business: pass `Option::and_then(tactic_by_id)`.)
pub fn tactic_by_id(id: &str) -> Option<&'static Value> {
    TACTICS.by_id.get(id).map(|&i| &TACTICS.list[i]).or_else(|| {
        demo_tactics().iter().find(|t| t["id"].as_str() == Some(id))
    })
}

/// Manager-selected openings. Keep the original random/default pools reproducible.
pub fn demo_tactics() -> &'static [Value] {
    static OPENINGS: Lazy<Vec<Value>> = Lazy::new(|| {
        serde_json::from_str(include_str!("../../../data/emsim/mirage_openings.json"))
            .expect("invalid bundled Mirage openings")
    });
    &OPENINGS
}

/// Python `v == x` for a JSON number/bool against an int.
fn num_eq(v: &Value, x: i64) -> bool {
    match v {
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i == x
            } else {
                n.as_f64() == Some(x as f64)
            }
        }
        Value::Bool(b) => (*b as i64) == x,
        _ => false,
    }
}

/// `get_tactics(map, side, buy_type, only_default)`: StrategyManager.GetTactics, file order.
pub fn get_tactics(map_name: &str, side: i64, buy_type: i64, only_default: bool) -> Vec<&'static Value> {
    tactics()
        .iter()
        .filter(|t| {
            t["map"].as_str() == Some(map_name)
                && num_eq(&t["teamSide"], side)
                && t["buyTypes"].as_array().map_or(false, |b| b.iter().any(|v| num_eq(v, buy_type)))
                && (!only_default || !truthy(t.get("isCustom")))
        })
        .collect()
}

static MAP_CACHE: Lazy<Mutex<HashMap<String, &'static Value>>> = Lazy::new(|| Mutex::new(HashMap::new()));

/// `map_json(name)`: maps/<name>.json, cached for the process (leaked: static data).
pub fn map_json(name: &str) -> &'static Value {
    let mut g = MAP_CACHE.lock().unwrap();
    if let Some(v) = g.get(name) {
        return v;
    }
    let v: &'static Value = Box::leak(Box::new(load_json(&root().join("maps").join(format!("{name}.json")))));
    g.insert(name.to_string(), v);
    v
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn data_basics() {
        assert_eq!(cost(""), 0);
        assert_eq!(cost("armor"), 650);
        assert_eq!(cost("no_such_item"), 0);
        assert_eq!(itype("armor"), Some(ARMOR));
        assert_eq!(itype("no_such_item"), None);
        assert!(tactic_by_id("default_ancient_1").is_some());
        assert!(!get_tactics("dust", 0, 0, true).is_empty());
        assert_eq!(map_json("dust")["id"].as_str(), Some("dust"));
        assert!(std::ptr::eq(map_json("dust"), map_json("dust")));
    }
}
