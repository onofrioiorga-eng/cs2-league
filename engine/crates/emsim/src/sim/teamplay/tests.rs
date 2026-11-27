use super::*;
use crate::sim::{PData, RoundParams, RoundTeamInput};
use crate::V3;

fn round() -> Manager {
    round_on("mirage", "mirage_teamplay")
}

fn round_on(map: &str, rule: &str) -> Manager {
    let rules = json!({"tactics":"mod","mod_on":[rule]});
    let params = RoundParams {
        map_name: map,
        seed: 17,
        decisive_type: 0,
        pistol_round: false,
        picked_carrier_id: None,
        record_frames: false,
        rules: &rules,
    };
    let input = [ATTACK, DEFEND].map(|side| RoundTeamInput {
        idx: side,
        side,
        handicap: 1.0,
        igl: 0.0,
        mapmod: 0.0,
        mod_ctx: (0, 0, 0, 0),
        tac: None,
        players: (0..5)
            .map(|i| PData {
                id: format!("p{side}{i}"),
                aid: format!("{side}:{i}"),
                current_hp: 100,
                ..Default::default()
            })
            .collect(),
    });
    let mut m = Manager::new(&params, input);
    m.total = m.freeze + 16.0;
    m
}

#[test]
fn map_profiles_require_the_new_rule_and_a_local_plant_sound() {
    assert!(!round_on("nuke", "mirage_teamplay").teamplay);
    assert!(!round_on("mirage", "pool_teamplay").teamplay);
    for map in ["ancient", "anubis", "dust", "inferno", "nuke", "overpass"] {
        let mut m = round_on(map, "pool_teamplay");
        assert!(m.teamplay && m.map_profile.is_some());
        let a = m.mod_site_pt(S_A);
        place(&mut m, 0, a);
        for pi in 5..10 {
            place(&mut m, pi, [a[0] + 25.0, a[1], a[2]]);
        }
        m.hear_plant(0);
        assert!(m.plant_sound.is_none());
        place(&mut m, 8, [a[0] + 6.0, a[1], a[2]]);
        m.hear_plant(0);
        assert_eq!(m.plant_sound, Some((m.total, S_A)));
        assert!(m.teams[DEFEND].mod_seen.is_empty());
    }
}

fn place(m: &mut Manager, pi: usize, p: V3) {
    let player = &mut m.players[pi];
    [player.x, player.y, player.z] = p;
    player.nn = None;
}

#[test]
fn reserve_moves_on_two_local_reports_and_leaves_an_anchor() {
    let mut m = round();
    let a = m.mod_site_pt(S_A);
    let b = m.mod_site_pt(S_B);
    for pi in [0, 1, 5] {
        place(&mut m, pi, a);
    }
    for pi in [6, 7, 8, 9] {
        place(&mut m, pi, b);
    }
    m.defence_tick();
    assert!(m.last_rotate.is_none());
    m.teams[DEFEND].mod_seen.insert(0, (m.total, a));
    m.defence_tick();
    assert!(m.last_rotate.is_none());
    m.teams[DEFEND].mod_seen.insert(1, (m.total, a));
    m.defence_tick();
    assert_eq!(m.events.last().unwrap()["other_anchors"], 3);
    let events = m.events.len();
    m.defence_tick();
    assert_eq!(m.events.len(), events);
    m.total += 13.0;
    m.defence_tick();
    assert_eq!(m.events.len(), events);
    for i in [7, 8, 9] {
        m.players[i].state = DEAD;
    }
    m.teams[DEFEND].mod_seen.insert(0, (m.total, a));
    m.teams[DEFEND].mod_seen.insert(1, (m.total, a));
    m.defence_tick();
    assert_eq!(m.events.len(), events);
}

#[test]
fn lineup_uses_inventory_once_and_preserves_the_route() {
    let mut m = round();
    let index = m
        .gpoints
        .iter()
        .position(|g| g.side == ATTACK && g.gtype == "smokegrenade")
        .unwrap();
    let start = m.gpoints[index].pos;
    for g in &mut m.gpoints {
        g.ready = false;
    }
    m.gpoints[index].ready = true;
    place(&mut m, 0, start);
    m.players[0].pd.current_items = vec!["smokegrenade".into()];
    let dest = m.mod_site_pt(S_A);
    m.p_set_target(0, dest, "", true, None, None);
    let path = m.players[0].path.clone();
    m.support_tick();
    assert_eq!(m.players[0].path, path);
    assert!(!has(&m.players[0].pd.current_items, "smokegrenade"));
    assert!(m.events.iter().any(|e| e["kind"] == "mirage_support"));
    m.total += 3.0;
    m.support_tick();
    assert_eq!(m.grenades.len(), 1);
}

#[test]
fn retake_uses_reachable_completion_time_including_kit() {
    let mut m = round();
    let bomb = m.mod_site_pt(S_A);
    m.bomb_planted = S_A;
    for player in &mut m.players {
        player.carrying = false;
    }
    m.bomb_pos = bomb;
    m.tbe = 35.0;
    for pi in [7, 8, 9] {
        m.players[pi].state = DEAD;
    }
    place(&mut m, 5, bomb);
    let far = m.mod_site_pt(S_B);
    place(&mut m, 6, far);
    m.players[6].pd.current_items.push("defuser".into());
    assert_eq!(m.select_bomb_defuser(DEFEND), Some(5));
    place(&mut m, 6, bomb);
    assert_eq!(m.select_bomb_defuser(DEFEND), Some(6));
    m.tbe = 4.0;
    assert!(m.select_bomb_defuser(DEFEND).is_none());
}

#[test]
fn fake_keeps_the_carrier_and_releases_to_the_other_site() {
    let mut m = round();
    assert!(m.start_fake(ATTACK, S_A));
    let (pi, real, until) = m.active_fake.unwrap();
    assert!(!m.players[pi].carrying);
    assert_eq!(real, S_B);
    m.total = until + 0.01;
    m.finish_fake();
    assert!(m.active_fake.is_none());
    assert_eq!(m.teams[ATTACK].call, SPLIT_B);
}
