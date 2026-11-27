//! `Player` methods of sim.py (py: sim.py:254-786), as `Manager` methods taking the player index.
#![allow(clippy::needless_range_loop)]

use super::consts::*;
use super::core::*;
use super::items;
use super::util::*;
use crate::data as D;
use crate::nav::FLT_MAX;
use crate::py;
use crate::V3;
use serde_json::{json, Value};

/// Python list index semantics for a node index that may be `-1` (`nav.nearest` found nothing):
/// `P[-1]` is the last node.
#[inline]
pub fn pyidx(i: usize, n: usize) -> usize {
    if i == usize::MAX { n - 1 } else { i }
}

impl Manager {
    // ---------------------------------------------------------------- init (py: sim.py:254)
    pub fn p_init_round(&mut self, pi: PI) {
        let p = &mut self.players[pi];
        p.state = STAY;
        p.watch_pri = None;
        p.timer = -1.0;
        p.shoot_timer = 0.0;
        p.blind_timer = -1.0;
        p.last_gren_timer = -1.0;
        p.tcs = TC_WAITING;
        p.carrying = false;
        p.tps = vec![];
        p.path = vec![];
        p.cand = None;
        p.enemy = None;
        p.movement_speed = 1.0;
        p.fire_movement_speed = 1.0;
        p.engage_cof = 1.0;
        p.delay_t = -1.0;
        p.mod_pend = None;
        p.mod_gate = None;
        p.mod_ha = false;
        p.mod_rot = None;
        p.visible = vec![];
        p.shift_not_set = true;
    }

    // ---------------------------------------------------------------- state (py: sim.py:274)
    pub fn p_set_state(&mut self, pi: PI, st: u8, timer: f64) {
        let p = &mut self.players[pi];
        p.state = st;
        p.watch_pri = None;
        p.timer = timer;
        if st == STAY {
            p.shoot_timer = 0.0;
            p.blind_timer = -1.0;
            p.last_gren_timer = -1.0;
        } else if st == WAIT || st == WAIT_DEFUSE {
            p.wait_timer = 0.0;
            p.start_wait = [p.x, p.y, p.z];
        } else if st == DEAD {
            p.blind_timer = -1.0;
            p.last_gren_timer = -1.0;
            p.delay_t = -1.0;
        }
    }

    // ---------------------------------------------------------------- target points (py: sim.py:287)
    /// SetTargetPoint @0x6E3900 (full overload)
    pub fn p_set_target(&mut self, pi: PI, pos: V3, action: &str, clear: bool, watch: Option<Vec<V3>>, extra: Option<Value>) {
        {
            let p = &mut self.players[pi];
            p.wait_watch = watch;
            if clear {
                p.tps.clear();
                if p.mod_pend.is_some() {
                    p.mod_pend = None;
                    p.delay_t = -1.0;
                }
                p.mod_gate = None;
            }
            p.mod_ha = false;
            p.mod_rot = None;
            p.tps.push(tp(pos, action, -1, extra));
        }
        self.p_proceed_set_target(pi, false);
    }

    pub fn p_set_target_push(&mut self, pi: PI, pos: V3, action: &str, extra: Option<Value>) {
        self.p_set_target(pi, pos, action, false, None, extra);
    }

    pub fn p_set_target_on_path(&mut self, pi: PI, pos: V3, n: i64, action: &str) {
        {
            let p = &mut self.players[pi];
            p.tps.clear();
            p.tps.push(tp(pos, action, if n > 0 { n } else { 1 }, None));
        }
        self.p_proceed_set_target(pi, false);
    }

    pub fn p_set_target_delay(&mut self, pi: PI, delay: f64, pos: V3, clear: bool) {
        let p = &mut self.players[pi];
        p.delayed_pos = Some(pos);
        p.delay_t = delay;
        p.delayed_clear = clear;
    }

    pub fn p_activate_delayed(&mut self, pi: PI) {
        if self.players[pi].delay_t > 0.0 {
            self.players[pi].delay_t = -1.0;
            if self.players[pi].mod_pend.is_some() {
                self.mod_release(pi);
            } else if self.players[pi].state != DEAD {
                let (pos, clear) = (self.players[pi].delayed_pos.unwrap(), self.players[pi].delayed_clear);
                self.p_set_target(pi, pos, "", clear, None, None);
            }
        }
    }

    pub fn p_proceed_set_target(&mut self, pi: PI, ignore_mff: bool) {
        self.players[pi].path = vec![];
        let n = self.pnode(pi);
        self.players[pi].node = n;
        let af = if self.players[pi].state == MOVE_FIRE { false } else { self.players[pi].avoid_flagged };
        self.p_move_to_position(pi, af);
        self.p_create_path(pi);
        let st = self.players[pi].state;
        if st == MOVE_DEFUSE {
        } else if st == MOVE_FIRE && !ignore_mff {
        } else {
            self.p_set_state(pi, MOVE, -1.0);
        }
    }

    // ---------------------------------------------------------------- movement (py: sim.py:335)
    pub fn p_move_to_position(&mut self, pi: PI, avoid_flagged: bool) {
        let nav = self.nav.clone();
        let p = &self.players[pi];
        if !p.path.is_empty() || p.tps.is_empty() {
            return;
        }
        let t = p.tps.last().unwrap().borrow().p;
        if (py::sq(p.x - t[0]) + py::sq(p.y - t[1]) + py::sq(p.z - t[2])).sqrt() <= ND {
            return;
        }
        let end = nav.nearest(t[0], t[1], t[2]);
        let sp = nav.smart_paths(p.node, end, false, avoid_flagged);
        let chosen = match &sp {
            None => None,
            Some(s) => self.p_roulette(pi, s),
        };
        let p = &mut self.players[pi];
        match chosen {
            None => p.path = vec![],
            Some(mut v) => {
                if v.len() > 1 {
                    v.remove(0);
                }
                p.path = v;
            }
        }
    }

    pub fn p_roulette(&mut self, pi: PI, sp: &crate::nav::Smart) -> Option<Vec<usize>> {
        let path = |i: usize| -> Vec<usize> { sp.path(i).iter().map(|&x| x as usize).collect() };
        let (npaths, lens) = (sp.len(), sp.lens());
        if npaths == 0 {
            return None;
        }
        if npaths == 1 {
            return Some(path(0));
        }
        let w: Vec<f64> = lens.iter().map(|&l| if l > 0.0 { py::pow(1.0 / l, 1.75) } else { FLT_MAX }).collect();
        let r = self.players[pi].rng.next_double() * py::sum(w.iter().copied());
        let mut c = 0.0;
        for i in 0..npaths {
            c += w[i];
            if c >= r {
                return Some(path(i));
            }
        }
        Some(path(0))
    }

    pub fn p_create_path(&mut self, pi: PI) {
        let nav = self.nav.clone();
        let step = {
            let p = &self.players[pi];
            MS * p.speed_delta * p.engage_cof * p.movement_speed
        };
        if self.players[pi].path.is_empty() {
            let p = &self.players[pi];
            if !moving(p.state) || p.tps.is_empty() {
                return;
            }
            let tpr = p.tps.last().unwrap().clone();
            let (tpp, action, extra) = {
                let t = tpr.borrow();
                (t.p, t.action.clone(), t.extra.clone())
            };
            let d = (py::sq(p.x - tpp[0]) + py::sq(p.y - tpp[1]) + py::sq(p.z - tpp[2])).sqrt();
            if d > step {
                let p = &mut self.players[pi];
                let (x, y, z) = move_towards(p.x, p.y, p.z, tpp[0], tpp[1], tpp[2], step * p.fire_movement_speed);
                p.x = x;
                p.y = y;
                p.z = z;
                return;
            }
            self.proceed_player_action(pi, &action, extra);
            if moving(self.players[pi].state) {
                if self.players[pi].tps.len() != 1 {
                    if !self.players[pi].tps.is_empty() {
                        self.players[pi].tps.pop();
                    }
                    self.p_proceed_set_target(pi, true);
                } else {
                    let t = self.players[pi].team;
                    let tm = &self.teams[t];
                    let ns = if tm.side == DEFEND && matches!(tm.call, ENGAGE_A | ENGAGE_B | DEFUSE_BOMB) { WAIT_DEFUSE } else { WAIT };
                    self.p_set_state(pi, ns, -1.0);
                    if self.tmod {
                        let w = match self.players[pi].mod_ww {
                            Some(ww) => Some(vec![ww]),
                            None => self.mod_watch(pi, None, None),
                        };
                        self.players[pi].mod_ww = None;
                        if let Some(w) = w {
                            if !w.is_empty() {
                                self.players[pi].wait_watch = Some(w);
                            }
                        }
                    }
                    let p = &mut self.players[pi];
                    if p.tcs == TC_PROCEEDING && p.delay_t <= 0.0 {
                        p.tcs = TC_COMPLETED;
                    }
                }
            }
            return;
        }
        let node = self.players[pi].path[0];
        let q = nav.p[node];
        {
            let p = &mut self.players[pi];
            if !nav.tele.contains(&node) {
                let (x, y, z) = move_towards(p.x, p.y, p.z, q[0], q[1], q[2], step * p.fire_movement_speed);
                p.x = x;
                p.y = y;
                p.z = z;
            } else {
                p.x = q[0];
                p.y = q[1];
                p.z = q[2];
            }
            p.dirv = [q[0] - p.x, q[1] - p.y, q[2] - p.z];
        }
        let p = &self.players[pi];
        if (py::sq(p.x - q[0]) + py::sq(p.y - q[1]) + py::sq(p.z - q[2])).sqrt() < step {
            let p = &mut self.players[pi];
            p.node = node;
            p.path.remove(0);
            if let Some(tpr) = p.tps.last().cloned() {
                let fire = {
                    let mut t = tpr.borrow_mut();
                    if t.act_on > 0 {
                        t.act_on -= 1;
                        if t.act_on == 0 { Some((t.action.clone(), t.extra.clone())) } else { None }
                    } else {
                        None
                    }
                };
                if let Some((action, extra)) = fire {
                    self.proceed_player_action(pi, &action, extra);
                    tpr.borrow_mut().action = String::new();
                }
            }
        }
    }

    pub fn p_shift(&mut self, pi: PI, ignore_cof: bool) {
        let nav = self.nav.clone();
        let p = &mut self.players[pi];
        let dt = p.speed_delta;
        if p.shift_wait > 0.0 {
            p.shift_wait -= dt;
            return;
        }
        let step = p.shift_speed * dt * (if ignore_cof { 1.0 } else { p.engage_cof });
        let [sx, sy, sz] = p.shift_coords;
        let (x, y, z) = move_towards(p.x, p.y, p.z, sx, sy, sz, step);
        p.x = x;
        p.y = y;
        p.z = z;
        p.dirv = [sx - p.x, sy - p.y, sz - p.z];
        if dt * p.shift_speed > (py::sq(p.x - sx) + py::sq(p.y - sy) + py::sq(p.z - sz)).sqrt() {
            if p.rng.next_double() > 0.66 {
                p.shift_wait = p.rng.next_double() * (2.0 / MS);
            }
            p.shift_speed = (p.rng.next_double() * 0.7 + 0.3) * MS;
            let b = nav.p[p.node];
            let x = p.rng.next_double() * ND - 0.5 * ND;
            let y = p.rng.next_double() * ND - 0.5 * ND;
            p.shift_coords = [b[0] + x, b[1] + y, b[2]];
        }
    }

    pub fn p_wait(&mut self, pi: PI, next_on_fire: bool) {
        if next_on_fire {
            return;
        }
        let nav = self.nav.clone();
        let dt = self.players[pi].speed_delta;
        self.players[pi].wait_timer -= dt;
        if self.players[pi].wait_timer <= 0.0 {
            let t = self.players[pi].team;
            if self.teams[t].side == DEFEND && matches!(self.teams[t].call, ENGAGE_A | ENGAGE_B | DEFUSE_BOMB) {
                self.p_set_state(pi, WAIT_DEFUSE, -1.0);
                return;
            }
            let holding = self.map_profile.is_some() && t == DEFEND && self.bomb_planted == S_NONE
                && self.mod_holder(pi) && self.teams[t].mod_plan.as_ref()
                    .and_then(|plan| plan.get(&pi)).is_some_and(|(q,_)| d3(q,&self.players[pi].pos()) < ND*2.0);
            let p = &mut self.players[pi];
            if holding {
                p.wait_action = "holdPosition".into();
            } else if p.wait_action == "changePosition" && p.rng.next_double() > 0.5 {
                p.wait_action = "shift".into();
            } else {
                p.wait_action = ["shift", "holdPosition", "changePosition"][p.rng.next(0, 3) as usize].into();
            }
            if p.delay_t > 0.0 && p.wait_action == "changePosition" {
                p.wait_action = "shift".into();
            }
            let a = p.wait_action.clone();
            if a == "shift" {
                p.wait_timer = p.rng.next_double() * 1.8 + 0.2;
                p.shift_wait = p.rng.range_f(0.0, 2.0 / MS);
                p.shift_speed = p.rng.range_f(0.3, 1.0) * MS;
                let x = p.rng.range_f(-0.5 * ND, 0.5 * ND);
                let y = p.rng.range_f(-0.5 * ND, 0.5 * ND);
                p.shift_coords = [p.x + x, p.y + y, p.z];
            } else if a == "changePosition" {
                let n = self.pnode(pi);
                let p = &mut self.players[pi];
                p.node = n;
                p.movement_speed = 0.5;
                p.wait_timer = p.rng.range_f(0.5, 2.0);
                let center = if p.rng.next_double() > 0.38 { p.start_wait } else { [p.x, p.y, p.z] };
                let mut cand = nav.nearest_nodes(&center, ND * 3.0);
                // ListExtensions.Shuffle: Fisher-Yates on the player's rng (py: sim.py:469)
                let mut n = cand.len() as i64 - 1;
                while n > 0 {
                    let mut k = py::int(p.rng.range_f(0.0, (n + 1) as f64));
                    if k > n {
                        k = n;
                    }
                    cand.swap(k as usize, n as usize);
                    n -= 1;
                }
                let mut pick = None;
                for &c in &cand {
                    if let Some(pp) = nav.generate_path(p.node, c, true, false) {
                        if pp.len() <= 5 {
                            pick = Some(c);
                            break;
                        }
                    }
                }
                let pick = pick.unwrap_or(cand[0]);
                p.tps.clear();
                p.tps.push(tp(nav.p[pyidx(pick, nav.n)], "", -1, None));
                p.path = vec![];
            } else {
                p.wait_timer = if a == "holdPosition" { p.rng.range_f(1.0, 3.0) } else { p.rng.range_f(0.0, 1.0) };
            }
            self.players[pi].switch_watch_timer = 0.0;
        }
        let a = self.players[pi].wait_action.clone();
        if a == "changePosition" {
            self.p_move_to_position(pi, false);
        } else if a == "shift" {
            self.p_shift(pi, false);
        }
        self.players[pi].switch_watch_timer -= dt;
        if self.players[pi].switch_watch_timer <= 0.0 {
            let p = &mut self.players[pi];
            p.switch_watch_timer = p.rng.next_double() * 0.45 + 0.4;
            let ww = p.wait_watch.clone();
            if let Some(ww) = ww {
                if !ww.is_empty() {
                    let c = ww[p.rng.next(0, ww.len() as i64) as usize];
                    let jx = p.rng.next_double() * (4.0 * ND) - 2.0 * ND;
                    let jy = p.rng.range_f(-2.0 * ND, 2.0 * ND);
                    let wp = [c[0] + jx, c[1] + jy, c[2]];
                    p.watch_pri = Some(wp);
                    let side = self.teams[p.team].side;
                    let team = p.team;
                    let thr = if side == ATTACK { 0.66 } else { 0.88 };
                    if self.players[pi].rng.next_double() > thr && !(self.tmod && self.mod_hold_util(team)) {
                        let n = nav.nearest(wp[0], wp[1], wp[2]);
                        let npos = nav.p[pyidx(n, nav.n)];
                        if !self.tmod || self.mod_watch_nade_ok(pi, npos) {
                            self.try_throw("smokegrenade", pi, npos, false, false);
                            self.try_throw(if side == ATTACK { "molotov" } else { "incgrenade" }, pi, npos, false, false);
                        }
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- per tick (py: sim.py:513)
    pub fn p_on_update(&mut self, pi: PI, dt: f64) {
        self.players[pi].speed_delta = dt;
        if self.players[pi].delay_t > 0.0 {
            self.players[pi].delay_t -= dt;
            if self.players[pi].delay_t <= 0.0 && self.players[pi].state != DEAD {
                if self.players[pi].mod_pend.is_some() {
                    self.mod_release(pi);
                } else {
                    let (pos, clear) = (self.players[pi].delayed_pos.unwrap(), self.players[pi].delayed_clear);
                    self.p_set_target(pi, pos, "", clear, None, None);
                }
            }
        }
        let st = self.players[pi].state;
        if st == DEAD || st == STAY {
            return;
        }
        let p = &self.players[pi];
        let blocked = if !self.grenades.is_empty() || p.fire_inv > 0.0 || p.blind_timer > -1.0 || p.last_gren_timer > -1.0 {
            self.p_check_grenades(pi)
        } else {
            false
        };
        let st = self.players[pi].state;
        if st != PLANTING && st != DEFUSING {
            self.p_check_enemies(pi);
        }
        let st = self.players[pi].state;
        if st == MOVE || st == MOVE_DEFUSE {
            self.players[pi].fire_movement_speed = if blocked { 0.0 } else { 1.0 };
            self.players[pi].movement_speed = if self.map_profile.is_some() && st == MOVE && self.wait_at_smoke(pi) {
                0.0
            } else if self.teamplay && st == MOVE {
                self.approach_speed(pi)
            } else { 1.0 };
            self.p_move_to_position(pi, false);
        } else if st == MOVE_FIRE {
            self.players[pi].fire_movement_speed = 1.0;
            self.players[pi].movement_speed = 1.0;
            self.p_move_to_position(pi, false);
        } else if st == WAIT || st == WAIT_DEFUSE {
            self.p_wait(pi, blocked);
        } else if st == PLANTING {
            if self.players[pi].timer > 0.0 {
                self.players[pi].timer -= dt;
            } else {
                self.proceed_player_action(pi, "bombPlanted", None);
            }
            return;
        } else if st == DEFUSING {
            if self.players[pi].timer > 0.0 {
                self.players[pi].timer -= dt;
            } else {
                self.proceed_player_action(pi, "bombDefused", None);
            }
            return;
        }
        if self.players[pi].mod_gate.is_some() && self.mod_gated(pi) {
            return;
        }
        self.p_create_path(pi);
        let p = &mut self.players[pi];
        if let Some(wp) = p.watch_pri {
            if wp[0] * wp[0] + wp[1] * wp[1] + wp[2] * wp[2] >= 1e-10 {
                p.dirv = [wp[0] - p.x, wp[1] - p.y, wp[2] - p.z];
            }
        }
    }

    // ---------------------------------------------------------------- fire (py: sim.py:561)
    pub fn p_check_grenades(&mut self, pi: PI) -> bool {
        let nav = self.nav.clone();
        let dt = self.players[pi].speed_delta;
        if self.players[pi].fire_inv > 0.0 {
            self.players[pi].fire_inv -= dt;
        }
        let mut blocked = false;
        let mut want_smoke = false;
        let snapshot: Vec<GrenRef> = self.grenades.clone();
        for g in snapshot {
            let (active, item, gp, owner) = {
                let gb = g.borrow();
                (gb.is_active(false), gb.item.clone(), [gb.x, gb.y, gb.z], gb.owner)
            };
            if !active || !is_inc(&item) {
                continue;
            }
            let r = ND * 6.0 * items::item(&item).unwrap().effect_radius;
            let p = &self.players[pi];
            if (py::sq(p.x - gp[0]) + py::sq(p.y - gp[1]) + py::sq(p.z - gp[2])).sqrt() <= r {
                if self.players[pi].fire_inv <= 0.0 {
                    self.players[pi].fire_inv = 0.2;
                    self.perform_shooting(owner, pi, 0.0, 0.0, &item);
                    if self.players[pi].state == DEAD {
                        return false;
                    }
                }
                if self.players[pi].state == MOVE_FIRE {
                    continue;
                }
                let pos = self.players[pi].pos();
                want_smoke = want_smoke || self.check_grenade_possibility("smokegrenade", pi, pos, true);
                let mut esc = nav.escape_nodes(&pos, ND * 5.0, &gp, r * 1.5);
                if !esc.is_empty() {
                    sort_by_key_f(&mut esc, |&n| d3(&nav.p[n], &pos));
                    let k = (esc.len() as f64 * 0.2).ceil() as i64;
                    let node = esc[self.players[pi].rng.next(0, k) as usize];
                    self.p_set_state(pi, MOVE_FIRE, -1.0);
                    self.p_set_target(pi, nav.p[node], "", false, None, None);
                }
            } else if matches!(self.players[pi].state, MOVE | MOVE_DEFUSE | WAIT | WAIT_DEFUSE) {
                let p = &self.players[pi];
                let step = MS * dt * p.engage_cof * p.movement_speed;
                let nxt;
                if !p.path.is_empty() {
                    let q = nav.p[p.path[0]];
                    let (a, b, c) = move_towards(p.x, p.y, p.z, q[0], q[1], q[2], step);
                    nxt = [a, b, c];
                } else if !p.tps.is_empty() && d3(&p.pos(), &p.tps.last().unwrap().borrow().p) > step {
                    let q = p.tps.last().unwrap().borrow().p;
                    let (a, b, c) = move_towards(p.x, p.y, p.z, q[0], q[1], q[2], step);
                    nxt = [a, b, c];
                } else {
                    continue;
                }
                if d3(&nxt, &gp) <= r {
                    blocked = true;
                }
            }
        }
        if want_smoke {
            let pos = self.players[pi].pos();
            self.try_throw("smokegrenade", pi, pos, true, false);
        }
        let p = &mut self.players[pi];
        if p.blind_timer > -1.0 {
            p.blind_timer = pmax(-1.0, p.blind_timer - dt);
        }
        if p.last_gren_timer > -1.0 {
            p.last_gren_timer = pmax(-1.0, p.last_gren_timer - dt);
        }
        blocked
    }

    // ---------------------------------------------------------------- CheckEnemies (py: sim.py:609)
    pub fn p_check_enemies(&mut self, pi: PI) {
        let ti = self.players[pi].team;
        let dt = self.players[pi].speed_delta;
        let (side, call, opp) = (self.teams[ti].side, self.teams[ti].call, self.teams[ti].opp);
        let mut md = self.teams[ti].handicap + self.teams[ti].igl + self.teams[ti].mapmod;
        if md < 0.25 {
            md = 0.25;
        }
        if self.players[pi].pd.current_weapon.is_empty() && md > 1.0 {
            md = 1.0;
        }
        let defend = side == DEFEND;
        let cb = defend && !(self.mod_ctpre && self.bomb_planted != S_NONE);
        let rt_eff = (if cb { 0.88 } else { 1.0 }) * self.players[pi].pd.reaction_time / md;
        let rs_eff = (if cb { 1.15 } else { 1.0 }) * self.players[pi].pd.reaction_speed;
        let mut tgt = 1.0;
        // ---- visibility scan
        let mut visible: Vec<PI> = vec![];
        let mut closest: Option<PI> = None;
        let (sx, sy, sz) = (self.players[pi].x, self.players[pi].y, self.players[pi].z);
        if !self.check_sphere(pi) {
            let mut dmin = FLT_MAX;
            let me = self.pnode(pi);
            let los = self.los.clone();
            let opp_players = self.teams[opp].players.clone();
            for e in opp_players {
                if self.players[e].state == DEAD {
                    continue;
                }
                let en = self.pnode(e);
                if los.cls[me][en] == 0 {
                    continue;
                }
                if self.visible_exact(pi, e) {
                    visible.push(e);
                    let q = &self.players[e];
                    let d = (py::sq(sx - q.x) + py::sq(sy - q.y) + py::sq(sz - q.z)).sqrt();
                    if d < dmin {
                        dmin = d;
                        closest = Some(e);
                    }
                }
            }
        }
        self.players[pi].visible = visible.clone();
        // ---- target state machine
        if let Some(en) = self.players[pi].enemy {
            let (ex, ey, ez, edead) = (self.players[en].x, self.players[en].y, self.players[en].z, self.players[en].state == DEAD);
            let p = &mut self.players[pi];
            if !edead && visible.contains(&en) {
                p.dirv = [ex - sx, ey - sy, ez - sz];
                p.last_known = [ex, ey, ez];
            } else {
                p.reaction_timer -= dt;
                if p.reaction_timer > 0.0 {
                    p.dirv = [ex - sx, ey - sy, ez - sz];
                } else {
                    if !edead {
                        let lk = p.last_known;
                        self.try_throw("hegrenade", pi, lk, false, false);
                    }
                    let p = &mut self.players[pi];
                    p.enemy = None;
                    p.reaction_timer = rt_eff;
                }
            }
        } else if let Some(c) = self.players[pi].cand {
            let (cx, cy, cz, cdead) = (self.players[c].x, self.players[c].y, self.players[c].z, self.players[c].state == DEAD);
            if !cdead && visible.contains(&c) {
                self.players[pi].reaction_timer -= dt;
                if self.players[pi].reaction_timer <= 0.0 {
                    {
                        let p = &mut self.players[pi];
                        p.enemy = Some(c);
                        p.dirv = [cx - sx, cy - sy, cz - sz];
                        p.cand = None;
                        if p.mod_ha {
                            p.mod_ha = false;
                            let nd = (py::sq(p.dirv[0]) + py::sq(p.dirv[1]) + py::sq(p.dirv[2])).sqrt();
                            if nd > 1e-9 {
                                p.cdir = [p.dirv[0] / nd, p.dirv[1] / nd, p.dirv[2] / nd];
                            }
                        }
                        p.reaction_timer = rt_eff;
                    }
                    let (a, b) = (self.players[pi].aid.clone(), self.players[c].aid.clone());
                    self.ev("spot", vec![("actor", json!(a)), ("target", json!(b))]);
                    if self.openings[ti].is_some() {
                        self.opening_spot(ti, pi, [cx, cy, cz]);
                    }
                    if self.tmod {
                        self.mod_contact(pi, c);
                    }
                    let pd = &self.players[pi].pd;
                    let w = if !pd.current_weapon.is_empty() { pd.current_weapon.clone() } else { pd.current_pistol.clone() };
                    if w.is_empty() {
                        return;
                    }
                    let bl = items::item(&w).unwrap().burst_length;
                    let p = &mut self.players[pi];
                    let r = p.rng.next(bl[0] as i64, bl[1] as i64);
                    p.burst_counter = if r > 1 { r } else { 1 };
                    p.burst_delay = 0.0;
                    if call == ENGAGE_A || call == ENGAGE_B {
                        let cp = [cx, cy, cz];
                        self.try_throw(if side == ATTACK { "molotov" } else { "incgrenade" }, pi, cp, false, false);
                        if self.players[pi].rng.next_double() > 0.75 {
                            self.try_throw("hegrenade", pi, cp, false, true);
                        }
                    }
                }
            } else {
                self.players[pi].cand = None;
            }
        } else if let Some(cl) = closest {
            self.players[pi].cand = Some(cl);
            if self.tmod {
                let q = &self.players[cl];
                let v = [q.x - sx, q.y - sy, q.z - sz];
                let p = &mut self.players[pi];
                let a = angle_deg(&p.cdir, &v);
                p.mod_ha = self.mod_holdaim && a <= MOD_HA_ANGLE && !moving(p.state) && p.blind_timer <= 0.0;
                if p.mod_ha {
                    p.reaction_timer = rt_eff * MOD_HA_K;
                } else {
                    p.reaction_timer = rt_eff * (1.0 + MOD_FOV_K * a / 180.0);
                }
            } else {
                self.players[pi].reaction_timer = rt_eff;
            }
        }
        if self.players[pi].cand.is_some() {
            tgt = 0.5;
            self.players[pi].watch_pri = None;
        }
        if self.players[pi].shoot_timer > 0.0 {
            self.players[pi].shoot_timer -= dt;
        }
        // ---- turning
        let en = self.players[pi].enemy;
        if self.players[pi].blind_timer <= 0.0 {
            let mut fast = false;
            if let Some(e) = en {
                let w = &self.players[pi].pd.current_weapon;
                if !w.is_empty() {
                    let q = &self.players[e];
                    if (py::sq(sx - q.x) + py::sq(sy - q.y) + py::sq(sz - q.z)).sqrt() <= ND * 6.0 * 1.5 && D::itype(w) != Some(D::SCOPED) {
                        fast = true;
                    }
                }
            }
            let t = rs_eff * md * dt * (if fast { 2.0 } else { 1.0 });
            let p = &mut self.players[pi];
            p.cdir = slerp_dir(&p.cdir, &p.dirv, t);
        }
        match en {
            None => self.players[pi].shift_not_set = true,
            Some(e) => {
                tgt = 0.25;
                self.players[pi].watch_pri = None;
                let ang = angle_deg(&self.players[pi].cdir, &self.players[pi].dirv);
                if ang <= 10.0 {
                    let st = self.players[pi].state;
                    if st != WAIT && st != WAIT_DEFUSE {
                        let p = &mut self.players[pi];
                        if p.shift_not_set {
                            p.shift_not_set = false;
                            p.shift_wait = p.rng.next_double() * (2.0 / MS);
                            p.shift_speed = (p.rng.next_double() * 0.7 + 0.3) * MS;
                            let x = p.rng.next_double() * ND - 0.5 * ND;
                            let y = p.rng.next_double() * ND - 0.5 * ND;
                            p.shift_coords = [p.x + x, p.y + y, p.z];
                        }
                        self.p_shift(pi, true);
                    }
                    self.players[pi].burst_delay -= dt;
                    tgt = 0.1;
                    if self.players[pi].burst_delay <= 0.0 && self.players[pi].shoot_timer <= 0.0 {
                        tgt = 0.0;
                        let (p, q) = (&self.players[pi], &self.players[e]);
                        let d = (py::sq(p.x - q.x) + py::sq(p.y - q.y) + py::sq(p.z - q.z)).sqrt();
                        self.perform_shooting(pi, e, d, (10.0 - ang) / 10.0, "");
                        let pd = &self.players[pi].pd;
                        let w = if !pd.current_weapon.is_empty() { pd.current_weapon.clone() } else { pd.current_pistol.clone() };
                        if let Some(it) = if w.is_empty() { None } else { items::item(&w) } {
                            let p = &mut self.players[pi];
                            p.shoot_timer = it.fire_rate;
                            p.burst_counter -= 1;
                            if p.burst_counter <= 0 {
                                let r = p.rng.next(it.burst_length[0] as i64, it.burst_length[1] as i64);
                                p.burst_counter = if r > 1 { r } else { 1 };
                                p.burst_delay = it.burst_delay;
                            }
                        }
                    }
                }
            }
        }
        // ---- engageEnemySpeedCof smoothing (M §5.1)
        {
            let p = &mut self.players[pi];
            let mut cof = p.engage_cof;
            if (cof - tgt).abs() <= dt {
                cof = tgt;
            } else if cof > tgt {
                cof -= dt * 0.75;
            } else {
                cof += dt * 1.25;
            }
            if p.state == MOVE_FIRE {
                cof = 1.0;
            }
            p.engage_cof = cof;
        }
        // ---- utility while engaging
        if visible.len() > 1 {
            let mut pts: Vec<(V3, f64)> = vec![];
            let hc2 = py::sq(ND * 2.5);
            let me = self.players[pi].pos();
            for i in 0..visible.len() {
                let a = self.players[visible[i]].pos();
                for j in (i + 1)..visible.len() {
                    let b = self.players[visible[j]].pos();
                    if py::sq(a[0] - b[0]) + py::sq(a[1] - b[1]) + py::sq(a[2] - b[2]) < hc2 {
                        let di = py::sq(a[0] - me[0]) + py::sq(a[1] - me[1]) + py::sq(a[2] - me[2]);
                        let dj = py::sq(b[0] - me[0]) + py::sq(b[1] - me[1]) + py::sq(b[2] - me[2]);
                        if dj < di { pts.push((b, dj)); } else { pts.push((a, di)); }
                    }
                }
            }
            if !pts.is_empty() {
                sort_by_key_f(&mut pts, |q| q.1);
                let t = pts[0].0;
                self.try_throw("hegrenade", pi, t, false, true);
            }
        }
        let call = self.teams[ti].call;
        if !visible.is_empty() && matches!(call, ENGAGE_A | ENGAGE_B | DEFEND_A | DEFEND_B) {
            let me = self.players[pi].pos();
            let mut s = visible.clone();
            sort_by_key_f(&mut s, |&e| { let q = &self.players[e]; py::sq(q.x - me[0]) + py::sq(q.y - me[1]) + py::sq(q.z - me[2]) });
            let far = self.players[*s.last().unwrap()].pos();
            self.try_throw("flashbang", pi, far, false, false);
        } else if !visible.is_empty() && self.mod_hf && self.mod_hold_state(ti) {
            self.mod_hold_flash(pi, &visible);
        }
        self.check_for_drop(pi, !visible.is_empty());
        if !visible.is_empty() && self.players[pi].state == MOVE_DEFUSE {
            self.p_set_state(pi, WAIT_DEFUSE, -1.0);
        }
        if visible.is_empty() && self.players[pi].state == WAIT_DEFUSE {
            self.try_to_defuse(pi);
        }
    }
}
