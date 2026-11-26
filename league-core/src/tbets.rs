//! 6190 `GET /cs-league/betting/{gid}`: the group's tournament betting board (betting.py BetStore.web_view),
//! with the market rules of tournaments.py (`_pairs`, `_round_label`, `_daily_pairings`) and the display
//! names of teams.py / tournaments.display_text.  Output is compared field by field with the Python view.
use crate::major::{funds, odds, MAX_STAKE, MIN_STAKE, RAKE};
use crate::py::{self, float};
use anyhow::Result;
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use unicode_normalization::UnicodeNormalization;

const MAX_ROUNDS: usize = 12;
const DAILY_FORMAT: &str = "daily_swiss_3w";
const DAILY_CAP: i64 = 64;
const CHAMP: &str = "CHAMP";

/// KINDS[kind]['name']
fn kind_name(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "daily" => "公开杯",
        "challenger" => "挑战赛",
        "elite" => "精英杯",
        "academy" => "青训杯",
        "qualifier" => "周赛预选赛",
        "weekly" => "周赛",
        "major" => "群 Major",
        "fixture" => "同档对阵",
        _ => return None,
    })
}

/// KINDS[kind].get('slots', 1)
fn slots(kind: &str) -> usize {
    if kind == "qualifier" { 2 } else { 1 }
}

fn stage_zh(stage: &str) -> Option<&'static str> {
    Some(match stage {
        "GROUP" => "小组赛",
        "ROUND_OF_64" => "64 强",
        "ROUND_OF_32" => "32 强",
        "ROUND_OF_16" => "16 强",
        "QUARTER_FINAL" => "八强",
        "SEMI_FINAL" => "半决赛",
        "GRAND_FINAL" => "决赛",
        _ => return None,
    })
}

fn int(v: &Value) -> i64 {
    v.as_i64().unwrap_or_else(|| v.as_f64().unwrap_or(0.0) as i64)
}
fn arr(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn seed(st: &Value, i: i64) -> f64 {
    st["teams"][i as usize]["seed"].as_f64().unwrap_or(0.0)
}
fn contains(list: &Value, x: i64) -> bool {
    arr(list).iter().any(|v| v.as_i64() == Some(x))
}

type Pair = (i64, i64, &'static str);

/// tournaments.daily_swiss_standings: team order of a daily Swiss state.
fn daily_standings(st: &Value) -> Vec<(i64, i64, i64)> {
    let sw = &st["swiss_state"];
    let three = st["format"].as_str() == Some(DAILY_FORMAT);
    let mut rows: Vec<(i64, i64, i64, f64, f64, f64)> = Vec::new(); // team, wins, losses, opponents, map_diff, seed
    for (key, rec) in sw["rec"].as_object().into_iter().flatten() {
        let team: i64 = key.parse().unwrap_or(0);
        let (w, l) = (int(&rec[0]), int(&rec[1]));
        let opp = arr(&sw["met"][key.as_str()]);
        let mut strength: f64 = opp.iter().map(|i| int(&sw["rec"][int(i).to_string()][0])).sum::<i64>() as f64;
        if !three && !opp.is_empty() {
            strength /= opp.len() as f64;
        }
        rows.push((team, w, l, strength, sw["map_diff"][key.as_str()].as_f64().unwrap_or(0.0), seed(st, team)));
    }
    rows.sort_by(|a, b| {
        let ka = (-a.1, if three { a.2 } else { 0 });
        let kb = (-b.1, if three { b.2 } else { 0 });
        ka.cmp(&kb)
            .then((-a.3).partial_cmp(&-b.3).unwrap())
            .then((-a.4).partial_cmp(&-b.4).unwrap())
            .then(a.5.partial_cmp(&b.5).unwrap())
    });
    rows.into_iter().map(|r| (r.0, r.1, r.2)).collect()
}

/// Python `min(seq, key=f)`: the first element with the smallest key.
fn py_min<T: Copy, K: PartialOrd>(seq: impl IntoIterator<Item = T>, f: impl Fn(T) -> K) -> Option<T> {
    let mut best: Option<(T, K)> = None;
    for x in seq {
        let k = f(x);
        if best.as_ref().map_or(true, |(_, bk)| k < *bk) {
            best = Some((x, k));
        }
    }
    best.map(|b| b.0)
}

/// tournaments._daily_pairings (games only; the bye is not part of a market)
fn daily_pairings(st: &Value) -> Vec<(i64, i64)> {
    let sw = &st["swiss_state"];
    let (rec, met) = (&sw["rec"], &sw["met"]);
    let three = st["format"].as_str() == Some(DAILY_FORMAT);
    let mut ordered: Vec<i64> = daily_standings(st).into_iter()
        .filter(|&(_, w, l)| !three || w.max(l) < 3).map(|r| r.0).collect();
    if ordered.len() % 2 == 1 {
        let byes = arr(&sw["byes"]);
        let count = |t: i64| byes.iter().filter(|v| v.as_i64() == Some(t)).count();
        let bye = py_min(ordered.iter().rev().copied(), count).unwrap();
        let pos = ordered.iter().position(|&x| x == bye).unwrap();
        ordered.remove(pos);
    }
    if arr(&st["rounds"]).is_empty() {
        let half = ordered.len() / 2;
        return ordered[..half].iter().copied().zip(ordered[half..].iter().rev().copied()).collect();
    }
    let wins = |t: i64| int(&rec[t.to_string()][0]);
    let gap = |a: i64, b: i64| (wins(a) - wins(b)).abs();
    let met_has = |a: i64, b: i64| contains(&met[a.to_string()], b);
    let mut games: Vec<(i64, i64)> = Vec::new();
    if three {
        let cost = |a: i64, b: i64| gap(a, b) * (DAILY_CAP + 1) + met_has(a, b) as i64;
        while !ordered.is_empty() {
            let a = ordered.remove(0);
            let b = py_min(ordered.iter().rev().copied(), |o| cost(a, o)).unwrap();
            let pos = ordered.iter().position(|&x| x == b).unwrap();
            ordered.remove(pos);
            games.push((a, b));
        }
        // repair avoidable repeats; as Python, the j loop goes on with the updated games[i]
        let mut improved = true;
        while improved {
            improved = false;
            for i in 0..games.len() {
                for j in i + 1..games.len() {
                    let ((a, b), (c, d)) = (games[i], games[j]);
                    let old = cost(a, b) + cost(c, d);
                    if old == 0 {
                        continue;
                    }
                    for (x, y) in [(c, d), (d, c)] {
                        if cost(a, x) + cost(b, y) < old {
                            games[i] = (a, x);
                            games[j] = (b, y);
                            improved = true;
                            break;
                        }
                    }
                }
            }
        }
        return games;
    }
    while !ordered.is_empty() {
        let a = ordered.remove(0);
        let possible: Vec<i64> = ordered.iter().copied().filter(|&b| !met_has(a, b)).collect();
        if !possible.is_empty() {
            let b = py_min(possible.iter().copied(), |i| (gap(a, i), -seed(st, i))).unwrap();
            let pos = ordered.iter().position(|&x| x == b).unwrap();
            ordered.remove(pos);
            games.push((a, b));
            continue;
        }
        let b = ordered.pop().unwrap();
        let mut repairs: Vec<(i64, usize, i64, i64)> = Vec::new();
        for (i, &(p, q)) in games.iter().enumerate() {
            for (x, y) in [(p, q), (q, p)] {
                if !met_has(a, x) && !met_has(b, y) {
                    repairs.push((gap(a, x) + gap(b, y) - gap(x, y), i, x, y));
                }
            }
        }
        let &(_, i, x, y) = repairs.iter().min().expect("no repair");
        games[i] = (a, x);
        games.push((b, y));
    }
    games
}

/// TourneyStore._pairs: [(a, b, stage)] of the next round, None when the phase is over.
fn pairs(st: &Value) -> Option<Vec<Pair>> {
    let ph = &st["phase"];
    let kind = st["kind"].as_str().unwrap_or("");
    match ph["type"].as_str()? {
        "pairs" => {
            if !arr(&st["rounds"]).is_empty() {
                return None;
            }
            let n = arr(&st["teams"]).len() as i64;
            Some((0..n).step_by(2).map(|a| (a, a + 1, "GROUP")).collect())
        }
        "se" => {
            let alive = arr(&ph["alive"]);
            if alive.len() <= slots(kind) {
                return None;
            }
            let mut stage = match alive.len() {
                2 => "GRAND_FINAL", 4 => "SEMI_FINAL", 8 => "QUARTER_FINAL",
                16 => "ROUND_OF_16", 32 => "ROUND_OF_32", 64 => "ROUND_OF_64", _ => "GROUP",
            };
            if kind == "qualifier" {
                stage = "GROUP";
            }
            Some(alive.iter().step_by(2).zip(alive.iter().skip(1).step_by(2))
                .filter_map(|(a, b)| Some((a.as_i64()?, b.as_i64()?, stage))).collect())
        }
        "gsl" => {
            let mut out = Vec::new();
            for g in arr(&ph["groups"]) {
                let t = |k: &str, i: usize| int(&g[k][i]);
                match int(&g["step"]) {
                    0 => { out.push((t("teams", 0), t("teams", 3), "GROUP")); out.push((t("teams", 1), t("teams", 2), "GROUP")); }
                    1 => { out.push((t("w", 0), t("w", 1), "GROUP")); out.push((t("l", 0), t("l", 1), "GROUP")); }
                    2 => out.push((t("dec", 0), t("dec", 1), "GROUP")),
                    _ => {}
                }
            }
            if out.is_empty() { None } else { Some(out) }
        }
        "swiss" => {
            let rec = ph["rec"].as_object()?;
            let active: Vec<i64> = rec.iter().filter(|(_, r)| int(&r[0]) < 3 && int(&r[1]) < 3)
                .map(|(k, _)| k.parse().unwrap_or(0)).collect();
            if active.is_empty() {
                return None;
            }
            let mut keys: Vec<(i64, i64)> = Vec::new();
            let mut buckets: HashMap<(i64, i64), Vec<i64>> = HashMap::new();
            for &i in &active {
                let r = &rec[&i.to_string()];
                let k = (int(&r[0]), int(&r[1]));
                if !buckets.contains_key(&k) {
                    keys.push(k);
                }
                buckets.entry(k).or_default().push(i);
            }
            keys.sort_by_key(|&(w, l)| (-w, l));
            let mut out = Vec::new();
            let mut carry: Vec<i64> = Vec::new();
            for k in keys {
                let mut b = buckets[&k].clone();
                b.sort_by(|x, y| seed(st, *x).partial_cmp(&seed(st, *y)).unwrap());
                let mut group: Vec<i64> = carry.drain(..).chain(b).collect();
                if group.len() % 2 == 1 {
                    carry = vec![group.pop().unwrap()];
                }
                let half = group.len() / 2;
                let top = group[..half].to_vec();
                let mut bottom: Vec<i64> = group[half..].iter().rev().copied().collect();
                for a in top {
                    let met = &ph["met"][a.to_string()];
                    let b = bottom.iter().copied().find(|&x| !contains(met, x)).unwrap_or(bottom[0]);
                    let pos = bottom.iter().position(|&x| x == b).unwrap();
                    bottom.remove(pos);
                    out.push((a, b, "GROUP"));
                }
            }
            Some(out)
        }
        "daily_swiss" => Some(daily_pairings(st).into_iter().map(|(a, b)| (a, b, "GROUP")).collect()),
        _ => None,
    }
}

/// TourneyStore._round_label
fn round_label(st: &Value, pairs: &[Pair]) -> String {
    let ph = &st["phase"];
    match ph["type"].as_str().unwrap_or("") {
        "pairs" => return "同档 BO3".into(),
        "gsl" => {
            return ["小组赛 首轮", "小组赛 胜者组/败者组", "小组赛 决胜局"][int(&ph["groups"][0]["step"]) as usize].into();
        }
        "swiss" | "daily_swiss" => return format!("瑞士轮 第 {} 轮", arr(&st["rounds"]).len() + 1),
        _ => {}
    }
    let alive = arr(&ph["alive"]).len();
    if st["kind"].as_str() == Some("qualifier") {
        return format!("预选赛 {} 进 {}", alive, alive / 2);
    }
    stage_zh(pairs[0].2).map(str::to_string).unwrap_or_else(|| format!("{alive} 强"))
}

/// BetStore.markets: open markets of a running tournament state.
pub fn markets(st: &Value) -> Vec<(String, String, Vec<i64>, String)> {
    let kind = st["kind"].as_str().unwrap_or("");
    if kind == "fixture" {
        return vec![];
    }
    let rounds = arr(&st["rounds"]);
    let mut out = Vec::new();
    let p = if py::truthy(&st["phase"]) && rounds.len() < MAX_ROUNDS { pairs(st) } else { None };
    if let Some(p) = p.filter(|p| !p.is_empty()) {
        let idx0: usize = rounds.iter().map(|r| arr(&r["matches"]).len()).sum();
        let label = round_label(st, &p);
        for (i, (a, b, _)) in p.iter().enumerate() {
            out.push((format!("S{}", idx0 + i), (idx0 + i + 1).to_string(), vec![*a, *b], label.clone()));
        }
    }
    if rounds.is_empty() && kind != "qualifier" {
        out.push((CHAMP.into(), "冠军".into(), (0..arr(&st["teams"]).len() as i64).collect(), "冠军盘".into()));
    }
    out
}

/// cp1252 code of a character of U+0080..U+009F's cp1252 decoding (the bytes 0x80..0x9F)
fn cp1252(c: char) -> Option<u8> {
    const T: [(u8, char); 27] = [(0x80, '\u{20ac}'), (0x82, '\u{201a}'), (0x83, '\u{192}'), (0x84, '\u{201e}'), (0x85, '\u{2026}'),
        (0x86, '\u{2020}'), (0x87, '\u{2021}'), (0x88, '\u{2c6}'), (0x89, '\u{2030}'), (0x8a, '\u{160}'), (0x8b, '\u{2039}'),
        (0x8c, '\u{152}'), (0x8e, '\u{17d}'), (0x91, '\u{2018}'), (0x92, '\u{2019}'), (0x93, '\u{201c}'), (0x94, '\u{201d}'),
        (0x95, '\u{2022}'), (0x96, '\u{2013}'), (0x97, '\u{2014}'), (0x98, '\u{2dc}'), (0x99, '\u{2122}'), (0x9a, '\u{161}'),
        (0x9b, '\u{203a}'), (0x9c, '\u{153}'), (0x9e, '\u{17e}'), (0x9f, '\u{178}')];
    T.iter().find(|(_, x)| *x == c).map(|(b, _)| *b)
}
/// `_CONT`: a UTF-8 continuation byte misread as Latin-1 or cp1252, as its byte
fn cont(c: char) -> Option<u8> {
    if ('\u{80}'..='\u{bf}').contains(&c) { Some(c as u32 as u8) } else { cp1252(c) }
}

/// tournaments.display_text (multiline=False): mojibake repair, control and bidi characters dropped, NFC.
pub fn display_text(value: &str) -> String {
    let cs: Vec<char> = value.chars().collect();
    let mut fixed = String::new();
    let mut i = 0;
    while i < cs.len() {
        let c = cs[i];
        let need = match c { '\u{c2}'..='\u{df}' => 1, '\u{e0}'..='\u{ef}' => 2, '\u{f0}'..='\u{f4}' => 3, _ => 0 };
        if need > 0 && i + need < cs.len() + 0 && cs.len() - i > need {
            let tail: Option<Vec<u8>> = cs[i + 1..=i + need].iter().map(|&x| cont(x)).collect();
            if let Some(tail) = tail {
                let mut raw = vec![c as u32 as u8];
                raw.extend(tail);
                match std::str::from_utf8(&raw) {
                    Ok(s) => fixed.push_str(s),
                    Err(_) => fixed.extend(&cs[i..=i + need]),
                }
                i += need + 1;
                continue;
            }
        }
        fixed.push(c);
        i += 1;
    }
    let text = fixed.replace("\r\n", "\n").replace('\r', "\n");
    let mut clean = String::new();
    for c in text.chars() {
        if matches!(c, '\n' | '\t' | '\u{2028}' | '\u{2029}') {
            clean.push(' ');
        } else if !c.is_control() && !matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' | '\u{feff}') {
            clean.push(c);
        }
    }
    clean.nfc().collect()
}

/// teams.display_name: custom team name, then QQ card, nickname, uid.
fn display_name(db: &Connection, gid: &str, uid: &str) -> Result<String> {
    let team: Option<Option<String>> = match db.query_row("SELECT name FROM league_teams WHERE gid=?1 AND uid=?2", [gid, uid], |r| r.get(0)).optional() {
        Ok(v) => v,
        Err(e) if e.to_string().contains("no such table") => None,
        Err(e) => return Err(e.into()),
    };
    if let Some(Some(t)) = team.filter(|t| t.as_deref().map_or(false, |s| !s.is_empty())) {
        return Ok(t);
    }
    let row: Option<(Option<String>, Option<String>)> = db
        .query_row("SELECT card,nickname FROM league_members WHERE gid=?1 AND uid=?2", [gid, uid], |r| Ok((r.get(0)?, r.get(1)?)))
        .optional()?;
    let name = match row {
        Some((card, nick)) => card.filter(|s| !s.is_empty()).or(nick).unwrap_or_default(),
        None => String::new(),
    };
    Ok(if name.is_empty() { uid.to_string() } else { name })
}

/// TourneyStore._name (main groups; the web board is never asked for an academy gid)
fn tourney_name(db: &Connection, gid: &str, uid: &str) -> Result<String> {
    let label = display_text(&display_name(db, gid, uid)?);
    let t = label.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c) || c == '\u{85}');
    Ok(if t.is_empty() { uid.to_string() } else { t.to_string() })
}

/// BetStore.web_view(db, gid, uid)
pub fn web_view(db: &Connection, gid: &str, uid: Option<&str>) -> Result<Value> {
    let mut events = Vec::new();
    let mut q = db.prepare("SELECT id,state,next_at FROM cs_tourneys WHERE gid=?1 AND status='running' AND kind<>'fixture' ORDER BY start,id")?;
    let rows: Vec<(i64, String, Value)> = q.query_map([gid], |r| Ok((r.get(0)?, r.get(1)?, py::sql(r.get_ref(2)?))))?.collect::<Result<_, _>>()?;
    for (tid, raw, due) in rows {
        let st: Value = serde_json::from_str(&raw)?;
        let mut pools: HashMap<String, Vec<(i64, i64)>> = HashMap::new();
        let mut pq = db.prepare("SELECT market,pick,sum(stake) FROM cs_bets WHERE tid=?1 AND status='open' GROUP BY market,pick")?;
        for r in pq.query_map([tid], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?, r.get::<_, i64>(2)?)))? {
            let (code, pick, stake) = r?;
            pools.entry(code).or_default().push((pick, stake));
        }
        let mut markets_out = Vec::new();
        for (code, no, picks, label) in markets(&st) {
            let pool = pools.get(&code).cloned().unwrap_or_default();
            let get = |i: i64| pool.iter().filter(|p| p.0 == i).map(|p| p.1).last().unwrap_or(0);
            let total: i64 = pool.iter().map(|p| p.1).sum();
            let options: Vec<Value> = picks.iter().map(|&i| json!({"id": i, "name": st["teams"][i as usize]["name"],
                "pool": get(i), "odds": odds(total, get(i))})).collect();
            markets_out.push(json!({"code": code, "no": no, "label": label, "pool": total, "options": options}));
        }
        events.push(json!({"id": tid, "name": st["name"], "due": due, "markets": markets_out}));
    }
    let mut upcoming = Vec::new();
    let mut uq = db.prepare("SELECT id,kind,start FROM cs_tourneys WHERE gid=?1 AND status='signup' AND kind<>'fixture' ORDER BY start,id LIMIT 3")?;
    for r in uq.query_map([gid], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?, py::sql(r.get_ref(2)?))))? {
        let (id, kind, start) = r?;
        upcoming.push(json!({"id": id, "name": kind_name(&kind).unwrap_or(""), "start": start}));
    }
    let mut ranking = Vec::new();
    let mut rq = db.prepare("SELECT uid,sum(payout-stake) AS net,count(*) FROM cs_bets WHERE gid=?1 AND status<>'open' GROUP BY uid ORDER BY net DESC,uid LIMIT 15")?;
    let rank_rows: Vec<(String, Value, i64)> = rq.query_map([gid], |r| Ok((r.get(0)?, py::sql(r.get_ref(1)?), r.get(2)?)))?.collect::<Result<_, _>>()?;
    for (u, net, n) in rank_rows {
        ranking.push(json!({"name": tourney_name(db, gid, &u)?, "net": net, "count": n}));
    }
    let mine = match uid {
        None => Value::Null,
        Some(uid) => {
            let (balance, held) = funds(db, gid, uid)?;
            let (net, count): (Value, i64) = db.query_row(
                "SELECT coalesce(sum(payout-stake),0),count(*) FROM cs_bets WHERE gid=?1 AND uid=?2 AND status<>'open'",
                [gid, uid], |r| Ok((py::sql(r.get_ref(0)?), r.get(1)?)))?;
            let fields = "id,tid,market,pick,stake,status,payout";
            let mut history: Vec<(i64, i64, String, i64, i64, String, Value)> = Vec::new();
            for sql in [format!("SELECT {fields} FROM cs_bets WHERE gid=?1 AND uid=?2 AND status='open' ORDER BY id DESC"),
                        format!("SELECT {fields} FROM cs_bets WHERE gid=?1 AND uid=?2 AND status<>'open' ORDER BY settled DESC,id DESC LIMIT 20")] {
                let mut hq = db.prepare(&sql)?;
                for r in hq.query_map([gid, uid], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?, py::sql(r.get_ref(6)?))))? {
                    history.push(r?);
                }
            }
            let mut teams: HashMap<i64, (String, Vec<Value>)> = HashMap::new();
            let mut tickets = Vec::new();
            for (bid, tid, market, pick, stake, status, payout) in history {
                if !teams.contains_key(&tid) {
                    let t: Option<(Option<String>, Option<String>)> = db.query_row(
                        "SELECT json_extract(state,'$.name'),json_extract(state,'$.teams') FROM cs_tourneys WHERE gid=?1 AND id=?2",
                        rusqlite::params![gid, tid], |r| Ok((r.get(0)?, r.get(1)?))).optional()?;
                    let entry = match t {
                        Some((name, list)) => {
                            let list: Value = serde_json::from_str(list.as_deref().filter(|s| !s.is_empty()).unwrap_or("[]"))?;
                            (name.filter(|s| !s.is_empty()).unwrap_or_else(|| format!("赛事 #{tid}")),
                             arr(&list).iter().map(|x| x["name"].clone()).collect())
                        }
                        None => (format!("赛事 #{tid}"), vec![]),
                    };
                    teams.insert(tid, entry);
                }
                let (event, names) = &teams[&tid];
                let pick_name = if pick >= 0 && (pick as usize) < names.len() { names[pick as usize].clone() } else { json!("队伍") };
                tickets.push(json!({"id": bid, "event": event, "market": market, "pick": pick_name, "stake": stake, "status": status, "payout": payout}));
            }
            json!({"uid": uid, "available": balance - held, "net": net, "count": count, "tickets": tickets})
        }
    };
    let mut out = Map::new();
    out.insert("events".into(), Value::Array(events));
    out.insert("upcoming".into(), Value::Array(upcoming));
    out.insert("ranking".into(), Value::Array(ranking));
    out.insert("mine".into(), mine);
    out.insert("minimum".into(), json!(MIN_STAKE));
    out.insert("maximum".into(), json!(MAX_STAKE));
    out.insert("rake".into(), float(RAKE));
    Ok(Value::Object(out))
}
