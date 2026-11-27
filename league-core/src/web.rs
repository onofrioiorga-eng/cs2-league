//! 6190 through league-core: every request (read or write) is handed, unchanged, to a Python worker that hosts the
//! plugin's own web app (league_worker.op_web); the handler's SQL runs on league-core's connection, so
//! league-core is the only writer.  A pool of (worker, connection) pairs; one request per pair at a time.
use crate::worker::{is_worker_error, Spec, Worker};
use anyhow::Result;
use axum::body::{Body, Bytes};
use axum::extract::State;
use axum::http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode, Uri};
use axum::response::Response;
use base64::Engine as _;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

/// Plugin code generation: AstrBot writes STATE/league-core-web-reload whenever it (re)loads the plugin
/// (league_proxy.py); `watch_reload` bumps this and every worker of an older generation is replaced before its next
/// request, so league-core runs the same plugin code as AstrBot.
pub static CODE_GEN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
pub const WEB_RELOAD: &str = "league-core-web-reload";

fn code_gen() -> u64 {
    CODE_GEN.load(std::sync::atomic::Ordering::SeqCst)
}

pub fn watch_reload(state: PathBuf) {
    std::thread::spawn(move || {
        let file = state.join(WEB_RELOAD);
        let mut seen = std::fs::read_to_string(&file).ok();
        loop {
            std::thread::sleep(Duration::from_secs(2));
            let now = std::fs::read_to_string(&file).ok();
            if now.is_some() && now != seen {
                CODE_GEN.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                tracing::info!("plugin (re)loaded by AstrBot: web/qq/jobs workers replaced before their next request");
                seen = now;
            }
        }
    });
}

pub struct Pool {
    spec: Spec,
    db: PathBuf,
    free: Mutex<Vec<(Option<(Worker, u64)>, Connection)>>,
    ready: Condvar,
    timeout: Duration,
}

impl Pool {
    pub fn new(spec: Spec, db: PathBuf, n: usize, timeout: Duration) -> Result<Arc<Pool>> {
        let mut free = Vec::new();
        for _ in 0..n.max(1) {
            free.push((None, Self::open(&db)?));
        }
        Ok(Arc::new(Pool { spec, db, free: Mutex::new(free), ready: Condvar::new(), timeout }))
    }
    fn open(db: &PathBuf) -> Result<Connection> {
        let c = Connection::open(db)?;
        c.busy_timeout(Duration::from_secs(15))?; // as LeagueStore.connect
        if REPLAY.load(std::sync::atomic::Ordering::Relaxed) {
            install_markers(&c)?;
        }
        Ok(c)
    }
    /// One request on a free pair; the worker is dropped (and respawned next time) after a crash or timeout.
    pub fn call(&self, req: &Value) -> Result<Value> {
        let (worker, conn) = {
            let mut g = self.free.lock().unwrap();
            loop {
                if let Some(pair) = g.pop() { break pair; }
                g = self.ready.wait(g).unwrap();
            }
        };
        let gen = code_gen();
        let mut worker = match worker {
            Some((w, g)) if g == gen => Some(w),
            _ => match Worker::spawn(self.spec.clone()) { Ok(w) => Some(w), Err(e) => { self.put(None, conn); return Err(e) } },
        };
        if let Some(step) = req.get("replay_step").and_then(Value::as_str) { set_step(&conn, step); }
        // writes: the whole request is one transaction (the plugin's own transactions become savepoints), so a crash
        // or kill in the middle commits nothing; reads (GET / HEAD) keep the plugin's own short transactions
        let outer = req["tx"].as_str() == Some("outer");
        let mut r = if outer {
            match conn.execute_batch("BEGIN IMMEDIATE") {
                Ok(()) => worker.as_mut().unwrap().call(req, Some(&conn), self.timeout),
                Err(e) => Err(e.into()),
            }
        } else {
            worker.as_mut().unwrap().call(req, Some(&conn), self.timeout)
        };
        if outer && r.is_ok() {
            if let Err(e) = conn.execute_batch("COMMIT") { r = Err(e.into()); }
        }
        if !conn.is_autocommit() {
            if !outer { tracing::warn!("web: transaction left open by the handler, rolled back"); }
            let _ = conn.execute_batch("ROLLBACK");
        }
        if let Err(e) = &r {
            if is_worker_error(e).is_none() { worker = None; }
        }
        let conn = if conn.is_autocommit() { conn } else { Self::open(&self.db).unwrap_or(conn) };
        self.put(worker.map(|w| (w, gen)), conn);
        r
    }
    fn put(&self, w: Option<(Worker, u64)>, c: Connection) {
        self.free.lock().unwrap().push((w, c));
        self.ready.notify_one();
    }
}

fn b64(v: &Value) -> Vec<u8> {
    v.get("$b").and_then(Value::as_str).and_then(|s| base64::engine::general_purpose::STANDARD.decode(s).ok()).unwrap_or_default()
}

/// The original client address, set by AstrBot's forwarding middleware (league_proxy.py); not passed to the plugin.
pub const REMOTE_HEADER: &str = "x-league-core-remote";

pub async fn handle(State(pool): State<Arc<Pool>>, method: Method, uri: Uri, headers: HeaderMap, body: Bytes) -> Response {
    if let Some(app) = READS.get() {
        if (method == Method::GET || method == Method::HEAD) && uri.path().starts_with("/cs-league/read/") {
            if let Some(r) = read_inprocess(&pool, app.clone(), &method, &uri, &headers).await {
                return r;
            }
        }
    }
    let remote = headers.get(REMOTE_HEADER).and_then(|v| v.to_str().ok()).unwrap_or("127.0.0.1").to_string();
    forward(pool, "web", method, uri, headers, body, remote).await
}

/// One HTTP request, unchanged, to a worker op (`web`: the plugin's 6190 app; `major_http`: league-major's app);
/// GET / HEAD in session mode, anything else inside league-core's BEGIN IMMEDIATE ... COMMIT.
pub async fn forward(pool: Arc<Pool>, op: &str, method: Method, uri: Uri, headers: HeaderMap, body: Bytes, remote: String) -> Response {
    let hs: Vec<Value> = headers.iter().filter(|(k, _)| k.as_str() != REMOTE_HEADER)
        .filter_map(|(k, v)| v.to_str().ok().map(|v| json!([k.as_str(), v]))).collect();
    let path = uri.path_and_query().map(|p| p.as_str().to_string()).unwrap_or_else(|| uri.path().to_string());
    let step = headers.get("x-replay-step").and_then(|v| v.to_str().ok()).map(str::to_string);
    let tx = if method == Method::GET || method == Method::HEAD { "session" } else { "outer" };
    let req = json!({"op": op, "tx": tx, "method": method.as_str(), "path": path, "headers": hs, "remote": remote, "replay_step": step,
                     "body": if body.is_empty() { Value::Null } else { json!({"$b": base64::engine::general_purpose::STANDARD.encode(&body)}) }});
    let res = tokio::task::spawn_blocking(move || pool.call(&req)).await;
    let v = match res {
        Ok(Ok(v)) => v,
        Ok(Err(e)) => {
            tracing::error!("{op} {path}: {e:#}");
            return Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from("500: Internal Server Error")).unwrap();
        }
        Err(e) => {
            tracing::error!("{op} {path}: {e}");
            return Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::empty()).unwrap();
        }
    };
    let mut r = Response::new(Body::from(b64(&v["body"])));
    *r.status_mut() = StatusCode::from_u16(v["status"].as_u64().unwrap_or(500) as u16).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    for h in v["headers"].as_array().into_iter().flatten() {
        if let (Some(k), Some(val)) = (h[0].as_str(), h[1].as_str()) {
            if let (Ok(k), Ok(val)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(val)) {
                r.headers_mut().append(k, val);
            }
        }
    }
    r
}

// ---------------------------------------------------------------- 6190 /cs-league/read/ in this process (par-D)
/// The read service, when league-core serves it (`--reads-cache`): 6190's /cs-league/read/{path} (the plugin's
/// league_read_bridge.py, which forwards to cs-league-reads:6193) is answered here without a worker or the network.
pub static READS: std::sync::OnceLock<Arc<crate::http::App>> = std::sync::OnceLock::new();
static READS_ROUTER: std::sync::OnceLock<axum::Router> = std::sync::OnceLock::new();
/// 6190's security / cache headers for /cs-league/read/ (league_web.py `headers` middleware), probed from the plugin
/// code in a worker once per code generation, so the policy is the plugin's and not a copy.
static READ_POLICY: Mutex<Option<(u64, Vec<(HeaderName, HeaderValue)>)>> = Mutex::new(None);
const POLICY_HEADERS: [&str; 5] = ["cache-control", "x-content-type-options", "referrer-policy", "x-frame-options", "content-security-policy"];

async fn read_policy(pool: &Arc<Pool>) -> Option<Vec<(HeaderName, HeaderValue)>> {
    let gen = code_gen();
    if let Some((g, p)) = READ_POLICY.lock().unwrap().clone() {
        if g == gen {
            return Some(p);
        }
    }
    // an invalid path: league_read_bridge raises HTTPNotFound before any upstream call; the middleware adds the headers
    let req = json!({"op": "web", "tx": "session", "method": "GET", "path": "/cs-league/read/.lc-probe", "headers": [],
                     "remote": "127.0.0.1", "replay_step": null, "body": null});
    let p = pool.clone();
    let v = match tokio::task::spawn_blocking(move || p.call(&req)).await {
        Ok(Ok(v)) => v,
        _ => return None,
    };
    if v["status"].as_u64() != Some(404) {
        return None;
    }
    let mut out = vec![];
    for h in v["headers"].as_array().into_iter().flatten() {
        if let (Some(k), Some(val)) = (h[0].as_str(), h[1].as_str()) {
            if POLICY_HEADERS.contains(&k.to_ascii_lowercase().as_str()) {
                if let (Ok(k), Ok(val)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(val)) {
                    out.push((k, val));
                }
            }
        }
    }
    if out.len() != POLICY_HEADERS.len() {
        return None;
    }
    *READ_POLICY.lock().unwrap() = Some((gen, out.clone()));
    Some(out)
}

fn percent_decode(s: &str) -> Option<String> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            let h = std::str::from_utf8(&b[i + 1..i + 3]).ok().and_then(|x| u8::from_str_radix(x, 16).ok());
            if let Some(v) = h { out.push(v); i += 3; continue; }
        }
        out.push(b[i]);
        i += 1;
    }
    String::from_utf8(out).ok()
}

/// league_read_bridge: `[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*`, at most 240 characters
fn read_path_ok(p: &str) -> bool {
    !p.is_empty() && p.len() <= 240
        && p.split(|c| c == '.' || c == '/').all(|seg| !seg.is_empty() && seg.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-'))
}

/// The bridge's request (Authorization, X-Manager-Token, If-None-Match, If-Modified-Since and the query) to the read
/// routes, its response reduced as the bridge does (status, body, Content-Type / ETag / Last-Modified), plus 6190's
/// headers.  None: serve the request through the worker as before (policy probe failed).
async fn read_inprocess(pool: &Arc<Pool>, app: Arc<crate::http::App>, method: &Method, uri: &Uri, headers: &HeaderMap) -> Option<Response> {
    use axum::http::header;
    let policy = read_policy(pool).await?;
    let sub = percent_decode(&uri.path()["/cs-league/read/".len()..]);
    let mut resp = match sub.filter(|p| read_path_ok(p)) {
        None => {
            let mut r = Response::new(Body::from("404: Not Found"));
            *r.status_mut() = StatusCode::NOT_FOUND;
            r.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static("text/plain; charset=utf-8"));
            r
        }
        Some(p) => {
            let target = match uri.query() { Some(q) => format!("/cs-league/read/{p}?{q}"), None => format!("/cs-league/read/{p}") };
            let mut b = axum::http::Request::builder().method(method.clone()).uri(target);
            for n in ["authorization", "x-manager-token", "if-none-match", "if-modified-since"] {
                if let Some(v) = headers.get(n) { b = b.header(n, v.clone()); }
            }
            let router = READS_ROUTER.get_or_init(|| crate::http::reads_router(app)).clone();
            let r = tower::ServiceExt::oneshot(router, b.body(Body::empty()).ok()?).await.ok()?;
            let (parts, body) = r.into_parts();
            let bytes = axum::body::to_bytes(body, usize::MAX).await.ok()?;
            let mut out = Response::new(Body::from(bytes));
            *out.status_mut() = parts.status;
            for n in [header::CONTENT_TYPE, header::ETAG, header::LAST_MODIFIED] {
                if let Some(v) = parts.headers.get(&n) { out.headers_mut().insert(n, v.clone()); }
            }
            // web.Response(body=bytes) without a Content-Type
            out.headers_mut().entry(header::CONTENT_TYPE).or_insert(HeaderValue::from_static("application/octet-stream"));
            out
        }
    };
    for (k, v) in policy {
        resp.headers_mut().insert(k, v);
    }
    Some(resp)
}

/// The QQ command pool: one long-lived `_qq` worker, commands one at a time, each in BEGIN IMMEDIATE ... COMMIT
/// (task B's "outer" mode: the plugin's own transactions become savepoints inside it), rolled back on any error.
pub struct QqPool {
    inner: Mutex<(Option<Worker>, Connection, u64)>,
    spec: Spec,
    timeout: Duration,
}

impl QqPool {
    pub fn new(spec: Spec, db: &PathBuf, timeout: Duration) -> Result<Arc<QqPool>> {
        Ok(Arc::new(QqPool { inner: Mutex::new((None, Pool::open(db)?, 0)), spec, timeout }))
    }
    pub fn command(&self, mut req: Value) -> std::result::Result<Value, String> {
        let mut g = self.inner.lock().unwrap();
        let (worker, conn, born) = &mut *g;
        if *born != code_gen() {
            *worker = None;
        }
        if worker.is_none() {
            *worker = Some(Worker::spawn(self.spec.clone()).map_err(|e| format!("{e:#}"))?);
            *born = code_gen();
        }
        req["op"] = json!("qq_command");
        req["tx"] = json!("outer");
        if let Some(step) = req.get("step").and_then(Value::as_str) { set_step(conn, step); }
        conn.execute_batch("BEGIN IMMEDIATE").map_err(|e| e.to_string())?;
        let r = worker.as_mut().unwrap().call(&req, Some(conn), self.timeout);
        match r {
            Ok(v) => match conn.execute_batch("COMMIT") {
                Ok(()) => Ok(v),
                Err(e) => { let _ = conn.execute_batch("ROLLBACK"); Err(format!("commit: {e}")) }
            },
            Err(e) => {
                if !conn.is_autocommit() { let _ = conn.execute_batch("ROLLBACK"); }
                if is_worker_error(&e).is_none() { *worker = None; }
                Err(format!("{e:#}"))
            }
        }
    }
}

pub async fn qq_command(State(pool): State<Arc<QqPool>>, body: Bytes) -> Response {
    let req: Value = match serde_json::from_slice(&body) {
        Ok(v @ Value::Object(_)) => v,
        _ => return Response::builder().status(StatusCode::BAD_REQUEST).body(Body::from("bad request")).unwrap(),
    };
    let handler = req["handler"].as_str().unwrap_or("?").to_string();
    match tokio::task::spawn_blocking(move || pool.command(req)).await {
        Ok(Ok(v)) => {
            let mut r = Response::new(Body::from(v.to_string()));
            r.headers_mut().insert("content-type", HeaderValue::from_static("application/json"));
            r
        }
        Ok(Err(e)) => {
            tracing::error!("qq {handler}: {e}");
            Response::builder().status(StatusCode::SERVICE_UNAVAILABLE).body(Body::from(json!({"error": e}).to_string())).unwrap()
        }
        Err(e) => Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from(e.to_string())).unwrap(),
    }
}

// ---------------------------------------------------------------- replay tests only (`web --replay`)
/// Test switch: step markers on every write connection, /__lc/tick.  Never set in production.
pub static REPLAY: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Task A's marker (replay_det._install_marker), on a league-core connection: one count per row written by the
/// current replay step, in the same transaction as the write.  The step comes from temp.replay_cur (set by
/// league-core from X-Replay-Step / "step"), not from a SQL function.
pub fn install_markers(c: &Connection) -> Result<()> {
    let has: bool = c.query_row("SELECT count(*) FROM main.sqlite_master WHERE type='table' AND name='replay_marker'", [], |r| r.get::<_, i64>(0))? > 0;
    if !has { return Ok(()); }
    c.execute_batch("CREATE TEMP TABLE IF NOT EXISTS replay_cur(step TEXT)")?;
    let names: Vec<String> = c.prepare("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name<>'replay_marker'")?
        .query_map([], |r| r.get(0))?.collect::<rusqlite::Result<_>>()?;
    let mut sql = String::new();
    for n in names {
        for ev in ["INSERT", "UPDATE", "DELETE"] {
            sql += &format!("CREATE TEMP TRIGGER IF NOT EXISTS \"rm_{}_{n}\" AFTER {ev} ON main.\"{n}\" WHEN (SELECT step FROM temp.replay_cur) IS NOT NULL BEGIN \
                UPDATE replay_marker SET n=n+1 WHERE step=(SELECT step FROM temp.replay_cur); \
                INSERT INTO replay_marker(step,n) SELECT (SELECT step FROM temp.replay_cur),1 WHERE NOT EXISTS \
                (SELECT 1 FROM replay_marker WHERE step=(SELECT step FROM temp.replay_cur)); END;\n", &ev[..1]);
        }
    }
    c.execute_batch(&sql)?;
    Ok(())
}

pub fn set_step(c: &Connection, step: &str) {
    let _ = c.execute_batch("CREATE TEMP TABLE IF NOT EXISTS replay_cur(step TEXT)");
    let _ = c.execute("DELETE FROM temp.replay_cur", []);
    let _ = c.execute("INSERT INTO temp.replay_cur VALUES(?1)", [step]);
}

pub struct Ticker(pub Mutex<crate::matchloop::MatchLoop>);

/// POST /__lc/tick {"what": "matches"|"tourneys", "now": f64, "step": str}: one iteration of league-core's own
/// match loop / tournament loop (tournament series computed synchronously), at the replay's virtual time.
pub async fn tick(State(t): State<Arc<Ticker>>, body: Bytes) -> Response {
    let q: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
    let res = tokio::task::spawn_blocking(move || -> Result<Value> {
        let mut ml = t.0.lock().unwrap();
        let now = q["now"].as_f64().unwrap_or_else(crate::http::now);
        if let Some(step) = q["step"].as_str() { set_step(ml.conn(), step); }
        match q["what"].as_str() {
            Some("matches") => Ok(json!({"ok": true, "errors": ml.tick(now)?})),
            Some("tourneys") => Ok(json!({"ok": true, "r": ml.tourney_tick(now, true, Duration::from_secs(3600))?})),
            _ => anyhow::bail!("unknown tick"),
        }
    }).await;
    match res {
        Ok(Ok(v)) => Response::new(Body::from(v.to_string())),
        Ok(Err(e)) => Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from(json!({"error": format!("{e:#}")}).to_string())).unwrap(),
        Err(e) => Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from(e.to_string())).unwrap(),
    }
}

// ---------------------------------------------------------------- background jobs (main.py's loops, single writer)
pub const JOBS_ENABLE: &str = "league-core-jobs-enable";
pub const JOBS_ALIVE: &str = "league-core-jobs-alive";

/// One scheduler thread per pool: `jobs` = [(name, first delay s, period s, period after a failure s)].  Runs only while
/// the switch file exists; each pass writes the heartbeat AstrBot's loops stand down on.
pub fn run_jobs(pool: Arc<Pool>, state: PathBuf, jobs: Vec<(&'static str, f64, f64, f64)>, heartbeat: bool) {
    std::thread::spawn(move || {
        let start = crate::http::now();
        let mut next: Vec<f64> = jobs.iter().map(|j| start + j.1).collect();
        loop {
            let now = crate::http::now();
            if state.join(JOBS_ENABLE).exists() {
                if heartbeat {
                    crate::matchloop::write_atomic(&state.join(JOBS_ALIVE), &format!("{now:?}"));
                }
                for (i, (name, _, period, retry)) in jobs.iter().enumerate() {
                    if now < next[i] { continue; }
                    let r = pool.call(&json!({"op": "job", "name": name}));
                    next[i] = crate::http::now() + match &r {
                        Ok(v) => { tracing::info!("job {name}: {v}"); *period }
                        Err(e) => { tracing::warn!("job {name} failed, retry in {retry} s: {e:#}"); *retry }
                    };
                }
            }
            std::thread::sleep(Duration::from_secs(5));
        }
    });
}

// ---------------------------------------------------------------- outbox for the thin adapter (it never opens the db)
pub struct Outbox(pub Mutex<Connection>);

impl Outbox {
    pub fn open(db: &PathBuf) -> Result<Arc<Outbox>> {
        Ok(Arc::new(Outbox(Mutex::new(Pool::open(db)?))))
    }
}

fn has_image_col(c: &Connection) -> bool {
    c.prepare("SELECT image FROM league_core_outbox LIMIT 0").is_ok()
}

/// GET /outbox/pending: unsent rows in id order; a row with a picture only once league-core rendered it
/// (image = file path, '' = rendering failed: send the text).
pub async fn outbox_pending(State(ob): State<Arc<Outbox>>) -> Response {
    let res = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c = ob.0.lock().unwrap();
        let exists: i64 = c.query_row("SELECT count(*) FROM sqlite_master WHERE name='league_core_outbox'", [], |r| r.get(0))?;
        if exists == 0 { return Ok(json!({"rows": []})); }
        let img = has_image_col(&c);
        let sql = if img {
            "SELECT id,gid,text,short,card IS NOT NULL,image FROM league_core_outbox WHERE sent IS NULL AND (card IS NULL OR image IS NOT NULL) ORDER BY id LIMIT 20"
        } else {
            "SELECT id,gid,text,short,card IS NOT NULL,NULL FROM league_core_outbox WHERE sent IS NULL AND card IS NULL ORDER BY id LIMIT 20"
        };
        let mut q = c.prepare(sql)?;
        let rows: Vec<Value> = q.query_map([], |r| Ok(json!({"id": r.get::<_, i64>(0)?, "gid": r.get::<_, String>(1)?, "text": r.get::<_, String>(2)?,
            "short": r.get::<_, Option<String>>(3)?, "card": r.get::<_, bool>(4)?, "image": r.get::<_, Option<String>>(5)?})))?
            .collect::<rusqlite::Result<_>>()?;
        Ok(json!({"rows": rows}))
    }).await;
    match res {
        Ok(Ok(v)) => Response::new(Body::from(v.to_string())),
        Ok(Err(e)) => Response::builder().status(StatusCode::SERVICE_UNAVAILABLE).body(Body::from(e.to_string())).unwrap(),
        Err(e) => Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from(e.to_string())).unwrap(),
    }
}

/// POST /outbox/done {"id", "delivered"}: as league_outbox.done (only an unsent row).
pub async fn outbox_done(State(ob): State<Arc<Outbox>>, body: Bytes) -> Response {
    let q: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
    let res = tokio::task::spawn_blocking(move || -> Result<usize> {
        let c = ob.0.lock().unwrap();
        Ok(c.execute("UPDATE league_core_outbox SET sent=?1,delivered=?2 WHERE id=?3 AND sent IS NULL",
                      rusqlite::params![crate::http::now(), q["delivered"].as_bool().unwrap_or(false) as i64, q["id"].as_i64().unwrap_or(-1)])?)
    }).await;
    match res {
        Ok(Ok(n)) => Response::new(Body::from(json!({"updated": n}).to_string())),
        Ok(Err(e)) => Response::builder().status(StatusCode::SERVICE_UNAVAILABLE).body(Body::from(e.to_string())).unwrap(),
        Err(e) => Response::builder().status(StatusCode::INTERNAL_SERVER_ERROR).body(Body::from(e.to_string())).unwrap(),
    }
}

/// Internal endpoints (/qq/command, /outbox/*, /__lc/tick) answer only direct callers on the socket: a request that came
/// through AstrBot's public 6190 forwarding carries X-League-Core-Remote (the proxy always sets it and drops any
/// client copy) and is refused.
pub async fn internal_only(req: axum::extract::Request, next: axum::middleware::Next) -> Response {
    if req.headers().contains_key(REMOTE_HEADER) || !req.uri().path().starts_with('/') {
        return Response::builder().status(StatusCode::NOT_FOUND).body(Body::from("404: Not Found")).unwrap();
    }
    next.run(req).await
}
