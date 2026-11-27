use super::*;
use crate::sim::{PData, RoundParams, RoundTeamInput};
use serde_json::Value;

fn setup(rotate: bool) -> Manager {
    let rules = json!({});
    let params = RoundParams {
        map_name: "mirage",
        seed: 40,
        decisive_type: 0,
        pistol_round: false,
        picked_carrier_id: None,
        record_frames: false,
        rules: &rules,
    };
    let teams = [0, 1].map(|side| {
        let tac = if side == 0 {
            let mut v = crate::data::tactic_by_id("demo_mirage_b_split")
                .unwrap()
                .clone();
            v["demoOpening"]["allowRotation"] = json!(rotate);
            Some(v)
        } else {
            None
        };
        RoundTeamInput {
            idx: side,
            side,
            handicap: 1.0,
            igl: 0.0,
            mapmod: 0.0,
            mod_ctx: (0, 0, 0, 0),
            tac,
            players: (0..5)
                .map(|i| PData {
                    id: format!("p{side}{i}"),
                    aid: format!("{side}:{i}"),
                    current_hp: 100,
                    current_role: "rifler".into(),
                    ..Default::default()
                })
                .collect(),
        }
    });
    let mut m = Manager::new(&params, teams);
    m.total = m.freeze;
    assert!(m.start_demo_opening(0));
    m
}
fn tick(m: &mut Manager, s: f64) {
    m.total = m.freeze + s;
    m.update_demo_opening(0);
}
fn calls(m: &Manager) -> Vec<Value> {
    m.events
        .iter()
        .filter(|e| e["kind"] == "call" && e["team"] == 0)
        .cloned()
        .collect()
}
fn has(m: &Manager, call: &str) -> bool {
    m.events.iter().any(|e| e["call"] == call)
}

#[test]
fn unreported_defender_positions_leave_orders_and_targets_identical() {
    let mut a = setup(true);
    let mut b = setup(true);
    let site = b.mod_site_pt(S_B);
    for pi in b.teams[1].players.clone() {
        [b.players[pi].x, b.players[pi].y, b.players[pi].z] = site;
        b.players[pi].nn = None;
    }
    for t in [12., 15., 18., 23., 30., 38.] {
        tick(&mut a, t);
        tick(&mut b, t);
        assert_eq!(calls(&a), calls(&b));
        for pi in 0..5 {
            assert_eq!(a.players[pi].path, b.players[pi].path);
        }
    }
}

#[test]
fn mid_contact_pauses_once_and_b_contact_releases_the_hold() {
    let mut m = setup(false);
    let members = m.openings[0].as_ref().unwrap().members;
    tick(&mut m, 15.);
    m.opening_spot(0, members[3], m.mod_site_pt(S_A));
    tick(&mut m, 16.);
    assert!(has(&m, "demo_b_wait_mid"));
    assert!(m.openings[0].as_ref().unwrap().split.paused_at.is_some());
    m.split_took_damage(members[0]);
    tick(&mut m, 17.);
    assert!(has(&m, "demo_b_revealed"));
    tick(&mut m, 18.);
    assert_eq!(
        calls(&m)
            .iter()
            .filter(|c| c["call"] == "demo_b_wait_mid")
            .count(),
        1
    );
    let mut quiet = setup(false);
    tick(&mut quiet, 15.);
    quiet.split_took_damage(members[3]);
    tick(&mut quiet, 16.);
    tick(&mut quiet, 20.);
    assert!(has(&quiet, "demo_b_resume"));
}

#[test]
fn rotation_checks_manager_permission_carrier_position_and_remaining_time() {
    for (allow, near_b, clock, want_a) in [
        (true, false, 75., true),
        (false, false, 75., false),
        (true, true, 75., false),
        (true, false, 2., false),
    ] {
        let mut m = setup(allow);
        tick(&mut m, 15.);
        let members = m.openings[0].as_ref().unwrap().members;
        for &pi in &members {
            m.players[pi].carrying = false;
        }
        for &pi in &members[3..] {
            m.players[pi].state = DEAD;
        }
        let pi = members[0];
        m.players[pi].carrying = true;
        let at = if near_b {
            m.mod_site_pt(S_B)
        } else {
            m.mod_site_pt(S_A)
        };
        [m.players[pi].x, m.players[pi].y, m.players[pi].z] = at;
        m.round_timer = clock;
        tick(&mut m, 17.);
        assert!(has(
            &m,
            if want_a {
                "demo_b_pivot"
            } else {
                "demo_b_support_lost"
            }
        ));
    }
}
