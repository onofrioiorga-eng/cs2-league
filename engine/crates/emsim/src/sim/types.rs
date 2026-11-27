//! Contract between `api` (match.py port) and `sim` (sim.py port).
//!
//! FIXED INTERFACE: the api agent builds `RoundTeamInput`s exactly like match.py builds its
//! `S.Team` objects and calls `run_round`; the sim agent implements `run_round` as
//! `Manager(...)` + `mgr.run()` and fills `RoundOutput`.  Fields may be ADDED (with defaults)
//! by the sim agent, but the ones below must keep their names and meaning.

use indexmap::IndexMap;
use serde_json::Value;

/// `sim.PData` (`__slots__` names in snake_case).
#[derive(Clone, Debug, Default)]
pub struct PData {
    pub id: String,
    pub nick: String,
    pub role: String,
    pub secondary_role: String,
    pub current_role: String,
    pub reaction_time: f64,
    pub reaction_speed: f64,
    pub aim: f64,
    pub pistol_mastery: f64,
    pub scoped_mastery: f64,
    pub clutch_mastery: f64,
    pub current_hp: i64,
    pub current_armor: i64,
    pub current_weapon: String,
    pub current_pistol: String,
    pub current_items: Vec<String>,
    pub current_money: i64,
    pub time_up_survived: bool,
    /// attacker aid (or "" for world damage, Python key `None`) -> [damage, sim time]
    pub damage_map: IndexMap<String, (i64, f64)>,
    pub aid: String,
    pub planted_or_defused: bool,
    pub queued_drop: Vec<String>,
    pub queued_buy_drop: Vec<String>,
    pub queued_buy_loadout: Vec<String>,
    pub queued_receive_drop: Vec<String>,
}

/// What match.py sets on each `S.Team` before `S.Manager(...)`.
#[derive(Clone, Debug)]
pub struct RoundTeamInput {
    /// team index in the match (0/1), `T.idx`
    pub idx: usize,
    /// 0 = attack (T), 1 = defence (CT), `T.side`
    pub side: usize,
    pub handicap: f64,
    /// `T.mod_ctx` = (own loseBonus, round number, own score, opponent score)
    pub mod_ctx: (i64, i64, i64, i64),
    pub igl: f64,
    pub mapmod: f64,
    /// `T.tac`: the TacticsData dict (from data::tactic_by_id) or None
    pub tac: Option<Value>,
    /// the five players' PData, slot order (`Player(None, T, j, pd)`)
    pub players: Vec<PData>,
}

/// Everything match.py reads back from the Manager after `mgr.run()`.
#[derive(Clone, Debug)]
pub struct RoundOutput {
    /// `mgr.run()` return value (R_* code, see RESULT_NAMES)
    pub result: i64,
    /// final PData per input team (same order as the `teams` argument: [attack, defence]),
    /// slot order within a team
    pub players: [Vec<PData>; 2],
    /// `mgr.events` (each a JSON object with the same keys/values as the Python dict)
    pub events: Vec<Value>,
    /// `mgr.frames` as the Python dict {"dt","players","x","y","hp"} (raw map coordinates; api normalises)
    pub frames: Value,
    pub total: f64,
    pub freeze: f64,
    pub finish_total: Option<f64>,
    pub ticks: i64,
    pub shots: i64,
}

/// Parameters of `Manager.__init__` that are not team data.
#[derive(Clone, Debug)]
pub struct RoundParams<'a> {
    pub map_name: &'a str,
    pub seed: i64,
    /// (attack TacticsData | None, defence TacticsData | None) -- same objects as teams[i].tac
    pub decisive_type: i64,
    pub pistol_round: bool,
    pub picked_carrier_id: Option<String>,
    pub record_frames: bool,
    /// `state["rules"]` (JSON object, possibly empty)
    pub rules: &'a Value,
}
