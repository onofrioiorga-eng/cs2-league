//! Read-only league endpoints of cs-league-reads (league-reads/service.py, tourney_players.py).
//! The connection's main database is the derived standings cache; the league database is attached as `live`.
use crate::py::{self, Num};
use anyhow::Result;
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Map, Value};

const PLAYOFF: &[&str] = &["ROUND_OF_16", "QUARTER_FINAL", "SEMI_FINAL", "GRAND_FINAL"];
const TOTALS: &[&str] = &["maps", "rounds", "kills", "deaths", "damage", "rating_points", "rated_rounds"];

pub fn availability(db: &Connection, gid: &str) -> Result<Value> {
    let mut q = db.prepare_cached(
        "SELECT l.uid, m.status FROM live.cs_match_locks l
         LEFT JOIN live.cs_matches m ON m.id=l.mid AND m.gid=l.gid WHERE l.gid=?1")?;
    let mut rows = q.query([gid])?;
    let mut busy = Map::new();
    while let Some(r) = rows.next()? {
        let uid = match py::sql(r.get_ref(0)?) { Value::String(s) => s, v => v.to_string() };
        let status: Option<String> = r.get(1)?;
        let state = match status.as_deref() {
            Some("invite") => "invited",
            None | Some("finished") | Some("cancelled") => "unavailable",
            _ => "playing",
        };
        busy.insert(uid, json!(state));
    }
    Ok(json!({"busy": busy}))
}

pub fn events(db: &Connection, gid: &str) -> Result<Value> {
    let mut q = db.prepare_cached(
        "SELECT id,kind,start,status,json_extract(state,'$.name'),
         coalesce(json_array_length(state,'$.rounds'),0) FROM live.cs_tourneys
         WHERE gid IN (?1,?2) AND status IN ('running','finished') ORDER BY start DESC,id DESC LIMIT 80")?;
    let academy = format!("academy:{gid}");
    let mut rows = q.query([gid, academy.as_str()])?;
    let mut out = Vec::new();
    while let Some(r) = rows.next()? {
        let c: Vec<Value> = (0..6).map(|i| py::sql(r.get_ref(i).unwrap())).collect();
        let name = if py::truthy(&c[4]) { c[4].clone() } else { c[1].clone() };
        out.push(json!({"id": c[0], "name": name, "start": c[2], "status": c[3], "rounds": c[5]}));
    }
    Ok(Value::Array(out))
}

struct Row {
    head: Map<String, Value>, // uid, pid, name, team, tier, historic_tier
    series: i64,
    totals: Vec<Num>,
}

/// tourney_players.standings(..., cached_only=True); None = unknown event (404).
pub fn standings(db: &Connection, gid: &str, tid: i64, phase: &str, tiers: &Map<String, Value>) -> Result<Option<Value>> {
    let academy = format!("academy:{gid}");
    let event: Option<(String, Option<String>)> = db
        .query_row(
            "SELECT gid,state FROM live.cs_tourneys WHERE id=?1 AND gid IN (?2,?3) AND status IN ('running','finished')",
            rusqlite::params![tid, gid, academy],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let Some((gid, raw)) = event else { return Ok(None) };
    let raw = raw.filter(|s| !s.is_empty()).unwrap_or_else(|| "{}".into());
    let st: Value = serde_json::from_str(&raw)?;
    let empty = vec![];
    let teams = st.get("teams").and_then(Value::as_array).unwrap_or(&empty);
    let mut cached: Vec<(i64, Option<String>)> = Vec::new();
    {
        let mut q = db.prepare_cached(
            "SELECT m.mid,s.stats FROM live.cs_tourney_matches m
             LEFT JOIN main.cs_tourney_player_stats s ON s.mid=m.mid WHERE m.tid=?1 AND m.gid=?2")?;
        let mut rows = q.query(rusqlite::params![tid, gid])?;
        while let Some(r) = rows.next()? {
            let (mid, stats): (i64, Option<String>) = (r.get(0)?, r.get(1)?);
            match cached.iter_mut().find(|(m, _)| *m == mid) {
                Some(slot) => slot.1 = stats, // dict(): the last row of a key wins
                None => cached.push((mid, stats)),
            }
        }
    }
    let mut rows: Vec<((String, String), Row)> = Vec::new();
    let (mut series, mut covered) = (0i64, 0i64);
    for rnd in st.get("rounds").and_then(Value::as_array).unwrap_or(&empty) {
        for m in rnd["matches"].as_array().unwrap_or(&empty) {
            let playoff = m.get("stage").and_then(Value::as_str).map_or(false, |s| PLAYOFF.contains(&s));
            if (phase == "playoff" && !playoff) || (phase == "early" && playoff) {
                continue;
            }
            series += 1;
            let Some(mid) = m.get("mid").and_then(Value::as_i64) else { continue };
            let Some((_, stats)) = cached.iter().find(|(c, _)| *c == mid) else { continue };
            let Some(stats) = stats else { continue }; // cached_only: no backfill from cs_matches
            let parts: Value = serde_json::from_str(stats)?;
            let parts = parts.as_array().cloned().unwrap_or_default();
            if parts.is_empty() {
                continue;
            }
            covered += 1;
            for part in &parts {
                let side = part["side"].as_i64().unwrap_or(0);
                let ti = if side == 0 { &m["a"] } else { &m["b"] };
                let team = &teams[ti.as_u64().unwrap() as usize];
                let uid = team.get("uid").cloned().unwrap_or(Value::Null);
                let pid = part["pid"].as_str().unwrap_or("").to_string();
                if !py::truthy(&uid) || pid.starts_with("trainee-") {
                    continue;
                }
                let key = (uid.as_str().map(str::to_string).unwrap_or_else(|| uid.to_string()), pid.clone());
                if !rows.iter().any(|(k, _)| *k == key) {
                    let snapshot = team.get("card_tiers").and_then(|t| t.get(&pid)).cloned().unwrap_or(Value::Null);
                    let tier = if py::truthy(&snapshot) { snapshot.clone() } else { tiers.get(&pid).cloned().unwrap_or(Value::Null) };
                    let mut head = Map::new();
                    head.insert("uid".into(), uid.clone());
                    head.insert("pid".into(), json!(pid));
                    head.insert("name".into(), part["name"].clone());
                    head.insert("team".into(), team["name"].clone());
                    head.insert("tier".into(), tier);
                    head.insert("historic_tier".into(), json!(py::truthy(&snapshot)));
                    rows.push((key.clone(), Row { head, series: 0, totals: vec![Num::Int(0); TOTALS.len()] }));
                }
                let row = &mut rows.iter_mut().find(|(k, _)| *k == key).unwrap().1;
                row.series += 1;
                for (i, field) in TOTALS.iter().enumerate() {
                    let v = Num::from_json(&part[*field]).ok_or_else(|| anyhow::anyhow!("bad {field}"))?;
                    row.totals[i] = row.totals[i].add(v);
                }
            }
        }
    }
    let mut out = Vec::new();
    for (_, r) in rows {
        let [maps, rounds, kills, deaths, damage, points, rated] = r.totals[..] else { unreachable!() };
        let mut o = r.head;
        o.insert("series".into(), json!(r.series));
        o.insert("maps".into(), maps.json());
        o.insert("rounds".into(), rounds.json());
        o.insert("kills".into(), kills.json());
        o.insert("deaths".into(), deaths.json());
        let rating = if rated == rounds && !rated.is_zero() {
            py::float(py::round_n(points.f64() / (100.0 * rated.f64()), 2))
        } else {
            Value::Null
        };
        o.insert("rating".into(), rating);
        anyhow::ensure!(!rounds.is_zero(), "division by zero rounds"); // Python raises too
        o.insert("adr".into(), py::float(py::round_n(damage.f64() / rounds.f64(), 1)));
        o.insert("small".into(), json!(r.series < 2 || maps.f64() < 5.0));
        out.push(Value::Object(o));
    }
    Ok(Some(json!({"series": series, "covered": covered, "rows": out})))
}
