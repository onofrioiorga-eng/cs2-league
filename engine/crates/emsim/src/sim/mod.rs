//! One-round simulation (port of `emsim/sim.py`).
//!
//! Entry point used by `api`: [`run_round`] (= `Manager(...)` + `mgr.run()` in match.py).

mod awareness;
mod teamplay;
mod utility;
mod types;
pub use types::*;

pub mod consts;
pub mod items;
pub mod util;
pub mod core;
pub mod player;
pub mod manager;
mod objectives;
mod combat;


/// `S.Manager(m, mj, nav, los, sim_teams, round_seed, (tac0, tac1), decisive, pistol, record_frames, rules).run()`
/// `teams` = [attack, defence] exactly as match.py builds them.
pub fn run_round(params: &RoundParams, teams: [RoundTeamInput; 2]) -> RoundOutput {
    let mut m = core::Manager::new(params, teams);
    let result = m.run(400.0);
    m.output(result)
}

mod calls;

mod formation;
mod opening;
