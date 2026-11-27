//! Hit resolution, round statistics, and kill events for the match simulation.
use super::consts::*;
use super::core::{Drop, Manager, PI};
use super::items::item;
use super::util::{has, remove_first};
use crate::{data, nav::FLT_MAX, py};
use serde_json::{json, Value};
use std::{cell::RefCell, rc::Rc};

struct Hit {
    weapon: String,
    damage: i64,
    armor_damage: i64,
    part: &'static str,
}

// The reference truncates both the reduced damage and the armor charge before
// deciding whether the remaining armor absorbs the whole charge.
fn armored(damage: i64, reduced: i64, armor: i64, carry_excess: bool) -> (i64, i64) {
    let charge = ((damage - reduced) as f64 * 0.5) as i64;
    if charge <= armor {
        (reduced, charge)
    } else {
        (
            if carry_excess {
                damage - 2 * armor
            } else {
                reduced
            },
            armor,
        )
    }
}

impl Manager {
    fn roll_hit(
        &mut self,
        who: PI,
        target: PI,
        distance: f64,
        angle: f64,
        special: &str,
    ) -> Option<Hit> {
        let shooter = &self.players[who];
        let pd = &shooter.pd;
        let tid = &self.players[target].pd;
        let weapon = if !special.is_empty() {
            special
        } else if !pd.current_weapon.is_empty() {
            &pd.current_weapon
        } else {
            &pd.current_pistol
        };
        let it = item(weapon)?;
        let mut scale = 1.0;
        let mut leg = (1.0 - angle) * 0.3;
        let mut head = pd.aim * angle;
        let mut hit = (pd.aim + angle) * 0.5;
        match it.typ.as_str() {
            data::PISTOL => {
                hit = (pd.pistol_mastery + hit) * 0.5;
                head = head * 0.12 * pd.pistol_mastery;
            }
            data::SCOPED => {
                hit = (pd.scoped_mastery + hit) * 0.5;
                head = head * 0.10 * pd.scoped_mastery;
                leg *= 0.2;
                if self.scoped_close > distance {
                    hit *= 0.15;
                }
            }
            _ => {
                head *= 0.22;
                if ND * 6.0 > distance {
                    hit *= 1.33;
                }
            }
        }
        if ND * it.effective_distance * 6.0 > distance {
            hit *= it.effective_accuracy;
        } else {
            hit *= it.dist_acc_drop;
            scale = it.dist_dmg_drop;
        }
        if self.alive_count(shooter.team) == 1 {
            hit = (pd.clutch_mastery + hit) * 0.5;
        }
        if self.tmod && moving(shooter.state) {
            hit *= 1.0 - MOD_MOVE_INACC * shooter.engage_cof * shooter.movement_speed;
        }
        if it.typ == data::GRENADE {
            hit = 2.0;
        }
        if self.rng.f() > hit {
            return None;
        }
        let part = if !special.is_empty() {
            "body"
        } else if leg > self.rng.f() {
            "leg"
        } else if head > self.rng.f() {
            "head"
        } else {
            "body"
        };
        let (damage, armor_damage) = if part == "head" {
            let d = self
                .rng
                .next(it.damage_head[0] as i64, it.damage_head[1] as i64);
            if tid.current_armor > 0 && has(&tid.current_items, "armor_helmet") {
                let reduced = self.rng.next(
                    it.damage_head_helmet[0] as i64,
                    it.damage_head_helmet[1] as i64,
                );
                armored(d, reduced, tid.current_armor, true)
            } else {
                (d, 0)
            }
        } else {
            let mut d = if weapon == "hegrenade" {
                let x = distance / (ND * it.effect_radius * 6.0);
                let mut t = (py::pow((1.0 + x).ln(), 1.5) / 2.0_f64.ln()).clamp(0.0, 1.0);
                if self.tmod {
                    t = 1.0 - t;
                }
                (it.damage[0] + (it.damage[1] - it.damage[0]) * t) as i64
            } else {
                (self.rng.next(it.damage[0] as i64, it.damage[1] as i64) as f64 * scale) as i64
            };
            if part == "leg" {
                d = (d as f64 * it.leg_cof) as i64;
            }
            if tid.current_armor > 0 && !it.ignores_armor {
                armored(
                    d,
                    (d as f64 * it.armor_cof) as i64,
                    tid.current_armor,
                    special.is_empty() || weapon == "hegrenade",
                )
            } else {
                (d, 0)
            }
        };
        Some(Hit {
            weapon: weapon.to_owned(),
            damage,
            armor_damage,
            part,
        })
    }

    pub fn perform_shooting(
        &mut self,
        who: PI,
        target: PI,
        distance: f64,
        angle: f64,
        special: &str,
    ) {
        self.apply_shot(Some(who), target, distance, angle, special)
    }

    pub(super) fn apply_shot(
        &mut self,
        who: Option<PI>,
        target: PI,
        distance: f64,
        angle: f64,
        special: &str,
    ) {
        if who.is_some() && special.is_empty() {
            self.shots += 1;
        }
        if self.players[target].pd.current_hp <= 0 {
            return;
        }
        let hit = if let Some(w) = who {
            let Some(hit) = self.roll_hit(w, target, distance, angle, special) else {
                return;
            };
            hit
        } else {
            let radius = BOMB_EXP_R * ND;
            if distance > radius {
                return;
            }
            let base = ((1.0 - distance / radius) * 200.0) as i64;
            let armor = self.players[target].pd.current_armor;
            let (damage, armor_damage) = if armor > 0 {
                armored(base, (base as f64 * 0.5) as i64, armor, true)
            } else {
                (base, 0)
            };
            Hit {
                weapon: "planted_c4".into(),
                damage,
                armor_damage,
                part: "body",
            }
        };
        if hit.damage <= 0 {
            return;
        }
        let attacker = who
            .map(|w| self.players[w].pd.id.clone())
            .unwrap_or_default();
        let actor = json!(who.map(|w| &self.players[w].aid));
        let enemy = who.is_some_and(|w| self.players[w].team != self.players[target].team);
        let pd = &mut self.players[target].pd;
        let damage = hit.damage.min(pd.current_hp);
        let armor_damage = hit.armor_damage.min(pd.current_armor);
        pd.current_hp -= damage;
        pd.current_armor -= armor_damage;
        if armor_damage > 0 && pd.current_armor <= 0 {
            remove_first(&mut pd.current_items, "armor_helmet");
        }
        let mut fields = vec![
            ("actor", actor),
            ("target", json!(self.players[target].aid)),
            ("dmg", json!(damage)),
            ("weapon", json!(hit.weapon)),
            ("part", json!(hit.part)),
        ];
        if !enemy {
            fields.push(("friendly", json!(who.is_some())));
        }
        self.ev("damage", fields);
        if enemy && damage > 0 { self.split_took_damage(target); }
        let pd = &mut self.players[target].pd;
        let entry = pd.damage_map.entry(attacker).or_insert((0, self.total));
        entry.0 += damage + armor_damage;
        entry.1 = self.total;
        if pd.current_hp <= 0 {
            self.record_kill(who, target, &hit.weapon, hit.part == "head");
        }
    }

    fn record_kill(&mut self, who: Option<PI>, target: PI, weapon: &str, headshot: bool) {
        let t = self.players[target].team;
        let pos = self.players[target].pos();
        let pd = &mut self.players[target].pd;
        pd.current_hp = 0;
        pd.current_armor = 0;
        if !pd.current_weapon.is_empty() {
            self.drops.push(Rc::new(RefCell::new(Drop {
                iid: pd.current_weapon.clone(),
                pos,
                active: true,
            })));
        }
        if has(&pd.current_items, "defuser") {
            self.drops.push(Rc::new(RefCell::new(Drop {
                iid: "defuser".into(),
                pos,
                active: true,
            })));
        }
        let enemy_kill = who.is_some_and(|w| self.players[w].team != t);
        let kill_item = if who.is_some() {
            item(weapon)
                .and_then(|it| it.custom_kill_item.as_deref())
                .unwrap_or(weapon)
        } else {
            weapon
        };
        if let Some(w) = who.filter(|_| enemy_kill) {
            self.players[w].kills_round += 1;
            self.players[w].pd.current_money += item(kill_item).map_or(0, |it| it.bonus);
        }
        let flashed = who.is_some_and(|w| self.players[w].blind_timer > 0.0);
        let previous = self.players[target].state;
        self.p_set_state(target, DEAD, -1.0);
        let victim = json!(self.players[target].aid);
        if previous == PLANTING {
            self.ev("plant_interrupted", vec![("actor", victim.clone())]);
            self.ptc(t, RETURN_BOMB, 0.0, true);
        } else if previous == DEFUSING {
            self.ev("defuse_interrupted", vec![("actor", victim.clone())]);
            let call = if self.select_bomb_defuser(t).is_some() {
                DEFUSE_BOMB
            } else {
                LEAVE_BOMB
            };
            self.ptc(t, call, 0.0, true);
        }
        let killer_id = who.map_or("", |w| &self.players[w].pd.id);
        let target_p = &self.players[target];
        let mut assist = None;
        let mut best = -1;
        for (id, &(damage, time)) in &target_p.pd.damage_map {
            if id.is_empty() || id == killer_id {
                continue;
            }
            if damage > best && (damage >= 50 || (damage >= 27 && self.total - time <= 2.0)) {
                best = damage;
                assist = Some(id.as_str());
            }
        }
        let aid = |id: Option<&str>| -> Value {
            json!(id
                .filter(|id| !id.is_empty())
                .and_then(|id| self.players.iter().find(|q| q.pd.id == id))
                .map(|p| &p.aid))
        };
        let assist = aid(assist);
        let flash_assist = aid(who.and_then(|w| {
            let by = &target_p.blinded_by;
            (target_p.blind_timer > 0.0
                && by != killer_id
                && self.teams[self.players[w].team]
                    .players
                    .iter()
                    .any(|&q| self.players[q].pd.id == *by))
            .then_some(by.as_str())
        }));
        let first = !self.round_finished && !self.first_kill;
        self.first_kill |= first;
        self.ev(
            "kill",
            vec![
                ("actor", json!(who.map(|w| &self.players[w].aid))),
                ("target", victim),
                ("weapon", json!(kill_item)),
                ("headshot", json!(headshot)),
                ("assist", assist),
                ("flash", json!(flashed)),
                ("flash_assist", flash_assist),
                ("wallbang", json!(false)),
                ("teamkill", json!(who.is_some() && !enemy_kill)),
                ("first", json!(first)),
            ],
        );
        if self.players[target].carrying {
            self.drop_objective(target);
            self.ptc(t, RETURN_BOMB, 0.0, false);
        }
        self.after_kill(who, target);
    }

    fn holding_at_kill(&self, team: usize) -> bool {
        matches!(
            self.teams[team].call,
            OCCUPY | OCCUPY_RANDOM | STAY_ON_POS | CHECK_OPP
        ) || (self.tmod && matches!(self.teams[team].call, PUSH | CHECK_ENEMY))
    }

    fn after_kill(&mut self, who: Option<PI>, target: PI) {
        let t = self.players[target].team;
        let opp = self.teams[t].opp;
        let pos = self.players[target].pos();
        let ct_died = self.teams[t].side == DEFEND;
        if self.mod_ctrot && ct_died && !self.round_finished {
            self.mod_ctrot_death
                .insert(self.mod_site_of(pos), self.total);
            self.mod_ctrot_check();
        }
        let split = |site| if site == S_A { SPLIT_A } else { SPLIT_B };
        let kill_rule = self.tmod && self.mod_on.contains("ctkill");
        if ct_died && self.holding_at_kill(t) && !self.teamplay {
            let engage = matches!(self.teams[opp].call, ENGAGE_A | ENGAGE_B);
            let site = if !engage {
                None
            } else if kill_rule {
                self.mod_ctkill_site(t, target)
            } else {
                Some(if self.teams[opp].call == ENGAGE_A {
                    S_A
                } else {
                    S_B
                })
            };
            if let Some(site) = site {
                self.ptc(t, split(site), 0.0, false);
            } else {
                let site = self.mod_site_of(pos);
                for q in self.teams[t].players.clone() {
                    if !self.players[q].alive() {
                        continue;
                    }
                    let qp = self.players[q].pos();
                    if !self
                        .closest_tp(ATTACK, &qp, PLANTSITE, S_ANY)
                        .is_some_and(|p| p.site != site)
                    {
                        continue;
                    }
                    if self.rng.f() <= 0.4 && self.players[q].tcs != TC_PROCEEDING {
                        let points = self.closest_tps(DEFEND, &qp, ONPLANT, FLT_MAX, site);
                        if points.is_empty() {
                            continue;
                        }
                        let p = &points[self.rng.next(0, points.len() as i64) as usize];
                        let nodes = self.nav.nearest_nodes(&p.p, 2.5 * ND);
                        let n = self.rnd_node(&nodes);
                        self.p_set_target(q, self.nav.p[n], "", true, None, None);
                        self.players[q].tcs = TC_PROCEEDING;
                    }
                }
            }
        }
        if self.alive_count(t) == 0 {
            if ct_died {
                self.do_round_finished(if self.bomb_planted == S_NONE {
                    R_ATT_KILLED
                } else {
                    R_ATT_KILLED_PLANTED
                });
            } else if self.bomb_planted == S_NONE {
                self.do_round_finished(R_DEF_KILLED);
            } else if self.teams[opp].call != DEFUSE_BOMB && !self.team_has_active_defuser(opp) {
                if self.select_bomb_defuser(opp).is_some() {
                    self.ptc(opp, DEFUSE_BOMB, 0.0, false);
                } else if self.teams[opp].call != LEAVE_BOMB {
                    self.ptc(opp, LEAVE_BOMB, 0.0, false);
                }
            }
        } else if !ct_died && !self.teamplay
            && who.is_some_and(|w| self.players[w].team == opp)
            && self.holding_at_kill(opp)
            && matches!(self.teams[t].call, ENGAGE_A | ENGAGE_B)
        {
            let site = if kill_rule {
                self.mod_ctkill_site(opp, target)
            } else {
                Some(if self.teams[t].call == ENGAGE_A {
                    S_A
                } else {
                    S_B
                })
            };
            if let Some(site) = site {
                self.ptc(opp, split(site), 0.0, false);
            }
        }
    }
}
