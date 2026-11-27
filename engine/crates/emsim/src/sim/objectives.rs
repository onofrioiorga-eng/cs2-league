//! Objective, inventory and round-end events from the reference simulation.
use super::consts::*;
use super::core::{Manager, PI};
use super::items::item;
use super::player::pyidx;
use super::util::{d3, has, remove_first};
use crate::py::round_n;
use serde_json::{json, Value};

impl Manager {
    pub(super) fn drop_objective(&mut self, pi: PI) {
        let player = &mut self.players[pi];
        player.carrying = false;
        remove_first(&mut player.pd.current_items, "c4");
        let node = self.nav.nearest(player.x, player.y, player.z);
        let [x, y, z] = self.nav.p[pyidx(node, self.nav.p.len())];
        self.bomb_pos = [
            x + self.rng.range_f(-0.5 * ND, 0.5 * ND),
            y + self.rng.range_f(-0.5 * ND, 0.5 * ND),
            z,
        ];
        self.ev(
            "drop",
            vec![
                ("actor", json!(self.players[pi].aid)),
                ("item", json!("c4")),
                ("x", json!(round_n(self.bomb_pos[0], 2))),
                ("y", json!(round_n(self.bomb_pos[1], 2))),
            ],
        );
    }

    pub fn proceed_player_action(&mut self, pi: PI, action: &str, extra: Option<Value>) {
        if self.round_finished || !self.players[pi].alive() {
            return;
        }
        let team = self.players[pi].team;
        let actor = json!(self.players[pi].aid);
        match action {
            "dropBomb" if self.players[pi].carrying => self.drop_objective(pi),
            "pickBomb" => {
                if self.team_carrying(team)
                    || self
                        .picked_carrier
                        .is_some_and(|q| q != pi && self.players[q].alive())
                {
                    return;
                }
                let bomb = self.bomb_local();
                if d3(&self.players[pi].pos(), &bomb) <= 2.0 * ND {
                    let p = &mut self.players[pi];
                    p.carrying = true;
                    p.pd.current_items.insert(0, "c4".into());
                    p.avoid_flagged = false;
                    self.ev("pickup", vec![("actor", actor), ("item", json!("c4"))]);
                    self.team_call_decision(team);
                } else {
                    self.p_set_target(pi, bomb, "pickBomb", true, None, None);
                    self.players[pi].tcs = TC_PROCEEDING;
                }
            }
            "plantBomb" if self.players[pi].carrying => {
                self.p_set_state(pi, PLANTING, 3.0);
                self.players[pi].tcs = TC_PROCEEDING;
                self.ev("plant_start", vec![("actor", actor)]);
                if self.map_profile.is_some() { self.hear_plant(pi); }
            }
            "defuseBomb" => {
                let bomb = self.bomb_local();
                if d3(&self.players[pi].pos(), &bomb) < 1.5 * ND {
                    let kit = has(&self.players[pi].pd.current_items, "defuser");
                    self.p_set_state(pi, DEFUSING, if kit { 5.0 } else { 10.0 });
                    self.players[pi].tcs = TC_PROCEEDING;
                    self.ev("defuse_start", vec![("actor", actor), ("kit", json!(kit))]);
                    self.team_call_decision(team);
                    self.ptc(self.teams[team].opp, RETURN_BOMB, 0.0, false);
                } else {
                    self.p_set_target_push(pi, bomb, "defuseBomb", None);
                    self.players[pi].tcs = TC_PROCEEDING;
                }
            }
            "bombPlanted" => self.bomb_planted_by(pi),
            "bombDefused" => {
                self.tbe = 0.0;
                self.players[pi].pd.planted_or_defused = true;
                self.players[pi].pd.current_money += item("bombDefused").map_or(300, |it| it.bonus);
                self.ev("defuse", vec![("actor", actor)]);
                self.do_round_finished(R_DEFUSED);
            }
            "throwGrenadeFromPoint" => {
                if let Some(index) = extra.as_ref().and_then(Value::as_u64) {
                    let point = &self.gpoints[index as usize];
                    let mut route = vec![self.players[pi].pos()];
                    route.extend(&point.points);
                    self.try_throw_route(&point.gtype.clone(), pi, route, false, false, false);
                }
            }
            _ => {}
        }
    }

    fn bomb_planted_by(&mut self, pi: PI) {
        let team = self.players[pi].team;
        let ct = self.teams[team].opp;
        let side = self.teams[team].side;
        let pos = self.players[pi].pos();
        self.players[pi].pd.planted_or_defused = true;
        self.round_timer = -1.0;
        self.round_timer_running = false;
        self.bomb_planted = self
            .closest_tp(side, &pos, PLANTSITE, S_ANY)
            .map_or(S_A, |tp| tp.site);
        self.tbe = MAX_BOMB_TIME;
        self.players[pi].carrying = false;
        remove_first(&mut self.players[pi].pd.current_items, "c4");
        self.players[pi].pd.current_money += item("bombPlanted").map_or(300, |it| it.bonus);
        self.bomb_pos = pos;
        if self.mod_ctrot {
            self.mod_ctrot_check();
            self.mod_ctrot_cancel(ct, "plant_other", None);
        }
        let site_a = self.bomb_planted == S_A;
        self.ev(
            "plant",
            vec![
                ("actor", json!(self.players[pi].aid)),
                ("site", json!(if site_a { "A" } else { "B" })),
                ("x", json!(round_n(pos[0], 2))),
                ("y", json!(round_n(pos[1], 2))),
            ],
        );
        self.p_set_state(pi, WAIT, -1.0);
        self.players[pi].tcs = TC_COMPLETED;
        self.ptc(team, if site_a { DEFEND_A } else { DEFEND_B }, 0.0, false);
        for gp in &mut self.gpoints {
            if gp.side != side {
                gp.other_ready = true;
            }
        }
        let attackers = self.alive_count(team);
        let defenders = self.alive_count(ct);
        // The reference's pistol-round low_hp flag compares a nonnegative count to a negative count.
        let retake = defenders + i64::from(!self.ct_save) >= attackers
            || self.is_decisive
            || (self.tmod
                && !self.mod_off.contains("decisive")
                && self.mod_save_blocked(true, attackers, defenders).is_some());
        if retake {
            let cur = match self.teams[ct].call {
                SPLIT_A | ENGAGE_A => S_A,
                SPLIT_B | ENGAGE_B => S_B,
                _ => S_NONE,
            };
            if cur != self.bomb_planted {
                self.ptc(ct, if site_a { SPLIT_A } else { SPLIT_B }, 0.0, false);
            }
        } else {
            self.ptc(ct, LEAVE_BOMB, 0.0, false);
        }
    }

    pub fn check_for_drop(&mut self, pi: PI, has_target: bool) {
        let player = &self.players[pi];
        let weapon = player.pd.current_weapon.as_str();
        if !player.alive() || (has_target && !weapon.is_empty()) || matches!(weapon, "awp" | "ak47")
        {
            return;
        }
        let pickup = self.drops.iter().find(|drop| {
            let d = drop.borrow();
            let eligible = if d.iid == "defuser" {
                self.teams[player.team].side != ATTACK && !has(&player.pd.current_items, "defuser")
            } else {
                weapon.is_empty() || matches!(d.iid.as_str(), "awp" | "ak47")
            };
            d.active && eligible && d3(&player.pos(), &d.pos) <= ND * 3.0
        });
        if let Some(drop) = pickup {
            let mut d = drop.borrow_mut();
            let iid = d.iid.clone();
            d.active = false;
            std::mem::drop(d);
            let p = &mut self.players[pi];
            if iid == "defuser" {
                p.pd.current_items.push(iid.clone());
            } else {
                p.pd.current_weapon = iid.clone();
                if let Some(it) = item(&iid) {
                    p.shoot_timer = it.fire_rate;
                }
            }
            self.ev(
                "pickup",
                vec![("actor", json!(self.players[pi].aid)), ("item", json!(iid))],
            );
        }
    }

    pub fn do_round_finished(&mut self, result: i64) {
        if self.round_finished {
            if result == R_EXPLODED {
                self.exploded_when_finished = true;
            }
            return;
        }
        self.round_finished = true;
        self.exploded_when_finished = false;
        self.result = result;
        self.finish_total = Some(self.total);
        self.round_timer = -1.0;
        self.round_timer_running = false;
        if result == R_EXPLODED {
            self.ev("explode", vec![]);
        }
        for t in 0..2 {
            self.teams[t].call = BLANK;
            for pi in self.teams[t].players.clone() {
                if result == R_EXPLODED {
                    self.apply_shot(
                        None,
                        pi,
                        d3(&self.players[pi].pos(), &self.bomb_pos),
                        0.0,
                        "",
                    );
                }
                let p = &mut self.players[pi];
                if !matches!(p.state, DEAD | PLANTING) && !p.carrying {
                    p.pd.time_up_survived = result == R_TIMEUP && self.teams[t].side == ATTACK;
                }
            }
        }
        self.ev(
            "round_end_pre",
            vec![("result", json!(RESULT_NAMES[result as usize]))],
        );
    }
}
