//! Read-only SQLite access.  Long-lived connections (no per-request open), each request in one
//! deferred read transaction (a consistent snapshot, as the Python code does with BEGIN), a short busy
//! timeout instead of the 15 s of the Python stores: when the shared database is locked the HTTP layer
//! answers from its cache of the last good response instead of queueing.
use anyhow::Result;
use rusqlite::{Connection, OpenFlags};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

pub struct Db {
    main: PathBuf,
    attach_live: Option<PathBuf>,
    busy: Duration,
    idle: Mutex<Vec<Connection>>,
}

pub fn uri(path: &Path) -> String {
    let p = path.to_string_lossy().replace('\\', "/");
    let p = if p.as_bytes().get(1) == Some(&b':') { format!("/{p}") } else { p };
    format!("file:{p}?mode=ro")
}

impl Db {
    /// `main` opened read-only; with `attach_live`, that database is attached read-only as `live`.
    pub fn new(main: PathBuf, attach_live: Option<PathBuf>, busy: Duration) -> Db {
        Db { main, attach_live, busy, idle: Mutex::new(Vec::new()) }
    }

    fn open(&self) -> Result<Connection> {
        let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI | OpenFlags::SQLITE_OPEN_NO_MUTEX;
        let conn = Connection::open_with_flags(uri(&self.main), flags)?;
        conn.busy_timeout(self.busy)?;
        if let Some(live) = &self.attach_live {
            conn.execute("ATTACH DATABASE ?1 AS live", [uri(live)])?;
        }
        conn.execute_batch("PRAGMA query_only=ON")?;
        Ok(conn)
    }

    /// Run `f` inside one read transaction on a pooled connection.
    pub fn read<R>(&self, f: impl FnOnce(&Connection) -> Result<R>) -> Result<R> {
        let conn = match self.idle.lock().unwrap().pop() {
            Some(c) => c,
            None => self.open()?,
        };
        conn.execute_batch("BEGIN")?;
        let out = f(&conn);
        let end = conn.execute_batch(if out.is_ok() { "COMMIT" } else { "ROLLBACK" });
        if end.is_ok() && conn.is_autocommit() {
            let mut idle = self.idle.lock().unwrap();
            if idle.len() < 8 {
                idle.push(conn);
            }
        }
        out
    }
}

/// True when the error is SQLite telling us another process holds the lock.
pub fn is_busy(e: &anyhow::Error) -> bool {
    e.chain().any(|c| {
        matches!(c.downcast_ref::<rusqlite::Error>(),
            Some(rusqlite::Error::SqliteFailure(f, _))
                if matches!(f.code, rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked))
    })
}
