//! Manager: construction, main loop, LOS, helpers and the team AI decision tree
//! (py: sim.py:792-1505).

use super::consts::*;
use super::core::*;
use super::player::pyidx;
use super::types::{RoundParams, RoundTeamInput};
use super::util::*;
use crate::data as D;
use crate::nav::FLT_MAX;
use crate::py;
use crate::rng::NetRandom;
use crate::V3;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::sync::atomic::Ordering;

fn v3(v: &Value) -> V3 {
    [v[0].as_f64().unwrap(), v[1].as_f64().unwrap(), v[2].as_f64().unwrap()]
}
pub fn str_list(v: Option<&Value>) -> Vec<String> {
    v.and_then(|x| x.as_array()).map(|a| a.iter().filter_map(|s| s.as_str().map(String::from)).collect()).unwrap_or_default()
}
pub fn has_rule(tac: &Option<Value>, key: &str, rule: &str) -> bool {
    match tac {
        Some(t) => t.get(key).and_then(|x| x.as_array()).map(|a| a.iter().any(|s| s.as_str() == Some(rule))).unwrap_or(false),
        None => false,
    }
}

impl Manager {
    /// `Manager.__init__` (py: sim.py:792)
    pub fn new(params: &RoundParams, teams_in: [RoundTeamInput; 2]) -> Manager {
        let map_name = params.map_name.to_string();
        let mj: &'static Value = D::map_json(&map_name);
        let nav = crate::nav::get_nav(&map_name);
        let los = crate::geom::get_los(&map_name);
        let rules = params.rules;
        let rget = |k: &str| if rules.is_object() { rules.get(k) } else { None };
        let scoped_close = rget("scoped_close").and_then(|v| v.as_f64()).unwrap_or(ND * 6.0 * 1.5);
        let tmod = rget("tactics").and_then(|v| v.as_str()).unwrap_or("original") == "mod";
        let mrng = if tmod {
            let h = Sha256::digest(format!("{}|mod", params.seed).as_bytes());
            let s = (u32::from_be_bytes([h[0], h[1], h[2], h[3]]) & 0x7FFF_FFFF) as i64;
            Some(NetRandom::new(s))
        } else {
            None
        };
        let mod_off: HashSet<String> = if tmod { str_list(rget("mod_off")).into_iter().collect() } else { HashSet::new() };
        let mod_on: HashSet<String> = if tmod { str_list(rget("mod_on")).into_iter().collect() } else { HashSet::new() };
        let map_profile = crate::map_profile::profile(&map_name).filter(|_| mod_on.contains("pool_teamplay"));
        let mod_nukefix = mod_on.contains("nukefix") && mod_nukefix_ct_spawn(&map_name).is_some();
        let spawn_ct_override = if mod_nukefix { mod_nukefix_ct_spawn(&map_name) } else { None };
        let n_players: usize = teams_in.iter().map(|t| t.players.len()).sum();
        let mut players = vec![];
        let mut teams_vec = vec![];
        for (ti, t) in teams_in.into_iter().enumerate() {
            let mut idxs = vec![];
            for (j, pd) in t.players.into_iter().enumerate() {
                idxs.push(players.len());
                players.push(Player::new(ti, j, pd, n_players));
            }
            teams_vec.push(Team {
                idx: t.idx, side: t.side, players: idxs, handicap: t.handicap, igl: t.igl, mapmod: t.mapmod, tac: t.tac,
                call: BLANK, call_timer: 0.0, opp: 1 - ti, mod_mid: None, mod_spot: None, mod_lurker: None,
                mod_tags: HashSet::new(), mod_plan: None, mod_anchor: None, mod_fr: None, mod_seen: Default::default(),
                mod_save: false, mod_ctx: t.mod_ctx, mod_tnow: None, mod_tnow_nd: 0, mod_now: false,
            });
        }
        let t1 = teams_vec.pop().unwrap();
        let t0 = teams_vec.pop().unwrap();
        let mut frames = Map::new();
        frames.insert("dt".into(), json!(FRAME_DT));
        for k in ["players", "x", "y", "hp"] {
            frames.insert(k.into(), json!([]));
        }
        let mut tac_pts: [Vec<TacPt>; 2] = [vec![], vec![]];
        for (s, key) in [(0usize, "T"), (1usize, "CT")] {
            for tp in mj["tactical"][key].as_array().unwrap() {
                tac_pts[s].push(TacPt {
                    p: v3(&tp["p"]),
                    alert: al(tp["alert"].as_str().unwrap()),
                    site: site_of_name(tp["site"].as_str().unwrap()),
                    raw: tp,
                });
            }
        }
        let mut m = Manager {
            teamplay: map_profile.is_some() || (map_name == "mirage" && mod_on.contains("mirage_teamplay")),
            map_profile,
            last_rotate: None, plant_sound: None, last_support: [-100.0; 2], active_fake: None,
            openings: [None, None],
            map_name: map_name.clone(), mj, spawn_ct_override, nav, los, scoped_close, tmod, mrng, mod_off,
            mod_ctpre: mod_on.contains("ctpre"), mod_nukefix, mod_holdaim: mod_on.contains("holdaim"),
            mod_ctrot: mod_on.contains("ctrot"), mod_ctrot_log: vec![], mod_ctrot_death: Default::default(), mod_ctrot_k: 0,
            mod_hf: mod_on.contains("holdflash"), mod_tf: mod_on.contains("turnflash"), mod_turn_ev: vec![], mod_on,
            teams: [t0, t1], players, events: vec![], record_frames: params.record_frames, frames, frame_order: None,
            grenades: vec![], drops: vec![], gid: 0, total: 0.0, round_timer: ROUND_TIME, round_timer_running: false,
            bomb_planted: S_NONE, tbe: 0.0, bomb_fast: false, explode_at: None, explode_started: false,
            round_finished: false, finish_total: None, result: R_NOT, exploded_when_finished: false, bomb_pos: [0.0; 3],
            check_gp_timer: 0.0, mod_tick: 0, mod_tinfo_n: 0, freeze: FREEZE_TIME, plant_site: None, first_kill: false,
            shots: 0, rng: NetRandom::new(params.seed), is_decisive: matches!(params.decisive_type, 2 | 3 | 4),
            is_pistol: params.pistol_round, ct_save: false, picked_carrier: None, carrier_start: 0, gpoints: vec![],
            tac_pts, ticks: 0,
        };
        // --- StartNextRound (M §8.1)
        let dtac = m.teams[1].tac.clone();
        if !m.is_decisive && dtac.is_some() {
            if has_rule(&dtac, "bombPlantedRules", "bomb_ct_alwaysRetake") {
                m.is_decisive = true;
            } else if has_rule(&dtac, "bombPlantedRules", "bomb_ct_saveIfLessOrEqual") {
                m.ct_save = true;
            }
        }
        let mut carrier = m.rng.next(0, 5) as usize;
        let pref: Option<String> = match &params.picked_carrier_id {
            Some(s) if !s.is_empty() => Some(s.clone()),
            _ => m.teams[0].tac.as_ref().and_then(|t| t.get("customBombCarrier")).and_then(|v| v.as_str())
                .filter(|s| !s.is_empty()).map(String::from),
        };
        if let Some(pref) = pref {
            for (j, &pi) in m.teams[0].players.iter().enumerate() {
                if m.players[pi].pd.id == pref {
                    carrier = j;
                    m.picked_carrier = Some(pi);
                    break;
                }
            }
        }
        for ti in 0..2 {
            m.teams[ti].call = BLANK;
            m.teams[ti].call_timer = 0.0;
            let sp: Vec<V3> = if m.teams[ti].side == ATTACK {
                m.mj["spawn"]["T"].as_array().unwrap().iter().map(v3).collect()
            } else if let Some(o) = &m.spawn_ct_override {
                o.clone()
            } else {
                m.mj["spawn"]["CT"].as_array().unwrap().iter().map(v3).collect()
            };
            let idxs = m.teams[ti].players.clone();
            for (j, pi) in idxs.into_iter().enumerate() {
                let s = m.rng.next(0, 1_000_000);
                m.players[pi].rng = NetRandom::new(s);
                m.p_init_round(pi);
                let pos = if j < sp.len() { sp[j] } else { sp[0] };
                m.players[pi].x = pos[0];
                m.players[pi].y = pos[1];
                m.players[pi].z = pos[2];
                m.players[pi].nn = None;
                let n = m.pnode(pi);
                m.players[pi].node = n;
                if m.teams[ti].side == ATTACK && j == carrier {
                    m.players[pi].carrying = true;
                    m.players[pi].pd.current_items.insert(0, "c4".into());
                }
            }
        }
        m.carrier_start = carrier;
        for g in mj["grenades"].as_array().unwrap() {
            let gtype = g["type"].as_str().unwrap().to_string();
            let thr = if is_inc(&gtype) { 0.7 } else { 0.33 };
            let ready = m.rng.f() >= thr;
            m.gpoints.push(GrenadePoint {
                pos: v3(&g["from"]),
                side: if g["side"].as_str() == Some("T") { ATTACK } else { DEFEND },
                points: g["points"].as_array().unwrap().iter().map(v3).collect(),
                gtype, ready, other_ready: false,
            });
        }
        for ti in 0..2 {
            let br = if m.tmod { str_list(m.teams[ti].tac.as_ref().and_then(|t| t.get("basicRules"))) } else { vec![] };
            m.teams[ti].mod_tags = br.iter().filter(|r| r.starts_with("basic_t_") || r.starts_with("basic_ct_"))
                .map(|r| r.splitn(3, '_').nth(2).unwrap_or("").to_string()).collect();
        }
        if m.tmod && !m.mod_off.contains("less") {
            for k in 0..m.gpoints.len() {
                let t = if m.gpoints[k].side == ATTACK { 0 } else { 1 };
                if m.teams[t].mod_tags.contains("lessDefaultGrenades") && m.gpoints[k].ready
                    && m.mrng.as_mut().unwrap().f() >= MOD_LESS_NADES {
                    m.gpoints[k].ready = false;
                }
            }
        }
        m
    }

    pub fn ev(&mut self, kind: &str, kw: Vec<(&str, Value)>) {
        let mut o = Map::new();
        for (k, v) in kw {
            o.insert(k.to_string(), v);
        }
        o.insert("t".into(), json!(py::round_n(self.total - self.freeze, 3)));
        o.insert("kind".into(), json!(kind));
        if self.round_finished {
            o.insert("post".into(), json!(true));
        }
        self.events.push(Value::Object(o));
    }

    pub fn run(&mut self, max_time: f64) -> i64 {
        self.total += self.freeze;
        self.round_timer_running = true;
        for t in 0..2 {
            if !self.start_demo_opening(t) {
                self.proceed_team_call(t, OCCUPY, 0.0, false);
            }
        }
        let frame_every = py::round_int(FRAME_DT / DT);
        let mut tick: i64 = 0;
        loop {
            if self.record_frames && tick % frame_every == 0 {
                self.frame();
            }
            self.on_update();
            tick += 1;
            if let Some(ea) = self.explode_at {
                if self.total >= ea - 1e-9 {
                    self.explode_at = None;
                    self.do_round_finished(R_EXPLODED);
                }
            }
            if self.round_finished && self.total >= self.finish_total.unwrap() + POST_ROUND - 1e-9 {
                break;
            }
            if self.total > max_time {
                if !self.round_finished {
                    self.do_round_finished(R_TIMEUP);
                }
                break;
            }
        }
        if self.result == R_ATT_KILLED_PLANTED && self.exploded_when_finished {
            self.result = R_ATT_KILLED_EXPLODED;
        }
        if self.record_frames {
            self.frame();
        }
        self.ticks = tick;
        self.result
    }

    fn frame(&mut self) {
        if self.frame_order.is_none() {
            let mut o: Vec<PI> = (0..self.players.len()).collect();
            o.sort_by(|a, b| self.players[*a].aid.cmp(&self.players[*b].aid));
            self.frames.insert("players".into(), json!(o.iter().map(|&i| self.players[i].aid.clone()).collect::<Vec<_>>()));
            self.frame_order = Some(o);
        }
        let order = self.frame_order.clone().unwrap();
        let xs: Vec<Value> = order.iter().map(|&i| json!(py::round_n(self.players[i].x, 2))).collect();
        let ys: Vec<Value> = order.iter().map(|&i| json!(py::round_n(self.players[i].y, 2))).collect();
        let hp: Vec<Value> = order.iter().map(|&i| json!(std::cmp::max(0, self.players[i].pd.current_hp))).collect();
        self.frames["x"].as_array_mut().unwrap().push(Value::Array(xs));
        self.frames["y"].as_array_mut().unwrap().push(Value::Array(ys));
        self.frames["hp"].as_array_mut().unwrap().push(Value::Array(hp));
    }

    pub fn on_update(&mut self) {
        let dt = DT;
        self.total += dt;
        if self.round_timer_running {
            self.round_timer -= dt;
            if self.round_timer < 0.0 {
                self.round_timer = -1.0;
                self.round_timer_running = false;
                self.do_round_finished(R_TIMEUP);
            }
        }
        if self.mod_ctrot && !self.round_finished {
            self.mod_ctrot_k += 1;
            if self.mod_ctrot_k % 15 == 0 {
                self.mod_ctrot_check();
            }
        }
        if self.tmod && self.openings[0].is_none() && !self.mod_off.contains("tsave") && self.bomb_planted == S_NONE && !self.round_finished {
            self.mod_tick += 1;
            if self.mod_tick % 15 == 0 {
                self.mod_tsave_check();
            }
        }
        if self.tbe > 0.0 {
            self.tbe -= dt;
            let t = self.tbe;
            if !self.bomb_fast && t < 10.0 {
                self.bomb_fast = true;
                let (dti, ati) = (1usize, 0usize);
                if self.teams[dti].call != DEFUSE_BOMB && !self.team_has_active_defuser(dti) {
                    let a_d = self.alive_count(dti);
                    let a_a = self.alive_count(ati);
                    if a_a == 0 || a_d >= a_a + 2 {
                        if self.select_bomb_defuser(dti).is_some() {
                            self.proceed_team_call(dti, DEFUSE_BOMB, 0.0, false);
                        } else if self.teams[dti].call != LEAVE_BOMB {
                            self.proceed_team_call(dti, LEAVE_BOMB, 0.0, false);
                        }
                    } else if self.teams[dti].call != LEAVE_BOMB {
                        self.proceed_team_call(dti, LEAVE_BOMB, 0.0, false);
                    }
                }
                if self.teams[ati].call != LEAVE_BOMB && self.teams[dti].call != DEFUSE_BOMB && !self.team_has_active_defuser(dti) {
                    self.proceed_team_call(ati, LEAVE_BOMB, 0.0, false);
                }
            }
            if t <= 1.75 && !self.explode_started {
                self.explode_started = true;
                self.explode_at = Some(self.total + 1.5);
            }
        }
        if self.tmod && self.openings[0].is_none() && self.mod_on.contains("topen_now") && !self.round_finished {
            self.mod_tinfo_n += 1;
            if self.mod_tinfo_n % 15 == 0 {
                self.mod_tinfo_tick(0);
            }
        }
        let mut idle = [false, false];
        for i in 0..2 {
            let mut busy = 0;
            let idxs = self.teams[i].players.clone();
            for pi in idxs {
                if self.players[pi].state != DEAD {
                    self.p_on_update(pi, dt);
                } else {
                    let p = &mut self.players[pi];
                    p.speed_delta = dt;
                    if p.delay_t > 0.0 {
                        p.delay_t -= dt;
                    }
                }
                let p = &self.players[pi];
                if p.state == DEAD || p.tcs != TC_PROCEEDING {
                    continue;
                }
                if !p.carrying {
                    busy += 1;
                } else if p.path.len() >= 5 {
                    busy += 1;
                } else {
                    busy += (p.state == PLANTING) as i64 + (p.state == DEFUSING) as i64;
                }
            }
            idle[i] = busy == 0;
        }
        for i in 0..2 {
            if self.openings[i].is_some() {
                self.update_demo_opening(i);
            } else if idle[i] {
                if self.teams[i].call_timer >= 0.0 {
                    self.teams[i].call_timer -= dt;
                } else {
                    self.team_call_decision(i);
                }
            }
        }
        if !self.grenades.is_empty() {
            let snap = self.grenades.clone();
            for g in snap {
                self.grenade_update(&g, dt);
                let (reached, effect) = { let b = g.borrow(); (b.reached, b.effect) };
                if reached && effect < -1.0 {
                    if let Some(k) = self.grenades.iter().position(|x| std::rc::Rc::ptr_eq(x, &g)) {
                        self.grenades.remove(k);
                    }
                }
            }
        }
        if !self.round_timer_running && !(self.teamplay && self.bomb_planted != S_NONE && !self.round_finished) {
            return;
        }
        self.check_gp_timer -= dt;
        if self.check_gp_timer < 0.0 {
            self.check_gp_timer = 1.0;
            if self.teamplay {
                if self.bomb_planted == S_NONE {
                    self.defence_tick();
                    self.support_tick();
                } else {
                    self.retake_support();
                }
            } else {
                self.check_grenade_points();
            }
        }
    }

    pub fn check_sphere(&mut self, pi: PI) -> bool {
        let los = self.los.clone();
        let p = &mut self.players[pi];
        let (x, y, z) = (p.x, p.y, p.z);
        let mut hit = false;
        let mut cached = false;
        if let Some(cp) = p.cs_pos {
            let (dx, dy, dz) = (x - cp[0], y - cp[1], z - cp[2]);
            let lim = p.cs_clear;
            if dx * dx + dy * dy + dz * dz < lim * lim {
                hit = p.cs_hit;
                cached = true;
            }
        }
        if !cached {
            let (h, clr) = los.check_sphere(x, y, z);
            hit = h;
            p.cs_pos = Some([x, y, z]);
            p.cs_hit = h;
            p.cs_clear = (clr - 0.1).abs() * 0.999;
        }
        if hit {
            return true;
        }
        for g in &self.grenades {
            let g = g.borrow();
            if g.collider && g.item == "smokegrenade" {
                let (cx, cy, cz) = (g.dest[0], g.dest[1], g.dest[2] + SMOKE_DZ);
                if py::sq(x - cx) + py::sq(y - cy) + py::sq(z + VDZ - cz) <= py::sq(SMOKE_R + 0.1) {
                    return true;
                }
            }
        }
        false
    }

    pub fn pnode(&mut self, pi: PI) -> usize {
        let p = &self.players[pi];
        let (x, y, z) = (p.x, p.y, p.z);
        if let Some(c) = p.nn {
            let (dx, dy, dz) = (x - c.0, y - c.1, z - c.2);
            if dx * dx + dy * dy + dz * dz < c.4 {
                return c.3;
            }
        }
        let (n, d1, d2) = self.nav.nearest2(x, y, z);
        let sl = (d2 - d1) * 0.5;
        self.players[pi].nn = Some((x, y, z, n, sl * sl));
        n
    }

    pub fn visible(&mut self, a: PI, b: PI) -> bool {
        let (na, nb) = (self.pnode(a), self.pnode(b));
        if self.los.cls[na][nb] == 0 {
            return false;
        }
        self.visible_exact(a, b)
    }

    pub fn visible_exact(&mut self, a: PI, b: PI) -> bool {
        let los = self.los.clone();
        let (ax, ay, az) = (self.players[a].x, self.players[a].y, self.players[a].z);
        let (bx, by, bz) = (self.players[b].x, self.players[b].y, self.players[b].z);
        let mut res: Option<bool> = None;
        if let Some(c) = self.players[a].los_cache[b] {
            let (dax, day, daz) = (ax - c.a[0], ay - c.a[1], az - c.a[2]);
            let (dbx, dby, dbz) = (bx - c.b[0], by - c.b[1], bz - c.b[2]);
            let da = dax * dax + day * day + daz * daz;
            let db = dbx * dbx + dby * dby + dbz * dbz;
            if da == 0.0 && db == 0.0 {
                res = Some(c.res);
            } else if !c.res && ((da < c.m2 && db < c.m2)
                || (c.k >= 0 && los.tri_blocks(c.k as usize, ax, ay, az + VDZ, bx, by, bz + VDZ))) {
                res = Some(false);
                if da >= c.m2 || db >= c.m2 {
                    self.players[a].los_cache[b] = Some(LosEntry { a: [ax, ay, az], b: [bx, by, bz], m2: 0.0, res: false, ca: c.ca, cb: c.cb, k: c.k });
                }
            } else if da < c.m2 && db < c.m2 && c.ca >= 0 {
                res = Some(c.res);
            }
        }
        let res = match res {
            Some(r) => r,
            None => {
                let (bab, mut mab, bba, mut mba, ca, cb, kab, kba) = los.linecast_pair(ax, ay, az + VDZ, bx, by, bz + VDZ);
                let r = !bab;
                mab *= 0.999;
                mba *= 0.999;
                self.players[a].los_cache[b] = Some(LosEntry { a: [ax, ay, az], b: [bx, by, bz], m2: mab * mab, res: r, ca, cb, k: kab });
                self.players[b].los_cache[a] = Some(LosEntry { a: [bx, by, bz], b: [ax, ay, az], m2: mba * mba, res: !bba, ca: cb, cb: ca, k: kba });
                los.n_exact.fetch_add(1, Ordering::Relaxed);
                r
            }
        };
        if !res {
            return false;
        }
        if !self.grenades.is_empty() {
            return !self.smoke_blocks(&[ax, ay, az + VDZ], &[bx, by, bz + VDZ]);
        }
        true
    }

    pub fn point_visible(&mut self, pt: &V3, pi: PI) -> bool {
        let na = pyidx(self.nav.nearest(pt[0], pt[1], pt[2]), self.nav.n);
        let nb = self.pnode(pi);
        let pp = self.players[pi].pos();
        if !self.los.clear_between(na, nb, pt, &pp) {
            return false;
        }
        if !self.grenades.is_empty() {
            return !self.smoke_blocks(&[pt[0], pt[1], pt[2] + VDZ], &[pp[0], pp[1], pp[2] + VDZ]);
        }
        true
    }

    pub fn smoke_blocks(&self, a: &V3, b: &V3) -> bool {
        for g in &self.grenades {
            let g = g.borrow();
            if !(g.collider && g.item == "smokegrenade") {
                continue;
            }
            let (cx, cy, cz) = (g.dest[0], g.dest[1], g.dest[2] + SMOKE_DZ);
            let (ox, oy, oz) = (a[0] - cx, a[1] - cy, a[2] - cz);
            let r2 = SMOKE_R * SMOKE_R;
            if ox * ox + oy * oy + oz * oz <= r2 {
                continue;
            }
            let (dx, dy, dz) = (b[0] - a[0], b[1] - a[1], b[2] - a[2]);
            let aa = dx * dx + dy * dy + dz * dz;
            if aa == 0.0 {
                continue;
            }
            let bb = 2.0 * (ox * dx + oy * dy + oz * dz);
            let cc = ox * ox + oy * oy + oz * oz - r2;
            let disc = bb * bb - 4.0 * aa * cc;
            if disc < 0.0 {
                continue;
            }
            let t = (-bb - disc.sqrt()) / (2.0 * aa);
            if (0.0..=1.0).contains(&t) {
                return true;
            }
        }
        false
    }

    pub fn bomb_position(&self) -> V3 {
        for t in &self.teams {
            for &pi in &t.players {
                if self.players[pi].carrying {
                    return self.players[pi].pos();
                }
            }
        }
        self.bomb_pos
    }
    pub fn bomb_local(&self) -> V3 {
        self.bomb_position()
    }
    pub fn team_has_active_defuser(&self, t: usize) -> bool {
        self.teams[t].players.iter().any(|&pi| self.players[pi].state == DEFUSING)
    }
    pub fn team_carrying(&self, t: usize) -> bool {
        self.teams[t].players.iter().any(|&pi| self.players[pi].carrying)
    }
    pub fn alive_count(&self, t: usize) -> i64 {
        self.teams[t].players.iter().filter(|&&pi| self.players[pi].state != DEAD).count() as i64
    }
    pub fn pts(&self, side: usize) -> &Vec<TacPt> {
        &self.tac_pts[if side == ATTACK { 0 } else { 1 }]
    }
    pub fn site_ok(tp: &TacPt, site: i64) -> bool {
        site == S_ANY || tp.site == site || tp.site == S_ANY
    }
    pub fn get_tactical_points(&self, side: usize, alert: i64, site: i64, exact: bool) -> Vec<TacPt> {
        let mut out = vec![];
        for tp in self.pts(side) {
            if tp.alert != alert {
                continue;
            }
            if exact {
                if tp.site != site {
                    continue;
                }
            } else if !Self::site_ok(tp, site) {
                continue;
            }
            out.push(tp.clone());
        }
        out
    }
    pub fn closest_tp(&self, side: usize, pos: &V3, alert: i64, site: i64) -> Option<TacPt> {
        let mut best = None;
        let mut bd = FLT_MAX;
        for tp in self.pts(side) {
            if tp.alert != alert || !Self::site_ok(tp, site) {
                continue;
            }
            let d = d3(&tp.p, pos);
            if d < bd {
                bd = d;
                best = Some(tp.clone());
            }
        }
        best
    }
    pub fn closest_tps(&self, side: usize, pos: &V3, alert: i64, maxd: f64, site: i64) -> Vec<TacPt> {
        self.pts(side).iter().filter(|tp| tp.alert == alert && Self::site_ok(tp, site) && d3(&tp.p, pos) <= maxd).cloned().collect()
    }
    pub fn any_side_exact(&self, pos: &V3, alert: i64, maxd: f64, site: i64) -> Vec<TacPt> {
        self.pts(ATTACK).iter().chain(self.pts(DEFEND).iter())
            .filter(|tp| tp.site == site && tp.alert == alert && d3(&tp.p, pos) <= maxd).cloned().collect()
    }
    pub fn rnd_node(&mut self, nodes: &[usize]) -> usize {
        nodes[self.rng.next(0, nodes.len() as i64) as usize]
    }
    pub fn rd(&mut self, limit: f64) -> f64 {
        let t = pmax(0.0, limit - self.total);
        self.rng.range_f(0.1 * t, t)
    }
    pub fn estimate_path_length(&self, pi: PI, target: &V3) -> f64 {
        let p = self.players[pi].pos();
        let d = d3(&p, target);
        if ND >= d {
            return d;
        }
        let nav = &self.nav;
        match nav.smart_paths(nav.nearest(p[0], p[1], p[2]), nav.nearest(target[0], target[1], target[2]), false, false) {
            Some(s) => s.lens()[0],
            None => FLT_MAX,
        }
    }
    pub fn select_bomb_defuser(&self, t: usize) -> Option<PI> {
        if self.bomb_planted == S_NONE || !(self.tbe > 0.0) {
            return None;
        }
        let bomb = self.bomb_position();
        let run = MS * 0.75;
        let mut best: Option<PI> = None;
        let mut best_kit = false;
        let mut best_l = FLT_MAX;
        let mut best_eta = FLT_MAX;
        for &pi in &self.teams[t].players {
            let p = &self.players[pi];
            if p.state == DEAD {
                continue;
            }
            let kit = has(&p.pd.current_items, "defuser");
            let tdef = if kit { 5.0 } else { 10.0 };
            let l = self.estimate_path_length(pi, &bomb);
            if l == FLT_MAX {
                continue;
            }
            let eta = l / run + tdef;
            if eta > self.tbe - 0.7 {
                continue;
            }
            let better = if self.teamplay { eta < best_eta }
                else { (kit && !best_kit) || (kit == best_kit && best_l > l) };
            if best.is_none() || better {
                best_eta = eta;
                best = Some(pi);
                best_kit = kit;
                best_l = l;
            }
        }
        best
    }
    pub fn try_to_defuse(&mut self, pi: PI) {
        if self.bomb_planted == S_NONE {
            return;
        }
        let t = self.players[pi].team;
        if self.teams[t].players.iter().any(|&q| self.players[q].state == DEFUSING) {
            return;
        }
        self.p_set_state(pi, MOVE_DEFUSE, -1.0);
        let b = self.bomb_local();
        self.p_set_target_push(pi, b, "defuseBomb", None);
    }
    pub fn select_escape_node_index(&mut self, pi: PI, esc: &[usize]) -> usize {
        if esc.len() == 1 {
            return 0;
        }
        let bomb = self.bomb_position();
        let nav = self.nav.clone();
        let pos = self.players[pi].pos();
        let mut idx: Vec<usize> = (0..esc.len()).collect();
        sort_by_key_f(&mut idx, |&i| d3(&pos, &nav.p[esc[i]]));
        idx.truncate(6);
        let run = MS * 0.75;
        let mut cand = vec![];
        let mut ls = vec![];
        for i in idx {
            let l = self.estimate_path_length(pi, &nav.p[esc[i]]);
            if l == FLT_MAX {
                continue;
            }
            if self.tbe > 0.0 && l / run > self.tbe - 0.5 {
                continue;
            }
            cand.push(i);
            ls.push(l);
        }
        if cand.is_empty() {
            let all: Vec<usize> = (0..esc.len()).collect();
            return all[py::argmax_first(&all, |&i| d3(&bomb, &nav.p[esc[i]])).unwrap()];
        }
        if self.players[pi].pd.current_hp >= 40 {
            let w: Vec<f64> = ls.iter().map(|&l| py::pow(1.0 / pmax(l, 0.1), 1.75)).collect();
            let r = self.rng.next_double() * py::sum(w.iter().copied());
            let mut c = 0.0;
            for j in 0..cand.len() {
                c += w[j];
                if c >= r {
                    return cand[j];
                }
            }
            return *cand.last().unwrap();
        }
        cand[py::argmax_first(&cand, |&i| d3(&bomb, &nav.p[esc[i]])).unwrap()]
    }

    pub fn pick(&mut self, t: usize, key: &str) -> String {
        let l = str_list(self.teams[t].tac.as_ref().and_then(|x| x.get(key)));
        if self.teams[t].tac.is_none() || l.is_empty() {
            return "default".into();
        }
        l[self.rng.next(0, l.len() as i64) as usize].clone()
    }
    pub fn has_basic(&self, t: usize, rule: &str) -> bool {
        has_rule(&self.teams[t].tac, "basicRules", rule)
    }
    pub fn ptc(&mut self, t: usize, call: usize, timer: f64, force: bool) {
        self.proceed_team_call(t, call, timer, force);
    }

    pub fn team_call_decision(&mut self, t: usize) {
        if t==ATTACK && self.active_fake.is_some() { return; }
        let c = self.teams[t].call;
        let tt = self.total;
        let side = self.teams[t].side;
        // Leave time to travel and plant. The reference clock includes freeze time.
        let late = if side == ATTACK {
            self.commit_deadline()
        } else { 50.0 };
        if c == OCCUPY {
            if side == DEFEND {
                let r = self.pick(t, "earlyTimingRules");
                if r == "early_ct_agressivePush" || r == "early_ct_pushPositions" {
                    let call = if self.has_basic(t, "customPush") { PUSH } else { CHECK_OPP };
                    self.ptc(t, call, 0.0, false);
                } else {
                    self.ptc(t, CHECK_OPP, 0.0, false);
                }
            } else {
                if self.tmod {
                    self.mod_lurk_start(t);
                }
                let r = self.pick(t, "earlyTimingRules");
                if r == "early_t_rushA" {
                    self.ptc(t, SPLIT_A, 0.0, false);
                } else if r == "early_t_rushB" {
                    self.ptc(t, SPLIT_B, 0.0, false);
                } else if r == "early_t_holdPositions" {
                    let d = self.rd(20.0);
                    self.ptc(t, STAY_ON_POS, d, false);
                } else if r == "early_t_pushPositions" || r == "early_t_fastMid" {
                    let call = if self.has_basic(t, "customPush") { PUSH } else { CHECK_OPP };
                    let d = self.rd(20.0);
                    self.ptc(t, call, d, false);
                } else {
                    let d = self.rd(20.0);
                    self.ptc(t, CHECK_OPP, d, false);
                }
            }
        } else if c == OCCUPY_RANDOM {
            self.ptc(t, CHECK_OPP, 0.0, false);
        } else if c == LATE_CHECK || c == CHECK_OPP {
            if side != ATTACK {
                let mm = self.teams[t].mod_mid.as_deref().map(|s| !s.is_empty()).unwrap_or(false);
                if self.tmod && mm && tt <= 50.0 {
                    self.mod_mid_ct(t);
                }
                return;
            }
            if tt > late { self.late_t(t) } else { self.mid_t(t) }
        } else if c == STAY_ON_POS || c == PUSH || c == CHECK_ENEMY {
            if tt > late {
                if side == ATTACK {
                    self.late_t(t);
                }
                return;
            }
            if side == ATTACK { self.mid_t(t) } else { self.mid_ct(t) }
        } else if c == RETURN_BOMB {
            if self.bomb_planted == S_NONE {
                if self.team_carrying(t) {
                    let idxs = self.teams[t].players.clone();
                    for pi in idxs {
                        let p = &self.players[pi];
                        if p.state != DEAD && p.state != PLANTING && p.carrying {
                            let tp = self.closest_tp(side, &p.pos(), ENGAGE, S_ANY);
                            let call = if tp.map(|x| x.site == S_A).unwrap_or(false) { ENGAGE_A } else { ENGAGE_B };
                            self.ptc(t, call, 0.0, false);
                        }
                    }
                } else {
                    self.ptc(t, RETURN_BOMB, 0.0, true);
                }
            } else {
                let call = if self.bomb_planted == S_A { DEFEND_A } else { DEFEND_B };
                self.ptc(t, call, 0.0, false);
            }
        } else if c == DEFUSE_BOMB {
            if self.teams[t].players.iter().any(|&q| self.players[q].state != DEAD && self.players[q].state == DEFUSING) {
                let call = if self.bomb_planted == S_A { DEFEND_A } else { DEFEND_B };
                self.ptc(t, call, 0.0, false);
            } else {
                self.ptc(t, DEFUSE_BOMB, 0.0, false);
            }
        } else if c == SPLIT_A || c == SPLIT_B {
            if side == ATTACK && !self.team_carrying(t) {
                self.ptc(t, RETURN_BOMB, 0.0, false);
            } else {
                self.ptc(t, if c == SPLIT_A { ENGAGE_A } else { ENGAGE_B }, 0.0, false);
            }
        } else if c == ENGAGE_A || c == ENGAGE_B {
            if side == ATTACK && !self.team_carrying(t) {
                self.ptc(t, RETURN_BOMB, 0.0, false);
                return;
            }
            if self.bomb_planted == S_NONE {
                if side == ATTACK {
                    self.ptc(t, if c == ENGAGE_A { PLANT_A } else { PLANT_B }, 0.0, false);
                } else {
                    self.ptc(t, if c == ENGAGE_A { DEFEND_A } else { DEFEND_B }, 0.0, false);
                }
            } else if side == DEFEND {
                let call = if self.bomb_planted == S_A { DEFEND_A } else { DEFEND_B };
                self.ptc(t, call, 0.0, false);
            } else {
                self.ptc(t, if c == ENGAGE_A { DEFEND_A } else { DEFEND_B }, 0.0, false);
            }
        } else if c == PLANT_A || c == PLANT_B {
            if side == ATTACK && !self.team_carrying(t) {
                self.ptc(t, RETURN_BOMB, 0.0, false);
            } else {
                self.ptc(t, if c == PLANT_A { DEFEND_A } else { DEFEND_B }, 0.0, false);
            }
        } else if c == DEFEND_A || c == DEFEND_B {
            if self.bomb_planted == S_NONE {
                return;
            }
            let mut thr = 11.0;
            if side == ATTACK && self.teams[t].players.iter().any(|&q| self.players[q].state != DEAD && self.players[q].pd.current_hp < 40) {
                thr = 16.0;
            }
            if self.tbe <= thr {
                self.ptc(t, LEAVE_BOMB, 0.0, false);
            }
        }
    }

    fn commit_deadline(&self) -> f64 {
        self.map_profile.map_or(50.0, |map| self.freeze + map.plant_median - 24.0)
    }

    pub fn late_t(&mut self, t: usize) {
        let r = self.pick(t, "lateTimingRules");
        if r == "late_t_engageA" {
            self.ptc(t, SPLIT_A, 0.0, false);
        } else if r == "late_t_engageB" {
            self.ptc(t, SPLIT_B, 0.0, false);
        } else if self.map_profile.is_some() {
            let call = self.choose_open_site();
            self.ptc(t, call, 0.0, false);
        } else {
            let call = if self.rng.f() > 0.5 { SPLIT_A } else { SPLIT_B };
            self.ptc(t, call, 0.0, false);
        }
    }

    pub fn mid_t(&mut self, t: usize) {
        let r = self.pick(t, "midTimingRules");
        if self.teamplay && (r=="mid_t_fakeA" || r=="mid_t_fakeB")
            && self.start_fake(t,if r=="mid_t_fakeA" {S_A} else {S_B}) {return;}
        if r == "mid_t_checkEnemy" {
            let call = if self.has_basic(t, "customCheck") { CHECK_ENEMY } else { LATE_CHECK };
            let d = self.rd(self.commit_deadline());
            self.ptc(t, call, d, false);
        } else if r == "mid_t_holdPositions" {
            let d = self.rd(self.commit_deadline());
            self.ptc(t, STAY_ON_POS, d, false);
        } else if r == "mid_t_pushPositions" {
            let call = if self.has_basic(t, "customPush") { PUSH } else { LATE_CHECK };
            let d = self.rd(self.commit_deadline());
            self.ptc(t, call, d, false);
        } else if r == "mid_t_switchPositions" {
            self.ptc(t, OCCUPY_RANDOM, 0.0, false);
        } else if r == "mid_t_fakeA" || r == "mid_t_splitA" {
            self.ptc(t, SPLIT_A, 0.0, false);
        } else if r == "mid_t_fakeB" || r == "mid_t_splitB" {
            self.ptc(t, SPLIT_B, 0.0, false);
        } else {
            let d = self.rd(self.commit_deadline());
            self.ptc(t, LATE_CHECK, d, false);
        }
    }

    pub fn mid_ct(&mut self, t: usize) {
        if self.tmod && self.teams[t].mod_mid.is_some() {
            self.mod_mid_ct(t);
            return;
        }
        let r = self.pick(t, "midTimingRules");
        if r == "mid_ct_stackA" {
            self.ptc(t, DEFEND_A, 0.0, false);
        } else if r == "mid_ct_stackB" {
            self.ptc(t, DEFEND_B, 0.0, false);
        } else if r == "mid_ct_holdPositions" {
            let d = self.rd(50.0);
            self.ptc(t, STAY_ON_POS, d, false);
        } else if r == "mid_ct_allowRotate" {
            self.ptc(t, OCCUPY_RANDOM, 0.0, false);
        } else if r == "mid_ct_checkEnemy" {
            let call = if self.has_basic(t, "customCheck") { CHECK_ENEMY } else { CHECK_OPP };
            let d = self.rd(50.0);
            self.ptc(t, call, d, false);
        } else if r == "mid_ct_pushPositions" {
            let call = if self.has_basic(t, "customPush") { PUSH } else { CHECK_OPP };
            let d = self.rd(50.0);
            self.ptc(t, call, d, false);
        } else {
            let d = self.rd(50.0);
            self.ptc(t, CHECK_OPP, d, false);
        }
    }

    pub fn mod_rd(&mut self, limit: f64) -> f64 {
        let t = pmax(0.0, limit - self.total);
        self.mrng.as_mut().unwrap().range_f(0.1 * t, t)
    }

    pub fn mod_mid_ct(&mut self, t: usize) {
        let r = self.teams[t].mod_mid.clone().unwrap_or_default();
        self.teams[t].mod_mid = Some(String::new());
        if r == "mid_ct_stackA" {
            self.ptc(t, DEFEND_A, 0.0, false);
        } else if r == "mid_ct_stackB" {
            self.ptc(t, DEFEND_B, 0.0, false);
        } else if r == "mid_ct_holdPositions" || r == "mid_ct_allowRotate" {
            let d = self.mod_rd(50.0);
            self.ptc(t, STAY_ON_POS, d, false);
        } else if r == "mid_ct_checkEnemy" {
            let call = if self.has_basic(t, "customCheck") { CHECK_ENEMY } else { CHECK_OPP };
            let d = self.mod_rd(50.0);
            self.ptc(t, call, d, false);
        } else if r == "mid_ct_pushPositions" {
            let call = if self.has_basic(t, "customPush") { PUSH } else { CHECK_OPP };
            let d = self.mod_rd(50.0);
            self.ptc(t, call, d, false);
        }
    }
}
