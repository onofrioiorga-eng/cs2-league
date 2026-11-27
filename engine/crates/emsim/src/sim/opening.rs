//! Short, manager-selected opening prefixes. All destinations are ordinary nav targets.
use super::consts::*;
use super::core::{Manager, PI};
use super::util::d3;
use crate::V3;
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Copy, Clone, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Plan {
    Split,
    Mid,
    Anchors,
    BGroup,
    BSplit,
    FourMid,
    Spread,
    AHeavy,
    MidScreen,
    SiteHold,
}

#[derive(Copy, Clone, Deserialize)]
struct Route {
    lane: char,
    nodes: [usize; 5],
}

#[derive(Deserialize)]
struct Template {
    kind: Plan,
    seconds: [u8; 5],
    routes: [Route; 5],
    #[serde(default, rename = "allowRotation")]
    allow_rotation: bool,
    #[serde(default, rename = "approachNodes")]
    approach_nodes: Option<[usize; 5]>,
}

pub(super) struct Opening {
    template: Template,
    members: [PI; 5], // indexed by route, fixed for the round
    stage: [usize; 5],
    arrived: [Option<f64>; 5],
    wait_announced: bool,
    last_spot: Option<(i64, f64)>,
    rotated: Option<usize>,
    split: SplitMidround,
}

mod split_midround;
use split_midround::SplitMidround;

impl Manager {
    pub(super) fn opening_flex_available(&self, team: usize, pi: PI) -> bool {
        self.openings[team].as_ref().is_none_or(|o| {
            o.rotated.is_none() && o.members.iter().zip(o.template.routes)
                .any(|(&member, route)| member == pi && route.lane == 'M')
        })
    }

    pub(super) fn assign_opening_flex(&mut self, team: usize, pi: PI) {
        if let Some(o) = self.openings[team].as_mut() {
            o.rotated = o.members.iter().position(|&member| member == pi);
        }
    }

    pub(super) fn start_demo_opening(&mut self, t: usize) -> bool {
        let Some(tac) = self.teams[t].tac.as_ref() else {
            return false;
        };
        let Some(raw) = tac.get("demoOpening") else {
            return false;
        };
        if self.map_name != "mirage" || tac["teamSide"].as_u64() != Some(self.teams[t].side as u64)
        {
            return false;
        }
        let template: Template =
            serde_json::from_value(raw.clone()).expect("bundled opening template");
        let mut available = self.teams[t].players.clone();
        if available.len() != 5
            || (template.kind == Plan::BSplit
                && template
                    .approach_nodes
                    .is_none_or(|goals| goals.iter().any(|&n| n >= self.nav.n)))
            || template
                .routes
                .iter()
                .flat_map(|r| r.nodes)
                .any(|n| n >= self.nav.n)
        {
            return false;
        }
        let mut members = [0; 5];
        for (slot, route) in template.routes.iter().enumerate() {
            let first = self.nav.p[route.nodes[0]];
            let nearest = available
                .iter()
                .enumerate()
                .min_by(|(_, &a), (_, &b)| {
                    d3(&self.players[a].pos(), &first)
                        .total_cmp(&d3(&self.players[b].pos(), &first))
                })
                .unwrap()
                .0;
            members[slot] = available.remove(nearest);
        }
        let opening = Opening {
            template,
            members,
            stage: [0; 5],
            arrived: [None; 5],
            wait_announced: false,
            last_spot: None,
            rotated: None,
            split: SplitMidround::default(),
        };
        let assignments: Vec<_> = opening
            .members
            .iter()
            .zip(opening.template.routes)
            .map(|(&pi, r)| json!({"actor":self.players[pi].aid,"lane":r.lane,"nodes":r.nodes}))
            .collect();
        let name = match opening.template.kind {
            Plan::Split => "demo_split",
            Plan::Mid => "demo_mid",
            Plan::Anchors => "demo_anchors",
            Plan::BGroup => "demo_b_group",
            Plan::BSplit => "demo_b_split",
            Plan::FourMid => "demo_four_mid",
            Plan::Spread => "demo_spread",
            Plan::AHeavy => "demo_a_heavy",
            Plan::MidScreen => "demo_mid_screen",
            Plan::SiteHold => "demo_site_hold",
        };
        self.opening_call(
            t,
            name,
            json!({"routes":assignments,"seconds":opening.template.seconds}),
        );
        for (i, &pi) in opening.members.iter().enumerate() {
            self.opening_target(pi, opening.template.routes[i].nodes[0]);
        }
        self.openings[t] = Some(opening);
        true
    }

    fn opening_target(&mut self, pi: PI, node: usize) {
        self.p_set_target(pi, self.nav.p[node], "", true, None, None);
        self.players[pi].tcs = TC_PROCEEDING;
    }

    fn opening_call(&mut self, t: usize, call: &str, detail: Value) {
        self.ev(
            "call",
            vec![
                ("team", json!(self.teams[t].idx)),
                (
                    "side",
                    json!(if self.teams[t].side == ATTACK {
                        "T"
                    } else {
                        "CT"
                    }),
                ),
                ("call", json!(call)),
                ("opening", detail),
            ],
        );
    }

    pub(super) fn end_opening_for_objective(&mut self, t: usize) {
        self.openings[t] = None;
        self.opening_call(t, "demo_objective", Value::Null);
    }

    // Called only on a confirmed, team-local spot. Mid-map sightings have no site label.
    pub(super) fn opening_spot(&mut self, t: usize, reporter: PI, pos: V3) {
        self.split_report(t, reporter, "spot");
        let site = self.mod_site_of(pos);
        let near_site =
            matches!(site, S_A | S_B) && d3(&pos, &self.mod_site_pt(site)) <= MOD_SITE_R;
        let Some(o) = self.openings[t].as_mut() else {
            return;
        };
        let palace_contact = o.template.kind == Plan::Mid
            && site == S_A
            && o.members.iter().zip(o.template.routes).any(|(&pi, r)| {
                pi == reporter && r.lane == 'P' && d3(&self.nav.p[r.nodes[4]], &pos) <= MOD_SITE_R
            });
        if near_site || palace_contact {
            o.last_spot = Some((site, self.total));
        }
    }

    pub(super) fn update_demo_opening(&mut self, t: usize) {
        let mut o = self.openings[t].take().unwrap();
        if self.round_finished {
            return;
        }
        let now = self.total - self.freeze;
        if o.template.kind == Plan::BSplit && now + DT / 2.0 >= 15.0 {
            self.update_split_midround(t, o, now);
            return;
        }
        let last = o.template.seconds.len() - 1;
        for (i, &pi) in o.members.iter().enumerate() {
            if !self.players[pi].alive() || o.arrived[i].is_some() || o.rotated == Some(i) {
                continue;
            }
            let stage = o.stage[i];
            let route = &o.template.routes[i];
            if d3(&self.players[pi].pos(), &self.nav.p[route.nodes[stage]]) > ND {
                continue;
            }
            if stage == last {
                o.arrived[i] = Some(crate::py::round_n(now, 2));
            } else if now + DT / 2.0 >= f64::from(o.template.seconds[stage]) {
                o.stage[i] += 1;
                self.opening_target(pi, route.nodes[stage + 1]);
            }
        }
        let spot = o
            .last_spot
            .filter(|(_, at)| self.total - at <= MOD_SEEN_MEMORY)
            .map(|(s, _)| s);
        let live = |i: usize| self.players[o.members[i]].alive();
        let on_lane = |lane: char, ready: bool| {
            (0..5).any(|i| {
                live(i) && o.template.routes[i].lane == lane && (!ready || o.arrived[i].is_some())
            })
        };
        let ready = (0..5)
            .filter(|&i| live(i) && o.arrived[i].is_some())
            .count();
        let alive = (0..5).filter(|&i| live(i)).count();
        let nominal = f64::from(o.template.seconds[last]);
        let decision = match o.template.kind {
            Plan::Split if !on_lane('R', false) || !on_lane('P', false) => {
                Some(("demo_regroup", SPLIT_A))
            }
            Plan::Split
                if now >= nominal
                    && ready >= alive.min(3)
                    && on_lane('R', true)
                    && on_lane('P', true) =>
            {
                Some(("demo_together", ENGAGE_A))
            }
            Plan::Split if now >= nominal + 7.0 => Some(("demo_timeout", SPLIT_A)),
            Plan::Split => {
                if !o.wait_announced && (on_lane('R', true) || on_lane('P', true)) {
                    self.opening_call(t, "demo_wait", json!({"ready":ready}));
                    o.wait_announced = true;
                }
                None
            }
            Plan::Mid if now >= nominal && (ready >= alive.min(3) || now >= nominal + 5.0) => {
                let mid_under_pressure =
                    o.members.iter().zip(o.template.routes).any(|(&pi, route)| {
                        route.lane == 'M' && self.players[pi].pd.current_hp <= 70
                    });
                Some(if !on_lane('P', false) {
                    ("demo_wing_lost", SPLIT_B)
                } else if spot == Some(S_A) {
                    ("demo_mid_b", SPLIT_B)
                } else if mid_under_pressure && spot != Some(S_B) {
                    ("demo_mid_pressure", SPLIT_B)
                } else {
                    ("demo_mid_a", SPLIT_A)
                })
            }
            Plan::BGroup => {
                let missing_lane = !on_lane('B', false);
                let lanes_ready = on_lane('B', true);
                if missing_lane || alive < 3 || now >= nominal + 7.0 {
                    Some(("demo_regroup_b", SPLIT_B))
                } else if now >= nominal && ready >= 3 && lanes_ready {
                    Some(("demo_enter_b", ENGAGE_B))
                } else {
                    None
                }
            }
            Plan::FourMid | Plan::Spread if now >= nominal => {
                let wing = if o.template.kind == Plan::FourMid {
                    'A'
                } else {
                    'B'
                };
                let gathered = on_lane('M', true) && on_lane(wing, true);
                if (gathered && ready >= alive.min(3))
                    || !on_lane(wing, false)
                    || now >= nominal + 5.0
                {
                    let side_b = if o.template.kind == Plan::FourMid {
                        !on_lane('A', false) || spot == Some(S_A)
                    } else if !on_lane('B', false) {
                        false
                    } else if !on_lane('A', false) {
                        true
                    } else {
                        spot.map_or(on_lane('B', true) && !on_lane('A', true), |s| s == S_A)
                    };
                    Some(if side_b {
                        ("demo_select_b", SPLIT_B)
                    } else {
                        ("demo_select_a", SPLIT_A)
                    })
                } else {
                    None
                }
            }
            Plan::Anchors | Plan::AHeavy | Plan::MidScreen | Plan::SiteHold if now >= if self.teamplay { 30.0 } else { 20.0 } => {
                Some(("demo_hold", CHECK_OPP))
            }
            Plan::Anchors | Plan::AHeavy | Plan::MidScreen if !self.teamplay => {
                if let (None, Some(site)) = (o.rotated, spot) {
                    let anchor = if site == S_A { 'A' } else { 'B' };
                    let dest = o
                        .template
                        .routes
                        .iter()
                        .find(|r| r.lane == anchor)
                        .unwrap()
                        .nodes[last];
                    let distance =
                        |i: usize| d3(&self.players[o.members[i]].pos(), &self.nav.p[dest]);
                    let flex = (0..5)
                        .filter(|&i| {
                            o.template.routes[i].lane == 'M'
                                && live(i)
                                && self.players[o.members[i]].enemy.is_none()
                        })
                        .min_by(|&i, &j| distance(i).total_cmp(&distance(j)));
                    if let Some(flex) = flex {
                        self.opening_target(o.members[flex], dest);
                        self.opening_call(
                            t,
                            if site == S_A {
                                "demo_cover_a"
                            } else {
                                "demo_cover_b"
                            },
                            json!({"actor":self.players[o.members[flex]].aid,"node":dest}),
                        );
                        o.rotated = Some(flex);
                    }
                }
                None
            }
            _ => None,
        };
        if let Some((reason, call)) = decision {
            self.opening_call(
                t,
                reason,
                json!({"arrivals":o.arrived,"ready":ready,"alive":alive}),
            );
            self.proceed_team_call(t, call, 0.0, false);
        } else {
            self.openings[t] = Some(o);
        }
    }
}
