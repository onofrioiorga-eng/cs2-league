//! emsim: Rust port of the Esports Manager 2026 (v1.1.6) real-time round simulation.
//!
//! Module-for-module port of the Python reference in `reference/plugin_v7/emsim/`
//! (`rng.py` -> `rng`, `geom.py` -> `geom`, ...).  The goal is bit-exact equality with the
//! reference: same seed + same state + same orders => identical RoundReport.
//! Porting rules: docs/PORTING.md.  Differential tests: tools/ref_runner.py + crates/emsim-cli.

pub mod py;
pub mod rng;
pub mod npz;
pub mod memo;
pub mod data;
pub mod map_profile;
pub mod geom;
pub mod nav;
pub mod economy;
pub mod sim;
pub mod api;

pub type V3 = [f64; 3];
