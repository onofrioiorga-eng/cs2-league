//! HTTP routes of the shadow service: same URLs, status codes, error texts and JSON fields as
//! cs-league-major (6194, GET only) and cs-league-reads (6193).  Additions: gzip, ETag/304, and
//! a stale-on-busy cache (answer with the last good body, header `X-League-Core-Stale: <seconds>`).
use crate::{auth, db, major, quotes::Quotes, reads};
use axum::body::Body;
use axum::extract::{Path, Query, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::Router;
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::Semaphore;

pub struct App {
    pub major: db::Db,
    pub reads: db::Db,
    pub quotes: Quotes,
    pub tiers: RwLock<Map<String, Value>>,
    pub major_assets: PathBuf,
    pub reads_assets: PathBuf,
    pub slots: Semaphore,
    stale: Mutex<HashMap<String, (Instant, Vec<u8>)>>,
}

impl App {
    pub fn new(major: db::Db, reads: db::Db, quotes: Quotes, major_assets: PathBuf, reads_assets: PathBuf) -> App {
        App { major, reads, quotes, tiers: RwLock::new(Map::new()), major_assets, reads_assets,
              slots: Semaphore::new(4), stale: Mutex::new(HashMap::new()) }
    }
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64()
}

fn text(status: StatusCode, body: &str) -> Response {
    (status, [(header::CONTENT_TYPE, "text/plain; charset=utf-8")], body.to_string()).into_response()
}

/// aiohttp's default body of an HTTPException without text.
fn plain(status: StatusCode) -> Response {
    text(status, &format!("{}: {}", status.as_u16(), status.canonical_reason().unwrap_or("")))
}

fn json_body(app: &App, key: &str, value: &Value, req: &HeaderMap) -> Response {
    let body = serde_json::to_vec(value).unwrap();
    let etag = format!("W/\"{}\"", &hex::encode(Sha256::digest(&body))[..20]);
    {
        let mut stale = app.stale.lock().unwrap();
        if stale.len() > 4096 {
            stale.clear();
        }
        stale.insert(key.to_string(), (Instant::now(), body.clone()));
    }
    if req.get(header::IF_NONE_MATCH).and_then(|v| v.to_str().ok()) == Some(etag.as_str()) {
        return (StatusCode::NOT_MODIFIED, [(header::ETAG, etag)]).into_response();
    }
    let mut r = Response::new(Body::from(body));
    r.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static("application/json; charset=utf-8"));
    r.headers_mut().insert(header::ETAG, HeaderValue::from_str(&etag).unwrap());
    r
}

/// Database error: the cached body when the shared database is locked, otherwise 503 (reads) / 500.
fn db_error(app: &App, key: &str, e: anyhow::Error, unavailable: StatusCode) -> Response {
    if db::is_busy(&e) {
        if let Some((at, body)) = app.stale.lock().unwrap().get(key).cloned() {
            let mut r = Response::new(Body::from(body));
            r.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static("application/json; charset=utf-8"));
            r.headers_mut().insert("x-league-core-stale", HeaderValue::from(at.elapsed().as_secs()));
            return r;
        }
        tracing::warn!("database busy, no cached answer for {key}");
        return Response::builder().status(StatusCode::SERVICE_UNAVAILABLE).body(Body::empty()).unwrap();
    }
    tracing::error!("{key}: {e:#}");
    Response::builder().status(unavailable).body(Body::empty()).unwrap()
}

/// Whole-request deadline for the database work: a statement-level busy timeout adds up over several
/// statements, so a long write lock on the shared database could hold a request for seconds.  Past the
/// deadline the request is answered like a busy database (cached body or 503); the blocking job finishes alone.
const DB_DEADLINE: std::time::Duration = std::time::Duration::from_secs(2);

async fn with_deadline<T: Send + 'static>(job: impl FnOnce() -> anyhow::Result<T> + Send + 'static) -> anyhow::Result<T> {
    match tokio::time::timeout(DB_DEADLINE, tokio::task::spawn_blocking(job)).await {
        Ok(joined) => joined.unwrap(),
        Err(_) => Err(anyhow::Error::new(rusqlite::Error::SqliteFailure(
            rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_BUSY), Some("request deadline".into())))),
    }
}

fn bearer(h: &HeaderMap) -> String {
    let v = h.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).unwrap_or("");
    v.strip_prefix("Bearer ").unwrap_or("").to_string()
}

// ---------------------------------------------------------------- 6194 Major board
async fn major_get(State(app): State<Arc<App>>, Path(gid): Path<String>, h: HeaderMap) -> Response {
    if gid.is_empty() || !gid.bytes().all(|b| b.is_ascii_digit()) {
        return plain(StatusCode::NOT_FOUND);
    }
    let token = bearer(&h);
    let manager = h.get("x-manager-token").map(|v| v.to_str().map(str::to_string).unwrap_or_else(|_| "\u{0}".into())).unwrap_or_default();
    if token.is_empty() || token.len() > 100 || !token.is_ascii() {
        return text(StatusCode::FORBIDDEN, "请从本群联赛链接进入。");
    }
    if !manager.is_empty() && (manager.len() > 100 || !manager.is_ascii() || manager.contains('\u{0}')) {
        return text(StatusCode::UNAUTHORIZED, "请重新登录经理账号。");
    }
    let key = format!("major|{gid}|{}", auth::digest(&format!("{token}\n{manager}")));
    let app2 = app.clone();
    let res = with_deadline(move || {
        app2.major.read(|c| {
            if !auth::group_ok(c, &gid, &token)? {
                return Ok(Err(auth::Denied::Group(auth::GROUP_INVALID)));
            }
            let uid = if manager.is_empty() {
                None
            } else {
                match auth::manager(c, &gid, &manager, now())? {
                    Ok(uid) => Some(uid),
                    Err(msg) => return Ok(Err(auth::Denied::Manager(msg))),
                }
            };
            let snap = app2.quotes.snapshot();
            Ok(Ok(major::web_view(c, &gid, uid.as_deref(), now(), &snap)?))
        })
    })
    .await;
    // As league-major: only the JSON answer carries these headers, raised HTTP errors do not.
    let ok = |mut r: Response| {
        r.headers_mut().insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        r.headers_mut().insert("x-content-type-options", HeaderValue::from_static("nosniff"));
        r
    };
    match res {
        Ok(Ok(v)) => ok(json_body(&app, &key, &v, &h)),
        Ok(Err(auth::Denied::Group(m))) => text(StatusCode::FORBIDDEN, m),
        Ok(Err(auth::Denied::Manager(m))) => text(StatusCode::UNAUTHORIZED, m),
        Err(e) => {
            let r = db_error(&app, &key, e, StatusCode::INTERNAL_SERVER_ERROR);
            if r.status() == StatusCode::OK { ok(r) } else { r }
        }
    }
}

async fn major_post() -> Response {
    text(StatusCode::METHOD_NOT_ALLOWED, "league-core shadow: read only")
}

async fn asset(dir: PathBuf, name: &str, mime: &'static str, cache: &'static str) -> Response {
    match tokio::fs::read(dir.join(name)).await {
        Ok(b) => ([(header::CONTENT_TYPE, mime), (header::CACHE_CONTROL, cache), (header::X_CONTENT_TYPE_OPTIONS, "nosniff")], b).into_response(),
        Err(_) => plain(StatusCode::NOT_FOUND),
    }
}

async fn major_js(State(app): State<Arc<App>>) -> Response {
    asset(app.major_assets.clone(), "major.js", "application/javascript; charset=utf-8", "no-cache").await
}
async fn major_css(State(app): State<Arc<App>>) -> Response {
    asset(app.major_assets.clone(), "major.css", "text/css; charset=utf-8", "no-cache").await
}

// ---------------------------------------------------------------- 6193 reads
fn group_access(gid: &str, h: &HeaderMap) -> Option<String> {
    let token = bearer(h);
    let ok = !gid.is_empty() && gid.bytes().all(|b| b.is_ascii_digit()) && !token.is_empty() && token.is_ascii() && token.len() <= 100;
    ok.then_some(token)
}

fn reads_headers(mut r: Response) -> Response {
    let h = r.headers_mut();
    h.entry(header::CACHE_CONTROL).or_insert(HeaderValue::from_static("no-store"));
    h.insert("x-content-type-options", HeaderValue::from_static("nosniff"));
    h.insert("x-frame-options", HeaderValue::from_static("DENY"));
    h.insert("referrer-policy", HeaderValue::from_static("no-referrer"));
    h.insert("content-security-policy", HeaderValue::from_static("default-src 'none'; frame-ancestors 'none'"));
    r
}

enum ReadOut {
    Json(Value),
    Forbidden,
    NotFound,
}

async fn read_route(app: Arc<App>, gid: String, h: HeaderMap, tid: Option<String>, phase: Option<String>, kind: &'static str) -> Response {
    let Some(token) = group_access(&gid, &h) else { return reads_headers(plain(StatusCode::FORBIDDEN)) };
    let tid = match tid {
        None => None,
        Some(t) if !t.is_empty() && t.len() <= 18 && t.bytes().all(|b| b.is_ascii_digit()) => Some(t.parse::<i64>().unwrap()),
        Some(_) => return reads_headers(plain(StatusCode::NOT_FOUND)),
    };
    let phase = phase.unwrap_or_else(|| "all".into());
    if !matches!(phase.as_str(), "all" | "early" | "playoff") {
        return reads_headers(plain(StatusCode::BAD_REQUEST));
    }
    let key = format!("{kind}|{gid}|{tid:?}|{phase}|{}", auth::digest(&token));
    let _slot = app.slots.acquire().await.unwrap();
    let tiers = app.tiers.read().unwrap().clone();
    let app2 = app.clone();
    let gid2 = gid.clone();
    let res = with_deadline(move || {
        app2.reads.read(|c| {
            // check_group reads live.league_groups
            let row: Option<String> = rusqlite::OptionalExtension::optional(
                c.query_row("SELECT token FROM live.league_groups WHERE gid=?1", [gid2.as_str()], |r| r.get(0)))?;
            if !row.map_or(false, |t| t.len() == token.len() && subtle::ConstantTimeEq::ct_eq(t.as_bytes(), token.as_bytes()).into()) {
                return Ok(ReadOut::Forbidden);
            }
            Ok(match (kind, tid) {
                ("availability", _) => ReadOut::Json(reads::availability(c, &gid2)?),
                (_, None) => ReadOut::Json(reads::events(c, &gid2)?),
                (_, Some(t)) => match reads::standings(c, &gid2, t, &phase, &tiers)? {
                    Some(v) => ReadOut::Json(v),
                    None => ReadOut::NotFound,
                },
            })
        })
    })
    .await;
    let r = match res {
        Ok(ReadOut::Json(v)) => {
            if kind == "standings" && tid.is_some() && app.tiers.read().unwrap().is_empty() {
                plain(StatusCode::SERVICE_UNAVAILABLE)
            } else {
                json_body(&app, &key, &v, &h)
            }
        }
        Ok(ReadOut::Forbidden) => plain(StatusCode::FORBIDDEN),
        Ok(ReadOut::NotFound) => plain(StatusCode::NOT_FOUND),
        Err(e) => db_error(&app, &key, e, StatusCode::SERVICE_UNAVAILABLE),
    };
    reads_headers(r)
}

async fn availability(State(app): State<Arc<App>>, Path(gid): Path<String>, h: HeaderMap) -> Response {
    read_route(app, gid, h, None, None, "availability").await
}
async fn events(State(app): State<Arc<App>>, Path(gid): Path<String>, Query(q): Query<HashMap<String, String>>, h: HeaderMap) -> Response {
    read_route(app, gid, h, None, q.get("phase").cloned(), "standings").await
}
async fn standings(State(app): State<Arc<App>>, Path((gid, tid)): Path<(String, String)>, Query(q): Query<HashMap<String, String>>, h: HeaderMap) -> Response {
    read_route(app, gid, h, Some(tid), q.get("phase").cloned(), "standings").await
}
async fn reads_asset(State(app): State<Arc<App>>, Path(name): Path<String>) -> Response {
    let mime = match name.as_str() {
        "event_players.js" => "text/javascript; charset=utf-8",
        "event_players.css" => "text/css; charset=utf-8",
        _ => return reads_headers(plain(StatusCode::NOT_FOUND)),
    };
    reads_headers(asset(app.reads_assets.clone(), &name, mime, "public, no-cache").await)
}
async fn health(State(app): State<Arc<App>>) -> Response {
    let ready = !app.tiers.read().unwrap().is_empty();
    let status = if ready { StatusCode::OK } else { StatusCode::SERVICE_UNAVAILABLE };
    reads_headers((status, axum::Json(serde_json::json!({"ready": ready}))).into_response())
}

pub fn router(app: Arc<App>) -> Router {
    Router::new()
        .route("/cs-league/major/{gid}", get(major_get).post(major_post))
        .route("/cs-league/static/major.js", get(major_js))
        .route("/cs-league/static/major.css", get(major_css))
        .route("/cs-league/read/opponent-availability/{gid}", get(availability))
        .route("/cs-league/read/event-players/{gid}", get(events))
        .route("/cs-league/read/event-players/{gid}/{tid}", get(standings))
        .route("/cs-league/read/assets/{name}", get(reads_asset))
        .route("/cs-league/read/health", get(health))
        .layer(tower_http::compression::CompressionLayer::new().gzip(true))
        .with_state(app)
}

/// Card tiers for the standings, from the AstrBot card catalog (as cs-league-reads does).
pub async fn refresh_tiers(app: Arc<App>, url: String) {
    let client = reqwest::Client::builder().timeout(std::time::Duration::from_secs(8)).build().unwrap();
    let mut etag = String::new();
    loop {
        let mut req = client.get(&url);
        if !etag.is_empty() {
            req = req.header(header::IF_NONE_MATCH, etag.clone());
        }
        match req.send().await {
            Ok(r) if r.status() == StatusCode::NOT_MODIFIED => {}
            Ok(r) if r.status().is_success() => {
                let tag = r.headers().get(header::ETAG).and_then(|v| v.to_str().ok()).unwrap_or("").to_string();
                match r.json::<Value>().await {
                    Ok(v) => {
                        let mut t = Map::new();
                        for c in v["cards"].as_array().into_iter().flatten() {
                            if let Some(id) = c["id"].as_str() {
                                t.insert(id.to_string(), c["tier"].clone());
                            }
                        }
                        if t.is_empty() {
                            tracing::warn!("empty card catalog");
                        } else {
                            *app.tiers.write().unwrap() = t;
                            etag = tag;
                        }
                    }
                    Err(e) => tracing::warn!("card catalog: {e}"),
                }
            }
            Ok(r) => tracing::warn!("card catalog: HTTP {}", r.status()),
            Err(e) => tracing::warn!("card catalog: {e}"),
        }
        let wait = if app.tiers.read().unwrap().is_empty() { 3 } else { 60 };
        tokio::time::sleep(std::time::Duration::from_secs(wait)).await;
    }
}
