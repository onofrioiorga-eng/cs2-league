//! Team calls, opening positions and split rotations (sim.py 2321–2798).
use super::consts::*;
use super::core::Manager;
use super::formation::{point, Positions};
use super::manager::{has_rule, str_list};
use super::util::{d3, has, min_by_first};
use crate::nav::FLT_MAX;
use crate::py;
use crate::V3;
use serde_json::json;

impl Manager {
    fn mod_tsave_move(&mut self, t: usize) {
        let sp: Vec<_> = self.mj["spawn"]["T"]
            .as_array()
            .unwrap()
            .iter()
            .map(point)
            .collect();
        let mut free: Vec<_> = (0..sp.len()).collect();
        for pi in self.teams[t].players.clone() {
            let p = &self.players[pi];
            if matches!(p.state, DEAD | PLANTING | DEFUSING) {
                continue;
            }
            let k = if free.is_empty() {
                0
            } else {
                let i = py::argmin_first(&free, |&i| d3(&sp[i], &p.pos())).unwrap();
                free.remove(i)
            };
            self.players[pi].avoid_flagged = false;
            self.p_set_target(pi, self.nearest_pos(sp[k]), "", true, None, None);
            self.players[pi].tcs = TC_PROCEEDING;
        }
    }

    fn call_random_index(&mut self, len: usize) -> usize {
        self.rng.next(0, len as i64) as usize
    }

    fn random_near(&mut self, pos: V3, radius: f64) -> V3 {
        let nodes = self.nav.nearest_nodes(&pos, radius);
        let node = self.rnd_node(&nodes);
        self.nav.p[node]
    }

    pub fn proceed_team_call(&mut self, t: usize, mut call: usize, timer: f64, force: bool) {
        if t==ATTACK && (self.bomb_planted!=S_NONE || matches!(call,RETURN_BOMB|LEAVE_BOMB|ENGAGE_A|ENGAGE_B)) {self.active_fake=None;}
        if self.openings[t].is_some() {
            if self.bomb_planted == S_NONE && call != RETURN_BOMB {
                return;
            }
            self.end_opening_for_objective(t);
        }
        if call == RETURN_BOMB && self.teams[t].call == RETURN_BOMB && !force {
            return;
        }
        if self.tmod && self.teams[t].mod_save && call != LEAVE_BOMB {
            return;
        }
        let side = self.teams[t].side;
        if self.mod_ctrot
            && side == DEFEND
            && matches!(call, SPLIT_A | SPLIT_B | DEFUSE_BOMB | LEAVE_BOMB)
        {
            self.mod_ctrot_cancel(t, "ct_call", None);
        }
        let previous = self.teams[t].call;
        let mod_ct = self.tmod && side == DEFEND;
        let lurk = self.tmod && self.teams[t].mod_lurker.is_some();
        let tac = self.teams[t].tac.clone();
        if mod_ct && call == OCCUPY {
            let mid = str_list(tac.as_ref().and_then(|v| v.get("midTimingRules")));
            if !mid.is_empty() {
                let rule = &mid[self.mrng.as_mut().unwrap().next(0, mid.len() as i64) as usize];
                if matches!(rule.as_str(), "mid_ct_stackA" | "mid_ct_stackB") {
                    call = if rule == "mid_ct_stackA" {
                        DEFEND_A
                    } else {
                        DEFEND_B
                    };
                    self.teams[t].mod_mid = Some(String::new());
                } else {
                    self.teams[t].mod_mid = Some(rule.clone());
                }
            }
        }
        self.teams[t].call_timer = timer;
        self.teams[t].call = call;
        self.ev(
            "call",
            vec![
                ("team", json!(self.teams[t].idx)),
                ("side", json!(if side == ATTACK { "T" } else { "CT" })),
                ("call", json!(CALL_NAMES[call])),
            ],
        );
        let players = self.teams[t].players.clone();
        match call {
            LEAVE_BOMB if self.tmod && self.teams[t].mod_save => self.mod_tsave_move(t),
            OCCUPY | OCCUPY_RANDOM | LEAVE_BOMB => self.occupy(t, call),
            STAY_ON_POS => {
                for pi in players {
                    let pos = self.players[pi].pos();
                    let site = self
                        .closest_tp(side, &pos, INITIAL, S_ANY)
                        .map_or(S_ANY, |tp| tp.site);
                    let watch = self
                        .any_side_exact(&pos, WATCH, ND * 6.0 * 3.0, site)
                        .into_iter()
                        .map(|tp| tp.p)
                        .filter(|q| d3(q, &pos) > 4.0 * ND)
                        .collect();
                    self.players[pi].wait_watch = Some(watch);
                    if self.tmod && self.players[pi].alive() {
                        self.players[pi].wait_watch = self.mod_watch(pi, None, None);
                    }
                }
            }
            LATE_CHECK => {
                for pi in players {
                    if self.players[pi].state != WAIT || (lurk && self.mod_lurking(pi)) {
                        continue;
                    }
                    let pos = self.players[pi].pos();
                    if self.rng.f() <= 0.75 {
                        let tp = self.closest_tp(side, &pos, DANGER, S_ANY).unwrap();
                        let q = self.random_near(tp.p, 2.5 * ND);
                        self.p_set_target(pi, q, "", true, None, None);
                    } else {
                        let near = self.closest_tps(side, &pos, DANGER, 10.0 * ND, S_ANY);
                        if !near.is_empty() {
                            let q = near[self.call_random_index(near.len())].p;
                            self.p_set_target(pi, q, "", true, None, None);
                        }
                        let site = self
                            .closest_tp(side, &self.players[pi].pos(), DANGER, S_ANY)
                            .map_or(S_ANY, |tp| tp.site);
                        let init = self.get_tactical_points(side, INITIAL, site, false);
                        if !init.is_empty() {
                            let q = init[self.call_random_index(init.len())].p;
                            self.p_set_target(pi, q, "", false, None, None);
                        }
                    }
                    self.players[pi].tcs = TC_PROCEEDING;
                }
                self.tail_default_timer(t);
            }
            CHECK_OPP => {
                let freeze = mod_ct && self.mod_has_info(t, None);
                for pi in players {
                    if !matches!(self.players[pi].state, WAIT | WAIT_DEFUSE)
                        || (lurk && self.mod_lurking(pi))
                        || freeze
                    {
                        continue;
                    }
                    if mod_ct
                        && !self.mod_off.contains("ctpos")
                        && self.teams[t]
                            .mod_plan
                            .as_ref()
                            .is_some_and(|m| m.contains_key(&pi))
                    {
                        if let Some(q) = self.mod_ct_check(pi) {
                            self.p_set_target(pi, q, "", true, None, None);
                            self.players[pi].tcs = TC_PROCEEDING;
                        }
                        continue;
                    }
                    let pos = self.players[pi].pos();
                    let mut near = self.closest_tps(side, &pos, DANGER, 10.0 * ND, S_ANY);
                    if side == DEFEND {
                        near.extend(self.closest_tps(DEFEND, &pos, ONPLANT, 10.0 * ND, S_ANY));
                    }
                    if !near.is_empty() {
                        let q = near[self.call_random_index(near.len())].p;
                        self.p_set_target(pi, q, "", true, None, None);
                        self.players[pi].tcs = TC_PROCEEDING;
                    }
                }
                self.tail_default_timer(t);
            }
            RETURN_BOMB => {
                for pi in players {
                    if !self.players[pi].alive() || (lurk && self.mod_lurking(pi)) {
                        continue;
                    }
                    let bomb = self.bomb_local();
                    let down = self.bomb_planted == S_NONE;
                    let q = if down && d3(&self.players[pi].pos(), &bomb) < 2.5 * ND {
                        bomb
                    } else {
                        self.random_near(bomb, 2.5 * ND)
                    };
                    self.p_set_target(pi, q, if down { "pickBomb" } else { "" }, true, None, None);
                    self.players[pi].tcs = TC_PROCEEDING;
                }
            }
            PUSH => {
                let freeze = mod_ct && self.mod_has_info(t, None);
                for pi in players {
                    if self.players[pi].state != WAIT
                        || freeze
                        || (lurk && self.mod_lurking(pi))
                        || (mod_ct && self.mod_holder(pi))
                    {
                        continue;
                    }
                    if !has_rule(&tac, "basicRules", "customPush") {
                        continue;
                    }
                    let pos = self.players[pi].pos();
                    let mut found = vec![];
                    for v in tac
                        .as_ref()
                        .and_then(|v| v["customPushPoints"].as_array())
                        .into_iter()
                        .flatten()
                    {
                        let v = point(v);
                        if d3(&pos, &v) < 12.0 {
                            found.push(self.random_near(v, 2.5 * ND));
                        }
                    }
                    if !found.is_empty() {
                        let q = found[self.call_random_index(found.len())];
                        self.p_set_target(pi, q, "", true, None, None);
                        self.players[pi].tcs = TC_PROCEEDING;
                    }
                }
            }
            CHECK_ENEMY => {
                if !has_rule(&tac, "basicRules", "customCheck") {
                    return;
                }
                let mut waiting: Vec<_> = players
                    .into_iter()
                    .filter(|&p| {
                        self.players[p].state == WAIT
                            && !(lurk && self.mod_lurking(p))
                            && !(mod_ct && self.mod_holder(p))
                    })
                    .collect();
                if mod_ct && self.mod_has_info(t, None) {
                    waiting.clear();
                }
                for v in tac
                    .as_ref()
                    .and_then(|v| v["customWatchPoints"].as_array())
                    .into_iter()
                    .flatten()
                {
                    let watch = point(v);
                    let Some(idx) =
                        py::argmin_first(&waiting, |&pi| d3(&self.players[pi].pos(), &watch))
                    else {
                        continue;
                    };
                    let nodes = self.nav.nearest_nodes(&watch, 2.5 * ND);
                    if !nodes.is_empty() {
                        let pi = waiting.remove(idx);
                        let n = self.rnd_node(&nodes);
                        self.p_set_target(pi, self.nav.p[n], "", true, None, None);
                        self.players[pi].tcs = TC_PROCEEDING;
                    }
                }
            }
            DEFUSE_BOMB => {
                let selected = self.select_bomb_defuser(t);
                for pi in players {
                    if self.map_profile.is_some() {
                        if !self.players[pi].alive() || self.players[pi].state == DEFUSING { continue; }
                        if Some(pi) == selected {
                            self.p_set_state(pi, MOVE_DEFUSE, -1.0);
                            self.p_set_target(pi, self.bomb_local(), "defuseBomb", true, None, None);
                        } else if let Some(cover) = self.closest_tp(side, &self.players[pi].pos(), ONPLANT, self.bomb_planted) {
                            let watch = self.mod_watch(pi, Some(cover.p), Some(self.bomb_planted));
                            self.p_set_target(pi, cover.p, "", true, watch, None);
                        }
                        self.players[pi].tcs = TC_PROCEEDING;
                        continue;
                    }
                    if self.players[pi].alive() {
                        self.p_set_target_push(pi, self.bomb_local(), "defuseBomb", None);
                        self.players[pi].tcs = TC_PROCEEDING;
                    }
                }
            }
            SPLIT_A | SPLIT_B => self.split(t, call),
            ENGAGE_A | ENGAGE_B => {
                let site = if call == ENGAGE_A { S_A } else { S_B };
                self.mark_decisive(side);
                let keep = mod_ct && self.bomb_planted == S_NONE;
                for pi in players {
                    if matches!(self.players[pi].state, DEAD | PLANTING | DEFUSING)
                        || (lurk && self.mod_lurking(pi))
                        || (keep && self.mod_keep(pi, site))
                    {
                        continue;
                    }
                    if side == ATTACK {
                        self.players[pi].avoid_flagged = false;
                    }
                    let nodes = self.tactical_nodes(side, ONPLANT, site, 2.5 * ND);
                    let node = self.rnd_node(&nodes);
                    self.p_set_target(pi, self.nav.p[node], "", true, None, None);
                    if let Some(d) = self.closest_tp(side, &self.players[pi].pos(), DANGER, S_ANY) {
                        let choices: Vec<_> = d.raw["c"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .map(|v| &self.pts(side)[v.as_u64().unwrap() as usize])
                            .filter(|tp| tp.site == site || tp.site == S_ANY)
                            .map(|tp| tp.p)
                            .collect();
                        if !choices.is_empty() {
                            let q = choices[self.call_random_index(choices.len())];
                            self.p_set_target(pi, q, "", false, None, None);
                        }
                    }
                    self.players[pi].tcs = TC_PROCEEDING;
                }
                if self.tmod && side == ATTACK && self.bomb_planted == S_NONE {
                    self.mod_form(t, Some(self.mod_site_pt(site)));
                    self.mod_overwatch(t, site);
                }
                if let Some(pi) = self.teams[t]
                    .mod_lurker
                    .filter(|&pi| lurk && side == ATTACK && self.mod_lurking(pi))
                {
                    if let Some(tp) =
                        self.closest_tp(ATTACK, &self.players[pi].pos(), DANGER, S_ANY)
                    {
                        let nodes = self.nav.nearest_nodes(&tp.p, 2.5 * ND);
                        self.players[pi].avoid_flagged = false;
                        let idx = self.mrng.as_mut().unwrap().next(0, nodes.len() as i64) as usize;
                        self.p_set_target(pi, self.nav.p[nodes[idx]], "", true, None, None);
                    }
                    self.players[pi].tcs = TC_COMPLETED;
                }
            }
            PLANT_A | PLANT_B | DEFEND_A | DEFEND_B => {
                let site = if matches!(call, PLANT_B | DEFEND_B) {
                    S_B
                } else {
                    S_A
                };
                let keep = mod_ct
                    && self.bomb_planted == S_NONE
                    && matches!(previous, ENGAGE_A | ENGAGE_B | SPLIT_A | SPLIT_B);
                let mut by_role = Positions::new();
                let mut spread = std::collections::VecDeque::new();
                if mod_ct && self.bomb_planted == S_NONE && !keep {
                    if self.mod_off.contains("ctpos") {
                        spread = self.mod_stack_spots(site, false).into();
                    } else {
                        by_role = self.mod_stack_roles(t, site);
                    }
                }
                let post = if self.tmod
                    && side == ATTACK
                    && self.bomb_planted != S_NONE
                    && !self.mod_off.contains("post")
                {
                    self.mod_post_spots(t, site)
                } else {
                    Positions::new()
                };
                for pi in players {
                    if matches!(self.players[pi].state, DEAD | PLANTING | DEFUSING)
                        || (lurk && self.mod_lurking(pi))
                        || (keep && self.mod_keep(pi, site))
                    {
                        continue;
                    }
                    if let Some((pos, look)) =
                        by_role.get(&pi).copied().or_else(|| spread.pop_front())
                    {
                        self.players[pi].mod_ww = look;
                        self.p_set_target(pi, self.nearest_pos(pos), "", true, None, None);
                    } else if let Some(&(q, look)) = post.get(&pi) {
                        let n = self.nav.nearest(q[0], q[1], q[2]);
                        self.players[pi].avoid_flagged = false;
                        let watch = if let Some(v) = look {
                            Some(vec![v])
                        } else {
                            let pts = self.mod_threat_points(n, ATTACK);
                            (!pts.is_empty()).then_some(pts)
                        };
                        self.p_set_target(pi, self.nearest_pos(q), "", true, watch, None);
                        self.players[pi].mod_ww = look;
                    } else {
                        if side == ATTACK {
                            self.players[pi].avoid_flagged = false;
                        }
                        if self.players[pi].carrying {
                            let nodes = self.tactical_nodes(side, PLANTSITE, site, 1.5 * ND);
                            let n = self.rnd_node(&nodes);
                            self.p_set_target(pi, self.nav.p[n], "plantBomb", true, None, None);
                        } else {
                            let nodes = self.tactical_nodes(side, ONPLANT, site, 2.5 * ND);
                            let n = self.rnd_node(&nodes);
                            let pos = self.nav.p[n];
                            let watch = self
                                .any_side_exact(&pos, WATCH, ND * 6.0 * 3.0, site)
                                .into_iter()
                                .map(|tp| tp.p)
                                .filter(|q| d3(q, &pos) > 4.0 * ND)
                                .collect();
                            self.p_set_target(pi, pos, "", true, Some(watch), None);
                        }
                    }
                    self.players[pi].tcs = TC_PROCEEDING;
                }
            }
            _ => {}
        }
    }

    fn tactical_nodes(&self, side: usize, alert: i64, site: i64, r: f64) -> Vec<usize> {
        self.get_tactical_points(side, alert, site, false)
            .into_iter()
            .flat_map(|tp| self.nav.nearest_nodes(&tp.p, r))
            .collect()
    }

    fn mark_decisive(&mut self, side: usize) {
        if side == DEFEND && !(self.tmod && !self.mod_off.contains("decisive")) {
            self.is_decisive = true;
        }
    }

    fn tail_default_timer(&mut self, t: usize) {
        if self.teams[t].side == ATTACK
            && !self.team_carrying(t)
            && self.teams[t]
                .tac
                .as_ref()
                .is_some_and(|v| v["name"] == "default")
        {
            self.teams[t].call_timer = self.rng.range_f(5.0, 30.0);
        }
    }

    fn occupy(&mut self, t: usize, call: usize) {
        let side = self.teams[t].side;
        let tac = self.teams[t].tac.clone();
        let players = self.teams[t].players.clone();
        let mut found = vec![];
        let mut custom = false;
        let mut defuser = None;
        let mut tps = vec![];
        if call != LEAVE_BOMB && tac.is_some() && call != OCCUPY_RANDOM {
            let starts = str_list(tac.as_ref().and_then(|v| v.get("startPoints")));
            for (rule, site) in [("toA", S_A), ("toB", S_B), ("toAB", S_ANY)] {
                if has(&starts, rule) {
                    tps.extend(self.get_tactical_points(side, INITIAL, site, true));
                }
            }
            if has(&starts, "customStart") {
                custom = true;
                for p in tac
                    .as_ref()
                    .and_then(|v| v["customStartPoints"].as_array())
                    .into_iter()
                    .flatten()
                {
                    let near = self.nav.nearest_nodes(&point(p), 2.5 * ND);
                    found.push(self.rnd_node(&near));
                }
            }
            if tps.is_empty() {
                tps = self.get_tactical_points(side, INITIAL, S_ANY, false);
            }
        } else if call == LEAVE_BOMB && side == DEFEND {
            for gp in &mut self.gpoints {
                gp.other_ready = false;
            }
            let b = self.bomb_position();
            let site = self
                .closest_tp(ATTACK, &b, PLANTSITE, S_ANY)
                .map_or(S_ANY, |tp| tp.site);
            tps =
                self.get_tactical_points(side, INITIAL, if site == S_A { S_B } else { S_A }, true);
            if self.alive_count(t) < self.alive_count(self.teams[t].opp) {
                if self.tbe >= 6.25 {
                    let mut best = FLT_MAX;
                    for &pi in &players {
                        let p = &self.players[pi];
                        let distance = d3(&p.pos(), &b);
                        if p.alive()
                            && distance <= ND * BOMB_EXP_R * 0.5
                            && has(&p.pd.current_items, "defuser")
                            && distance < best
                        {
                            best = distance;
                            defuser = Some(pi);
                        }
                    }
                }
            } else {
                defuser = self.select_bomb_defuser(t);
            }
        } else {
            tps = self.get_tactical_points(side, INITIAL, S_ANY, false);
        }
        if !custom {
            for tp in &tps {
                found.extend(self.nav.nearest_nodes(&tp.p, 2.5 * ND));
            }
        }
        let drop = side == ATTACK
            && call == OCCUPY
            && !has_rule(&tac, "basicRules", "basic_t_doNotDropBomb")
            && !has_rule(&tac, "earlyTimingRules", "early_t_rushA")
            && !has_rule(&tac, "earlyTimingRules", "early_t_rushB")
            && self.rng.f() < 0.75;
        let mut order = players.clone();
        if custom {
            order.sort_by_key(|&pi| self.players[pi].pd.current_role != "sniper");
            for &pi in players.iter().rev() {
                if self.players[pi].pd.secondary_role == "lurker" {
                    order.retain(|&q| q != pi);
                    order.push(pi);
                }
            }
        }
        for pi in players {
            if matches!(self.players[pi].state, DEAD | DEFUSING) {
                continue;
            }
            if call == OCCUPY {
                self.players[pi].avoid_flagged = side == ATTACK;
            }
            let idx = if custom {
                order.iter().position(|&q| q == pi).unwrap()
            } else if call == LEAVE_BOMB && Some(pi) != defuser {
                let esc = self.nav.escape_nodes(
                    &self.players[pi].pos(),
                    ND * BOMB_EXP_R * 2.5,
                    &self.bomb_position(),
                    ND * BOMB_EXP_R,
                );
                if esc.is_empty() {
                    self.call_random_index(found.len())
                } else if self.tmod && side == DEFEND && !self.mod_off.contains("leavepath") {
                    let (choices, idx) = self.mod_leave_choice(pi, esc);
                    found = choices;
                    idx
                } else {
                    let idx = self.select_escape_node_index(pi, &esc);
                    found = esc;
                    idx
                }
            } else {
                self.call_random_index(found.len())
            };
            let idx = idx.min(found.len() - 1);
            let target = self.nav.p[found[idx]];
            if self.players[pi].carrying && drop {
                let index = self.rng.next(10, 20);
                self.p_set_target_on_path(pi, target, index, "dropBomb");
            } else if call == OCCUPY {
                let delay = self.rng.range_f(0.0, 0.5);
                self.p_set_target_delay(pi, delay, target, true);
            } else if Some(pi) == defuser {
                self.p_set_target_push(pi, self.bomb_local(), "defuseBomb", None);
            } else {
                self.p_set_target(pi, target, "", true, None, None);
            }
            self.players[pi].tcs = TC_PROCEEDING;
            if !custom && found.len() > 1 {
                found.remove(idx);
            }
        }
        if self.tmod && call == OCCUPY {
            if side == ATTACK {
                self.mod_form_occupy(t);
            } else if !self.mod_off.contains("ctpos") {
                self.mod_ct_setup(t, &tps);
            }
        }
    }

    fn mod_ctrot_info(&self, t: usize, site: i64, t0: f64) -> Option<&'static str> {
        if self.teams[t]
            .mod_seen
            .values()
            .any(|&(tm, pos)| tm >= t0 - MOD_INFO_WINDOW && self.mod_site_of(pos) == site)
        {
            return Some("lock");
        }
        if self.mod_ctrot_death.get(&site).copied().unwrap_or(-1.0) >= t0 {
            return Some("death");
        }
        (self.bomb_planted == site).then_some("plant")
    }

    pub(super) fn mod_ctrot_cancel(&mut self, t: usize, why: &str, site: Option<i64>) {
        for &q in &self.teams[t].players {
            if let Some((s, _, _, li)) = self.players[q].mod_rot {
                if site.is_none() || site == Some(s) {
                    self.mod_ctrot_log[li].insert("why".into(), json!(format!("cancel:{why}")));
                    self.players[q].mod_rot = None;
                }
            }
        }
    }

    pub fn mod_ctrot_check(&mut self) {
        for t in 0..2 {
            if self.teams[t].side != DEFEND {
                continue;
            }
            for pi in self.teams[t].players.clone() {
                let Some((site, target, t0, li)) = self.players[pi].mod_rot else {
                    continue;
                };
                if !self.players[pi].alive() {
                    self.mod_ctrot_log[li].insert("why".into(), json!("dead"));
                    self.players[pi].mod_rot = None;
                    continue;
                }
                if let Some(why) = self.mod_ctrot_info(t, site, t0) {
                    self.players[pi].mod_rot = None;
                    self.mod_ctrot_log[li].insert(
                        "rel".into(),
                        json!(py::round_n(self.total - self.freeze, 3)),
                    );
                    self.mod_ctrot_log[li].insert("why".into(), json!(why));
                    self.p_set_target(pi, target, "", true, None, None);
                    self.players[pi].tcs = TC_PROCEEDING;
                }
            }
        }
    }

    fn split(&mut self, t: usize, call: usize) {
        let side = self.teams[t].side;
        let opp = self.teams[t].opp;
        let site = if call == SPLIT_A { S_A } else { S_B };
        let other = if site == S_A { S_B } else { S_A };
        self.mark_decisive(side);
        let mut carrier_stays = false;
        let mut moved = vec![];
        for pi in self.teams[t].players.clone() {
            if !self.players[pi].alive() || (self.tmod && self.mod_lurking(pi)) {
                continue;
            }
            if side == ATTACK {
                self.players[pi].avoid_flagged = false;
            }
            let pos = self.players[pi].pos();
            if self
                .closest_tp(side, &pos, DANGER, S_ANY)
                .is_none_or(|tp| tp.site == other)
            {
                let tp = if side != DEFEND {
                    self.closest_tp(side, &pos, DANGER, site).unwrap()
                } else {
                    let mut list = self.closest_tps(DEFEND, &pos, DANGER, FLT_MAX, site);
                    if self.tmod {
                        list.extend(self.closest_tps(DEFEND, &pos, INITIAL, FLT_MAX, site));
                        min_by_first(&list, |tp| d3(&tp.p, &pos))
                    } else {
                        list.extend(self.closest_tps(ATTACK, &pos, DANGER, FLT_MAX, site));
                        list[self.call_random_index(list.len())].clone()
                    }
                };
                let q = self.random_near(tp.p, 2.5 * ND);
                self.p_set_target(pi, q, "", true, None, None);
                self.players[pi].tcs = TC_PROCEEDING;
                moved.push(pi);
            } else if self.players[pi].carrying {
                carrier_stays = true;
            }
        }
        if side == ATTACK && !carrier_stays && !(self.teamplay && self.team_carrying(t)) {
            if moved.is_empty() {
                moved.extend(
                    self.teams[t]
                        .players
                        .iter()
                        .copied()
                        .filter(|&q| self.players[q].alive()),
                );
            }
            let bomb = self.bomb_local();
            let q = self
                .picked_carrier
                .filter(|&pi| self.players[pi].alive())
                .or_else(|| {
                    py::argmin_first(&moved, |&pi| d3(&self.players[pi].pos(), &bomb))
                        .map(|i| moved[i])
                });
            if let Some(pi) = q {
                self.players[pi].avoid_flagged = true;
                self.p_set_target_push(pi, bomb, "pickBomb", None);
                self.players[pi].tcs = TC_PROCEEDING;
            }
        }
        if side == ATTACK && !self.teamplay {
            let hold = self.mod_ctrot;
            let info = if hold {
                self.mod_ctrot_cancel(opp, "switch", Some(other));
                self.mod_ctrot_info(opp, site, self.total)
            } else {
                None
            };
            for pi in self.teams[opp].players.clone() {
                if !self.players[pi].alive() {
                    continue;
                }
                let pos = self.players[pi].pos();
                if self
                    .closest_tp(ATTACK, &pos, PLANTSITE, S_ANY)
                    .is_none_or(|tp| tp.site != other)
                {
                    continue;
                }
                if self.rng.f() > 0.5
                    || self.players[pi].tcs == TC_PROCEEDING
                    || (hold && self.players[pi].mod_rot.is_some())
                {
                    continue;
                }
                let list = self.closest_tps(self.teams[opp].side, &pos, ONPLANT, FLT_MAX, site);
                let tp = &list[self.call_random_index(list.len())];
                let target = self.random_near(tp.p, 2.5 * ND);
                if hold {
                    let t0 = py::round_n(self.total - self.freeze, 3);
                    let entry = json!({"t0":t0,"site":site,"ct":self.players[pi].no,"rel":info.map(|_|t0),"why":info});
                    self.mod_ctrot_log.push(entry.as_object().unwrap().clone());
                    if info.is_none() {
                        self.players[pi].mod_rot =
                            Some((site, target, self.total, self.mod_ctrot_log.len() - 1));
                        continue;
                    }
                }
                self.p_set_target(pi, target, "", true, None, None);
                self.players[pi].tcs = TC_PROCEEDING;
            }
        }
        if self.tmod && side == ATTACK {
            self.mod_form(t, None);
        }
    }
}
