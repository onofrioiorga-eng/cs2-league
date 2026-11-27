//! Constants of sim.py (py: sim.py:16-89, 1750).

#![allow(dead_code)]

pub const DT: f64 = 1.0 / 60.0;
pub const ND: f64 = 2.0; // SimMap.nodesDist
pub const MS: f64 = 6.66; // SimMap.mapSpeed
pub const ROUND_TIME: f64 = 115.0;
pub const MAX_BOMB_TIME: f64 = 40.0;
pub const BOMB_EXP_R: f64 = 19.2;
pub const GREN_SPEED: f64 = MS * 6.6; // 43.956
pub const FREEZE_TIME: f64 = 4.0;
pub const POST_ROUND: f64 = 4.0;
pub const VDZ: f64 = -2.0;
pub const SMOKE_R: f64 = 5.6;
pub const SMOKE_DZ: f64 = -2.4;
pub const FRAME_DT: f64 = 0.25;

// ---- rules['tactics'] == 'mod' only
pub const MOD_FOV_K: f64 = 1.0;
pub const MOD_HA_K: f64 = 0.6;
pub const MOD_HA_ANGLE: f64 = 30.0;
pub const MOD_MOVE_INACC: f64 = 0.5;
pub const MOD_INFO_WINDOW: f64 = 3.0;
pub const MOD_LESS_NADES: f64 = 0.5;
pub const MOD_WATCH_NADE_MAX: f64 = ND * 14.0;
pub const MOD_FORM_GAP: f64 = 0.75;
pub const MOD_FORM_MAX: f64 = 4.0;
pub const MOD_SITE_R: f64 = 16.0;
pub const MOD_POST_OUT: [f64; 2] = [18.0, 26.0];
pub const MOD_SEEN_MEMORY: f64 = 5.0;
pub const MOD_TSAVE_CELLS: [(i64, i64); 4] = [(2, 5), (1, 5), (1, 4), (1, 3)];
pub const MOD_LOSS_BONUS: (i64, i64) = (1400, 500);
pub const MOD_PLANT_TIME: f64 = 3.0;
pub const MOD_TURN_BLIND: f64 = 0.35;

/// MOD_FORM_RANK
pub fn mod_form_rank(role: &str) -> i64 {
    match role {
        "entry" => 0,
        "support" => 1,
        "igl" => 2,
        "lurker" => 2,
        "awp" => 3,
        _ => panic!("MOD_FORM_RANK[{role}]"),
    }
}

/// MOD_CT_DEAL
pub fn mod_ct_deal(role: &str) -> i64 {
    match role {
        "awp" => 0,
        "igl" => 1,
        "entry" => 2,
        "support" => 3,
        "lurker" => 4,
        _ => panic!("MOD_CT_DEAL[{role}]"),
    }
}

/// MOD_NUKEFIX_CT_SPAWN
pub fn mod_nukefix_ct_spawn(map: &str) -> Option<Vec<[f64; 3]>> {
    if map == "nuke" {
        Some(vec![
            [4.0, -20.0, -13.877],
            [2.0, -20.0, -13.877],
            [0.56, -20.0, -13.877],
            [0.56, -22.0, -13.877],
            [0.58, -24.0, -13.877],
        ])
    } else {
        None
    }
}

/// MOD_CTANCHOR: per map, [(site, anchor node point, facing point)] in dict order
pub fn mod_ctanchor(map: &str) -> Vec<(i64, [f64; 3], [f64; 3])> {
    if map == "ancient" {
        vec![
            (0, [-22.22, 18.0, -3.668], [-23.73, 12.24, -3.71]),
            (1, [36.0, 18.0, -3.871], [39.82, -5.15, -2.6]),
        ]
    } else {
        vec![]
    }
}

// PlayerState
pub const STAY: u8 = 0;
pub const MOVE: u8 = 1;
pub const MOVE_DEFUSE: u8 = 2;
pub const MOVE_FIRE: u8 = 3;
pub const WAIT: u8 = 4;
pub const WAIT_DEFUSE: u8 = 5;
pub const PLANTING: u8 = 6;
pub const DEFUSING: u8 = 7;
pub const DEAD: u8 = 8;

#[inline]
pub fn moving(st: u8) -> bool {
    st == MOVE || st == MOVE_DEFUSE || st == MOVE_FIRE
}

// TeamCallState
pub const TC_WAITING: u8 = 0;
pub const TC_COMPLETED: u8 = 1;
pub const TC_PROCEEDING: u8 = 2;
pub const TC_INTERRUPTED: u8 = 3;

// TeamCall
pub const BLANK: usize = 0;
pub const OCCUPY: usize = 1;
pub const OCCUPY_RANDOM: usize = 2;
pub const STAY_ON_POS: usize = 3;
pub const LATE_CHECK: usize = 4;
pub const CHECK_OPP: usize = 5;
pub const RETURN_BOMB: usize = 6;
pub const PUSH: usize = 7;
pub const CHECK_ENEMY: usize = 8;
pub const LEAVE_BOMB: usize = 9;
pub const DEFUSE_BOMB: usize = 10;
pub const SPLIT_A: usize = 11;
pub const GROUP_A: usize = 12;
pub const ENGAGE_A: usize = 13;
pub const PLANT_A: usize = 14;
pub const DEFEND_A: usize = 15;
pub const SPLIT_B: usize = 16;
pub const GROUP_B: usize = 17;
pub const ENGAGE_B: usize = 18;
pub const PLANT_B: usize = 19;
pub const DEFEND_B: usize = 20;

/// MOD_HOLD_CALLS
pub const MOD_HOLD_CALLS: [usize; 7] = [OCCUPY, OCCUPY_RANDOM, STAY_ON_POS, LATE_CHECK, CHECK_OPP, PUSH, CHECK_ENEMY];
/// Manager.MOD_TNOW_PRE
pub const MOD_TNOW_PRE: [usize; 10] =
    [SPLIT_A, SPLIT_B, ENGAGE_A, ENGAGE_B, PLANT_A, PLANT_B, DEFEND_A, DEFEND_B, RETURN_BOMB, LEAVE_BOMB];

pub const CALL_NAMES: [&str; 21] = [
    "Blank",
    "OccupyStartPositions",
    "OccupyRandomStartPositions",
    "StayOnPosition",
    "LateCheckOpponentPositions",
    "CheckOpponentPositions",
    "ReturnToTakeBomb",
    "PushPositions",
    "CheckEnemy",
    "LeaveBomb",
    "DefuseBomb",
    "SplitToA",
    "GroupToA",
    "EngageA",
    "PlantBombA",
    "DefendBombA",
    "SplitToB",
    "GroupToB",
    "EngageB",
    "PlantBombB",
    "DefendBombB",
];

// Alert levels
pub const SPAWN: i64 = 0;
pub const INITIAL: i64 = 1;
pub const DANGER: i64 = 2;
pub const ENGAGE: i64 = 3;
pub const ONPLANT: i64 = 4;
pub const PLANTSITE: i64 = 5;
pub const WATCH: i64 = 6;

/// AL[name]
pub fn al(name: &str) -> i64 {
    match name {
        "Spawn" => 0,
        "Initial" => 1,
        "Danger" => 2,
        "Engage" => 3,
        "OnPlant" => 4,
        "PlantSite" => 5,
        "Watch" => 6,
        _ => panic!("AL[{name}]"),
    }
}

// Sites
pub const S_A: i64 = 0;
pub const S_B: i64 = 1;
pub const S_ANY: i64 = 2;
pub const S_NONE: i64 = 3;

/// SITE[name]
pub fn site_of_name(name: &str) -> i64 {
    match name {
        "A" => 0,
        "B" => 1,
        "Any" => 2,
        "None" => 3,
        _ => panic!("SITE[{name}]"),
    }
}

pub const ATTACK: usize = 0;
pub const DEFEND: usize = 1;

// RoundResult
pub const R_NOT: i64 = 0;
pub const R_EXPLODED: i64 = 1;
pub const R_DEFUSED: i64 = 2;
pub const R_TIMEUP: i64 = 3;
pub const R_ATT_KILLED: i64 = 4;
pub const R_DEF_KILLED: i64 = 5;
pub const R_ATT_KILLED_PLANTED: i64 = 6;
pub const R_ATT_KILLED_EXPLODED: i64 = 7;
pub const RESULT_NAMES: [&str; 8] = [
    "NotPlayed",
    "BombExploded",
    "BombDefused",
    "TimeUp",
    "AttackKilledAll",
    "DefenceKilledAll",
    "AttackKilledAllBombPlanted",
    "AttackKilledAllBombExploaded",
];

#[inline]
pub fn is_inc(s: &str) -> bool {
    s == "molotov" || s == "incgrenade"
}
#[inline]
pub fn is_smoke_fire(s: &str) -> bool {
    s == "smokegrenade" || s == "molotov" || s == "incgrenade"
}
#[inline]
pub fn is_he_decoy(s: &str) -> bool {
    s == "hegrenade" || s == "decoy"
}
