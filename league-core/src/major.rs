//! PGL Singapore Major board, read side (league-major/major_betting.py MajorBook.web_view).
use crate::py::{self, float};
use crate::quotes;
use anyhow::Result;
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::collections::HashMap;

pub const RAKE: f64 = 0.05;
pub const MIN_STAKE: i64 = 10_000;
pub const MAX_STAKE: i64 = 2_000_000;
pub const INITIAL: i64 = 10_000_000; // league.py INITIAL: wallet of a member without a wallet row
const FRESH: f64 = 180.0;

/// BetStore.odds: pool odds including the stake; None when nobody or only this side bet.
pub fn odds(total: i64, mine: i64) -> Value {
    if mine == 0 || total == mine {
        return Value::Null;
    }
    float(1.0 + ((total - mine) as f64 * (1.0 - RAKE)) / mine as f64)
}

fn num(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

/// major_betting.market_state
pub fn market_state(status: &str, start: &Value, seen: &Value, mid: &Value, locked: &Value, result: &Value, now: f64) -> &'static str {
    if py::truthy(result) {
        return if result.as_str() == Some("refund") { "refund" } else { "finished" };
    }
    if matches!(status, "cancelled" | "canceled" | "void") {
        return "refund";
    }
    if !py::truthy(mid) {
        return "tbd";
    }
    if status == "live" {
        return "live";
    }
    if py::truthy(locked) || now >= num(start) || status != "upcoming" {
        return "closed";
    }
    if now - num(seen) < FRESH { "open" } else { "stale" }
}

/// league.py LeagueStore._funds: (balance, held by open offers and wants)
pub fn funds(db: &Connection, gid: &str, uid: &str) -> Result<(i64, i64)> {
    let balance: Option<i64> = db
        .query_row("SELECT balance FROM league_wallet WHERE gid=?1 AND uid=?2", [gid, uid], |r| r.get(0))
        .optional()?;
    let offers: i64 = db.query_row(
        "SELECT coalesce(sum(amount),0) FROM league_offers WHERE gid=?1 AND buyer=?2 AND status='active'",
        [gid, uid], |r| r.get(0))?;
    let wants: i64 = db.query_row(
        "SELECT coalesce(sum(price),0) FROM league_wants WHERE gid=?1 AND buyer=?2 AND status='open'",
        [gid, uid], |r| r.get(0))?;
    Ok((balance.unwrap_or(INITIAL), offers + wants))
}

pub fn web_view(db: &Connection, gid: &str, uid: Option<&str>, now: f64, snapshot: &Value) -> Result<Value> {
    let mut pools: HashMap<i64, HashMap<i64, i64>> = HashMap::new();
    {
        let mut q = db.prepare_cached(
            "SELECT -tid,pick,sum(stake) FROM cs_sg26_tickets WHERE gid=?1 AND tid<0 GROUP BY tid,pick")?;
        let mut rows = q.query([gid])?;
        while let Some(r) = rows.next()? {
            pools.entry(r.get(0)?).or_default().insert(r.get(1)?, r.get(2)?);
        }
    }
    let mut fixtures: Vec<Map<String, Value>> = Vec::new();
    let mut q = db.prepare_cached(
        "SELECT f.stage,f.slot,f.title,f.start,f.format,f.status,f.score,f.seen,s.id,s.a,s.b,s.name_a,s.name_b,s.locked,s.result,
                coalesce(p.stake_a,0),coalesce(p.stake_b,0)
         FROM cs_sg26_schedule f LEFT JOIN cs_sg26_series s ON s.id=f.market_id
         LEFT JOIN cs_sg26_system_pool p ON p.market_id=s.id AND p.placed<f.start ORDER BY f.stage,f.start,f.slot")?;
    let mut rows = q.query([])?;
    while let Some(r) = rows.next()? {
        let c: Vec<Value> = (0..17).map(|i| py::sql(r.get_ref(i).unwrap())).collect();
        let (mid, status) = (&c[8], c[5].as_str().unwrap_or(""));
        let (stake_a, stake_b) = (c[15].as_i64().unwrap_or(0), c[16].as_i64().unwrap_or(0));
        let pool = mid.as_i64().and_then(|m| pools.get(&m));
        let get = |pick: i64| pool.and_then(|p| p.get(&pick)).copied().unwrap_or(0);
        let amounts = [get(0) + stake_a, get(1) + stake_b];
        let total = amounts[0] + amounts[1];
        let teams: Vec<Value> = if py::truthy(mid) {
            [(&c[9], &c[11], amounts[0], stake_a), (&c[10], &c[12], amounts[1], stake_b)]
                .iter()
                .map(|(k, n, amount, system)| {
                    json!({"key": k, "name": n, "amount": amount, "systemStake": system, "odds": odds(total, *amount)})
                })
                .collect()
        } else {
            vec![]
        };
        let state = market_state(status, &c[3], &c[7], mid, &c[13], &c[14], now);
        let mut f = Map::new();
        for (k, v) in [("stage", &c[0]), ("slot", &c[1]), ("title", &c[2]), ("start", &c[3]), ("format", &c[4]), ("id", mid)] {
            f.insert(k.into(), v.clone());
        }
        f.insert("teams".into(), Value::Array(teams));
        f.insert("seen".into(), c[7].clone());
        f.insert("state".into(), json!(state));
        f.insert("score".into(), c[6].clone());
        f.insert("winner".into(), c[14].clone());
        fixtures.push(f);
    }
    quotes::attach(&mut fixtures, snapshot, now);
    let mine = match uid {
        Some(uid) if !uid.is_empty() => {
            let (bal, held) = funds(db, gid, uid)?;
            let mut q = db.prepare_cached(
                "SELECT b.id,CASE b.pick WHEN 0 THEN s.name_a ELSE s.name_b END,b.stake,b.status,b.payout
                 FROM cs_sg26_tickets b JOIN cs_sg26_series s ON s.id=-b.tid WHERE b.gid=?1 AND b.uid=?2 ORDER BY b.id DESC")?;
            let mut rows = q.query([gid, uid])?;
            let mut tickets = Vec::new();
            while let Some(r) = rows.next()? {
                let c: Vec<Value> = (0..5).map(|i| py::sql(r.get_ref(i).unwrap())).collect();
                tickets.push(json!({"id": c[0], "team": c[1], "stake": c[2], "status": c[3], "payout": c[4]}));
            }
            json!({"uid": uid, "available": bal - held, "tickets": tickets})
        }
        _ => Value::Null,
    };
    Ok(json!({"fixtures": fixtures, "mine": mine, "minimum": MIN_STAKE, "maximum": MAX_STAKE, "rake": RAKE, "now": now}))
}
