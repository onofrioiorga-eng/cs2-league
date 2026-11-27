//! league-core: CS league service in Rust.  Stage 2: read endpoints only (shadow, side by side with the
//! Python services).  See ../README.md.
mod auth;
mod db;
mod http;
mod major;
mod majorsvc;
mod matchloop;
mod worker;
mod py;
mod quotes;
mod reads;
mod tbets;
mod pyrandom;
mod catalog;
mod catalog_consts;
mod web;

use anyhow::{bail, Context, Result};
use serde_json::{Map, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

fn args() -> (String, HashMap<String, String>, Vec<String>) {
    let mut it = std::env::args().skip(1);
    let cmd = it.next().unwrap_or_default();
    let (mut opts, mut rest) = (HashMap::new(), Vec::new());
    while let Some(a) = it.next() {
        if let Some(k) = a.strip_prefix("--") {
            opts.insert(k.to_string(), it.next().unwrap_or_default());
        } else {
            rest.push(a);
        }
    }
    (cmd, opts, rest)
}

fn opt(o: &HashMap<String, String>, k: &str) -> Result<PathBuf> {
    Ok(PathBuf::from(o.get(k).with_context(|| format!("--{k} is required"))?))
}

fn main() -> Result<()> {
    tracing_subscriber::fmt().with_writer(std::io::stderr).with_ansi(false).with_env_filter(
        tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into())).init();
    let (cmd, o, rest) = args();
    match cmd.as_str() {
        "serve" => serve(&o),
        "dump" => dump(&o, &rest),
        "loop" => run_loop(&o, false),
        "tourney-loop" => run_loop(&o, true),
        "betting-view" => betting_view(&o, &rest),
        "web" => web_serve(&o),
        "major" => major_serve(&o),
        "all" => run_all(&o),
        "pyrandom-check" => pyrandom_check(&rest),
        "cards-view" => { let db = rusqlite::Connection::open_with_flags(db::uri(&opt(&o, "db")?), rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI)?; println!("{}", catalog::Catalog::build(&opt(&o, "plugin")?, &db)?.card_list()?); Ok(()) }
        "card-views" => { let db = rusqlite::Connection::open_with_flags(db::uri(&opt(&o, "db")?), rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI)?; println!("{}", catalog::Catalog::build(&opt(&o, "plugin")?, &db)?.card_details()?); Ok(()) }
        "catalog-dump" => { let db = rusqlite::Connection::open_with_flags(db::uri(&opt(&o, "db")?), rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI)?; println!("{}", catalog::Catalog::build(&opt(&o, "plugin")?, &db)?.dump()); Ok(()) }
        _ => bail!("usage: league-core serve --live DB --cache DB --quotes FILE --listen ADDR --cards URL --major-assets DIR --reads-assets DIR [--busy-ms N]\n       league-core dump --live DB --cache DB --quotes FILE --tiers FILE NOW..."),
    }
}

/// `web --db DB --state DIR --plugin-root DIR --worker league_worker.py [--python python] [--listen ADDR] [--workers N]`:
/// all 6190 requests through league-core (plugin handlers in Python workers, SQL on league-core's connections).
fn web_serve(o: &HashMap<String, String>) -> Result<()> {
    let spec = worker::Spec {
        python: o.get("python").cloned().unwrap_or_else(|| "python3".into()),
        script: opt(o, "worker")?,
        plugin_root: opt(o, "plugin-root")?,
        state: opt(o, "state")?,
        engine: "_web".into(),
        env: vec![],
    };
    let n: usize = o.get("workers").map_or(Ok(4), |v| v.parse())?;
    let spec_qq = spec.clone();
    let spec_tick = spec.clone();
    let spec_jobs = spec.clone();
    let replay = o.contains_key("replay");
    let outbox_render = o.contains_key("outbox-render");
    if replay {
        web::REPLAY.store(true, std::sync::atomic::Ordering::Relaxed);
        tracing::warn!("REPLAY TEST MODE: step markers and /__lc/tick enabled");
    }
    let (db_path, state_dir) = (opt(o, "db")?, opt(o, "state")?);
    // the plugin stores' start-up migrations, once, through league-core (AstrBot ran them in Main.__init__)
    if !o.contains_key("no-startup") {
        let boot = web::Pool::new(worker::Spec { engine: "_startup".into(), ..spec.clone() }, opt(o, "db")?, 1, Duration::from_secs(600))?;
        let r = boot.call(&serde_json::json!({"op": "startup"}))?;
        tracing::info!("start-up migrations: {r}");
    }
    let pool = web::Pool::new(spec, opt(o, "db")?, n, Duration::from_secs(o.get("timeout").map_or(Ok(30), |v| v.parse())?))?;
    web::watch_reload(state_dir.clone());
    let listen = o.get("listen").cloned().unwrap_or_else(|| "127.0.0.1:6191".into());
    tokio::runtime::Builder::new_multi_thread().worker_threads(2).max_blocking_threads(n + 4).enable_all().build()?.block_on(async move {
        tracing::info!("league-core web listening on {listen}, {n} workers");
        let qq_spec = worker::Spec { engine: "_qq".into(), ..spec_qq };
        let qq = web::QqPool::new(qq_spec, &db_path, Duration::from_secs(60))?;
        // heartbeat for AstrBot (6190 forwarding and QQ commands): it serves itself when this file is older than 5 s
        let alive = state_dir.join("league-core-web-alive");
        tokio::spawn(async move {
            loop {
                let now = format!("{:?}", http::now());
                matchloop::write_atomic(&alive, &now);
                matchloop::write_atomic(&alive.with_file_name("league-core-qq-alive"), &now); // task B's adapter
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
        });
        // main.py's background loops (switch file league-core-jobs-enable): the same periods as main.py
        let jobs_spec = worker::Spec { engine: "_jobs".into(), ..spec_jobs.clone() };
        let jobs_pool = web::Pool::new(jobs_spec, db_path.clone(), 1, Duration::from_secs(600))?;
        let mut jobs = vec![("payroll", 0.0, 300.0, 300.0), ("trade_digest", 60.0, 60.0, 60.0),
            ("academy_notices", 0.0, 15.0, 15.0), ("member_sync", 0.0, 900.0, 30.0)];
        // pictures of outbox rows for the thin adapter (rollout batch 6); the full plugin renders them itself
        if outbox_render {
            jobs.push(("outbox_render", 0.0, 3.0, 3.0));
        }
        web::run_jobs(jobs_pool, state_dir.clone(), jobs, true);
        let vac_spec = worker::Spec { engine: "_vac".into(), ..spec_jobs };
        let vac_pool = web::Pool::new(vac_spec, db_path.clone(), 1, Duration::from_secs(3600))?;
        web::run_jobs(vac_pool, state_dir.clone(), vec![("vac", 180.0, 6.0 * 3600.0, 6.0 * 3600.0)], false);
        let outbox = web::Outbox::open(&db_path)?;
        let mut internal = axum::Router::new()
            .route("/qq/command", axum::routing::post(web::qq_command).with_state(qq))
            .route("/outbox/pending", axum::routing::get(web::outbox_pending).with_state(outbox.clone()))
            .route("/outbox/done", axum::routing::post(web::outbox_done).with_state(outbox));
        if replay {
            // replay tests: league-core's own match / tournament loop, one iteration per request, no timers
            let cfg = matchloop::Config { db: db_path.clone(), state: state_dir.clone(), python: spec_tick.python.clone(),
                script: spec_tick.script.clone(), plugin_root: spec_tick.plugin_root.clone(), roots: HashMap::new(),
                sim_workers: 1, call_timeout: Duration::from_secs(600), astrbot_grace: None, worker_env: vec![] };
            let ml = matchloop::MatchLoop::new(cfg)?;
            web::install_markers(ml.conn())?;
            internal = internal.route("/__lc/tick", axum::routing::post(web::tick).with_state(Arc::new(web::Ticker(Mutex::new(ml)))));
        }
        let internal = internal.layer(axum::middleware::from_fn(web::internal_only));
        // par-D: /cs-league/read/ answered in this process (--reads-cache), and optionally 6194 / 6193 (--major-src)
        if o.contains_key("major-src") {
            for (addr, router) in majorsvc::start(o)? {
                let l = tokio::net::TcpListener::bind(&addr).await?;
                tracing::info!("league-core major/reads listening on {addr}");
                tokio::spawn(async move { axum::serve(l, router).with_graceful_shutdown(majorsvc::shutdown()).await });
            }
        } else if majorsvc::reads_app(o)?.is_some() {
            tracing::info!("/cs-league/read/ served in this process");
        }
        let app = axum::Router::new().merge(internal).fallback(web::handle).with_state(pool);
        let stop = async {
            let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
            tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = term.recv() => {} }
        };
        // unix:PATH (the state directory, shared with AstrBot: league-core keeps --network none) or HOST:PORT
        if let Some(path) = listen.strip_prefix("unix:") {
            let _ = std::fs::remove_file(path);
            let listener = tokio::net::UnixListener::bind(path)?;
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o666))?;
            axum::serve(listener, app).with_graceful_shutdown(stop).await?;
        } else {
            let listener = tokio::net::TcpListener::bind(&listen).await?;
            axum::serve(listener, app).with_graceful_shutdown(stop).await?;
        }
        Ok(())
    })
}

/// `major`: 6194 (league-major) and 6193 (league-reads) in league-core, nothing else (no 6190, QQ or jobs); options
/// in majorsvc::start.  Plugin reloads by AstrBot (league-core-web-reload) replace the Major workers too.
fn major_serve(o: &HashMap<String, String>) -> Result<()> {
    let state = opt(o, "state")?;
    let n: usize = o.get("major-workers").map_or(Ok(2), |v| v.parse())?;
    tokio::runtime::Builder::new_multi_thread().worker_threads(2).max_blocking_threads(n + 8).enable_all().build()?.block_on(async move {
        web::watch_reload(state);
        let mut tasks = vec![];
        for (addr, router) in majorsvc::start(o)? {
            let l = tokio::net::TcpListener::bind(&addr).await?;
            tracing::info!("league-core major/reads listening on {addr}");
            tasks.push(tokio::spawn(async move { axum::serve(l, router).with_graceful_shutdown(majorsvc::shutdown()).await }));
        }
        for t in tasks {
            t.await??;
        }
        tracing::info!("stop signal: requests in flight finished");
        Ok(())
    })
}

fn serve(o: &HashMap<String, String>) -> Result<()> {
    let busy = Duration::from_millis(o.get("busy-ms").map_or(Ok(250), |v| v.parse())?);
    let live = opt(o, "live")?;
    let app = Arc::new(http::App::new(
        db::Db::new(live.clone(), None, busy),
        db::Db::new(opt(o, "cache")?, Some(live), busy),
        quotes::Quotes::new(opt(o, "quotes")?),
        opt(o, "major-assets")?,
        opt(o, "reads-assets")?,
    ));
    let listen = o.get("listen").cloned().unwrap_or_else(|| "127.0.0.1:6295".into());
    let cards = o.get("cards").cloned();
    tokio::runtime::Builder::new_multi_thread().worker_threads(2).max_blocking_threads(8).enable_all().build()?.block_on(async move {
        if let Some(url) = cards {
            tokio::spawn(http::refresh_tiers(app.clone(), url));
        }
        let listener = tokio::net::TcpListener::bind(&listen).await?;
        tracing::info!("league-core listening on {listen}");
        axum::serve(listener, http::router(app))
            .with_graceful_shutdown(async { let _ = tokio::signal::ctrl_c().await; })
            .await?;
        Ok(())
    })
}

/// Same keys as tools/stage2_ref.py, for the field-by-field comparison with the Python services.
fn dump(o: &HashMap<String, String>, nows: &[String]) -> Result<()> {
    let live = opt(o, "live")?;
    let major_db = db::Db::new(live.clone(), None, Duration::from_secs(5));
    let reads_db = db::Db::new(opt(o, "cache")?, Some(live), Duration::from_secs(5));
    let snapshot = quotes::Quotes::new(opt(o, "quotes")?).snapshot();
    let tiers: Map<String, Value> = serde_json::from_slice(&std::fs::read(opt(o, "tiers")?)?)?;
    let mut out = Map::new();
    let groups: Vec<String> = major_db.read(|c| {
        let mut q = c.prepare("SELECT gid FROM league_groups ORDER BY gid")?;
        let v = q.query_map([], |r| r.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        Ok(v)
    })?;
    for now in nows {
        let now: f64 = now.parse()?;
        for gid in &groups {
            let uids: Vec<String> = major_db.read(|c| {
                let mut v: Vec<String> = c.prepare("SELECT DISTINCT uid FROM cs_sg26_tickets WHERE gid=?1 ORDER BY uid")?
                    .query_map([gid], |r| r.get(0))?.collect::<rusqlite::Result<_>>()?;
                v.extend(c.prepare("SELECT uid FROM league_members WHERE gid=?1 AND active AND uid NOT IN
                    (SELECT uid FROM cs_sg26_tickets WHERE gid=?1) ORDER BY uid LIMIT 3")?
                    .query_map([gid], |r| r.get::<_, String>(0))?.collect::<rusqlite::Result<Vec<_>>>()?);
                v.push("999999999".into());
                Ok(v)
            })?;
            for uid in std::iter::once(None).chain(uids.iter().map(|u| Some(u.as_str()))) {
                let v = major_db.read(|c| major::web_view(c, gid, uid, now, &snapshot))?;
                out.insert(format!("major|{}|{gid}|{}", py::float_str(now), uid.unwrap_or("")), v);
            }
        }
    }
    for gid in &groups {
        reads_db.read(|c| {
            out.insert(format!("availability|{gid}"), reads::availability(c, gid)?);
            let ev = reads::events(c, gid)?;
            for e in ev.as_array().unwrap() {
                let tid = e["id"].as_i64().unwrap();
                for phase in ["all", "early", "playoff"] {
                    let v = reads::standings(c, gid, tid, phase, &tiers)?.unwrap_or(Value::Null);
                    out.insert(format!("standings|{gid}|{tid}|{phase}"), v);
                }
            }
            out.insert(format!("events|{gid}"), ev);
            Ok(())
        })?;
    }
    serde_json::to_writer(std::io::stdout().lock(), &out)?;
    Ok(())
}

/// The match loop.  `--clock stdin`: test mode, driven by lines `tick NOW` / `resume NOW` / `reload`
/// (answers `done ERRORS`); otherwise real time, one tick per second.
/// `pyrandom-check FILE`: replay CPython random vectors (tools/pyrandom_vectors.py), print mismatches.
fn pyrandom_check(files: &[String]) -> Result<()> {
    use std::io::BufRead;
    let (mut cases, mut ops, mut bad) = (0, 0, 0);
    for line in std::io::BufReader::new(std::fs::File::open(&files[0])?).lines() {
        let v: Value = serde_json::from_str(&line?)?;
        let seed = &v["seed"];
        let mut r = if let Some(i) = seed.get("int") {
            let n = num_be(i.as_str().unwrap());
            pyrandom::PyRandom::from_int_be(&n)
        } else if let Some(s) = seed["str"].as_str() {
            pyrandom::PyRandom::from_str_seed(s)
        } else {
            pyrandom::PyRandom::from_bytes_seed(&hex::decode(seed["bytes"].as_str().unwrap())?)
        };
        cases += 1;
        for op in v["ops"].as_array().unwrap() {
            ops += 1;
            let (name, a, want) = (op[0].as_str().unwrap(), &op[1], &op[2]);
            let i = |k: usize| a[k].as_i64().unwrap();
            let got: Value = match name {
                "random" => serde_json::json!(r.random()),
                "getrandbits" => serde_json::json!(r.getrandbits(i(0) as u32)),
                "randrange" => serde_json::json!(r.randrange(i(0), i(1))),
                "randint" => serde_json::json!(r.randint(i(0), i(1))),
                "choice" => { let s: Vec<i64> = (0..i(0)).collect(); serde_json::json!(*r.choice(&s)) }
                "shuffle" => { let mut s: Vec<i64> = (0..i(0)).collect(); r.shuffle(&mut s); serde_json::json!(s) }
                "sample" => serde_json::json!(r.sample_indices(i(0) as usize, i(1) as usize)),
                "uniform" => serde_json::json!(r.uniform(a[0].as_f64().unwrap(), a[1].as_f64().unwrap())),
                "choices" => serde_json::json!(r.choices_indices(i(0) as usize, None, i(1) as usize)),
                "wchoices" => { let w: Vec<f64> = a[2].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
                                serde_json::json!(r.choices_indices(i(0) as usize, Some(&w), i(1) as usize)) }
                _ => bail!("op {name}"),
            };
            let same = match (&got, want) {
                (Value::Number(g), Value::Number(w)) if g.is_f64() || w.is_f64() => g.as_f64().map(f64::to_bits) == w.as_f64().map(f64::to_bits),
                _ => &got == want,
            };
            if !same {
                bad += 1;
                if bad <= 5 { eprintln!("case {cases} {name} {a}: got {got} want {want}"); }
                break; // the stream is off from here on
            }
        }
    }
    println!("cases {cases} ops {ops} mismatches {bad}");
    Ok(())
}

/// decimal string of a non-negative integer -> big-endian bytes
fn num_be(s: &str) -> Vec<u8> {
    let mut out: Vec<u8> = vec![0];
    for ch in s.bytes() {
        let mut carry = (ch - b'0') as u32;
        for b in out.iter_mut().rev() {
            let v = *b as u32 * 10 + carry;
            *b = (v & 0xff) as u8;
            carry = v >> 8;
        }
        while carry > 0 { out.insert(0, (carry & 0xff) as u8); carry >>= 8; }
    }
    out
}

/// `betting-view --db DB KEY...` (KEY = gid or gid:uid): BetStore.web_view of each key, one JSON object.
fn betting_view(o: &HashMap<String, String>, keys: &[String]) -> Result<()> {
    let db = rusqlite::Connection::open_with_flags(db::uri(&opt(o, "db")?),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI)?;
    db.busy_timeout(Duration::from_secs(5))?;
    db.execute_batch("BEGIN")?;
    let mut out = Map::new();
    for k in keys {
        let (gid, uid) = match k.split_once(':') { Some((g, u)) => (g, Some(u)), None => (k.as_str(), None) };
        out.insert(k.clone(), tbets::web_view(&db, gid, uid)?);
    }
    db.execute_batch("COMMIT")?;
    println!("{}", Value::Object(out));
    Ok(())
}

/// `all`: the single league-core process (single writer, single code copy): the BO3 match loop and the tournament
/// loop on their own threads (own connections and workers, exactly as `loop` / `tourney-loop`), and the 6190 channel
/// with QQ commands and the background jobs (`web`) on the main thread.  Options: those of `loop` and `web`.
/// SIGTERM: the web server stops, each loop finishes its current tick, then the process exits.
fn run_all(o: &HashMap<String, String>) -> Result<()> {
    let stop = Arc::new(std::sync::atomic::AtomicBool::new(false));
    for sig in [signal_hook::consts::SIGTERM, signal_hook::consts::SIGINT] {
        signal_hook::flag::register(sig, stop.clone())?;
    }
    let matches = make_loop(o)?;
    let mut ot = o.clone();
    ot.remove("runner");
    ot.remove("runner-equiv");                 // the round runner serves 3D rounds; tournaments compute in sub-processes
    let tourneys = make_loop(&ot)?;
    let (s1, s2) = (stop.clone(), stop.clone());
    let h1 = std::thread::Builder::new().name("matches".into()).spawn(move || drive_loop(matches, false, s1))?;
    let h2 = std::thread::Builder::new().name("tourneys".into()).spawn(move || drive_loop(tourneys, true, s2))?;
    let web = web_serve(o);
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    for (name, h) in [("matches", h1), ("tourneys", h2)] {
        match h.join() {
            Ok(Err(e)) => tracing::error!("{name} loop: {e:#}"),
            Err(_) => tracing::error!("{name} loop panicked"),
            Ok(Ok(())) => {}
        }
    }
    web
}

/// The match loop's configuration from the command line (loop, tourney-loop, all).
fn make_loop(o: &HashMap<String, String>) -> Result<matchloop::MatchLoop> {
    let mut roots = HashMap::new();
    if let Some(list) = o.get("engine-roots") {
        for item in list.split(',').filter(|s| !s.is_empty()) {
            let (k, v) = item.split_once('=').context("--engine-roots VERSION=DIR,...")?;
            roots.insert(k.to_string(), PathBuf::from(v));
        }
    }
    let cfg = matchloop::Config {
        db: opt(o, "db")?,
        state: opt(o, "state")?,
        python: o.get("python").cloned().unwrap_or_else(|| "python3".into()),
        script: opt(o, "worker")?,
        plugin_root: opt(o, "plugin-root")?,
        roots,
        sim_workers: o.get("sim-workers").map_or(Ok(3), |v| v.parse())?,
        call_timeout: Duration::from_secs(o.get("timeout").map_or(Ok(120), |v| v.parse())?),
        astrbot_grace: o.get("astrbot-grace").map(|v| v.parse()).transpose()?,
        worker_env: match (o.get("runner"), o.get("runner-equiv")) {
            (Some(r), Some(e)) => vec![("LEAGUE_CORE_RUNNER".into(), r.clone()), ("LEAGUE_CORE_RUNNER_EQUIV".into(), e.clone())],
            (None, None) => vec![],
            _ => anyhow::bail!("--runner and --runner-equiv go together"),
        },
    };
    matchloop::MatchLoop::new(cfg)
}

fn run_loop(o: &HashMap<String, String>, tourneys: bool) -> Result<()> {
    let mut ml = make_loop(o)?;
    if o.get("clock").map(String::as_str) == Some("stdin") {
        use std::io::BufRead;
        let stdout = std::io::stdout();
        for line in std::io::stdin().lock().lines() {
            let line = line?;
            let mut parts = line.split_whitespace();
            let reply = match (parts.next(), parts.next().map(str::parse::<f64>)) {
                (Some("tick"), Some(Ok(now))) => format!("done {}", ml.tick(now)?),
                (Some("resume"), Some(Ok(now))) => { let (g, n) = ml.resume(now)?; format!("done {g} {n}") }
                (Some("reload"), _) => { ml.reload(); "done 0".into() }
                (Some("stats"), _) => format!("done {:?}", ml.stats),
                (Some("runner-stats"), _) => format!("done {}", ml.runner_stats()),
                (Some("tourney"), Some(Ok(now))) => {
                    let sync = parts.next() == Some("sync");
                    format!("done {}", ml.tourney_tick(now, sync, Duration::from_secs(7200))?)
                }
                (Some("tourney-idle"), _) => format!("done {}", ml.tourney_idle()?),
                _ => format!("error {line}"),
            };
            use std::io::Write;
            writeln!(stdout.lock(), "{reply}")?;
        }
        return Ok(());
    }
    // SIGTERM / SIGINT (docker stop): finish the current tick, stop the workers, exit; the plugin takes over
    // OWNER_GRACE seconds after the last heartbeat.
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    for sig in [signal_hook::consts::SIGTERM, signal_hook::consts::SIGINT] {
        signal_hook::flag::register(sig, stop.clone())?;
    }
    drive_loop(ml, tourneys, stop)
}

/// The real-time loop until `stop`: BO3 matches every second, or tournaments every 30 s.
fn drive_loop(mut ml: matchloop::MatchLoop, tourneys: bool, stop: Arc<std::sync::atomic::AtomicBool>) -> Result<()> {
    if !tourneys {
        let (gap, shifted) = ml.resume(http::now())?;
        tracing::info!("BO3 比赛恢复：停机 {gap:.1} 秒，{shifted} 场进行中比赛的倒计时已顺延");
    }
    // tournaments: main.run_tourneys ticks every 30 s; matches: every second
    let period = Duration::from_secs(if tourneys { 30 } else { 1 });
    while !stop.load(std::sync::atomic::Ordering::Relaxed) {
        let started = std::time::Instant::now();
        if tourneys {
            match ml.tourney_tick(http::now(), false, Duration::from_secs(600)) {
                Ok(v) if v["notes"].as_u64().unwrap_or(0) > 0 => tracing::info!("赛事推进：{} 条播报写入发件箱", v["notes"]),
                Ok(_) => {}
                Err(e) => tracing::error!("赛事推进失败，将重试: {e:#}"),
            }
        } else {
            if let Err(e) = ml.tick(http::now()) {
                tracing::error!("BO3比赛推进失败，将重试: {e:#}");
            }
            if let Some(line) = ml.timing.report(Duration::from_secs(60)) {
                tracing::info!("推进耗时(ms，近 60 秒): {line}");
            }
        }
        let pause = period.saturating_sub(started.elapsed()).max(Duration::from_millis(200));
        let until = std::time::Instant::now() + pause;
        while std::time::Instant::now() < until && !stop.load(std::sync::atomic::Ordering::Relaxed) {
            std::thread::sleep(Duration::from_millis(50));
        }
    }
    tracing::info!("stop signal: match loop ended after a complete tick");
    drop(ml); // workers are killed with their pools
    Ok(())
}
