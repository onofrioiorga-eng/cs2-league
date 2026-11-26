//! Public moneylines next to the Major board (league-major/major_prices.py: load, attach, team_key).
use serde_json::{json, Map, Value};
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::SystemTime;
use unicode_normalization::UnicodeNormalization;

pub const QUOTE_INTERVAL: f64 = 60.0;

const ALIASES: &[(&str, &str)] = &[
    ("nip", "ninjasinpyjamas"), ("9z", "9zglobant"), ("imperial", "imperialesports"),
    ("lynnvision", "lynnvisiongaming"), ("dendelecs", "dendele"), ("faze", "fazeclan"),
    ("teamliquid", "liquid"), ("navi", "natusvincere"), ("mibr", "madeinbrazil"), ("g2", "g2esports"),
    ("falcons", "teamfalcons"), ("vitality", "teamvitality"), ("spirit", "teamspirit"), ("mongolz", "themongolz"),
];

pub fn team_key(name: &str) -> String {
    let lowered: String = name.nfkd().collect::<String>().to_lowercase();
    let key: String = lowered.chars().filter(|c| c.is_ascii_lowercase() || c.is_ascii_digit()).collect();
    ALIASES.iter().find(|(k, _)| *k == key).map(|(_, v)| v.to_string()).unwrap_or(key)
}

/// latest.json, re-read when its modification time or size changes (the Python service reads it per request).
pub struct Quotes {
    path: PathBuf,
    cached: Mutex<(Option<(SystemTime, u64)>, Value)>,
}

impl Quotes {
    pub fn new(path: PathBuf) -> Quotes {
        Quotes { path, cached: Mutex::new((None, json!({}))) }
    }
    pub fn snapshot(&self) -> Value {
        let stamp = std::fs::metadata(&self.path).ok().and_then(|m| Some((m.modified().ok()?, m.len())));
        let mut c = self.cached.lock().unwrap();
        if stamp.is_none() || c.0 != stamp {
            c.1 = std::fs::read(&self.path)
                .ok()
                .and_then(|b| serde_json::from_slice(&b).ok())
                .unwrap_or_else(|| json!({}));
            c.0 = stamp;
        }
        c.1.clone()
    }
}

fn int(v: &Value) -> i64 {
    v.as_i64().unwrap_or_else(|| v.as_f64().unwrap_or(0.0) as i64)
}

/// major_prices.attach: add `polymarket` to fixtures that match exactly one market and vice versa.
pub fn attach(fixtures: &mut [Map<String, Value>], snapshot: &Value, now: f64) {
    let seen = snapshot.get("seen").cloned().unwrap_or(json!(0));
    let seen_f = seen.as_f64().unwrap_or(0.0);
    if seen_f == 0.0 || !(0.0 <= now - seen_f && now - seen_f < 3600.0) {
        return;
    }
    let empty = vec![];
    let markets = snapshot.get("markets").and_then(Value::as_array).unwrap_or(&empty);
    let market_keys: Vec<Vec<String>> = markets
        .iter()
        .map(|m| m["teams"].as_array().map(|t| t.iter().map(|n| team_key(n.as_str().unwrap_or(""))).collect()).unwrap_or_default())
        .collect();
    // candidates keyed like Python's dict on f['id'] (insertion order kept)
    let mut candidates: Vec<(Value, Vec<(usize, Vec<usize>)>)> = Vec::new();
    for f in fixtures.iter() {
        let teams = f["teams"].as_array().unwrap();
        let state = f["state"].as_str().unwrap_or("");
        if teams.len() != 2 || state == "finished" || state == "refund" {
            continue;
        }
        let keys: Vec<String> = teams.iter().map(|t| team_key(t["name"].as_str().unwrap_or(""))).collect();
        let mut pair = keys.clone();
        pair.sort();
        pair.dedup();
        for (i, m) in markets.iter().enumerate() {
            let sides = &market_keys[i];
            let mut set = sides.clone();
            set.sort();
            set.dedup();
            if set != pair || (int(&f["start"]) - int(&m["start"])).abs() > 3600 {
                continue;
            }
            let stage_bad = crate::py::truthy(&m["stage"]) && m["stage"] != f["stage"];
            let fmt_bad = crate::py::truthy(&m["fmt"]) && m["fmt"] != f["format"];
            if stage_bad || fmt_bad {
                continue;
            }
            let order: Vec<usize> = keys.iter().map(|k| sides.iter().position(|s| s == k).unwrap()).collect();
            let id = f["id"].clone();
            match candidates.iter_mut().find(|(k, _)| *k == id) {
                Some((_, v)) => v.push((i, order)),
                None => candidates.push((id, vec![(i, order)])),
            }
        }
    }
    let mut uses = vec![0usize; markets.len()];
    for (_, hits) in &candidates {
        for (i, _) in hits {
            uses[*i] += 1;
        }
    }
    for f in fixtures.iter_mut() {
        let Some((_, hits)) = candidates.iter().find(|(k, _)| *k == f["id"]) else { continue };
        if hits.len() == 1 && uses[hits[0].0] == 1 {
            let (i, order) = &hits[0];
            let market = &markets[*i];
            let history = match market.get("history") {
                Some(h) if crate::py::truthy(h) => h.clone(),
                _ => json!([[], []]),
            };
            let prices: Vec<Value> = order.iter().map(|&s| market["prices"][s].clone()).collect();
            let hist: Vec<Value> = order.iter().map(|&s| history[s].clone()).collect();
            f.insert(
                "polymarket".into(),
                json!({"prices": prices, "history": hist, "seen": seen, "stale": now - seen_f >= 3.0 * QUOTE_INTERVAL}),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::team_key;
    #[test]
    fn keys() {
        assert_eq!(team_key("Team Vitality"), "teamvitality");
        assert_eq!(team_key("Vitality"), "teamvitality");
        assert_eq!(team_key("NAVI"), "natusvincere");
        assert_eq!(team_key("Ninjas in Pyjamas"), "ninjasinpyjamas");
        assert_eq!(team_key("NiP"), "ninjasinpyjamas");
    }
}
