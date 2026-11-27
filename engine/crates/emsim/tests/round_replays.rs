//! Recorded Python round reports and save states. The fixtures were recorded
//! using `tools/refharness.py run <case> --no-frames`.
use emsim::api::{new_match, play_round};
use serde_json::{json, Value};

/// JSON object order is immaterial. The reference also permits integer-valued
/// floats to be stored as integers; preserve signed zero when comparing them.
fn compare(actual: &Value, expected: &Value, path: &mut String) {
    let parent = path.len();
    match (actual, expected) {
        (Value::Number(a), Value::Number(b)) if a.is_f64() || b.is_f64() => {
            assert_eq!(
                a.as_f64().unwrap().to_bits(),
                b.as_f64().unwrap().to_bits(),
                "{path}: Rust {a}, Python {b}"
            );
        }
        (Value::Object(a), Value::Object(b)) => {
            assert_eq!(a.len(), b.len(), "{path}");
            for (k, v) in b {
                path.push('.');
                path.push_str(k);
                compare(
                    a.get(k).unwrap_or_else(|| panic!("missing {path}")),
                    v,
                    path,
                );
                path.truncate(parent);
            }
        }
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                path.push_str(&format!("[{i}]"));
                compare(x, y, path);
                path.truncate(parent);
            }
        }
        _ => assert_eq!(actual, expected, "{path}"),
    }
}

#[test]
fn replay_reference_rounds() {
    for (input, records) in [
        (
            include_str!("../../../tools/cases/dust_prod_0.json"),
            include_str!("../../../out/ref_dust_prod_0.jsonl"),
        ),
        (
            include_str!("../../../tools/cases/mirage_prod_0.json"),
            include_str!("../../../out/ref_m5.jsonl"),
        ),
    ] {
        let case: Value = serde_json::from_str(input).unwrap();
        let mut state = new_match(
            case["map"].as_str().unwrap(),
            &case["teams"],
            case["seed"].as_str().unwrap(),
            case["first_attack"].as_i64().unwrap(),
            [1.0; 2],
            [0.0; 2],
            &case["rules"],
        )
        .unwrap();
        for line in records.lines().filter(|s| !s.is_empty()) {
            let reference: Value = serde_json::from_str(line).unwrap();
            let round = reference["round"].as_i64().unwrap();
            let default = json!([null, null]);
            let orders = case["orders"].get(round.to_string()).unwrap_or(&default);
            let report = play_round(&mut state, orders, false).unwrap();
            let name = format!("{} round {round}", case["name"]);
            compare(&report, &reference["report"], &mut format!("{name}.report"));
            compare(&state, &reference["state"], &mut format!("{name}.state"));
        }
    }
}

#[test]
fn nuke_spawn_override_applies_to_attacker_sightlines() {
    let mut case: Value =
        serde_json::from_str(include_str!("../../../tools/cases/nuke_prod_0.json")).unwrap();
    case["rules"]["mod_on"] = json!([
        "ctanchor",
        "nukefix",
        "turnflash",
        "holdaim",
        "holdflash",
        "ctpre",
        "ctrot",
        "ctkill",
        "nadelos",
        "topen_now"
    ]);
    case["rules"]["mod_off"] = json!([]);
    let mut state = new_match(
        "nuke",
        &case["teams"],
        "modswitch-nuke-1",
        case["first_attack"].as_i64().unwrap(),
        [1.0; 2],
        [0.0; 2],
        &case["rules"],
    )
    .unwrap();
    let default = json!([null, null]);
    let report = play_round(
        &mut state,
        case["orders"].get("1").unwrap_or(&default),
        false,
    )
    .unwrap();
    // Without the Nuke CT spawn overlay the first shot here lands a tick early.
    assert_eq!(
        report["events"][29],
        json!({
            "actor": "0:1", "target": "1:4", "dmg": 8, "weapon": "glock", "part": "leg",
            "t": 19.917, "kind": "damage"
        })
    );
}
