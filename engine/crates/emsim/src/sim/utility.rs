//! In-game utility inventory, travel, timed effects and lineup markers.
use super::consts::*;
use super::core::{GrenRef, Grenade, Manager, PI};
use super::items::item;
use super::util::{d3, has, move_towards, remove_first};
use crate::{py::round_n, V3};
use serde_json::json;
use std::{cell::RefCell, rc::Rc};

impl Manager {
    pub fn check_grenade_possibility(
        &mut self,
        iid: &str,
        pi: PI,
        target: V3,
        ignore_timer: bool,
    ) -> bool {
        let p = &self.players[pi];
        if self.round_finished || (!ignore_timer && p.last_gren_timer > 0.0) {
            return false;
        }
        let inventory = &p.pd.current_items;
        if is_inc(iid) {
            if !has(inventory, "molotov") && !has(inventory, "incgrenade") {
                return false;
            }
        } else if !has(inventory, iid) {
            return false;
        }
        let team = p.team;
        if self.alive_count(self.teams[team].opp) == 0 {
            return false;
        }
        let radius = ND * 6.0 * item(iid).unwrap().effect_radius;
        if is_inc(iid) || iid == "hegrenade" {
            let distance = d3(&p.pos(), &target);
            if distance <= radius || (iid == "hegrenade" && distance >= ND * 14.0) {
                return false;
            }
            if self.teams[team]
                .players
                .iter()
                .any(|&q| self.players[q].alive() && d3(&self.players[q].pos(), &target) <= radius)
            {
                return false;
            }
        }
        if iid == "flashbang" {
            let members = self.teams[team].players.clone();
            let visible_count = members
                .iter()
                .filter(|&&q| self.players[q].alive()
                    && (!self.teamplay || d3(&self.players[q].pos(),&target) <= ND*6.0*2.5)
                    && self.point_visible(&target, q))
                .count();
            if visible_count >= 2 {
                return false;
            }
        }
        if !ignore_timer {
            for gr in &self.grenades {
                let g = gr.borrow();
                let radius = ND * 6.0 * item(&g.item).unwrap().effect_radius;
                if d3(&g.dest, &target) > radius {
                    continue;
                }
                if self.players[g.owner].team == team {
                    if self.teamplay && (iid == "flashbang") != (g.item == "flashbang") {
                        continue;
                    }
                    if !is_he_decoy(iid) && !is_he_decoy(&g.item) && g.is_active(true) {
                        return false;
                    }
                } else if is_smoke_fire(iid) && is_smoke_fire(&g.item) && g.is_active(false) {
                    return false;
                }
            }
        }
        true
    }

    pub fn try_throw(
        &mut self,
        iid: &str,
        pi: PI,
        target: V3,
        ignore_timer: bool,
        add_random: bool,
    ) -> bool {
        self.try_throw_route(
            iid,
            pi,
            vec![self.players[pi].pos(), target],
            ignore_timer,
            add_random,
            false,
        )
    }

    pub(super) fn try_throw_route(
        &mut self,
        mut iid: &str,
        pi: PI,
        mut route: Vec<V3>,
        ignore_timer: bool,
        add_random: bool,
        use_mod_rng: bool,
    ) -> bool {
        let Some(&target) = route.last() else {
            return false;
        };
        if !self.check_grenade_possibility(iid, pi, target, ignore_timer) {
            if iid == "decoy"
                || ignore_timer
                || !self.check_grenade_possibility("decoy", pi, target, ignore_timer)
            {
                return false;
            }
            iid = "decoy";
        }
        if self.teamplay && is_inc(iid) && !has(&self.players[pi].pd.current_items, iid) {
            iid = if iid == "molotov" { "incgrenade" } else { "molotov" };
        }
        remove_first(&mut self.players[pi].pd.current_items, iid);
        if add_random {
            let nodes = self.nav.nearest_nodes(&target, ND * 2.0);
            if !nodes.is_empty() {
                let n = self.nav.p[nodes[self.rng.next(0, nodes.len() as i64) as usize]];
                if route.len() > 1 {
                    *route.last_mut().unwrap() = [
                        n[0] + self.rng.range_f(-1.33 * ND, 1.33 * ND),
                        n[1] + self.rng.range_f(-1.33 * ND, 1.33 * ND),
                        n[2] + self.rng.range_f(-1.33 * ND, 0.0),
                    ];
                }
            }
        }
        let draw = if use_mod_rng {
            self.mrng.as_mut().unwrap().next_double()
        } else {
            self.rng.next_double()
        };
        self.players[pi].last_gren_timer = draw * 2.5 + 1.5;
        self.players[pi].engage_cof = 0.0;
        self.gid += 1;
        let [x, y, z] = route[0];
        let dest = *route.last().unwrap();
        let mut g = Grenade {
            gid: self.gid,
            owner: pi,
            route,
            idx: 1,
            x,
            y,
            z,
            speed: GREN_SPEED,
            dest,
            item: iid.into(),
            dis_col: -1.0,
            ..Default::default()
        };
        if self.mod_tf && iid == "flashbang" {
            let opp = self.teams[self.players[pi].team].opp;
            g.mod_saw.extend(
                self.teams[opp]
                    .players
                    .iter()
                    .copied()
                    .filter(|&e| self.players[e].alive() && self.players[e].visible.contains(&pi)),
            );
        }
        self.grenades.push(Rc::new(RefCell::new(g)));
        self.ev(
            "grenade",
            vec![
                ("actor", json!(self.players[pi].aid)),
                ("type", json!(iid)),
                ("x", json!(round_n(dest[0], 2))),
                ("y", json!(round_n(dest[1], 2))),
            ],
        );
        true
    }

    pub fn grenade_update(&mut self, gr: &GrenRef, dt: f64) {
        let mut g = gr.borrow_mut();
        if g.reached {
            g.effect -= dt;
            if !g.pss_stopped && g.effect < 0.0 {
                g.pss_stopped = true;
                g.collider = false;
            }
            if g.dis_col > 0.0 {
                g.dis_col -= dt;
                if g.dis_col <= 0.0 && !g.pss_stopped {
                    g.collider = true;
                }
            }
            return;
        }
        let step = dt * g.speed;
        let seg = g.route[g.idx];
        let distance = d3(&[g.x, g.y, g.z], &seg);
        (g.x, g.y, g.z) = move_towards(g.x, g.y, g.z, seg[0], seg[1], seg[2], step);
        if step >= distance {
            g.idx += 1;
            if g.idx == g.route.len() {
                drop(g);
                self.grenade_destination(gr);
            } else {
                g.speed *= 0.66;
            }
        }
    }

    fn grenade_destination(&mut self, gr: &GrenRef) {
        let (dest, owner, iid) = {
            let mut g = gr.borrow_mut();
            g.reached = true;
            g.effect = item(&g.item).unwrap().effect_duration;
            g.collider = true;
            g.pss_stopped = false;
            g.dest = [g.x, g.y, g.z];
            (g.dest, g.owner, g.item.clone())
        };
        match iid.as_str() {
            "hegrenade" => {
                for pi in 0..self.players.len() {
                    let d = d3(&self.players[pi].pos(), &dest);
                    if self.players[pi].alive() && d <= ND * 6.0 * 0.85 {
                        self.perform_shooting(owner, pi, d, 1.0, "hegrenade");
                    }
                }
                for smoke in &self.grenades {
                    let mut s = smoke.borrow_mut();
                    if s.item == "smokegrenade"
                        && s.reached
                        && s.is_active(false)
                        && d3(&s.dest, &dest) < ND * 6.0 * (0.5 + 0.85)
                    {
                        s.collider = false;
                        s.dis_col = 1.0;
                    }
                }
            }
            "flashbang" => {
                for pi in 0..self.players.len() {
                    if !self.players[pi].alive() {
                        continue;
                    }
                    let radius = ND * 6.0 * 2.5;
                    let d = d3(&self.players[pi].pos(), &dest);
                    if d > radius || !self.point_visible(&dest, pi) {
                        continue;
                    }
                    let same_team = self.players[owner].team == self.players[pi].team;
                    let max_blind = if same_team { 1.0 } else { 2.0 };
                    let mut blind = if d <= 0.2 * radius {
                        max_blind
                    } else {
                        let fraction = ((d - 0.2 * radius) / (0.8 * radius)).clamp(0.0, 1.0);
                        max_blind + (0.0 - max_blind) * fraction
                    };
                    if self.mod_tf && blind > 0.0 {
                        blind = self.mod_turn_flash(pi, &gr.borrow(), blind);
                    }
                    self.players[pi].blind_timer = blind;
                    if blind > 0.0 {
                        self.players[pi].blinded_by = self.players[owner].pd.id.clone();
                        if !same_team {
                            let mut fields = vec![
                                ("target", json!(self.players[pi].aid)),
                                ("sec", json!(round_n(blind, 2))),
                                ("by", json!(self.players[owner].aid)),
                            ];
                            let extra = self.mod_turn_ev.clone();
                            fields.extend(extra.iter().map(|(k, v)| (k.as_str(), v.clone())));
                            self.ev("blind", fields);
                        }
                    }
                }
            }
            "smokegrenade" => {
                for other in &self.grenades {
                    let mut s = other.borrow_mut();
                    if is_inc(&s.item)
                        && s.reached
                        && s.is_active(false)
                        && d3(&s.dest, &dest) <= ND * 6.0 * (0.5 + 0.3)
                    {
                        end_effect(&mut s);
                    }
                }
            }
            iid if is_inc(iid) => {
                let overlaps = self.grenades.iter().any(|other| {
                    let s = other.borrow();
                    s.item == "smokegrenade"
                        && s.reached
                        && s.is_active(false)
                        && d3(&s.dest, &dest) <= ND * 6.0 * (0.5 + 0.3)
                });
                if overlaps {
                    end_effect(&mut gr.borrow_mut());
                }
            }
            _ => {}
        }
        let mut g = gr.borrow_mut();
        if g.effect <= 0.0 && !is_smoke_fire(&g.item) {
            g.collider = false;
        }
    }

    pub fn check_grenade_points(&mut self) {
        for i in 0..self.gpoints.len() {
            for team in 0..2 {
                // A lineup detour replaces the active path. The opening owns it until handoff.
                if self.openings[team].is_some() {
                    continue;
                }
                let gp = &self.gpoints[i];
                let same_side = self.teams[team].side == gp.side;
                if !(if same_side { gp.ready } else { gp.other_ready })
                    || (self.tmod && self.mod_saving(team))
                {
                    continue;
                }
                let pos = gp.pos;
                let iid = gp.gtype.clone();
                let target = *gp.points.last().expect("lineup destination");
                let mut best = None;
                let mut best_d = crate::nav::FLT_MAX;
                for pi in self.teams[team].players.clone() {
                    if !self.players[pi].alive() {
                        continue;
                    }
                    let distance = d3(&self.players[pi].pos(), &pos);
                    if distance >= ND * 4.0 {
                        continue;
                    }
                    let start = self.pnode(pi);
                    let end = self.nav.nearest(pos[0], pos[1], pos[2]);
                    if !self
                        .nav
                        .generate_path(start, end, true, false)
                        .is_some_and(|path| path.len() <= 5)
                    {
                        continue;
                    }
                    if self.check_grenade_possibility(&iid, pi, target, false) && distance < best_d
                    {
                        best_d = distance;
                        best = Some(pi);
                    }
                }
                if let Some(pi) = best {
                    if same_side {
                        self.gpoints[i].ready = false;
                    } else {
                        self.gpoints[i].other_ready = false;
                    }
                    if self.players[pi].delay_t > 0.0 {
                        self.p_activate_delayed(pi);
                    }
                    self.p_set_target(
                        pi,
                        pos,
                        "throwGrenadeFromPoint",
                        false,
                        None,
                        Some(json!(i)),
                    );
                }
            }
        }
    }
}

fn end_effect(g: &mut Grenade) {
    g.effect = -2.0;
    g.pss_stopped = true;
    g.collider = false;
}
