//! Engine worker processes (worker/league_worker.py) and the SQL bridge.
//!
//! A worker runs the plugin's Python match code; every statement it issues comes back here and runs on
//! the connection (and inside the transaction) league-core owns.  Python sqlite3 semantics are kept for
//! the results: rows as JSON arrays, `rowcount` = changes for DML and -1 for queries, `lastrowid` after
//! INSERT/REPLACE, constraint failures reported as IntegrityError.
use anyhow::{bail, Context, Result};
use base64::Engine as _;
use rusqlite::types::{Value as SqlValue, ValueRef};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

#[derive(Clone)]
pub struct Spec {
    pub python: String,
    pub script: PathBuf,
    pub plugin_root: PathBuf,
    pub state: PathBuf,
    pub engine: String,
    /// extra environment of the worker (stage 4: LEAGUE_CORE_RUNNER, LEAGUE_CORE_RUNNER_EQUIV)
    pub env: Vec<(String, String)>,
}

pub struct Worker {
    pub spec: Spec,
    child: Child,
    stdin: ChildStdin,
    lines: Receiver<String>,
    pub calls: u64,
}

#[derive(Debug)]
#[allow(dead_code)] // `kind` (Python exception class) is kept for logs / debugging
pub struct WorkerError {
    pub message: String,
    pub kind: String,
}
impl std::fmt::Display for WorkerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.message)
    }
}
impl std::error::Error for WorkerError {}

impl Worker {
    pub fn spawn(spec: Spec) -> Result<Worker> {
        let mut child = Command::new(&spec.python)
            .arg("-B").arg("-u").arg(&spec.script)
            .arg(&spec.plugin_root).arg(&spec.state).arg(&spec.engine)
            .envs(spec.env.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit())
            .spawn()
            .with_context(|| format!("starting worker {:?}", spec.script))?;
        let stdin = child.stdin.take().unwrap();
        let stdout = child.stdout.take().unwrap();
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                match line {
                    Ok(l) => { if tx.send(l).is_err() { break } }
                    Err(_) => break,
                }
            }
        });
        let mut w = Worker { spec, child, stdin, lines: rx, calls: 0 };
        let hello = w.call(&json!({"op": "hello"}), None, Duration::from_secs(180))?;
        tracing::info!("worker {} ready: {hello}", w.spec.engine);
        Ok(w)
    }

    /// One request; SQL issued by the worker meanwhile runs on `db` (None: the request must not use SQL).
    pub fn call(&mut self, req: &Value, db: Option<&Connection>, timeout: Duration) -> Result<Value> {
        self.calls += 1;
        let deadline = Instant::now() + timeout;
        send_line(&mut self.stdin, req).context("worker stdin")?;
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            let line = match self.lines.recv_timeout(left) {
                Ok(l) => l,
                Err(RecvTimeoutError::Timeout) => {
                    let _ = self.child.kill();
                    bail!("worker {} timed out after {:?}", self.spec.engine, timeout)
                }
                Err(RecvTimeoutError::Disconnected) => bail!("worker {} exited", self.spec.engine),
            };
            let msg: Value = serde_json::from_str(&line).with_context(|| format!("worker protocol: {line:.200}"))?;
            if let Some(sql) = msg.get("sql").and_then(Value::as_str) {
                let reply = match db {
                    Some(db) => execute(db, sql, msg["params"].as_array().map(Vec::as_slice).unwrap_or(&[])),
                    None => json!({"error": "no database for this request", "kind": "operational"}),
                };
                send_line(&mut self.stdin, &reply)?;
            } else if let Some(script) = msg.get("script").and_then(Value::as_str) {
                let reply = match db.map(|d| d.execute_batch(script)) {
                    Some(Ok(())) => json!({"rows": [], "rowcount": -1, "lastrowid": null}),
                    Some(Err(e)) => json!({"error": e.to_string(), "kind": "operational"}),
                    None => json!({"error": "no database for this request", "kind": "operational"}),
                };
                send_line(&mut self.stdin, &reply)?;
            } else if let Some(ok) = msg.get("ok") {
                return Ok(ok.clone());
            } else if let Some(err) = msg.get("err") {
                tracing::debug!("worker trace: {}", msg["trace"].as_str().unwrap_or(""));
                return Err(WorkerError { message: err.as_str().unwrap_or("").to_string(),
                                         kind: msg["type"].as_str().unwrap_or("").to_string() }.into());
            } else {
                bail!("worker protocol: unexpected {line:.200}");
            }
        }
    }
}

/// One protocol line in a single write: serde_json's Display writes a value in many small pieces, and ChildStdin
/// is unbuffered, so `writeln!(stdin, "{v}")` costs one write(2) per piece (thousands for an escaped match state).
fn send_line(w: &mut ChildStdin, v: &Value) -> std::io::Result<()> {
    let mut buf = serde_json::to_vec(v).map_err(std::io::Error::other)?;
    buf.push(b'\n');
    w.write_all(&buf)?;
    w.flush()
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn param(v: &Value) -> Result<SqlValue> {
    Ok(match v {
        Value::Null => SqlValue::Null,
        Value::Bool(b) => SqlValue::Integer(*b as i64),
        Value::Number(n) if n.is_i64() => SqlValue::Integer(n.as_i64().unwrap()),
        Value::Number(n) if n.is_u64() => bail!("integer parameter out of range: {n}"),
        Value::Number(n) => SqlValue::Real(n.as_f64().unwrap()),
        Value::String(s) => SqlValue::Text(s.clone()),
        Value::Object(o) if o.contains_key("$b") => SqlValue::Blob(
            base64::engine::general_purpose::STANDARD.decode(o["$b"].as_str().unwrap_or(""))?),
        other => bail!("unsupported parameter {other}"),
    })
}

fn cell(v: ValueRef<'_>) -> Value {
    match v {
        ValueRef::Blob(b) => json!({"$b": base64::engine::general_purpose::STANDARD.encode(b)}),
        other => crate::py::sql(other),
    }
}

fn kind(e: &rusqlite::Error) -> &'static str {
    match e {
        rusqlite::Error::SqliteFailure(f, _) if f.code == rusqlite::ErrorCode::ConstraintViolation => "constraint",
        rusqlite::Error::SqliteFailure(f, _)
            if matches!(f.code, rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked) => "busy",
        _ => "operational",
    }
}

/// Execute one statement for the worker; never fails the transaction on SQL errors (as sqlite3: the
/// failing statement is undone, the transaction continues, the caller sees the exception).
pub fn execute(db: &Connection, sql: &str, params: &[Value]) -> Value {
    let run = || -> std::result::Result<Value, rusqlite::Error> {
        let mut stmt = db.prepare_cached(sql)?;
        let values: Vec<SqlValue> = params.iter().map(param).collect::<Result<_>>()
            .map_err(|e| rusqlite::Error::ToSqlConversionFailure(e.into()))?;
        let cols = stmt.column_count();
        let names: Vec<Value> = stmt.column_names().iter().map(|n| json!(n)).collect();
        let mut rows_out = Vec::new();
        {
            let mut rows = stmt.query(rusqlite::params_from_iter(values.iter()))?;
            while let Some(r) = rows.next()? {
                rows_out.push(Value::Array((0..cols).map(|i| cell(r.get_ref(i).unwrap())).collect()));
            }
        }
        let head = sql.trim_start().get(..7).unwrap_or("").to_ascii_uppercase();
        let insert = head.starts_with("INSERT") || head.starts_with("REPLACE");
        let rowcount = if cols > 0 { -1 } else { db.changes() as i64 };
        Ok(json!({"rows": rows_out, "rowcount": rowcount, "cols": names,
                  "lastrowid": if insert { json!(db.last_insert_rowid()) } else { Value::Null }}))
    };
    match run() {
        Ok(v) => v,
        Err(e) => json!({"error": e.to_string(), "kind": kind(&e)}),
    }
}

pub fn is_worker_error(e: &anyhow::Error) -> Option<&WorkerError> {
    e.downcast_ref::<WorkerError>()
}
