//! Group links and manager sessions (MatchStore.group_auth / _auth / _member of matches.py).
use anyhow::Result;
use rusqlite::{Connection, OptionalExtension};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;

pub enum Denied {
    /// 403, message shown as plain text
    Group(&'static str),
    /// 401, message shown as plain text
    Manager(&'static str),
}

pub const GROUP_INVALID: &str = "群访问链接无效，请在群内发送 #联赛网页。";
pub const SESSION_INVALID: &str = "经理登录已失效，请重新配对。";
pub const NOT_MEMBER: &str = "仅本群有效成员可参加。";

pub fn digest(value: &str) -> String {
    hex::encode(Sha256::digest(value.as_bytes()))
}

/// Ok(true) when `token` is the group's link token (constant-time compare).
pub fn group_ok(db: &Connection, gid: &str, token: &str) -> Result<bool> {
    let row: Option<String> = db
        .query_row("SELECT token FROM league_groups WHERE gid=?1", [gid], |r| r.get(0))
        .optional()?;
    Ok(row.map_or(false, |t| t.len() == token.len() && bool::from(t.as_bytes().ct_eq(token.as_bytes()))))
}

/// The manager uid of a session token, or the message of the 401 the Python service sends.
pub fn manager(db: &Connection, gid: &str, token: &str, now: f64) -> Result<std::result::Result<String, &'static str>> {
    let uid: Option<String> = db
        .query_row(
            "SELECT uid FROM cs_sessions WHERE token_hash=?1 AND gid=?2 AND (expires IS NULL OR expires>?3)",
            rusqlite::params![digest(token), gid, now],
            |r| r.get(0),
        )
        .optional()?;
    let Some(uid) = uid else { return Ok(Err(SESSION_INVALID)) };
    let active: Option<rusqlite::types::Value> = db
        .query_row("SELECT active FROM league_members WHERE gid=?1 AND uid=?2", [gid, uid.as_str()], |r| r.get(0))
        .optional()?;
    let ok = match active {
        Some(rusqlite::types::Value::Integer(i)) => i != 0,
        Some(rusqlite::types::Value::Real(f)) => f != 0.0,
        Some(rusqlite::types::Value::Text(t)) => !t.is_empty(),
        _ => false,
    };
    Ok(if ok { Ok(uid) } else { Err(NOT_MEMBER) })
}
