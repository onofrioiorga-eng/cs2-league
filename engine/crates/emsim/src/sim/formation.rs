//! Game formation and site assignments (sim.py 1789–2261).
use super::consts::*;
use super::core::{Manager, TacPt, PI};
use super::manager::{has_rule, str_list};
use super::player::pyidx;
use super::util::{d3, max_by_first, min_by_first, sort_by_key_f};
use crate::nav::FLT_MAX;
use crate::V3;
use indexmap::IndexMap;
use serde_json::Value;

pub(super) type Positions = IndexMap<PI, (V3, Option<V3>)>;

pub(super) fn point(v: &Value) -> V3 {
    std::array::from_fn(|i| v[i].as_f64().expect("map coordinate"))
}

impl Manager {
    pub(super) fn nearest_pos(&self, q: V3) -> V3 {
        let node = self.nav.nearest(q[0], q[1], q[2]);
        self.nav.p[pyidx(node, self.nav.n)]
    }

    pub(super) fn mod_keep(&mut self, pi: PI, site: i64) -> bool {
        if !matches!(self.players[pi].state, WAIT | WAIT_DEFUSE)
            || self.mod_site_of(self.players[pi].pos()) != site
        {
            return false;
        }
        self.players[pi].wait_watch = self.mod_watch(pi, None, Some(site));
        true
    }

    pub(super) fn mod_role(&self, pi: PI) -> &'static str {
        let pd = &self.players[pi].pd;
        if pd.role == "sniper" {
            return "awp";
        }
        match pd.secondary_role.as_str() {
            "entry" => "entry",
            "support" => "support",
            "lurker" => "lurker",
            _ => "igl",
        }
    }

    pub(super) fn mod_site_pt(&self, site: i64) -> V3 {
        self.pts(ATTACK)
            .iter()
            .find(|tp| tp.alert == PLANTSITE && tp.site == site)
            .unwrap()
            .p
    }

    fn mod_site_pts(&self, site: i64) -> Vec<V3> {
        let c = self.mod_site_pt(site);
        let mut nodes = self.nav.nodes_within(c[0], c[1], c[2], 8.0);
        sort_by_key_f(&mut nodes, |&n| d3(&self.nav.p[n], &c));
        std::iter::once(c)
            .chain(nodes.iter().take(6).map(|&n| self.nav.p[n]))
            .collect()
    }

    fn mod_covers(&self, q: V3, site: i64) -> i64 {
        if d3(&q, &self.mod_site_pt(site)) <= MOD_SITE_R {
            return 2;
        }
        i64::from(self.mod_site_pts(site).iter().any(|c| {
            !self
                .los
                .linecast(q[0], q[1], q[2] + VDZ, c[0], c[1], c[2] + VDZ)
        }))
    }

    pub(super) fn mod_zone(&self, q: V3) -> i64 {
        let scores = [S_A, S_B].map(|s| (self.mod_covers(q, s), -d3(&q, &self.mod_site_pt(s)), s));
        let best = if scores[1] > scores[0] {
            scores[1]
        } else {
            scores[0]
        };
        if best.0 > 0 {
            best.2
        } else {
            S_NONE
        }
    }

    fn mod_zone_robust(&self, q: V3) -> bool {
        let z = self.mod_zone(q);
        self.nav
            .nodes_within(q[0], q[1], q[2], 2.0 * ND)
            .iter()
            .all(|&n| self.mod_zone(self.nav.p[n]) == z)
    }

    fn mod_sightline(&mut self, q: V3) -> f64 {
        let n = self.nav.nearest(q[0], q[1], q[2]);
        let pos = self.nav.p[pyidx(n, self.nav.n)];
        self.mod_threat_points(n, DEFEND)
            .iter()
            .map(|v| d3(&pos, v))
            .fold(0.0, f64::max)
    }

    pub fn mod_release(&mut self, pi: PI) {
        let p = &mut self.players[pi];
        p.delay_t = -1.0;
        let Some(mut held) = p.mod_pend.take() else {
            return;
        };
        if p.state == DEAD || self.round_finished || held.is_empty() {
            return;
        }
        held.append(&mut p.tps);
        p.tps = held;
        self.p_proceed_set_target(pi, false);
    }

    fn mod_eta(&self, pi: PI, goal: Option<V3>) -> f64 {
        let p = &self.players[pi];
        let mut pos = p.pos();
        let mut length = 0.0;
        for &node in &p.path {
            let q = self.nav.p[node];
            length += d3(&pos, &q);
            pos = q;
            if goal.is_some_and(|g| d3(&q, &g) <= MOD_SITE_R) {
                return length / MS;
            }
        }
        let end = goal.unwrap_or_else(|| p.tps[0].borrow().p);
        if d3(&pos, &end) > ND {
            let Some(paths) = self.nav.smart_paths(
                self.nav.nearest(pos[0], pos[1], pos[2]),
                self.nav.nearest(end[0], end[1], end[2]),
                false,
                false,
            ) else {
                return FLT_MAX;
            };
            length += paths.lens()[0] - if goal.is_some() { MOD_SITE_R } else { 0.0 };
        }
        length.max(0.0) / MS
    }

    pub(super) fn mod_form(&mut self, t: usize, goal: Option<V3>) {
        if self.mod_off.contains("form") {
            return;
        }
        if self.teams[t].mod_now && goal.is_some() {
            self.teams[t].mod_now = false;
            return;
        }
        let mut lineup = vec![];
        for &pi in &self.teams[t].players {
            let p = &self.players[pi];
            if matches!(p.state, DEAD | PLANTING | DEFUSING | MOVE_FIRE)
                || p.tcs != TC_PROCEEDING
                || p.tps.is_empty()
                || p.mod_pend.is_some()
                || self.mod_lurking(pi)
                || p.tps.last().unwrap().borrow().action == "pickBomb"
            {
                continue;
            }
            let eta = self.mod_eta(pi, goal);
            if eta >= FLT_MAX {
                continue;
            }
            let r = mod_form_rank(self.mod_role(pi));
            lineup.push((pi, if p.carrying { r.min(1) } else { r }, eta));
        }
        if lineup.len() < 2 {
            return;
        }
        let (_, lead_rank, lead_eta) = min_by_first(&lineup, |row| (row.1, row.2));
        let mut base = lead_eta - MOD_FORM_GAP * lead_rank as f64;
        if self.teamplay && goal.is_some() && lineup.len()>=3 && self.round_timer>25.0 {
            let mut times: Vec<_> = lineup.iter().map(|&(_,r,eta)|eta-MOD_FORM_GAP*r as f64).collect();
            times.sort_by(f64::total_cmp);
            // Allow the first entrant to wait briefly for a second route with a similar arrival time.
            base=base.max(times[1].min(base+MOD_FORM_MAX));
        }
        if goal.is_some() {
            self.teams[t].mod_fr = Some(lineup.iter().map(|&(pi, r, _)| (pi, r)).collect());
        }
        for (pi, r, eta) in lineup {
            let delay = MOD_FORM_MAX.min(base + MOD_FORM_GAP * r as f64 - eta);
            if let Some(g) = goal.filter(|_| r > lead_rank) {
                self.players[pi].mod_gate =
                    Some((g, r, self.total + delay.max(0.0) + eta + MOD_FORM_MAX));
            }
            if delay >= DT {
                let p = &mut self.players[pi];
                p.mod_pend = Some(std::mem::take(&mut p.tps));
                p.path.clear();
                self.p_set_state(pi, WAIT, -1.0);
                self.players[pi].delay_t = delay;
                if let Some(w) = self.mod_watch(pi, None, None) {
                    self.players[pi].wait_watch = Some(w);
                }
            }
        }
    }

    pub fn mod_gated(&mut self, pi: PI) -> bool {
        let p = &self.players[pi];
        let Some((goal, rank, until)) = p.mod_gate else {
            return false;
        };
        let ranks = self.teams[p.team].mod_fr.as_ref();
        if self.total <= until && self.bomb_planted == S_NONE {
            if let Some(rs) = ranks.filter(|rs| !rs.is_empty()) {
                if !moving(p.state) || d3(&p.pos(), &goal) > MOD_SITE_R + ND {
                    return false;
                }
                if rs.iter().any(|(&q, &r)| {
                    r < rank
                        && self.players[q].alive()
                        && d3(&self.players[q].pos(), &goal) > MOD_SITE_R
                }) {
                    return true;
                }
            }
        }
        self.players[pi].mod_gate = None;
        false
    }

    pub(super) fn mod_overwatch(&mut self, t: usize, site: i64) {
        if self.mod_off.contains("form") {
            return;
        }
        let c = self.mod_site_pt(site);
        let cand = self.mod_outside_pts(site);
        if cand.is_empty() {
            return;
        }
        for pi in self.teams[t].players.clone() {
            let p = &self.players[pi];
            if matches!(p.state, DEAD | PLANTING | DEFUSING)
                || p.carrying
                || self.mod_role(pi) != "awp"
                || self.mod_lurking(pi)
            {
                continue;
            }
            let pos = p.pos();
            let near: Vec<_> = cand
                .iter()
                .copied()
                .filter(|q| d3(q, &pos) <= 15.0 * ND)
                .collect();
            let q = if near.is_empty() {
                min_by_first(&cand, |q| d3(q, &pos))
            } else {
                max_by_first(&near, |q| d3(q, &c))
            };
            self.p_set_target(pi, self.nearest_pos(q), "", true, None, None);
            self.players[pi].mod_ww = Some(c);
            self.players[pi].tcs = TC_PROCEEDING;
        }
    }

    pub(super) fn mod_form_occupy(&mut self, t: usize) {
        if self.mod_off.contains("form") {
            return;
        }
        let lurk = !self.mod_off.contains("lurk") && self.teams[t].mod_tags.contains("lurkPlay");
        let a = self.mod_site_pt(S_A);
        let b = self.mod_site_pt(S_B);
        let mut ps = vec![];
        let mut targets = vec![];
        for &pi in &self.teams[t].players {
            let p = &self.players[pi];
            if !p.alive()
                || p.carrying
                || (lurk && self.mod_role(pi) == "lurker")
                || p.delay_t <= 0.0
            {
                continue;
            }
            targets.push(p.delayed_pos.unwrap());
            ps.push(pi);
        }
        ps.sort_by_key(|&pi| (mod_form_rank(self.mod_role(pi)), self.players[pi].no));
        sort_by_key_f(&mut targets, |q| d3(q, &a).min(d3(q, &b)));
        for (pi, q) in ps.into_iter().zip(targets) {
            self.players[pi].delayed_pos = Some(q);
        }
    }

    pub(super) fn mod_ctanchor_watch(&self, pi: PI, pos: Option<V3>) -> Option<Vec<V3>> {
        let p = &self.players[pi];
        let anchors = self.teams[p.team].mod_anchor.as_ref()?;
        let pos = pos.unwrap_or_else(|| p.pos());
        for (s, node, facing) in mod_ctanchor(&self.map_name) {
            if anchors.get(&s) == Some(&pi) && d3(&pos, &node) <= 3.0 * ND {
                return Some(vec![facing]);
            }
        }
        if self.map_profile.is_some() {
            let (&site, _) = anchors.iter().find(|(_, &anchor)| anchor == pi)?;
            if d3(&pos, &self.mod_site_pt(site)) <= MOD_SITE_R {
                let mut angles = self.visible_entrances(pos, site);
                angles.sort_by(|a, b| d3(&pos, a).total_cmp(&d3(&pos, b)));
                angles.truncate(2);
                if !angles.is_empty() { return Some(angles); }
            }
        }
        None
    }

    fn visible_entrances(&self, pos: V3, site: i64) -> Vec<V3> {
        self.pts(ATTACK).iter()
            .filter(|p| p.site == site && matches!(p.alert, DANGER | ENGAGE))
            .map(|p| p.p)
            .filter(|p| d3(&pos, p) >= 4.0 * ND
                && !self.los.linecast(pos[0], pos[1], pos[2] + VDZ, p[0], p[1], p[2] + VDZ))
            .collect()
    }

    /// An anchor arriving at a blind setup can hold a nearby authored position
    /// which sees an entrance to this site. A short connected route is required.
    fn covered_anchor(&self, spot: V3, site: i64, candidates: &[V3]) -> V3 {
        if !self.visible_entrances(spot, site).is_empty() { return spot; }
        let center = self.mod_site_pt(site);
        let start = self.nav.nearest(spot[0], spot[1], spot[2]);
        candidates.iter().copied()
            .filter(|p| d3(&spot, p) <= 5.0 * ND && d3(&center, p) <= MOD_SITE_R
                && !self.visible_entrances(*p, site).is_empty())
            .filter(|p| {
                let dest = self.nav.nearest(p[0], p[1], p[2]);
                self.nav.generate_path(start, dest, true, false).is_some_and(|path| path.len() <= 7)
            })
            .min_by(|a,b| d3(&spot,a).total_cmp(&d3(&spot,b))).unwrap_or(spot)
    }

    pub(super) fn mod_ct_setup(&mut self, t: usize, tps: &[TacPt]) {
        let mut players = self.teams[t].players.clone();
        players.sort_by_key(|&pi| (mod_ct_deal(self.mod_role(pi)), self.players[pi].no));
        let n = players.len();
        let tac = &self.teams[t].tac;
        let starts = str_list(tac.as_ref().and_then(|v| v.get("startPoints")));
        let custom = tac
            .as_ref()
            .and_then(|v| v["customStartPoints"].as_array())
            .filter(|pts| !pts.is_empty() && starts.iter().any(|r| r == "customStart"));
        let mut spots: Vec<V3> = if let Some(custom) = custom {
            (0..n)
                .map(|k| self.nearest_pos(point(&custom[k.min(custom.len() - 1)])))
                .collect()
        } else {
            let pts = if tps.is_empty() {
                self.get_tactical_points(DEFEND, INITIAL, S_ANY, false)
            } else {
                tps.to_vec()
            };
            (0..n)
                .map(|k| self.nearest_pos(pts[k % pts.len()].p))
                .collect()
        };
        let cand: Vec<_> = self
            .pts(DEFEND)
            .iter()
            .filter(|p| matches!(p.alert, INITIAL | DANGER | ONPLANT))
            .map(|p| self.nearest_pos(p.p))
            .collect();
        for (k, &pi) in players.iter().enumerate() {
            if self.mod_role(pi) != "awp" {
                continue;
            }
            let mut near = vec![spots[k]];
            near.extend(
                cand.iter()
                    .copied()
                    .filter(|q| d3(q, &spots[k]) <= 10.0 * ND),
            );
            let robust: Vec<_> = near
                .iter()
                .copied()
                .filter(|&q| self.mod_zone_robust(q))
                .collect();
            spots[k] = max_by_first(if robust.is_empty() { &near } else { &robust }, |&q| {
                self.mod_sightline(q)
            });
        }
        let sites = [self.mod_site_pt(S_A), self.mod_site_pt(S_B)];
        let on = |q: &V3, s: usize| d3(q, &sites[s]) <= MOD_SITE_R - 2.0 * ND;
        let single = !starts.is_empty()
            && (starts.iter().all(|s| s == "toA") || starts.iter().all(|s| s == "toB"));
        if !single {
            for site in 0..2 {
                if spots.iter().any(|q| on(q, site)) {
                    continue;
                }
                let other = 1 - site;
                let n_other = spots.iter().filter(|q| on(q, other)).count();
                let fix: Vec<_> = (0..n)
                    .filter(|&k| {
                        self.mod_role(players[k]) != "awp" && (n_other > 1 || !on(&spots[k], other))
                    })
                    .collect();
                let cs: Vec<_> = cand.iter().copied().filter(|q| on(q, site)).collect();
                if !fix.is_empty() && !cs.is_empty() {
                    let k = min_by_first(&fix, |&k| d3(&spots[k], &sites[site]));
                    spots[k] = min_by_first(&cs, |q| d3(q, &spots[k]));
                }
            }
        }
        let mut anchors = IndexMap::new();
        for site in 0..2 {
            let ks: Vec<_> = (0..n)
                .filter(|&k| on(&spots[k], site) && !anchors.values().any(|&v| v == k))
                .collect();
            if !ks.is_empty() {
                anchors.insert(
                    site as i64,
                    min_by_first(&ks, |&k| {
                        (
                            self.mod_role(players[k]) == "awp",
                            d3(&spots[k], &sites[site]),
                        )
                    }),
                );
            }
        }
        if self.tmod && self.mod_on.contains("ctanchor") {
            if self.map_profile.is_some() {
                for (&site, &k) in &anchors {
                    spots[k] = self.covered_anchor(spots[k], site, &cand);
                }
            }
            for (site, q, _) in mod_ctanchor(&self.map_name) {
                if let Some(&k) = anchors.get(&site) {
                    spots[k] = self.nearest_pos(q);
                }
            }
        }
        let mut plan = IndexMap::new();
        for (k, &pi) in players.iter().enumerate() {
            plan.insert(pi, (spots[k], self.mod_zone(spots[k])));
            let p = &mut self.players[pi];
            if !matches!(p.state, DEAD | DEFUSING) && p.delay_t > 0.0 {
                p.delayed_pos = Some(spots[k]);
            }
        }
        self.teams[t].mod_plan = Some(plan);
        self.teams[t].mod_anchor =
            Some(anchors.into_iter().map(|(s, k)| (s, players[k])).collect());
    }

    pub(super) fn mod_holder(&self, pi: PI) -> bool {
        let t = &self.teams[self.players[pi].team];
        !self.mod_off.contains("ctpos")
            && t.mod_plan.as_ref().is_some_and(|m| m.contains_key(&pi))
            && (self.mod_role(pi) == "awp"
                || t.mod_anchor
                    .as_ref()
                    .is_some_and(|m| m.values().any(|&v| v == pi)))
    }

    pub(super) fn mod_ct_check(&self, pi: PI) -> Option<V3> {
        let p = &self.players[pi];
        let t = &self.teams[p.team];
        if self.mod_role(pi) == "awp"
            || t.mod_anchor
                .as_ref()
                .is_some_and(|m| m.values().any(|&v| v == pi))
        {
            return None;
        }
        let (spot, zone) = *t.mod_plan.as_ref()?.get(&pi)?;
        let mut near = self.closest_tps(DEFEND, &p.pos(), DANGER, 10.0 * ND, S_ANY);
        near.extend(self.closest_tps(DEFEND, &p.pos(), ONPLANT, 10.0 * ND, S_ANY));
        let candidates: Vec<_> = near
            .into_iter()
            .map(|tp| tp.p)
            .filter(|&q| self.mod_zone(q) == zone)
            .collect();
        (!candidates.is_empty()).then(|| min_by_first(&candidates, |q| d3(q, &spot)))
    }

    pub(super) fn mod_stack_roles(&mut self, t: usize, site: i64) -> Positions {
        let mut free = self.mod_stack_spots(site, true);
        let mut players: Vec<_> = self.teams[t]
            .players
            .iter()
            .copied()
            .filter(|&pi| !matches!(self.players[pi].state, DEAD | PLANTING | DEFUSING))
            .collect();
        players.sort_by_key(|&pi| (mod_ct_deal(self.mod_role(pi)), self.players[pi].no));
        let mut out = Positions::new();
        for pi in players {
            if free.is_empty() {
                break;
            }
            let k = if self.mod_role(pi) == "awp" {
                crate::py::argmax_first(&free, |v| self.mod_sightline(v.0)).unwrap()
            } else {
                0
            };
            out.insert(pi, free.remove(k));
        }
        out
    }

    fn mod_route_spots(&self, site: i64, dist: f64) -> Vec<V3> {
        let c = self.mod_site_pt(site);
        let b = self.nav.nearest(c[0], c[1], c[2]);
        let spawn = self
            .spawn_ct_override
            .as_ref()
            .map(|s| s[0])
            .unwrap_or_else(|| point(&self.mj["spawn"]["CT"][0]));
        let mut out = vec![];
        for g in [spawn, self.mod_site_pt(if site == S_A { S_B } else { S_A })] {
            let end = self.nav.nearest(g[0], g[1], g[2]);
            if let Some(paths) = self.nav.smart_paths(b, end, false, false) {
                for path in paths.paths() {
                    if let Some(q) = path
                        .iter()
                        .map(|&n| self.nav.p[n as usize])
                        .find(|q| d3(q, &c) >= dist)
                    {
                        if out.iter().all(|o| d3(&q, o) > 4.0 * ND) {
                            out.push(q);
                        }
                    }
                }
            }
        }
        out
    }

    fn mod_outside_pts(&self, site: i64) -> Vec<V3> {
        let c = self.mod_site_pt(site);
        self.pts(ATTACK)
            .iter()
            .filter(|t| {
                matches!(t.alert, DANGER | ENGAGE)
                    && t.site == site
                    && d3(&t.p, &c) > MOD_SITE_R + 2.0 * ND
                    && self.mod_covers(t.p, site) > 0
            })
            .map(|t| t.p)
            .collect()
    }

    pub(super) fn mod_post_spots(&self, t: usize, site: i64) -> Positions {
        let tac = &self.teams[t].tac;
        let mode = if has_rule(tac, "bombPlantedRules", "bomb_t_someHoldPoint") {
            0
        } else if has_rule(tac, "bombPlantedRules", "bomb_t_allAgressive") {
            1
        } else {
            return Positions::new();
        };
        let c = self.mod_site_pt(site);
        let mut alive: Vec<_> = self.teams[t]
            .players
            .iter()
            .copied()
            .filter(|&pi| !matches!(self.players[pi].state, DEAD | PLANTING | DEFUSING))
            .collect();
        let n = if mode == 0 {
            alive.len() / 2
        } else {
            alive.len()
        };
        let mut spots = if mode == 0 {
            self.mod_outside_pts(site)
        } else {
            vec![]
        };
        if spots.is_empty() {
            spots = self.mod_route_spots(site, MOD_POST_OUT[mode]);
        }
        if spots.is_empty() || n == 0 {
            return Positions::new();
        }
        let mut out = Positions::new();
        let mut used = vec![];
        alive.sort_by_key(|&pi| {
            let pri = match self.mod_role(pi) {
                "awp" => 0,
                "lurker" => 1,
                "igl" => 2,
                "support" => 3,
                _ => 4,
            };
            (
                d3(&self.players[pi].pos(), &c) <= MOD_SITE_R,
                pri,
                self.players[pi].no,
            )
        });
        for pi in alive.into_iter().take(n) {
            let pos = self.players[pi].pos();
            let dist = d3(&pos, &c);
            let q = if mode == 0 && dist > MOD_SITE_R && dist <= 2.5 * MOD_SITE_R {
                pos
            } else {
                let free: Vec<_> = spots
                    .iter()
                    .copied()
                    .filter(|q| !used.contains(q))
                    .collect();
                let q = min_by_first(if free.is_empty() { &spots } else { &free }, |q| {
                    d3(q, &pos)
                });
                used.push(q);
                q
            };
            out.insert(pi, (q, (mode == 0).then_some(c)));
        }
        out
    }

    fn mod_known_t(&mut self, t: usize) -> Vec<usize> {
        let mut known = std::collections::BTreeSet::new();
        for pi in self.teams[t].players.clone() {
            if !self.players[pi].alive() {
                continue;
            }
            for q in self.players[pi].visible.clone() {
                if self.players[q].alive() {
                    known.insert(self.pnode(q));
                }
            }
        }
        for (&q, &(tm, pos)) in &self.teams[t].mod_seen {
            if self.players[q].alive() && self.total - tm <= MOD_SEEN_MEMORY {
                known.insert(self.nav.nearest(pos[0], pos[1], pos[2]));
            }
        }
        known.into_iter().collect()
    }

    fn mod_route_exposed(&mut self, pi: PI, n: usize, known: &[usize]) -> bool {
        let start = self.pnode(pi);
        let Some(path) = self.nav.generate_path(start, n, false, false) else {
            return true;
        };
        let pos = self.players[pi].pos();
        path.into_iter().any(|m| {
            d3(&self.nav.p[m], &pos) > 2.0 * ND
                && known
                    .iter()
                    .any(|&k| self.los.cls[m][pyidx(k, self.nav.n)] == 2)
        })
    }

    pub(super) fn mod_leave_choice(&mut self, pi: PI, esc: Vec<usize>) -> (Vec<usize>, usize) {
        let known = self.mod_known_t(self.players[pi].team);
        if !known.is_empty() {
            let pos = self.players[pi].pos();
            let mut order = esc.clone();
            sort_by_key_f(&mut order, |&n| d3(&pos, &self.nav.p[n]));
            let safe: Vec<_> = order
                .into_iter()
                .take(18)
                .filter(|&n| !self.mod_route_exposed(pi, n, &known))
                .take(6)
                .collect();
            if !safe.is_empty() {
                let idx = self.select_escape_node_index(pi, &safe);
                return (safe, idx);
            }
            let sp = self
                .spawn_ct_override
                .as_ref()
                .map(|s| s[0])
                .unwrap_or_else(|| point(&self.mj["spawn"]["CT"][0]));
            let start = self.pnode(pi);
            if let Some(path) =
                self.nav
                    .generate_path(start, self.nav.nearest(sp[0], sp[1], sp[2]), false, false)
            {
                let bomb = self.bomb_position();
                if let Some(&end) = path.last() {
                    let n = path
                        .iter()
                        .copied()
                        .find(|&m| d3(&self.nav.p[m], &bomb) > ND * BOMB_EXP_R + ND)
                        .unwrap_or(end);
                    return (vec![n], 0);
                }
            }
        }
        let idx = self.select_escape_node_index(pi, &esc);
        (esc, idx)
    }

    fn mod_path_len(&self, a: V3, b: V3) -> f64 {
        let d = d3(&a, &b);
        if d <= ND {
            return d;
        }
        self.nav
            .smart_paths(
                self.nav.nearest(a[0], a[1], a[2]),
                self.nav.nearest(b[0], b[1], b[2]),
                false,
                false,
            )
            .map_or(FLT_MAX, |p| p.lens()[0])
    }

    pub(super) fn mod_plant_eta(&self, t: usize) -> f64 {
        let a = self.mod_site_pt(S_A);
        let b = self.mod_site_pt(S_B);
        let alive: Vec<_> = self.teams[t]
            .players
            .iter()
            .map(|&i| &self.players[i])
            .filter(|p| p.alive())
            .collect();
        let best_site = |pos| self.mod_path_len(pos, a).min(self.mod_path_len(pos, b));
        let length = if let Some(car) = alive.iter().find(|p| p.carrying) {
            best_site(car.pos())
        } else {
            let pos = self.bomb_position();
            let approach = alive
                .iter()
                .map(|p| self.mod_path_len(p.pos(), pos))
                .fold(FLT_MAX, f64::min);
            if approach < FLT_MAX {
                approach + best_site(pos)
            } else {
                FLT_MAX
            }
        };
        if length < FLT_MAX {
            length / MS + MOD_PLANT_TIME
        } else {
            FLT_MAX
        }
    }
}
