//! The BO3 match loop (MatchStore._tick of matches.py), owned by league-core.
//!
//! league-core picks the due matches, decides which 3D rounds are ready, runs their simulations in
//! parallel worker processes and owns every write transaction.  The state transitions and settlement
//! are the plugin's Python code, run by the workers on league-core's transaction (see worker.rs).
//! Workers are per engine version; they can be restarted between two ticks (new code) without stopping
//! any match, and league-core itself restarts with the deadline shift of maintenance.py.
use crate::worker::{Spec, Worker};
use anyhow::{Context, Result};
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::{mpsc, Mutex};
use std::time::Duration;

pub const HEARTBEAT: &str = "match-heartbeat";
pub const ALIVE: &str = "league-core-alive";
pub const RELOAD: &str = "league-core-reload";
/// Written every second by the AstrBot plugin (web pages and QQ commands of the managers).
pub const ASTRBOT_ALIVE: &str = "astrbot-alive";
/// Written by `league-core tourney-loop` every tick; the plugin's run_tourneys stands by while it is fresh.
pub const TOURNEY_ALIVE: &str = "league-core-tourney-alive";
const TOURNEY: &str = "_tourney";
const MIN_GAP: f64 = 3.0;
const CONTROL: &str = "_control";

pub struct Config {
    pub db: PathBuf,
    pub state: PathBuf,
    pub python: String,
    pub script: PathBuf,
    pub plugin_root: PathBuf,
    /// engine version -> plugin root holding that version's code (stage 4: keep old code for old matches)
    pub roots: HashMap<String, PathBuf>,
    pub sim_workers: usize,
    pub call_timeout: Duration,
    /// Pause the loop while AstrBot's heartbeat is older than this (managers cannot act); on its return
    /// shift the deadlines by the pause.  None: never pause (tests of the loop alone).
    pub astrbot_grace: Option<f64>,
    /// environment for every worker (the long-lived round runner of stage 4)
    pub worker_env: Vec<(String, String)>,
}

struct Pool {
    control: Option<Worker>,
    sims: Vec<Option<Worker>>,
}

pub struct MatchLoop {
    cfg: Config,
    conn: Connection,
    pools: HashMap<String, Pool>,
    emsim: String,
    pub stats: HashMap<&'static str, u64>,
    /// AstrBot's last heartbeat when the loop paused
    paused_since: Option<f64>,
    warned_no_astrbot: bool,
    /// per-call durations (ms) since the last timing report
    pub timing: Timing,
}

/// Durations of the loop's work, reported once a minute (log only; nothing depends on it).
pub struct Timing {
    since: std::time::Instant,
    tick: Vec<f64>,
    advance: Vec<f64>,
    commit: Vec<f64>,
    sim: Vec<f64>,
}

impl Timing {
    fn new() -> Timing {
        Timing { since: std::time::Instant::now(), tick: vec![], advance: vec![], commit: vec![], sim: vec![] }
    }
    /// One log line per `every` when there was work: count / mean / p95 / max in ms of each kind.
    pub fn report(&mut self, every: Duration) -> Option<String> {
        if self.since.elapsed() < every {
            return None;
        }
        let busy = !(self.advance.is_empty() && self.commit.is_empty() && self.sim.is_empty());
        let fmt = |name: &str, v: &mut Vec<f64>| {
            if v.is_empty() { return format!("{name} 0"); }
            v.sort_by(|a, b| a.partial_cmp(b).unwrap());
            let mean = v.iter().sum::<f64>() / v.len() as f64;
            let p95 = v[((v.len() as f64 * 0.95) as usize).min(v.len() - 1)];
            format!("{name} {} mean {mean:.1} p95 {p95:.1} max {:.1}", v.len(), v[v.len() - 1])
        };
        let line = format!("{} | {} | {} | {}", fmt("tick", &mut self.tick), fmt("advance", &mut self.advance),
                           fmt("commit", &mut self.commit), fmt("sim", &mut self.sim));
        *self = Timing::new();
        busy.then_some(line)
    }
}

struct Job {
    gid: String,
    mid: i64,
    engine: String,
    source: String,
}

fn ensure<'a>(pools: &'a mut HashMap<String, Pool>, stats: &mut HashMap<&'static str, u64>, sims: usize,
              spec: Spec, slot: Option<usize>) -> Result<&'a mut Worker> {
    let n = sims.max(1);
    let pool = pools.entry(spec.engine.clone()).or_insert_with(|| Pool { control: None, sims: (0..n).map(|_| None).collect() });
    let cell = match slot { None => &mut pool.control, Some(i) => &mut pool.sims[i] };
    if cell.is_none() {
        *cell = Some(Worker::spawn(spec)?);
        *stats.entry("worker_spawns").or_default() += 1;
    }
    Ok(cell.as_mut().unwrap())
}

fn f(v: &Value) -> Option<f64> {
    v.as_f64()
}

/// matches._round_ready
fn round_ready(s: &Value, now: f64) -> bool {
    let pause = s.get("pause_until").and_then(f).unwrap_or(0.0);
    let deadline = s.get("deadline").and_then(f);
    let all = (0..2).all(|i| crate::py::truthy(&s["ready"][i]) || crate::py::truthy(&s["auto"][i]));
    now >= pause && (deadline.map_or(false, |d| now >= d) || all)
}

pub fn write_atomic(path: &Path, text: &str) {
    let tmp = path.with_extension(format!("{}.tmp", std::process::id()));
    if std::fs::write(&tmp, text).and_then(|_| std::fs::rename(&tmp, path)).is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
}

impl MatchLoop {
    pub fn new(cfg: Config) -> Result<MatchLoop> {
        let conn = Connection::open(&cfg.db).with_context(|| format!("opening {:?}", cfg.db))?;
        conn.busy_timeout(Duration::from_secs(15))?; // as the plugin's LeagueStore.connect
        let mut ml = MatchLoop { cfg, conn, pools: HashMap::new(), emsim: String::new(), stats: HashMap::new(),
                                paused_since: None, warned_no_astrbot: false, timing: Timing::new() };
        let hello = ml.worker(CONTROL, None)?.call(&json!({"op": "hello"}), None, Duration::from_secs(60))?;
        ml.emsim = hello["emsim"].as_str().unwrap_or("emsim-1.0").to_string();
        Ok(ml)
    }

    fn spec(&self, engine: &str) -> Spec {
        Spec {
            python: self.cfg.python.clone(),
            script: self.cfg.script.clone(),
            plugin_root: self.cfg.roots.get(engine).cloned().unwrap_or_else(|| self.cfg.plugin_root.clone()),
            state: self.cfg.state.clone(),
            engine: engine.to_string(),
            env: self.cfg.worker_env.clone(),
        }
    }

    /// The control worker of an engine (slot None) or one of its simulation workers.
    fn worker(&mut self, engine: &str, slot: Option<usize>) -> Result<&mut Worker> {
        let spec = self.spec(engine);
        ensure(&mut self.pools, &mut self.stats, self.cfg.sim_workers, spec, slot)
    }

    fn drop_worker(&mut self, engine: &str, slot: Option<usize>) {
        if let Some(pool) = self.pools.get_mut(engine) {
            match slot { None => pool.control = None, Some(i) => pool.sims[i] = None }
        }
    }

    /// Restart every worker (new plugin code) between two ticks.
    /// Runner statistics of the workers (served / spawned / restarts), from their hello.
    pub fn runner_stats(&mut self) -> Value {
        let mut out = serde_json::Map::new();
        let keys: Vec<(String, usize)> = self.pools.iter().flat_map(|(k, p)| (0..p.sims.len()).map(move |i| (k.clone(), i))).collect();
        for (engine, slot) in keys {
            if let Some(Some(w)) = self.pools.get_mut(&engine).map(|p| p.sims[slot].as_mut()) {
                if let Ok(h) = w.call(&json!({"op": "hello"}), None, Duration::from_secs(10)) {
                    out.insert(format!("{engine}#{slot}"), h["runner_stats"].clone());
                }
            }
        }
        Value::Object(out)
    }

    pub fn reload(&mut self) {
        self.pools.clear();
        *self.stats.entry("reloads").or_default() += 1;
        tracing::info!("workers reloaded");
    }

    /// One transaction on league-core's connection with a control worker issuing the statements.
    fn in_tx(&mut self, engine: &str, req: Value) -> Result<Value> {
        self.conn.execute_batch("BEGIN IMMEDIATE")?;
        let timeout = self.cfg.call_timeout;
        let spec = self.spec(engine);
        // disjoint fields: the worker pool is borrowed mutably, the connection shared
        let result = ensure(&mut self.pools, &mut self.stats, self.cfg.sim_workers, spec, None)
            .and_then(|w| w.call(&req, Some(&self.conn), timeout));
        match result {
            Ok(v) => {
                self.conn.execute_batch("COMMIT")?;
                Ok(v)
            }
            Err(e) => {
                let _ = self.conn.execute_batch("ROLLBACK");
                if crate::worker::is_worker_error(&e).is_none() {
                    self.drop_worker(engine, None); // protocol failure, crash or timeout: fresh worker next time
                }
                Err(e)
            }
        }
    }

    fn last_alive(&self) -> Result<Option<f64>> {
        if let Some(v) = std::fs::read_to_string(self.cfg.state.join(HEARTBEAT)).ok().and_then(|t| t.trim().parse::<f64>().ok()) {
            if v > 0.0 {
                return Ok(Some(v));
            }
        }
        Ok(self.conn.query_row("SELECT max(updated) FROM cs_matches", [], |r| r.get::<_, Option<f64>>(0))?)
    }

    /// Start after a stop: shift every still-pending deadline by the downtime.  Returns (gap, shifted).
    pub fn resume(&mut self, now: f64) -> Result<(f64, i64)> {
        let last = self.last_alive()?;
        let gap = last.map_or(0.0, |l| now - l);
        let mut shifted = 0;
        if gap >= MIN_GAP {
            shifted = self.in_tx(CONTROL, json!({"op": "resume", "last": last.unwrap(), "gap": gap}))?.as_i64().unwrap_or(0);
        }
        self.beat(now);
        Ok((gap, shifted))
    }

    pub fn beat(&self, now: f64) {
        let text = format!("{now:?}");
        write_atomic(&self.cfg.state.join(HEARTBEAT), &text);
        write_atomic(&self.cfg.state.join(ALIVE), &text);
    }

    /// false while the loop must wait for AstrBot; shifts the deadlines when AstrBot is back.
    fn astrbot_gate(&mut self, now: f64) -> Result<bool> {
        let Some(grace) = self.cfg.astrbot_grace else { return Ok(true) };
        let beat = std::fs::read_to_string(self.cfg.state.join(ASTRBOT_ALIVE)).ok().and_then(|t| t.trim().parse::<f64>().ok());
        let Some(beat) = beat else {
            if !self.warned_no_astrbot {
                tracing::warn!("{ASTRBOT_ALIVE} missing: the plugin does not write it yet, running without the pause");
                self.warned_no_astrbot = true;
            }
            return Ok(true);
        };
        let fresh = now - beat < grace;
        match (fresh, self.paused_since) {
            (false, None) => {
                tracing::warn!("AstrBot heartbeat {:.1} s old: managers cannot act, match loop paused", now - beat);
                self.paused_since = Some(beat);
                *self.stats.entry("pauses").or_default() += 1;
                Ok(false)
            }
            (false, Some(_)) => Ok(false),
            (true, Some(since)) => {
                let gap = now - since;
                let shifted = self.in_tx(CONTROL, json!({"op": "resume", "last": since, "gap": gap}))?;
                tracing::info!("AstrBot back after {gap:.1} s: {shifted} matches' deadlines shifted, loop resumed");
                self.paused_since = None;
                Ok(true)
            }
            (true, None) => Ok(true),
        }
    }

    /// TourneyStore.tick at clock `now` (session mode: the plugin's own short transactions run as written on
    /// league-core's connection).  While AstrBot is down the tick is skipped: no publication nobody can see or
    /// bet around, as when the plugin itself is down.  Returns the worker's {notes, busy}, or null when skipped.
    pub fn tourney_tick(&mut self, now: f64, sync: bool, timeout: Duration) -> Result<Value> {
        if let Some(grace) = self.cfg.astrbot_grace {
            let beat = std::fs::read_to_string(self.cfg.state.join(ASTRBOT_ALIVE)).ok().and_then(|t| t.trim().parse::<f64>().ok());
            if beat.map_or(false, |b| now - b >= grace) {
                if self.paused_since.is_none() {
                    tracing::warn!("AstrBot heartbeat stale: tournament tick paused");
                    self.paused_since = beat;
                }
                write_atomic(&self.cfg.state.join(TOURNEY_ALIVE), &format!("{now:?}"));
                return Ok(Value::Null);
            }
            if self.paused_since.take().is_some() {
                tracing::info!("AstrBot back: tournament tick resumed");
            }
        }
        let r = self.in_session(TOURNEY, json!({"op": "tourney_tick", "now": now, "sync": sync}), timeout);
        write_atomic(&self.cfg.state.join(TOURNEY_ALIVE), &format!("{now:?}"));
        r
    }

    pub fn tourney_idle(&mut self) -> Result<Value> {
        self.in_session(TOURNEY, json!({"op": "tourney_idle"}), Duration::from_secs(30))
    }

    /// A worker request without an outer transaction; anything the worker leaves open is rolled back.
    fn in_session(&mut self, engine: &str, req: Value, timeout: Duration) -> Result<Value> {
        let spec = self.spec(engine);
        let result = ensure(&mut self.pools, &mut self.stats, self.cfg.sim_workers, spec, None)
            .and_then(|w| w.call(&req, Some(&self.conn), timeout));
        if !self.conn.is_autocommit() {
            tracing::warn!("{engine}: transaction left open by the worker, rolled back");
            let _ = self.conn.execute_batch("ROLLBACK");
        }
        if let Err(e) = &result {
            if crate::worker::is_worker_error(e).is_none() {
                self.drop_worker(engine, None);
            }
        }
        result
    }

    /// MatchStore._tick at clock `now`.  Errors of single matches are logged and counted, as the plugin does.
    /// The loop's write connection (replay tests install their step markers on it).
    pub fn conn(&self) -> &Connection {
        &self.conn
    }

    pub fn tick(&mut self, now: f64) -> Result<u64> {
        let started = std::time::Instant::now();
        let r = self.tick_inner(now);
        self.timing.tick.push(started.elapsed().as_secs_f64() * 1000.0);
        r
    }

    fn tick_inner(&mut self, now: f64) -> Result<u64> {
        if self.cfg.state.join(RELOAD).exists() {
            let _ = std::fs::remove_file(self.cfg.state.join(RELOAD));
            self.reload();
        }
        if !self.astrbot_gate(now)? {
            self.beat(now); // still alive: AstrBot keeps standing by
            return Ok(0);
        }
        let ids: Vec<(String, i64, String, Option<String>)> = {
            let mut q = self.conn.prepare_cached(
                "SELECT gid,id,status,json_extract(summary,'$.engine') FROM cs_matches WHERE status NOT IN ('finished','cancelled')
                 AND (status != 'playback' OR COALESCE(json_extract(summary,'$.deadline'),0) <= ?1)")?;
            let v = q.query_map([now], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?
                .collect::<rusqlite::Result<_>>()?;
            v
        };
        let mut errors = 0u64;
        let mut jobs: Vec<Job> = Vec::new();
        let batch = 2 * self.cfg.sim_workers.max(1);
        for (gid, mid, status, engine) in ids {
            if jobs.len() >= batch {
                errors += self.play_ready(std::mem::take(&mut jobs), now);
            }
            let mut engine = engine.unwrap_or_else(|| "3.0.0".into());
            if status == "prep" {
                let row: Option<String> = self.conn
                    .query_row("SELECT state FROM cs_matches WHERE id=?1 AND gid=?2 AND status='prep'", rusqlite::params![mid, gid], |r| r.get(0))
                    .optional()?;
                let Some(source) = row else { continue };
                let s: Value = match serde_json::from_str(&source) {
                    Ok(v) => v,
                    Err(e) => { tracing::error!("match {mid}: state is not JSON: {e}"); errors += 1; continue }
                };
                engine = s.get("engine").and_then(Value::as_str).unwrap_or("3.0.0").to_string();
                if engine == self.emsim {
                    if round_ready(&s, now) {
                        jobs.push(Job { gid, mid, engine, source });
                    }
                    continue;
                }
            }
            let t0 = std::time::Instant::now();
            let advanced = self.in_tx(&engine, json!({"op": "advance", "gid": gid, "mid": mid, "now": now}));
            self.timing.advance.push(t0.elapsed().as_secs_f64() * 1000.0);
            match advanced {
                Ok(Value::Bool(true)) => *self.stats.entry("advanced").or_default() += 1,
                Ok(_) => {}
                Err(e) => { tracing::warn!("BO3 比赛推进失败 match {mid}: {e:#}"); errors += 1 }
            }
        }
        errors += self.play_ready(jobs, now);
        self.beat(now);
        Ok(errors)
    }

    /// MatchStore._play_ready: simulate in parallel, commit each result as it completes.
    fn play_ready(&mut self, jobs: Vec<Job>, now: f64) -> u64 {
        if jobs.is_empty() {
            return 0;
        }
        let mut errors = 0;
        let engine = jobs[0].engine.clone(); // ready 3D rounds are all of the emsim version
        let n = self.cfg.sim_workers.max(1).min(jobs.len());
        let mut workers: Vec<(usize, Worker)> = Vec::new();
        for slot in 0..n {
            match self.worker(&engine, Some(slot)) {
                Ok(_) => workers.push((slot, self.pools.get_mut(&engine).unwrap().sims[slot].take().unwrap())),
                Err(e) => { tracing::warn!("3D 比赛工作进程不可用: {e:#}"); }
            }
        }
        if workers.is_empty() {
            return jobs.len() as u64;
        }
        let timeout = self.cfg.call_timeout;
        // admin card overrides, as AstrBot's main process has them (see league_worker.apply_overrides)
        let overrides: Value = match self.conn.prepare_cached("SELECT pid,tier,attrs,pos,updated FROM card_overrides ORDER BY pid")
            .and_then(|mut q| q.query_map([], |r| Ok(Value::Array((0..5).map(|i| crate::py::sql(r.get_ref(i).unwrap())).collect())))
                .and_then(|rows| rows.collect::<rusqlite::Result<Vec<Value>>>())) {
            Ok(rows) => Value::Array(rows),
            Err(e) => { tracing::warn!("card_overrides unreadable, simulating without: {e}"); Value::Null }
        };
        let overrides = &overrides;
        let queue = Mutex::new(jobs.into_iter().collect::<VecDeque<Job>>());
        let (tx, rx) = mpsc::channel::<(Job, Result<Value>, f64)>();
        let mut back: Vec<(usize, Option<Worker>)> = Vec::new();
        std::thread::scope(|scope| {
            let handles: Vec<_> = workers.into_iter().map(|(slot, mut w)| {
                let (queue, tx) = (&queue, tx.clone());
                scope.spawn(move || {
                    let mut alive = true;
                    loop {
                        let Some(job) = queue.lock().unwrap().pop_front() else { break };
                        let t0 = std::time::Instant::now();
                        let r = w.call(&json!({"op": "sim", "state": job.source, "overrides": overrides}), None, timeout);
                        let ms = t0.elapsed().as_secs_f64() * 1000.0;
                        if r.as_ref().err().map_or(false, |e| crate::worker::is_worker_error(e).is_none()) {
                            alive = false; // crashed / timed out: the job is retried at the next tick
                            let _ = tx.send((job, r, ms));
                            break;
                        }
                        let _ = tx.send((job, r, ms));
                    }
                    (slot, alive.then_some(w))
                })
            }).collect();
            drop(tx);
            // Commit as results arrive (as_completed), on this thread's connection.
            for (job, r, sim_ms) in rx.iter() {
                self.timing.sim.push(sim_ms);
                match r {
                    Ok(v) => {
                        let req = json!({"op": "commit", "source": job.source, "current": v["current"], "replay": v["replay"], "now": now});
                        let t0 = std::time::Instant::now();
                        let committed = self.in_tx(&job.engine, req);
                        self.timing.commit.push(t0.elapsed().as_secs_f64() * 1000.0);
                        match committed {
                            Ok(_) => *self.stats.entry("rounds").or_default() += 1,
                            Err(e) => { tracing::warn!("match {} round commit failed: {e:#}", job.mid); errors += 1 }
                        }
                    }
                    Err(e) => { tracing::warn!("match {} ({}) round failed: {e:#}", job.mid, job.gid); errors += 1 }
                }
            }
            for h in handles {
                back.push(h.join().unwrap());
            }
        });
        for (slot, w) in back {
            if let Some(pool) = self.pools.get_mut(&engine) {
                pool.sims[slot] = w;
            }
        }
        errors
    }
}
