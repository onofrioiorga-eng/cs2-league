//! Typed cache of `D.item(id)` fields used by sim.py (items.json is read through `crate::data`).

use once_cell::sync::Lazy;
use serde_json::Value;
use std::collections::HashMap;

#[derive(Clone, Debug)]
pub struct Item {
    pub typ: String,
    pub bonus: i64,
    pub damage: [f64; 2],
    pub damage_head: [f64; 2],
    pub damage_head_helmet: [f64; 2],
    pub fire_rate: f64,
    pub burst_length: [f64; 2],
    pub burst_delay: f64,
    pub effective_accuracy: f64,
    pub effective_distance: f64,
    pub dist_acc_drop: f64,
    pub dist_dmg_drop: f64,
    pub leg_cof: f64,
    pub armor_cof: f64,
    pub effect_radius: f64,
    pub effect_duration: f64,
    /// `it.get("customKillItem")` when truthy
    pub custom_kill_item: Option<String>,
    /// `it.get("ignoresArmor")` truthiness
    pub ignores_armor: bool,
}

fn f(v: &Value, k: &str) -> f64 {
    v[k].as_f64().unwrap_or_else(|| panic!("item field {k}"))
}
fn f2(v: &Value, k: &str) -> [f64; 2] {
    [v[k][0].as_f64().unwrap(), v[k][1].as_f64().unwrap()]
}

fn parse(v: &Value) -> Item {
    Item {
        typ: v["type"].as_str().unwrap_or("").to_string(),
        bonus: v["bonus"].as_i64().unwrap_or(0),
        damage: f2(v, "damage"),
        damage_head: f2(v, "damageHead"),
        damage_head_helmet: f2(v, "damageHeadHelmet"),
        fire_rate: f(v, "fireRate"),
        burst_length: f2(v, "burstLength"),
        burst_delay: f(v, "burstDelay"),
        effective_accuracy: f(v, "effectiveAccuracy"),
        effective_distance: f(v, "effectiveDistance"),
        dist_acc_drop: f(v, "distAccDrop"),
        dist_dmg_drop: f(v, "distDmgDrop"),
        leg_cof: f(v, "legCof"),
        armor_cof: f(v, "armorCof"),
        effect_radius: f(v, "effectRadius"),
        effect_duration: f(v, "effectDuration"),
        custom_kill_item: v
            .get("customKillItem")
            .and_then(|x| x.as_str())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string()),
        ignores_armor: v.get("ignoresArmor").and_then(|x| x.as_bool()).unwrap_or(false),
    }
}

static ITEMS: Lazy<HashMap<String, Item>> = Lazy::new(|| {
    let all = crate::data::items();
    let mut m = HashMap::new();
    if let Some(o) = all.as_object() {
        for (k, v) in o {
            m.insert(k.clone(), parse(v));
        }
    }
    m
});

/// `D.item(iid)` (None for unknown ids and "")
pub fn item(iid: &str) -> Option<&'static Item> {
    ITEMS.get(iid)
}
