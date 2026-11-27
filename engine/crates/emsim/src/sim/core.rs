//! Core data holders and the Manager struct of sim.py (py: sim.py:160-245, 792-920).
//!
//! Python object graph -> index-based Rust:
//!   * players live in `Manager::players`, global index `PI` = team * 5 + slot (team 0 = attack, 1 = defence);
//!     `Team::players` holds those indices in slot order.
//!   * `TP` and `Grenade` keep Python object identity semantics (shared / mutated through several lists),
//!     so they are `Rc<RefCell<..>>`.
#![allow(dead_code)]

use super::consts::*;
use super::types::PData;
use crate::geom::Los;
use crate::nav::Nav;
use crate::rng::NetRandom;
use crate::V3;
use indexmap::IndexMap;
use serde_json::{Map, Value};
use std::cell::RefCell;
use std::collections::HashSet;
use std::rc::Rc;
use std::sync::Arc;

/// global player index (team * 5 + slot)
pub type PI = usize;

#[derive(Clone, Debug)]
pub struct Tp {
    pub p: V3,
    pub action: String,
    pub act_on: i64,
    pub extra: Option<Value>,
}
pub type TpRef = Rc<RefCell<Tp>>;
pub fn tp(p: V3, action: &str, act_on: i64, extra: Option<Value>) -> TpRef {
    Rc::new(RefCell::new(Tp { p, action: action.to_string(), act_on, extra }))
}

#[derive(Clone, Debug)]
pub struct GrenadePoint {
    pub pos: V3,
    pub gtype: String,
    pub side: usize,
    pub points: Vec<V3>,
    pub ready: bool,
    pub other_ready: bool,
}

#[derive(Clone, Debug, Default)]
pub struct Grenade {
    pub gid: i64,
    pub owner: PI,
    pub route: Vec<V3>,
    pub idx: usize,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub speed: f64,
    pub reached: bool,
    pub effect: f64,
    pub pss_stopped: bool,
    pub dis_col: f64,
    pub collider: bool,
    pub dest: V3,
    pub item: String,
    /// [mod] turnflash: players who saw this flash coming
    pub mod_saw: Vec<PI>,
}
impl Grenade {
    pub fn is_active(&self, flying_too: bool) -> bool {
        if flying_too { self.effect >= 0.0 } else { self.effect > 0.0 }
    }
}
pub type GrenRef = Rc<RefCell<Grenade>>;

#[derive(Clone, Debug)]
pub struct Drop {
    pub iid: String,
    pub pos: V3,
    pub active: bool,
}

/// Visible-pair cache entry (py: sim.py:1125): (ax,ay,az,bx,by,bz, margin^2, clear, ca, cb, front tri)
#[derive(Clone, Copy, Debug)]
pub struct LosEntry {
    pub a: V3,
    pub b: V3,
    pub m2: f64,
    pub res: bool,
    pub ca: i64,
    pub cb: i64,
    pub k: i64,
}

pub struct Team {
    pub idx: usize,
    pub side: usize,
    pub players: Vec<PI>,
    pub handicap: f64,
    pub igl: f64,
    pub mapmod: f64,
    pub tac: Option<Value>,
    pub call: usize,
    pub call_timer: f64,
    pub opp: usize,
    /// None = none drawn; Some("") = already used
    pub mod_mid: Option<String>,
    pub mod_spot: Option<(f64, i64)>,
    pub mod_lurker: Option<PI>,
    /// frozenset of tag names (membership only)
    pub mod_tags: HashSet<String>,
    pub mod_plan: Option<IndexMap<PI, (V3, i64)>>,
    pub mod_anchor: Option<IndexMap<i64, PI>>,
    pub mod_fr: Option<IndexMap<PI, i64>>,
    pub mod_seen: IndexMap<PI, (f64, V3)>,
    pub mod_save: bool,
    pub mod_ctx: (i64, i64, i64, i64),
    pub mod_tnow: Option<(f64, i64)>,
    pub mod_tnow_nd: i64,
    pub mod_now: bool,
}

pub struct Player {
    pub team: usize,
    pub no: usize,
    pub pd: PData,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub node: usize,
    pub path: Vec<usize>,
    pub state: u8,
    pub tcs: u8,
    pub carrying: bool,
    pub shift_coords: V3,
    pub shift_speed: f64,
    pub shift_wait: f64,
    pub timer: f64,
    pub wait_timer: f64,
    pub wait_action: String,
    pub start_wait: V3,
    pub wait_watch: Option<Vec<V3>>,
    pub watch_pri: Option<V3>,
    pub switch_watch_timer: f64,
    pub blind_timer: f64,
    pub blinded_by: String,
    pub last_gren_timer: f64,
    pub avoid_flagged: bool,
    pub tps: Vec<TpRef>,
    pub movement_speed: f64,
    pub fire_movement_speed: f64,
    pub engage_cof: f64,
    pub shift_not_set: bool,
    pub dirv: V3,
    pub cdir: V3,
    pub rng: NetRandom,
    pub speed_delta: f64,
    pub delay_t: f64,
    pub delayed_pos: Option<V3>,
    pub delayed_clear: bool,
    pub visible: Vec<PI>,
    pub mod_ww: Option<V3>,
    pub cand: Option<PI>,
    pub enemy: Option<PI>,
    pub reaction_timer: f64,
    pub shoot_timer: f64,
    pub burst_counter: i64,
    pub burst_delay: f64,
    pub last_known: V3,
    pub fire_inv: f64,
    /// pnode cache (x, y, z, node, slack^2)
    pub nn: Option<(f64, f64, f64, usize, f64)>,
    /// visible_exact cache, indexed by the other player's PI
    pub los_cache: Vec<Option<LosEntry>>,
    pub cs_pos: Option<V3>,
    pub cs_hit: bool,
    pub cs_clear: f64,
    pub aid: String,
    pub kills_round: i64,
    pub mod_pend: Option<Vec<TpRef>>,
    pub mod_gate: Option<(V3, i64, f64)>,
    /// [mod] ctrot: (site, target, t0, log index)
    pub mod_rot: Option<(i64, V3, f64, usize)>,
    pub mod_ha: bool,
}

impl Player {
    /// `Player.__init__` (py: sim.py:216)
    pub fn new(team: usize, no: usize, pd: PData, n_players: usize) -> Player {
        let aid = pd.aid.clone();
        Player {
            team, no, pd, x: 0.0, y: 0.0, z: 0.0, node: 0, path: vec![], state: STAY, tcs: TC_WAITING,
            carrying: false, shift_coords: [0.0; 3], shift_speed: 0.0, shift_wait: 0.0, timer: 0.0,
            wait_timer: 0.0, wait_action: String::new(), start_wait: [0.0; 3], wait_watch: None, watch_pri: None,
            switch_watch_timer: 0.0, blind_timer: -1.0, blinded_by: String::new(), last_gren_timer: -1.0,
            avoid_flagged: false, tps: vec![], movement_speed: 1.0, fire_movement_speed: 1.0, engage_cof: 1.0,
            shift_not_set: true, dirv: [0.0, 0.0, 1.0], cdir: [0.0, 0.0, 1.0], rng: NetRandom::new(0),
            speed_delta: DT, delay_t: -1.0, delayed_pos: None, delayed_clear: false, visible: vec![], mod_ww: None,
            cand: None, enemy: None, reaction_timer: 0.0, shoot_timer: 0.0, burst_counter: 0, burst_delay: 0.0,
            last_known: [0.0; 3], fire_inv: 0.0, nn: None, los_cache: vec![None; n_players], cs_pos: None,
            cs_hit: false, cs_clear: 0.0, aid, kills_round: 0, mod_pend: None, mod_gate: None, mod_rot: None,
            mod_ha: false,
        }
    }
    #[inline]
    pub fn pos(&self) -> V3 { [self.x, self.y, self.z] }
    #[inline]
    pub fn alive(&self) -> bool { self.state != DEAD }
}

/// A typed tactical point (`mj["tactical"]["T"|"CT"][i]`), keeping the raw dict.
#[derive(Clone, Debug)]
pub struct TacPt {
    pub p: V3,
    pub alert: i64,
    pub site: i64,
    pub raw: &'static Value,
}

pub struct Manager {
    pub(super) teamplay: bool,
    pub(super) map_profile: Option<crate::map_profile::MapProfile>,
    pub(super) last_rotate: Option<f64>,
    pub(super) plant_sound: Option<(f64, i64)>,
    pub(super) last_support: [f64; 2],
    pub(super) active_fake: Option<(PI, i64, f64)>,
    pub(super) openings: [Option<super::opening::Opening>; 2],
    pub map_name: String,
    pub mj: &'static Value,
    /// [mod] nukefix: CT spawn overlay (None = map data)
    pub spawn_ct_override: Option<Vec<V3>>,
    pub nav: Arc<Nav>,
    pub los: Arc<Los>,
    pub scoped_close: f64,
    pub tmod: bool,
    pub mrng: Option<NetRandom>,
    pub mod_off: HashSet<String>,
    pub mod_on: HashSet<String>,
    pub mod_ctpre: bool,
    pub mod_nukefix: bool,
    pub mod_holdaim: bool,
    pub mod_ctrot: bool,
    pub mod_ctrot_log: Vec<Map<String, Value>>,
    pub mod_ctrot_death: IndexMap<i64, f64>,
    pub mod_ctrot_k: i64,
    pub mod_hf: bool,
    pub mod_tf: bool,
    /// extra fields of the next blind event (py dict, insertion order)
    pub mod_turn_ev: Vec<(String, Value)>,
    pub teams: [Team; 2],
    pub players: Vec<Player>,
    pub events: Vec<Value>,
    pub record_frames: bool,
    pub frames: Map<String, Value>,
    pub frame_order: Option<Vec<PI>>,
    pub grenades: Vec<GrenRef>,
    pub drops: Vec<Rc<RefCell<Drop>>>,
    pub gid: i64,
    pub total: f64,
    pub round_timer: f64,
    pub round_timer_running: bool,
    pub bomb_planted: i64,
    pub tbe: f64,
    pub bomb_fast: bool,
    pub explode_at: Option<f64>,
    pub explode_started: bool,
    pub round_finished: bool,
    pub finish_total: Option<f64>,
    pub result: i64,
    pub exploded_when_finished: bool,
    pub bomb_pos: V3,
    pub check_gp_timer: f64,
    pub mod_tick: i64,
    pub mod_tinfo_n: i64,
    pub freeze: f64,
    pub plant_site: Option<i64>,
    pub first_kill: bool,
    pub shots: i64,
    pub rng: NetRandom,
    pub is_decisive: bool,
    pub is_pistol: bool,
    pub ct_save: bool,
    pub picked_carrier: Option<PI>,
    pub carrier_start: usize,
    pub gpoints: Vec<GrenadePoint>,
    /// tactical points per side (0 = "T", 1 = "CT")
    pub tac_pts: [Vec<TacPt>; 2],
    pub ticks: i64,
}

impl Manager {
    /// What match.py reads back after `mgr.run()` (see `types::RoundOutput`).
    pub fn output(self, result: i64) -> super::types::RoundOutput {
        let Manager { players, teams, events, frames, total, freeze, finish_total, ticks, shots, .. } = self;
        let mut players: Vec<Option<Player>> = players.into_iter().map(Some).collect();
        let take = |t: &Team, ps: &mut Vec<Option<Player>>| -> Vec<PData> {
            t.players.iter().map(|&pi| ps[pi].take().unwrap().pd).collect()
        };
        let a = take(&teams[0], &mut players);
        let d = take(&teams[1], &mut players);
        super::types::RoundOutput {
            result, players: [a, d], events, frames: Value::Object(frames), total, freeze, finish_total, ticks, shots,
        }
    }
}
