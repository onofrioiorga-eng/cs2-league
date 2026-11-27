//! 6194 (PGL Singapore Major: board, bets, schedule sync, system pools, settlement) and 6193 (league read service)
//! inside league-core (2026-11-27, par-D).
//!
//! 6194: every request goes, unchanged, to the `_major` workers, which host league-major's own aiohttp application
//! (worker/major_ops.py, op major_http): routes, status codes, texts, static files and amounts are the release's code,
//! login checks / accounts / funds the plugin's (the same copy as 6190).  POST runs inside BEGIN IMMEDIATE ... COMMIT
//! held here (a crash or kill in the middle commits nothing).  The service's background tasks are league-core's:
//! the PGL poll (4 endpoints every 60 s, each response applied by MajorBook.sync in one transaction, stops once all 107
//! series are resolved) and the system-pool seeding loop (MajorBook.seed_due decides when to run next).
//! 6193: the Rust read endpoints (http.rs / reads.rs) and the standings index that fills the read cache
//! (tourney_players.summarize in the worker, the cache database written here).
use crate::{db, http, web, worker};
use anyhow::{bail, Context, Result};
use axum::body::Bytes;
use axum::extract::State;
use axum::http::{HeaderMap, Method, Uri};
use axum::response::Response;
use axum::Router;
use rusqlite::{Connection, OpenFlags, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

pub const PGL: &str = "https://news.pglesports.com/api/";
const PATHS: [&str; 4] = ["groupStageEndpoint?stage=1", "groupStageEndpoint?stage=2", "groupStageEndpoint?stage=3", "playoffsEndpoint"];
const POLL: Duration = Duration::from_secs(60);

pub struct Major {
    pub pool: Arc<web::Pool>,
    pgl: String,
    client: reqwest::Client,
    /// all 107 series resolved: the poll ended (and with it the seeding loop, as league-major's lifecycle)
    done: AtomicBool,
}

fn get<'a>(o: &'a HashMap<String, String>, k: &str) -> Option<&'a String> {
    o.get(k).filter(|v| !v.is_empty())
}

fn path(o: &HashMap<String, String>, k: &str) -> Result<PathBuf> {
    Ok(PathBuf::from(get(o, k).with_context(|| format!("--{k} is required"))?))
}

/// The read service's App (6193 listener and 6190's in-process /cs-league/read/), once per process.
pub fn reads_app(o: &HashMap<String, String>) -> Result<Option<Arc<http::App>>> {
    let Some(cache) = get(o, "reads-cache") else { return Ok(None) };
    if let Some(app) = web::READS.get() {
        return Ok(Some(app.clone()));
    }
    let busy = Duration::from_millis(o.get("busy-ms").map_or(Ok(250), |v| v.parse())?);
    let reads = db::Db::new(PathBuf::from(cache), Some(path(o, "db")?), busy);
    let app = Arc::new(http::App::reads_only(reads, path(o, "reads-assets")?));
    let url = get(o, "cards").cloned().unwrap_or_else(|| "http://astrbot:6190/cs-league/cards".into());
    tokio::spawn(http::refresh_tiers(app.clone(), url));
    let _ = web::READS.set(app.clone());
    Ok(Some(web::READS.get().unwrap().clone()))
}

/// Pools, background tasks and routers of the 6194 / 6193 services; call inside the tokio runtime.
/// Options: --db --state --plugin-root --worker [--python] --major-src DIR [--major-listen ADDR (0.0.0.0:6194)]
/// [--major-workers N (2)] [--pgl URL] [--no-major-jobs 1] [--reads-src DIR --reads-cache FILE --reads-assets DIR
/// --reads-listen ADDR [--cards URL] [--no-reads-index 1]] [--manual 1: tests, no timers, /__lc/major/* routes].
pub fn start(o: &HashMap<String, String>) -> Result<Vec<(String, Router)>> {
    let mut env = vec![];
    let major_src = get(o, "major-src").cloned();
    let reads_src = get(o, "reads-src").cloned();
    if let Some(s) = &major_src { env.push(("LEAGUE_CORE_MAJOR_SRC".to_string(), s.clone())); }
    if let Some(s) = &reads_src { env.push(("LEAGUE_CORE_READS_SRC".to_string(), s.clone())); }
    if env.is_empty() { bail!("--major-src or --reads-src is required"); }
    let spec = worker::Spec {
        python: o.get("python").cloned().unwrap_or_else(|| "python3".into()),
        script: path(o, "worker")?,
        plugin_root: path(o, "plugin-root")?,
        state: path(o, "state")?,
        engine: "_major".into(),
        env,
    };
    let n: usize = o.get("major-workers").map_or(Ok(2), |v| v.parse())?;
    let timeout = Duration::from_secs(o.get("major-timeout").map_or(Ok(30), |v| v.parse())?);
    let pool = web::Pool::new(spec, path(o, "db")?, n, timeout)?;
    // start every worker now (about 1.5 s each: plugin import, the league-major app), not on the first requests
    for _ in 0..n {
        let (p, op) = (pool.clone(), if major_src.is_some() { "major_complete" } else { "hello" });
        std::thread::spawn(move || {
            if let Err(e) = p.call(&json!({"op": op})) {
                tracing::warn!("major worker warm-up: {e:#}");
            }
        });
    }
    let manual = o.contains_key("manual");
    let m = Arc::new(Major {
        pool: pool.clone(),
        pgl: get(o, "pgl").cloned().unwrap_or_else(|| PGL.into()),
        // aiohttp ClientSession(timeout=15 s total, trust_env=True): reqwest also takes HTTP(S)_PROXY from the environment
        client: reqwest::Client::builder().timeout(Duration::from_secs(15)).build()?,
        done: AtomicBool::new(false),
    });
    let mut out = vec![];
    if major_src.is_some() {
        if !manual && !o.contains_key("no-major-jobs") {
            tokio::spawn(poll_loop(m.clone()));
            tokio::spawn(seed_loop(m.clone()));
        }
        let listen = o.get("major-listen").cloned().unwrap_or_else(|| "0.0.0.0:6194".into());
        out.push((listen, major_router(m.clone(), manual)));
    }
    if let Some(app) = reads_app(o)? {
        if reads_src.is_some() && !manual && !o.contains_key("no-reads-index") {
            index_loop(pool.clone(), path(o, "reads-cache")?, path(o, "db")?);
        }
        if let Some(listen) = get(o, "reads-listen") {
            let mut r = http::reads_router(app);
            if manual && reads_src.is_some() {
                let st = IndexState { pool: pool.clone(), cache: path(o, "reads-cache")?, live: path(o, "db")? };
                r = r.merge(Router::new().route("/__lc/reads/index", axum::routing::post(manual_index)).with_state(Arc::new(st)));
            }
            out.push((listen.clone(), r));
        }
    }
    Ok(out)
}

fn major_router(m: Arc<Major>, manual: bool) -> Router {
    let mut r = Router::new();
    if manual {
        r = r.route("/__lc/major/poll", axum::routing::post(manual_poll))
            .route("/__lc/major/seed", axum::routing::post(manual_seed))
            .route("/__lc/major/complete", axum::routing::post(manual_complete));
    }
    r.fallback(major_http).with_state(m)
}

/// Every 6194 request: league-major's application in a worker; POST in league-core's BEGIN IMMEDIATE ... COMMIT.
async fn major_http(State(m): State<Arc<Major>>, method: Method, uri: Uri, headers: HeaderMap, body: Bytes) -> Response {
    web::forward(m.pool.clone(), "major_http", method, uri, headers, body, "127.0.0.1".into()).await
}

async fn call(m: &Major, req: Value) -> Result<Value> {
    let p = m.pool.clone();
    tokio::task::spawn_blocking(move || p.call(&req)).await?
}

async fn complete(m: &Major) -> Result<bool> {
    Ok(call(m, json!({"op": "major_complete"})).await?["complete"].as_bool().unwrap_or(false))
}

async fn fetch(client: &reqwest::Client, url: String) -> Result<Value> {
    let r = client.get(&url).send().await?.error_for_status()?;
    let b = r.bytes().await?;
    Ok(serde_json::from_slice(&b)?) // response.json(content_type=None)
}

/// One poll: the four PGL endpoints concurrently, then each stage applied in its own transaction (BEGIN IMMEDIATE
/// held here; parse errors and failed fetches leave that stage untouched until the next poll).
pub async fn poll_once(m: &Major) -> Value {
    let url = |i: usize| format!("{}{}", m.pgl, PATHS[i]);
    let (a, b, c, d) = tokio::join!(fetch(&m.client, url(0)), fetch(&m.client, url(1)), fetch(&m.client, url(2)), fetch(&m.client, url(3)));
    let mut out = vec![];
    for (i, r) in [a, b, c, d].into_iter().enumerate() {
        let stage = i + 1;
        let res = match r {
            Ok(rows) => call(m, json!({"op": "major_sync", "tx": "outer", "stage": stage, "rows": rows})).await.map(|_| ()),
            Err(e) => Err(e),
        };
        if let Err(e) = &res {
            tracing::error!("Singapore Major stage {stage} sync failed: {e:#}");
        }
        out.push(json!({"stage": stage, "ok": res.is_ok(), "error": res.err().map(|e| format!("{e:#}"))}));
    }
    Value::Array(out)
}

/// league-major lifecycle.poll: complete? -> loop { the 4 stages; complete? -> stop; sleep 60 s }
async fn poll_loop(m: Arc<Major>) {
    let finished = |m: &Major, r: Result<bool>| match r {
        Ok(true) => {
            tracing::info!("Singapore Major complete: schedule polling and system pools stopped");
            m.done.store(true, Ordering::SeqCst);
            true
        }
        Ok(false) => false,
        // league-major's poll task died on this error; here the poll carries on (a busy database must not stop
        // settlement until the next restart)
        Err(e) => { tracing::error!("Singapore Major completion check failed: {e:#}"); false }
    };
    if finished(&m, complete(&m).await) {
        return;
    }
    loop {
        poll_once(&m).await;
        if finished(&m, complete(&m).await) {
            return;
        }
        tokio::time::sleep(POLL).await;
    }
}

async fn seed_loop(m: Arc<Major>) {
    while !m.done.load(Ordering::SeqCst) {
        let wait = match call(&m, json!({"op": "major_seed", "tx": "session"})).await {
            Ok(v) => v["wait"].as_f64().unwrap_or(60.0),
            Err(e) => {
                tracing::error!("Singapore Major system bets failed: {e:#}");
                60.0
            }
        };
        let wait = if wait.is_finite() { wait.clamp(0.0, 3600.0) } else { 60.0 };
        tokio::time::sleep(Duration::from_secs_f64(wait)).await;
    }
}

fn reply(r: Result<Value>) -> Response {
    let (status, v) = match r {
        Ok(v) => (200, v),
        Err(e) => (500, json!({"error": format!("{e:#}")})),
    };
    let mut resp = Response::new(axum::body::Body::from(v.to_string()));
    *resp.status_mut() = axum::http::StatusCode::from_u16(status).unwrap();
    resp
}

async fn manual_poll(State(m): State<Arc<Major>>) -> Response {
    reply(Ok(poll_once(&m).await))
}
async fn manual_seed(State(m): State<Arc<Major>>) -> Response {
    reply(call(&m, json!({"op": "major_seed", "tx": "session"})).await)
}
async fn manual_complete(State(m): State<Arc<Major>>) -> Response {
    reply(complete(&m).await.map(|c| json!({"complete": c})))
}

// ---------------------------------------------------------------- standings index (league-reads index_loop)
struct IndexState {
    pool: Arc<web::Pool>,
    cache: PathBuf,
    live: PathBuf,
}

/// The read cache, writable, with the league database attached read-only as `live` (league-reads connect(False)).
fn open_cache(cache: &PathBuf, live: &PathBuf) -> Result<Connection> {
    let p = cache.to_string_lossy().replace('\\', "/");
    let flags = OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_CREATE | OpenFlags::SQLITE_OPEN_URI | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let c = Connection::open_with_flags(format!("file:{p}?mode=rwc"), flags)?;
    c.busy_timeout(Duration::from_secs(2))?;
    c.execute("ATTACH DATABASE ?1 AS live", [db::uri(live)])?;
    Ok(c)
}

/// league-reads initialize()
fn initialize(c: &Connection) -> Result<()> {
    c.query_row("PRAGMA main.journal_mode=WAL", [], |_| Ok(()))?;
    c.execute("CREATE TABLE IF NOT EXISTS cs_tourney_player_stats(mid INTEGER PRIMARY KEY, stats TEXT NOT NULL)", [])?;
    c.query_row("SELECT mid FROM live.cs_tourney_matches LIMIT 1", [], |_| Ok(())).optional()?;
    Ok(())
}

/// league-reads index_batch(): up to 8 published series without a stats row, newest first; each summarised in the worker
/// and stored with INSERT OR IGNORE (the cache is derived data: a repeat is harmless).
fn index_batch(c: &Connection, pool: &web::Pool) -> Result<usize> {
    let pending: Vec<i64> = c.prepare_cached(
        "SELECT m.mid FROM live.cs_tourney_matches m
            JOIN live.cs_matches g ON g.id=m.mid
            LEFT JOIN main.cs_tourney_player_stats p ON p.mid=m.mid
            WHERE p.mid IS NULL ORDER BY m.mid DESC LIMIT 8")?
        .query_map([], |r| r.get(0))?.collect::<rusqlite::Result<_>>()?;
    for mid in &pending {
        let rec: Option<Option<String>> = c.query_row("SELECT state FROM live.cs_matches WHERE id=?1", [mid], |r| r.get(0)).optional()?;
        let Some(state) = rec else { continue };
        let state = state.with_context(|| format!("cs_matches {mid}: state is NULL"))?; // json.loads(None) raises too
        let v = pool.call(&json!({"op": "reads_summarize", "state": state}))?;
        let stats = v["stats"].as_str().context("reads_summarize: no stats")?;
        c.execute("INSERT OR IGNORE INTO cs_tourney_player_stats(mid,stats) VALUES(?1,?2)", rusqlite::params![mid, stats])?;
    }
    Ok(pending.len())
}

fn index_loop(pool: Arc<web::Pool>, cache: PathBuf, live: PathBuf) {
    std::thread::Builder::new().name("reads-index".into()).spawn(move || {
        let mut conn: Option<Connection> = None;
        loop {
            let r = (|| -> Result<usize> {
                if conn.is_none() {
                    let c = open_cache(&cache, &live)?;
                    initialize(&c)?;
                    conn = Some(c);
                }
                index_batch(conn.as_ref().unwrap(), &pool)
            })();
            let busy = match r {
                Ok(n) => n > 0,
                Err(e) => {
                    tracing::warn!("Standings indexing delayed: {e:#}");
                    conn = None;
                    false
                }
            };
            std::thread::sleep(if busy { Duration::from_millis(200) } else { Duration::from_secs(5) });
        }
    }).expect("reads-index thread");
}

async fn manual_index(State(st): State<Arc<IndexState>>) -> Response {
    let r = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c = open_cache(&st.cache, &st.live)?;
        initialize(&c)?;
        let mut total = 0;
        loop {
            let n = index_batch(&c, &st.pool)?;
            total += n;
            if n == 0 { break; }
        }
        Ok(json!({"indexed": total}))
    }).await;
    reply(r.map_err(anyhow::Error::from).and_then(|x| x))
}

/// SIGTERM / Ctrl-C: listeners stop accepting, requests in flight finish (a bet's transaction commits or never starts).
pub async fn shutdown() {
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
    tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = term.recv() => {} }
}
