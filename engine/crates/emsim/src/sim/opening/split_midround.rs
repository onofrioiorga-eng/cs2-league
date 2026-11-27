use super::{Manager, Opening, Plan, PI};
use crate::sim::consts::*;
use crate::sim::util::d3;
use serde_json::json;

#[cfg(test)]
mod tests;

// One bounded pause. A spotted player or incoming enemy damage is evidence for the
// reporting teammate's route, even when the contact is far from either bombsite.
#[derive(Default)]
pub(super) struct SplitMidround {
    advancing: bool,
    paused_at: Option<f64>,
    paused_once: bool,
    mid_contact: Option<f64>,
    b_contact: Option<f64>,
}

impl Manager {
    pub(super) fn split_report(&mut self, t: usize, reporter: PI, source: &str) {
        let Some(o) = self.openings[t]
            .as_mut()
            .filter(|o| o.template.kind == Plan::BSplit)
        else {
            return;
        };
        let Some(i) = o.members.iter().position(|&pi| pi == reporter) else {
            return;
        };
        let mid = o.template.routes[i].lane == 'M';
        let last = if mid {
            &mut o.split.mid_contact
        } else {
            &mut o.split.b_contact
        };
        let first = last.is_none();
        *last = Some(self.total - self.freeze);
        if first {
            self.opening_call(
                t,
                if mid {
                    "demo_b_mid_info"
                } else {
                    "demo_b_flank_info"
                },
                json!({"source":source,"reporter":self.players[reporter].aid}),
            );
        }
    }

    pub(in crate::sim) fn split_took_damage(&mut self, target: PI) {
        let t = self.players[target].team;
        self.split_report(t, target, "damage");
    }

    pub(super) fn update_split_midround(&mut self, t: usize, mut o: Opening, now: f64) {
        let goals = o
            .template
            .approach_nodes
            .expect("B split requires five approach nodes");
        if !o.split.advancing {
            o.split.advancing = true;
            for (i, &pi) in o.members.iter().enumerate() {
                if self.players[pi].alive() {
                    self.opening_target(pi, goals[i]);
                }
            }
            self.opening_call(
                t,
                "demo_b_approach",
                json!({"nodes":goals,"allow_rotation":o.template.allow_rotation}),
            );
        }
        let mut b_alive = 0;
        let mut mid_alive = 0;
        let mut b_ready = 0;
        let mut mid_ready = 0;
        let mut carrier = None;
        for (i, &pi) in o.members.iter().enumerate() {
            let p = &self.players[pi];
            if !p.alive() {
                continue;
            }
            let near = d3(&p.pos(), &self.nav.p[goals[i]]) <= 2.0 * ND;
            if o.template.routes[i].lane == 'M' {
                mid_alive += 1;
                mid_ready += usize::from(near);
            } else {
                b_alive += 1;
                b_ready += usize::from(near);
            }
            if p.carrying {
                carrier = Some(pi);
            }
        }
        let recent_mid = o
            .split
            .mid_contact
            .is_some_and(|at| now - at <= MOD_SEEN_MEMORY);
        let b_known = o.split.b_contact.is_some();
        let lost_support = mid_alive == 0 || b_alive <= 1;
        let mut decision = None;
        if lost_support || now >= 38.0 {
            let mut eta_a = None;
            let mut bomb_near_b = false;
            if let Some(pi) = carrier {
                bomb_near_b = d3(&self.players[pi].pos(), &self.mod_site_pt(S_B)) <= MOD_SITE_R;
                let travel = self.estimate_path_length(pi, &self.mod_site_pt(S_A)) / (MS * 0.75);
                if travel.is_finite() && travel < ROUND_TIME {
                    eta_a = Some(travel + MOD_PLANT_TIME + 5.0);
                }
            }
            let can_rotate = o.template.allow_rotation
                && !bomb_near_b
                && eta_a.is_some_and(|eta| eta <= self.round_timer);
            let (reason, call) = if can_rotate {
                ("demo_b_pivot", SPLIT_A)
            } else if lost_support {
                ("demo_b_support_lost", SPLIT_B)
            } else {
                ("demo_b_deadline", SPLIT_B)
            };
            decision = Some((
                reason,
                call,
                json!({"lost_support":lost_support,"allow_rotation":o.template.allow_rotation,
                "bomb_near_b":bomb_near_b,"carrier":carrier.map(|pi| &self.players[pi].aid),
                "eta_a":eta_a,"remaining":self.round_timer}),
            ));
        } else if let Some(start) = o.split.paused_at {
            if b_known || now - start >= 4.0 {
                for (i, &pi) in o.members.iter().enumerate() {
                    if o.template.routes[i].lane == 'B' && self.players[pi].alive() {
                        self.opening_target(pi, goals[i]);
                    }
                }
                o.split.paused_at = None;
                self.opening_call(
                    t,
                    if b_known {
                        "demo_b_revealed"
                    } else {
                        "demo_b_resume"
                    },
                    json!({"wait_s":now-start,"b_contact":o.split.b_contact}),
                );
            }
        } else if recent_mid && !b_known && !o.split.paused_once {
            for (i, &pi) in o.members.iter().enumerate() {
                if o.template.routes[i].lane == 'B' && self.players[pi].alive() {
                    // Keep the player able to see and fight while holding this position.
                    let p = self.players[pi].pos();
                    self.p_set_target(pi, p, "", true, None, None);
                }
            }
            o.split.paused_once = true;
            o.split.paused_at = Some(now);
            self.opening_call(
                t,
                "demo_b_wait_mid",
                json!({"mid_contact":o.split.mid_contact,"b_contact":null}),
            );
        } else if now >= 21.0 && mid_ready >= 1 && b_ready >= 2 {
            decision = Some((
                "demo_b_commit",
                ENGAGE_B,
                json!({"mid_contact":o.split.mid_contact,"b_contact":o.split.b_contact}),
            ));
        }
        if let Some((reason, call, mut evidence)) = decision {
            evidence["mid_alive"] = json!(mid_alive);
            evidence["b_alive"] = json!(b_alive);
            evidence["mid_ready"] = json!(mid_ready);
            evidence["b_ready"] = json!(b_ready);
            self.opening_call(t, reason, evidence);
            self.proceed_team_call(t, call, 0.0, false);
        } else {
            self.openings[t] = Some(o);
        }
    }
}
