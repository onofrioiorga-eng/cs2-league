//! Per-round information, observation and equipment-saving decisions for the mod rules.
use super::consts::*;
use super::core::{Grenade, Manager, PI};
use super::player::pyidx;
use super::util::{angle_deg, d3, has, min_by_first};
use crate::{data, economy, V3};
use serde_json::json;

impl Manager {
    pub(super) fn mod_site_of(&self, pos: V3) -> i64 {
        self.closest_tp(ATTACK, &pos, PLANTSITE, S_ANY)
            .map_or(S_ANY, |tp| tp.site)
    }

    pub fn mod_watch(&mut self, pi: PI, pos: Option<V3>, site: Option<i64>) -> Option<Vec<V3>> {
        let team = self.players[pi].team;
        let side = self.teams[team].side;
        if self.tmod
            && self.mod_on.contains("ctanchor")
            && side == DEFEND
            && self.teams[team]
                .mod_anchor
                .as_ref()
                .is_some_and(|x| !x.is_empty())
        {
            if let Some(points) = self.mod_ctanchor_watch(pi, pos) {
                return Some(points);
            }
        }
        let pos = pos.unwrap_or_else(|| self.players[pi].pos());
        let site = site.unwrap_or_else(|| self.mod_site_of(pos));
        let node = self.nav.nearest(pos[0], pos[1], pos[2]);
        let mut points = self.mod_threat_points(node, side);
        if points.is_empty() {
            points.extend(
                self.any_side_exact(&pos, WATCH, ND * 6.0 * 3.0, site)
                    .into_iter()
                    .filter(|tp| d3(&tp.p, &pos) > 4.0 * ND)
                    .map(|tp| tp.p),
            );
        }
        if points.is_empty() {
            points.extend(
                self.pts(ATTACK)
                    .iter()
                    .filter(|tp| {
                        matches!(tp.alert, ENGAGE | DANGER)
                            && tp.site == site
                            && d3(&tp.p, &pos) > 4.0 * ND
                    })
                    .map(|tp| tp.p),
            );
        }
        if points.is_empty() {
            return None;
        }
        let best = min_by_first(&points, |q| {
            let assigned = self.teams[team]
                .players
                .iter()
                .filter(|&&other| {
                    let p = &self.players[other];
                    other != pi
                        && p.alive()
                        && p.wait_watch.as_deref() == Some(std::slice::from_ref(q))
                })
                .count();
            (assigned, d3(q, &pos))
        });
        Some(vec![best])
    }

    pub(super) fn mod_threat_points(&self, node: usize, side: usize) -> Vec<V3> {
        let node = pyidx(node, self.nav.n);
        let spawn = if side == ATTACK {
            self.spawn_ct_override.as_ref().map(|spawns| spawns[0])
        } else {
            None
        }
        .unwrap_or_else(|| {
            let key = if side == DEFEND { "T" } else { "CT" };
            super::formation::point(&self.mj["spawn"][key][0])
        });
        let end = self.nav.nearest(spawn[0], spawn[1], spawn[2]);
        let mut points = Vec::new();
        if let Some(paths) = self.nav.smart_paths(node, end, false, false) {
            for path in paths.paths() {
                let mut best = None;
                for &next in path.iter().skip(1) {
                    let next = next as usize;
                    let d = d3(&self.nav.p[next], &self.nav.p[node]);
                    if d > ND * 30.0 {
                        break;
                    }
                    if self.los.cls[node][next] != 0 {
                        if d > 4.0 * ND {
                            best = Some(next);
                        }
                    } else if best.is_some() {
                        break;
                    }
                }
                if let Some(next) = best {
                    let point = self.nav.p[next];
                    if !points.contains(&point) {
                        points.push(point);
                    }
                }
            }
        }
        points
    }

    pub(super) fn mod_has_info(&self, t: usize, site: Option<i64>) -> bool {
        if self.teams[t].mod_spot.is_some_and(|(time, s)| {
            self.total - time <= MOD_INFO_WINDOW && site.is_none_or(|v| v == s)
        }) {
            return true;
        }
        self.teams[t].players.iter().any(|&pi| {
            let p = &self.players[pi];
            p.alive()
                && p.visible.iter().any(|&e| {
                    self.players[e].alive()
                        && site.is_none_or(|s| self.mod_site_of(self.players[e].pos()) == s)
                })
        })
    }

    pub fn mod_contact(&mut self, pi: PI, e: PI) {
        let team = self.players[pi].team;
        let epos = self.players[e].pos();
        let site = self.mod_site_of(epos);
        self.teams[team].mod_spot = Some((self.total, site));
        self.teams[team].mod_seen.insert(e, (self.total, epos));
        let members = self.teams[team].players.clone();
        for &q in &members {
            let p = &self.players[q];
            if q != pi
                && matches!(p.state, WAIT | WAIT_DEFUSE)
                && p.enemy.is_none()
                && p.cand.is_none()
                && self.mod_site_of(p.pos()) == site
                && p.visible.is_empty()
            {
                self.players[q].wait_watch = Some(vec![epos]);
                self.players[q].switch_watch_timer = 0.0;
            }
        }
        if self.teams[team].side != DEFEND
            || !matches!(
                self.teams[team].call,
                CHECK_OPP | PUSH | OCCUPY_RANDOM | CHECK_ENEMY
            )
        {
            return;
        }
        for q in members {
            let p = &mut self.players[q];
            if (self.teamplay && d3(&p.pos(),&epos)>MOD_SITE_R) || q == pi
                || p.state != MOVE
                || p.tcs != TC_PROCEEDING
                || p.enemy.is_some()
                || p.cand.is_some()
            {
                continue;
            }
            p.tps.clear();
            p.path.clear();
            self.p_set_state(q, WAIT, -1.0);
            self.players[q].tcs = TC_COMPLETED;
            self.players[q].wait_watch = Some(vec![epos]);
        }
    }

    pub(super) fn mod_stack_spots(&mut self, site: i64, det: bool) -> Vec<(V3, Option<V3>)> {
        let spots: Vec<_> = self
            .pts(DEFEND)
            .iter()
            .filter(|tp| tp.site == site && matches!(tp.alert, INITIAL | DANGER | ONPLANT))
            .map(|tp| tp.p)
            .collect();
        let entries_for = |alert| {
            self.pts(ATTACK)
                .iter()
                .filter(|tp| tp.site == site && tp.alert == alert)
                .map(|tp| tp.p)
                .collect::<Vec<_>>()
        };
        let mut entries = entries_for(ENGAGE);
        if entries.is_empty() {
            entries = entries_for(DANGER);
        }
        let nearest = |p: &V3| pyidx(self.nav.nearest(p[0], p[1], p[2]), self.nav.n);
        let spot_nodes: Vec<_> = spots.iter().map(nearest).collect();
        let entry_nodes: Vec<_> = entries.iter().map(nearest).collect();
        let mut free: Vec<_> = (0..spots.len()).collect();
        let mut pairs = Vec::new();
        for _ in 0..2 {
            for (j, entry) in entries.iter().enumerate() {
                let seeing: Vec<usize> = free
                    .iter()
                    .enumerate()
                    .filter(|(_, &i)| self.los.cls[spot_nodes[i]][entry_nodes[j]] != 0)
                    .map(|(index, _)| index)
                    .collect();
                if !seeing.is_empty() {
                    let pick = if det {
                        0
                    } else {
                        self.mrng.as_mut().unwrap().next(0, seeing.len() as i64) as usize
                    };
                    let i = free.remove(seeing[pick]);
                    pairs.push((spots[i], Some(*entry)));
                }
            }
        }
        while !free.is_empty() {
            let pick = if det {
                0
            } else {
                self.mrng.as_mut().unwrap().next(0, free.len() as i64) as usize
            };
            pairs.push((spots[free.remove(pick)], None));
        }
        pairs
    }

    pub(super) fn mod_saving(&self, team: usize) -> bool {
        let t = &self.teams[team];
        if self.mod_off.contains("save") || !t.mod_tags.contains("saveGrenades") {
            return false;
        }
        if t.side == ATTACK {
            !matches!(
                t.call,
                ENGAGE_A | ENGAGE_B | PLANT_A | PLANT_B | DEFEND_A | DEFEND_B
            )
        } else {
            t.mod_spot.is_none() && self.bomb_planted == S_NONE
        }
    }

    pub fn mod_hold_util(&mut self, team: usize) -> bool {
        self.mod_saving(team)
            || (!self.mod_off.contains("less")
                && self.teams[team].mod_tags.contains("lessDefaultGrenades")
                && self.mrng.as_mut().unwrap().f() >= MOD_LESS_NADES)
    }

    pub fn mod_watch_nade_ok(&self, pi: PI, pos: V3) -> bool {
        let p = &self.players[pi];
        if !self.mod_off.contains("nadecap") && d3(&p.pos(), &pos) > MOD_WATCH_NADE_MAX {
            return false;
        }
        !self.mod_on.contains("nadelos")
            || !self
                .los
                .linecast(p.x, p.y, p.z + VDZ, pos[0], pos[1], pos[2] + VDZ)
    }

    fn mod_pzone(&mut self, pi: PI) -> i64 {
        let node = self.pnode(pi);
        self.mod_zone(self.nav.p[pyidx(node, self.nav.n)])
    }

    pub fn mod_hold_state(&self, team: usize) -> bool {
        self.teams[team].side == DEFEND
            && self.bomb_planted == S_NONE
            && MOD_HOLD_CALLS.contains(&self.teams[team].call)
    }

    pub fn mod_hold_flash(&mut self, pi: PI, visible: &[PI]) {
        if !has(&self.players[pi].pd.current_items, "flashbang")
            || self.players[pi].last_gren_timer > 0.0
        {
            return;
        }
        let zone = self.mod_pzone(pi);
        if zone == S_NONE {
            return;
        }
        let pos = self.players[pi].pos();
        let mut best = None;
        let mut distance = -1.0;
        for &e in visible {
            let d = d3(&pos, &self.players[e].pos());
            if d <= MOD_WATCH_NADE_MAX && d > distance && self.mod_pzone(e) == zone {
                best = Some(e);
                distance = d;
            }
        }
        if let Some(e) = best {
            let dest = self.players[e].pos();
            if self.check_grenade_possibility("flashbang", pi, dest, false) {
                self.try_throw_route("flashbang", pi, vec![pos, dest], false, false, true);
            }
        }
    }

    pub(super) fn mod_turn_flash(&mut self, pi: PI, g: &Grenade, blind: f64) -> f64 {
        self.mod_turn_ev.clear();
        let p = &self.players[pi];
        let dir = [g.dest[0] - p.x, g.dest[1] - p.y, g.dest[2] - p.z];
        let base = if g.mod_saw.contains(&pi) {
            0.5
        } else if angle_deg(&p.cdir, &dir) <= 45.0 {
            0.35
        } else {
            0.0
        };
        if base == 0.0 || matches!(p.state, PLANTING | DEFUSING) {
            return blind;
        }
        let skill = ((0.85 - p.pd.reaction_time) / 0.65).clamp(0.0, 1.0);
        let mut chance = base * (0.6 + 0.8 * skill);
        if p.enemy.is_some() && angle_deg(&p.cdir, &p.dirv) <= 10.0 {
            chance *= 0.3;
        }
        if self.mrng.as_mut().unwrap().f() >= chance.min(0.8) {
            return blind;
        }
        self.mod_turn_ev.push(("turned".to_string(), json!(1)));
        let t = &self.teams[p.team];
        let mut modifier = (t.handicap + t.igl + t.mapmod).max(0.25);
        if p.pd.current_weapon.is_empty() && modifier > 1.0 {
            modifier = 1.0;
        }
        let time = if t.side == DEFEND { 0.88 } else { 1.0 } * p.pd.reaction_time / modifier;
        let p = &mut self.players[pi];
        p.enemy = None;
        p.cand = None;
        p.reaction_timer = time;
        blind * MOD_TURN_BLIND
    }

    pub(super) fn mod_lurking(&self, pi: PI) -> bool {
        let p = &self.players[pi];
        self.teams[p.team].mod_lurker == Some(pi)
            && p.alive()
            && !p.carrying
            && self.bomb_planted == S_NONE
            && self.alive_count(p.team) >= 2
    }

    pub fn mod_lurk_start(&mut self, team: usize) {
        if self.mod_off.contains("lurk") || !self.teams[team].mod_tags.contains("lurkPlay") {
            return;
        }
        for &q in &self.teams[team].players {
            let p = &self.players[q];
            if p.alive() && !p.carrying && p.pd.secondary_role == "lurker" {
                self.teams[team].mod_lurker = Some(q);
            }
        }
    }

    pub(super) fn mod_ctkill_site(&self, ct: usize, dead: PI) -> Option<i64> {
        let site = self.mod_site_of(self.players[dead].pos());
        (matches!(site, S_A | S_B) && self.mod_has_info(ct, Some(site))).then_some(site)
    }

    pub fn mod_tinfo_tick(&mut self, team: usize) {
        let t = &self.teams[team];
        if t.mod_tnow.is_some()
            || t.mod_save
            || self.bomb_planted != S_NONE
            || MOD_TNOW_PRE.contains(&t.call)
        {
            return;
        }
        let ct = 1;
        let deaths = t
            .players
            .iter()
            .chain(&self.teams[ct].players)
            .filter(|&&p| !self.players[p].alive())
            .count() as i64;
        if deaths == t.mod_tnow_nd {
            return;
        }
        self.teams[team].mod_tnow_nd = deaths;
        let sites = [self.mod_site_pt(S_A), self.mod_site_pt(S_B)];
        let count_near = |t: usize, s: usize, alive: bool, radius: f64| {
            self.teams[t]
                .players
                .iter()
                .filter(|&&p| {
                    self.players[p].alive() == alive
                        && d3(&self.players[p].pos(), &sites[s]) <= radius
                })
                .count()
        };
        let ct_killed = [0,1].map(|s| {
            if self.teamplay {
                self.teams[team].mod_seen.iter().filter(|&(enemy,&(at,pos))| {
                    !self.players[*enemy].alive() && self.total-at <= MOD_SEEN_MEMORY
                        && d3(&pos,&sites[s]) <= 30.0
                }).count()
            } else {
                count_near(ct,s,false,30.0)
            }
        });
        let opened = (0..2).find(|&s| {
            ct_killed[s] >= 2
                && ct_killed[s] > ct_killed[1 - s]
                && count_near(team, s, false, 30.0) == 0
                && self.alive_count(team) - self.alive_count(ct) >= 2
                && count_near(team, s, true, 45.0) > 0
        });
        if let Some(s) = opened {
            let bomb = self.bomb_local();
            let alive: Vec<_> = self.teams[team]
                .players
                .iter()
                .copied()
                .filter(|&q| self.players[q].alive())
                .collect();
            let fetch = if alive.iter().any(|&q| self.players[q].carrying) {
                None
            } else {
                self.picked_carrier
                    .filter(|&pc| self.players[pc].alive())
                    .or_else(|| Some(min_by_first(&alive, |&q| d3(&self.players[q].pos(), &bomb))))
            };
            self.teams[team].mod_tnow = Some((self.total, s as i64));
            self.teams[team].mod_now = true;
            self.ptc(team, if s == 0 { ENGAGE_A } else { ENGAGE_B }, 0.0, false);
            self.teams[team].mod_now = false;
            if let Some(q) = fetch.filter(|&q| self.players[q].alive() && !self.team_carrying(team))
            {
                self.players[q].avoid_flagged = true;
                self.p_set_target_push(q, bomb, "pickBomb", None);
                self.players[q].tcs = TC_PROCEEDING;
            }
        }
    }

    pub(super) fn mod_save_blocked(&self, ct: bool, ta: i64, ca: i64) -> Option<&'static str> {
        let (_, round, attack, defend) = self.teams[0].mod_ctx;
        if economy::is_map_finished(round, attack + i64::from(ct), defend + i64::from(!ct)) {
            return Some("mappoint");
        }
        if economy::half_number(round + 1) != -1 {
            return Some("half");
        }
        if (ct && ca == 2 && ta == 4) || (!ct && ta == 2 && ca == 4) {
            return Some("2v4");
        }
        None
    }

    pub fn mod_tsave_check(&mut self) {
        let (t, ct) = (0, 1);
        let ta = self.alive_count(t);
        let ca = self.alive_count(ct);
        if self.teams[t].mod_save || ta == 0 || ta >= ca {
            return;
        }
        // Give a viable two-player attack time to regroup while it still owns the objective.
        if self.teamplay && ta >= 2 && self.team_carrying(t)
            && self.round_timer > 55.0 && self.mod_plant_eta(t) + 5.0 < self.round_timer {
            return;
        }
        if !MOD_TSAVE_CELLS.contains(&(ta, ca)) && self.round_timer >= self.mod_plant_eta(t) {
            return;
        }
        if self.mod_save_blocked(false, ta, ca).is_some() {
            return;
        }
        let gear: i64 = self.teams[t]
            .players
            .iter()
            .map(|&p| &self.players[p])
            .filter(|p| p.alive())
            .map(|p| {
                data::cost(&p.pd.current_weapon)
                    + data::cost(&p.pd.current_pistol)
                    + p.pd
                        .current_items
                        .iter()
                        .filter(|id| id.as_str() != "c4")
                        .map(|id| data::cost(id))
                        .sum::<i64>()
            })
            .sum();
        let loss_bonus = self.teams[t].mod_ctx.0;
        if gear <= ta * (MOD_LOSS_BONUS.0 + MOD_LOSS_BONUS.1 * loss_bonus) {
            return;
        }
        self.teams[t].mod_save = true;
        self.ptc(t, LEAVE_BOMB, 0.0, false);
    }
}
