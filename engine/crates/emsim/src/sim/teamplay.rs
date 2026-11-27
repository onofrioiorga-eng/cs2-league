//! Team decisions in simulator map coordinates. Keep objective actions and route ownership intact.
use super::consts::*;
use super::core::Manager;
use super::util::{d3, has};
use serde_json::json;

#[cfg(test)]
mod tests;

impl Manager {
    pub(super) fn start_fake(&mut self, t: usize, site: i64) -> bool {
        if self.alive_count(t) < 3
            || !self.team_carrying(t)
            || self.round_timer < 38.0
            || self.teams[t].mod_save
        {
            return false;
        }
        let best = self.teams[t]
            .players
            .iter()
            .copied()
            .filter(|&i| {
                let p = &self.players[i];
                p.alive() && !p.carrying && p.enemy.is_none() && p.cand.is_none()
            })
            .filter_map(|i| {
                let dest = self
                    .closest_tp(ATTACK, &self.players[i].pos(), DANGER, site)?
                    .p;
                Some((i, dest, self.estimate_path_length(i, &dest)))
            })
            .filter(|v| v.2 < crate::nav::FLT_MAX)
            .min_by(|a, b| a.2.total_cmp(&b.2));
        let Some((pi, dest, path)) = best else {
            return false;
        };
        self.p_set_target(pi, dest, "", true, None, None);
        self.players[pi].tcs = TC_PROCEEDING;
        self.active_fake = Some((pi, 1 - site, self.total + (path / MS).clamp(2.0, 6.0)));
        self.ev(
            if self.map_profile.is_some() {
                "team_fake"
            } else {
                "mirage_fake"
            },
            vec![
                ("actor", json!(self.players[pi].aid)),
                ("team", json!(self.teams[t].idx)),
                ("site", json!(if site == S_A { "A" } else { "B" })),
            ],
        );
        true
    }

    fn finish_fake(&mut self) {
        let Some((pi, goal, until)) = self.active_fake else {
            return;
        };
        if self.bomb_planted != S_NONE || !self.team_carrying(ATTACK) || self.teams[ATTACK].mod_save
        {
            self.active_fake = None;
            return;
        }
        if self.total >= until || !self.players[pi].alive() || self.players[pi].enemy.is_some() {
            self.active_fake = None;
            self.ptc(
                ATTACK,
                if goal == S_A { SPLIT_A } else { SPLIT_B },
                0.0,
                false,
            );
        }
    }
    fn site_reports(&self, site: i64) -> usize {
        let center = self.mod_site_pt(site);
        let other = self.mod_site_pt(1 - site);
        self.teams[DEFEND]
            .mod_seen
            .values()
            .filter(|&&(at, pos)| {
                self.total - at <= MOD_SEEN_MEMORY
                    && d3(&pos, &center) <= MOD_SITE_R * 1.5
                    && (self.map_profile.is_none() || d3(&pos, &center) < d3(&pos, &other))
            })
            .count()
    }

    pub(super) fn hear_plant(&mut self, planter: usize) {
        let pos = self.players[planter].pos();
        // Use the same local hearing range as the manager observation model.
        let audible = self.teams[DEFEND]
            .players
            .iter()
            .any(|&i| self.players[i].alive() && d3(&self.players[i].pos(), &pos) <= 20.0);
        if !audible {
            return;
        }
        let site = self.mod_site_of(pos);
        if !matches!(site, S_A | S_B) {
            return;
        }
        self.plant_sound = Some((self.total, site));
        let target = self.mod_site_pt(site);
        // The sound identifies a site, not the planter's exact position.
        for pi in self.teams[DEFEND].players.clone() {
            let p = &self.players[pi];
            if !p.alive()
                || p.enemy.is_some()
                || p.blind_timer > 0.0
                || !self.point_visible(&target, pi)
            {
                continue;
            }
            for item in ["hegrenade", "incgrenade", "molotov"] {
                if has(&self.players[pi].pd.current_items, item)
                    && self.check_grenade_possibility(item, pi, target, false)
                    && self.try_throw(item, pi, target, false, false)
                {
                    self.last_support[DEFEND] = self.total;
                    self.ev(
                        "team_support",
                        vec![
                            ("actor", json!(self.players[pi].aid)),
                            ("team", json!(self.teams[DEFEND].idx)),
                            ("type", json!(item)),
                            ("source", json!("plant_sound")),
                        ],
                    );
                    return;
                }
            }
        }
    }

    pub(super) fn defence_tick(&mut self) {
        if self.round_finished || self.bomb_planted != S_NONE || self.total - self.freeze < 8.0 {
            return;
        }
        let team = DEFEND;
        let mut reports = [self.site_reports(S_A), self.site_reports(S_B)];
        // A nearby defender can relay the sector of running steps. Walking,
        // unseen distant players and repeated reports of one player do not add pressure.
        if self.map_profile.is_some() {
            let centers = [self.mod_site_pt(S_A), self.mod_site_pt(S_B)];
            for &i in &self.teams[ATTACK].players {
                let p = &self.players[i];
                if !p.alive()
                    || !matches!(p.state, MOVE | MOVE_FIRE)
                    || p.path.is_empty()
                    || p.movement_speed * p.fire_movement_speed < 0.8
                    || self.teams[DEFEND]
                        .mod_seen
                        .get(&i)
                        .is_some_and(|(at, _)| self.total - at <= MOD_SEEN_MEMORY)
                {
                    continue;
                }
                let pos = p.pos();
                if !self.teams[DEFEND]
                    .players
                    .iter()
                    .any(|&q| self.players[q].alive() && d3(&self.players[q].pos(), &pos) <= 20.0)
                {
                    continue;
                }
                let dist = centers.map(|c| d3(&c, &pos));
                let sector = usize::from(dist[1] < dist[0]);
                if dist[sector] <= MOD_SITE_R * 1.5 && dist[1 - sector] - dist[sector] > 4.0 {
                    reports[sector] += 1;
                }
            }
        }
        let sound = self.plant_sound.filter(|(at, _)| self.total - at <= 3.2);
        if let Some((_, site)) = sound {
            reports[site as usize] += 2;
        }
        let site = if reports[0] > reports[1] { S_A } else { S_B };
        let other = 1 - site;
        let count = reports[site as usize];
        let urgent = self.map_profile.is_some() && (count >= 3 || sound.is_some());
        if self
            .last_rotate
            .is_some_and(|at| self.total - at < if urgent { 4.0 } else { 12.0 })
        {
            return;
        }
        let loss = self
            .mod_ctrot_death
            .get(&site)
            .is_some_and(|&at| self.total - at <= MOD_SEEN_MEMORY);
        if count == 0 || reports[other as usize] > 0 || (count < 2 && !loss) {
            return;
        }
        let centers = [self.mod_site_pt(site), self.mod_site_pt(other)];
        let alive: Vec<_> = self.teams[team]
            .players
            .iter()
            .copied()
            .filter(|&i| self.players[i].alive())
            .collect();
        let near = |i: usize, n: usize| d3(&self.players[i].pos(), &centers[n]) <= MOD_SITE_R;
        let anchors = alive.iter().filter(|&&i| near(i, 1)).count();
        let at_site = alive.iter().filter(|&&i| near(i, 0)).count();
        if anchors == 0 || at_site >= count {
            return;
        }
        let Some(dest) = self
            .closest_tp(DEFEND, &centers[0], ONPLANT, site)
            .map(|tp| tp.p)
        else {
            return;
        };
        let pick = alive
            .iter()
            .copied()
            .filter(|&i| {
                let p = &self.players[i];
                self.opening_flex_available(team, i)
                    && p.cand.is_none()
                    && p.enemy.is_none()
                    && !near(i, 0)
                    && (anchors > 1 || !near(i, 1))
            })
            .map(|i| (i, self.estimate_path_length(i, &dest)))
            .filter(|v| v.1 < crate::nav::FLT_MAX)
            .min_by(|a, b| a.1.total_cmp(&b.1));
        if let Some((i, _)) = pick {
            let kept = anchors - usize::from(near(i, 1));
            self.p_set_target(i, dest, "", true, None, None);
            self.players[i].tcs = TC_PROCEEDING;
            self.assign_opening_flex(team, i);
            self.last_rotate = Some(self.total);
            self.ev(
                if self.map_profile.is_some() {
                    "team_rotate"
                } else {
                    "mirage_rotate"
                },
                vec![
                    ("team", json!(self.teams[team].idx)),
                    ("actor", json!(self.players[i].aid)),
                    ("site", json!(if site == S_A { "A" } else { "B" })),
                    ("reports", json!(self.site_reports(site))),
                    ("loss", json!(loss)),
                    ("other_anchors", json!(kept)),
                ],
            );
        }
    }

    pub(super) fn support_tick(&mut self) {
        if self.round_finished || self.bomb_planted != S_NONE {
            return;
        }
        self.finish_fake();
        for side in [ATTACK, DEFEND] {
            if self.total - self.last_support[side] < 2.0
                || self.mod_saving(side)
                || self.teams[side].call == LEAVE_BOMB
                || self.teams[side].call == RETURN_BOMB
            {
                continue;
            }
            let players = self.teams[side].players.clone();
            // Share confirmed contact positions with a nearby teammate who can support the duel.
            let seen: Vec<_> = self.teams[side]
                .mod_seen
                .values()
                .rev()
                .filter(|(at, _)| self.total - at <= 1.75)
                .map(|(_, pos)| *pos)
                .collect();
            let mut supported = false;
            'contact: for point in seen {
                for &pi in &players {
                    let p = &self.players[pi];
                    if !p.alive()
                        || !matches!(p.state, STAY | MOVE | WAIT)
                        || p.blind_timer > 0.0
                        || p.enemy.is_some()
                        || d3(&p.pos(), &point) > ND * 14.0
                    {
                        continue;
                    }
                    let iid = if has(&p.pd.current_items, "hegrenade") {
                        "hegrenade"
                    } else if has(&p.pd.current_items, "incgrenade") {
                        "incgrenade"
                    } else if has(&p.pd.current_items, "molotov") {
                        "molotov"
                    } else {
                        continue;
                    };
                    if self.point_visible(&point, pi)
                        && self.check_grenade_possibility(iid, pi, point, false)
                        && self.try_throw(iid, pi, point, false, false)
                    {
                        self.last_support[side] = self.total;
                        self.ev(
                            if self.map_profile.is_some() {
                                "team_support"
                            } else {
                                "mirage_support"
                            },
                            vec![
                                ("team", json!(self.teams[side].idx)),
                                ("actor", json!(self.players[pi].aid)),
                                ("type", json!(iid)),
                                ("source", json!("contact")),
                            ],
                        );
                        supported = true;
                        break 'contact;
                    }
                }
            }
            if supported {
                continue;
            }
            let mut candidates = Vec::new();
            for (index, gp) in self
                .gpoints
                .iter()
                .enumerate()
                .filter(|(_, p)| p.side == side && p.ready)
            {
                let Some(&dest) = gp.points.last() else {
                    continue;
                };
                for &pi in &players {
                    let p = &self.players[pi];
                    if !p.alive()
                        || !matches!(p.state, STAY | MOVE | WAIT)
                        || p.enemy.is_some()
                        || p.cand.is_some()
                        || p.blind_timer > 0.0
                        || p.last_gren_timer > 0.0
                        || !has(&p.pd.current_items, &gp.gtype)
                    {
                        continue;
                    }
                    let dist = d3(&p.pos(), &gp.pos);
                    if dist > ND * 2.5 {
                        continue;
                    }
                    let support = players.iter().copied().any(|i| {
                        i != pi
                            && self.players[i].alive()
                            && d3(&self.players[i].pos(), &dest) < MOD_SITE_R * 1.8
                    });
                    let recent = self.teams[side].mod_seen.values().any(|&(at, point)| {
                        self.total - at <= MOD_SEEN_MEMORY && d3(&point, &dest) <= MOD_SITE_R
                    });
                    // Smokes may prepare occupied approaches. Keep flashes for a teammate and fire for contested lanes.
                    if gp.gtype == "flashbang" && !support {
                        continue;
                    }
                    let early_denial = side == DEFEND && self.total - self.freeze <= 18.0;
                    if is_inc(&gp.gtype) && !recent && !support && !early_denial {
                        continue;
                    }
                    if gp.gtype == "smokegrenade"
                        && !support
                        && !recent
                        && self.total - self.freeze > 20.0
                    {
                        continue;
                    }
                    candidates.push((index, pi, dist));
                }
            }
            candidates.sort_by(|a, b| a.2.total_cmp(&b.2));
            for (index, pi, _) in candidates {
                let gp = &self.gpoints[index];
                let target = *gp.points.last().unwrap();
                let launch = self.nav.nearest(gp.pos[0], gp.pos[1], gp.pos[2]);
                let node = self.pnode(pi);
                if !self
                    .nav
                    .generate_path(node, launch, true, false)
                    .is_some_and(|p| p.len() <= 4)
                {
                    continue;
                }
                let gp = &self.gpoints[index];
                let iid = gp.gtype.clone();
                if !self.check_grenade_possibility(&iid, pi, target, false) {
                    continue;
                }
                let mut route = vec![self.players[pi].pos()];
                route.extend_from_slice(&self.gpoints[index].points);
                if self.try_throw_route(&iid, pi, route, false, false, false) {
                    self.gpoints[index].ready = false;
                    self.last_support[side] = self.total;
                    self.ev(
                        if self.map_profile.is_some() {
                            "team_support"
                        } else {
                            "mirage_support"
                        },
                        vec![
                            ("team", json!(self.teams[side].idx)),
                            ("actor", json!(self.players[pi].aid)),
                            ("type", json!(iid)),
                            ("marker", json!(index)),
                        ],
                    );
                    break;
                }
            }
        }
    }
    pub(super) fn approach_speed(&self, pi: usize) -> f64 {
        let p = &self.players[pi];
        let squad = &self.teams[p.team];
        if p.team != ATTACK
            || self.bomb_planted != S_NONE
            || self.openings[p.team].is_some()
            || p.enemy.is_some()
            || p.cand.is_some()
            || self.round_timer < 45.0
            || !matches!(
                squad.call,
                OCCUPY | OCCUPY_RANDOM | CHECK_OPP | SPLIT_A | SPLIT_B | CHECK_ENEMY
            )
            || squad
                .mod_spot
                .is_some_and(|(at, _)| self.total - at <= MOD_SEEN_MEMORY)
        {
            return 1.0;
        }
        if squad
            .tac
            .as_ref()
            .and_then(|t| t["earlyTimingRules"].as_array())
            .is_some_and(|v| {
                v.iter()
                    .any(|x| x.as_str().is_some_and(|s| s.contains("rush")))
            })
        {
            return 1.0;
        }
        // Keep the spawn rollout fast. On profiled maps restore running speed
        // after the early-contact window, even if neither side has spotted anyone.
        let elapsed = self.total - self.freeze;
        let walking = self.map_profile.map_or(elapsed > 7.0, |map| {
            elapsed > map.first_contact_q25 * 0.4 && elapsed < map.first_contact_median
        });
        if walking {
            0.53
        } else {
            1.0
        }
    }

    /// A lone entry can wait at the edge of an active opposing smoke. Keep the
    /// navigation order so the player can resume when support arrives or it clears.
    pub(super) fn wait_at_smoke(&self, pi: usize) -> bool {
        let p = &self.players[pi];
        if p.team != ATTACK
            || self.bomb_planted != S_NONE
            || self.round_timer <= 20.0
            || p.enemy.is_some()
            || self.grenades.is_empty()
            || self.alive_count(ATTACK) < 3
        {
            return false;
        }
        let Some(&next) = p.path.first() else {
            return false;
        };
        let pos = p.pos();
        let step = self.nav.p[next];
        let waiting = self.grenades.iter().any(|gr| {
            let g = gr.borrow();
            let edge = d3(&pos, &g.dest);
            g.item == "smokegrenade"
                && g.collider
                && g.reached
                && self.players[g.owner].team == DEFEND
                && edge >= SMOKE_R * 0.85
                && edge <= SMOKE_R + ND
                && d3(&step, &g.dest) < edge
        });
        if !waiting {
            return false;
        }
        !self.teams[ATTACK].players.iter().any(|&i| {
            i != pi && self.players[i].alive() && d3(&self.players[i].pos(), &pos) < 3.0 * ND
        })
    }
    /// Choose an uncalled destination using the carrier's reachable routes
    /// and reports available to T. Authored A/B calls take precedence.
    pub(super) fn choose_open_site(&mut self) -> usize {
        let profile = self.map_profile.expect("profiled mid-round call");
        let carrier = self.teams[ATTACK]
            .players
            .iter()
            .copied()
            .find(|&i| self.players[i].alive() && self.players[i].carrying);
        let sites = [self.mod_site_pt(S_A), self.mod_site_pt(S_B)];
        if let Some(pi) = carrier {
            let reachable = sites
                .map(|target| self.estimate_path_length(pi, &target) / MS + 4.0 < self.round_timer);
            if reachable[0] != reachable[1] {
                return if reachable[0] { SPLIT_A } else { SPLIT_B };
            }
        }
        let mut reports = [0_i32; 2];
        for &(when, pos) in self.teams[ATTACK].mod_seen.values() {
            if self.total - when > MOD_SEEN_MEMORY {
                continue;
            }
            let dist = sites.map(|p| d3(&p, &pos));
            let closest = usize::from(dist[1] < dist[0]);
            if dist[closest] <= MOD_SITE_R * 1.5 {
                reports[closest] += 1;
            }
        }
        let chance =
            (profile.plant_a_share + 0.16 * f64::from(reports[1] - reports[0])).clamp(0.1, 0.9);
        if self.rng.f() < chance {
            SPLIT_A
        } else {
            SPLIT_B
        }
    }
    pub(super) fn retake_support(&mut self) {
        if self.round_finished
            || self.bomb_planted == S_NONE
            || self.teams[DEFEND].call == LEAVE_BOMB
        {
            return;
        }
        let active = self.teams[DEFEND]
            .players
            .iter()
            .copied()
            .find(|&pi| self.players[pi].state == DEFUSING);
        let Some(defuser) = active.or_else(|| self.select_bomb_defuser(DEFEND)) else {
            return;
        };
        let bomb = self.bomb_local();
        if self.map_profile.is_some() && active.is_none() {
            let p = &self.players[defuser];
            let covered = self.teams[DEFEND].players.iter().any(|&i| {
                i != defuser
                    && self.players[i].alive()
                    && d3(&self.players[i].pos(), &bomb) < MOD_SITE_R
            });
            let safe = self.alive_count(ATTACK) == 0 || covered || self.tbe <= 12.0;
            if safe
                && p.enemy.is_none()
                && p.cand.is_none()
                && p.blind_timer <= 0.0
                && d3(&p.pos(), &bomb) < MOD_SITE_R
                && !p.tps.iter().any(|t| t.borrow().action == "defuseBomb")
            {
                self.p_set_state(defuser, MOVE_DEFUSE, -1.0);
                self.p_set_target(defuser, bomb, "defuseBomb", true, None, None);
                self.players[defuser].tcs = TC_PROCEEDING;
            }
        }
        if self.total - self.last_support[DEFEND] < 4.0 {
            return;
        }
        if d3(&self.players[defuser].pos(), &bomb) > MOD_SITE_R {
            return;
        }
        // A second defender with a clear throw can cover the player assigned to the C4.
        for pi in self.teams[DEFEND].players.clone() {
            let p = &self.players[pi];
            if pi == defuser
                || !p.alive()
                || !matches!(p.state, STAY | WAIT | MOVE)
                || p.blind_timer > 0.0
                || p.enemy.is_some()
                || p.cand.is_some()
                || d3(&p.pos(), &bomb) > MOD_SITE_R * 1.5
                || !has(&p.pd.current_items, "smokegrenade")
            {
                continue;
            }
            if !self.point_visible(&bomb, pi)
                || !self.check_grenade_possibility("smokegrenade", pi, bomb, false)
            {
                continue;
            }
            if self.try_throw("smokegrenade", pi, bomb, false, false) {
                self.last_support[DEFEND] = self.total;
                self.ev(
                    if self.map_profile.is_some() {
                        "team_retake"
                    } else {
                        "mirage_retake"
                    },
                    vec![
                        ("team", json!(self.teams[DEFEND].idx)),
                        ("actor", json!(self.players[pi].aid)),
                        ("defuser", json!(self.players[defuser].aid)),
                    ],
                );
                break;
            }
        }
    }
}
