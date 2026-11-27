"""Custom team identity per manager per group: team name + emblem (preset builder) + optional uploaded logo.

Storage: league_teams in the league database (one row per gid/uid).
- name    : 2-16 chars, unique per group (case-insensitive), no '#', '@', control chars or line breaks
- emblem  : JSON {"shape":0-5,"icon":0-19,"c1":"#rrggbb","c2":"#rrggbb","text":"ABC"}, drawn by web/emblem.js
- logo    : optional uploaded image (png / jpeg / webp, <= 64 KB, the page resizes to 128x128 before upload);
            served by content hash at /cs-league/teamlogo/<hash>; overrides the preset emblem when present.
Group admins can clear a logo / name with #重置队徽 QQ号 (main.py).
"""
import base64
import hashlib
import json
import re
import sqlite3
import time

SCHEMA = '''CREATE TABLE IF NOT EXISTS league_teams(gid TEXT,uid TEXT,name TEXT,emblem TEXT,logo BLOB,logo_type TEXT,logo_hash TEXT,
updated REAL,PRIMARY KEY(gid,uid));
CREATE INDEX IF NOT EXISTS league_team_logo ON league_teams(logo_hash);'''
SHAPES, ICONS = 6, 20
LOGO_MAX = 64 * 1024
LOGO_TYPES = {'image/png': b'\x89PNG\r\n\x1a\n', 'image/jpeg': b'\xff\xd8\xff', 'image/webp': b'RIFF'}
NAME_BAD = re.compile(r'[#@\x00-\x1f\x7f​-‏ -‮﻿<>]')
HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


def ensure(db):
    db.executescript(SCHEMA)


def clean_name(name):
    if not isinstance(name, str):
        raise ValueError('队名无效。')
    name = re.sub(r'\s+', ' ', name).strip()
    if NAME_BAD.search(name):
        raise ValueError('队名不能包含 #、@、尖括号或特殊控制字符。')
    if not 2 <= len(name) <= 16:
        raise ValueError('队名长度需为 2–16 个字符。')
    return name


def clean_emblem(e):
    if not isinstance(e, dict):
        raise ValueError('队徽配置无效。')
    try:
        shape, icon = int(e.get('shape', 0)), int(e.get('icon', 0))
    except (TypeError, ValueError):
        raise ValueError('队徽配置无效。')
    c1, c2 = str(e.get('c1', '')), str(e.get('c2', ''))
    if not (0 <= shape < SHAPES and 0 <= icon < ICONS and HEX.match(c1) and HEX.match(c2)):
        raise ValueError('队徽配置无效。')
    text = re.sub(r'[^0-9A-Za-z]', '', str(e.get('text', '')))[:3].upper()
    return {'shape': shape, 'icon': icon, 'c1': c1.lower(), 'c2': c2.lower(), 'text': text}


def clean_logo(data_url):
    """'data:image/png;base64,...' -> (bytes, mime)."""
    m = re.match(r'^data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=\s]+)$', data_url or '')
    if not m:
        raise ValueError('图片格式不支持，请用 PNG / JPG / WebP。')
    mime = m.group(1)
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except Exception:
        raise ValueError('图片数据无效。')
    if not raw or len(raw) > LOGO_MAX:
        raise ValueError('图片太大（上限 64 KB），请换一张或裁小一些。')
    if not raw.startswith(LOGO_TYPES[mime]) or (mime == 'image/webp' and raw[8:12] != b'WEBP'):
        raise ValueError('图片数据与格式不符。')
    return raw, mime


def _row(db, gid, uid):
    try:
        return db.execute('SELECT name,emblem,logo_hash,logo_type FROM league_teams WHERE gid=? AND uid=?', (gid, str(uid))).fetchone()
    except sqlite3.OperationalError:   # table not created yet
        return None


def _public(row):
    if not row:
        return None
    name, emblem, logo_hash, logo_type = row
    try:
        emblem = json.loads(emblem) if emblem else None
    except ValueError:
        emblem = None
    ext = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(logo_type or '', 'png')
    out = {'name': name or '', 'emblem': emblem, 'logo': f'/cs-league/teamlogo/{logo_hash}.{ext}' if logo_hash else None}
    return out if (out['name'] or out['emblem'] or out['logo']) else None


def public(db, gid, uid):
    return _public(_row(db, gid, uid))


def public_group(db, gid):
    rows = db.execute('SELECT uid,name,emblem,logo_hash,logo_type FROM league_teams WHERE gid=?', (gid,))
    return {row[0]: _public(row[1:]) for row in rows}


def name(db, gid, uid):
    row = _row(db, gid, uid)
    return row[0] if row and row[0] else ''


def display_name(db, gid, uid, *, fallback=None):
    """Team name for gameplay displays, with QQ card and nickname as fallbacks."""
    uid = str(uid)
    team = name(db, gid, uid)
    if team:
        return team
    row = db.execute('SELECT card,nickname FROM league_members WHERE gid=? AND uid=?',(gid,uid)).fetchone()
    return (row[0] or row[1] if row else '') or (uid if fallback is None else fallback)


def group_display_names(db, gid):
    return dict(db.execute("""
        SELECT m.uid, coalesce(nullif(t.name,''),nullif(m.card,''),nullif(m.nickname,''),m.uid)
        FROM league_members m LEFT JOIN league_teams t USING(gid,uid)
        WHERE m.gid=?
    """,(gid,)))


def save(db, gid, uid, payload):
    """payload keys (all optional): name (str, '' = clear), emblem (dict), logo (data URL, '' = clear)."""
    if not db.in_transaction:
        ensure(db)
        db.execute('BEGIN IMMEDIATE')
    uid = str(uid)
    cur = db.execute('SELECT name,emblem,logo,logo_type,logo_hash FROM league_teams WHERE gid=? AND uid=?', (gid, uid)).fetchone()
    name_, emblem, logo, logo_type, logo_hash = cur if cur else ('', None, None, None, None)
    if 'name' in payload:
        if payload['name'] in ('', None):
            name_ = ''
        else:
            name_ = clean_name(payload['name'])
            clash = db.execute('SELECT uid FROM league_teams WHERE gid=? AND uid<>? AND lower(name)=lower(?)', (gid, uid, name_)).fetchone()
            if clash:
                raise ValueError(f'“{name_}”已被本群其他经理使用，请换一个队名。')
    if 'emblem' in payload and payload['emblem'] is not None:
        emblem = json.dumps(clean_emblem(payload['emblem']), separators=(',', ':'))
    if 'logo' in payload:
        if payload['logo'] in ('', None):
            logo = logo_type = logo_hash = None
        else:
            logo, logo_type = clean_logo(payload['logo'])
            logo_hash = hashlib.sha256(logo).hexdigest()[:24]
    db.execute('INSERT INTO league_teams VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET name=excluded.name,emblem=excluded.emblem,'
               'logo=excluded.logo,logo_type=excluded.logo_type,logo_hash=excluded.logo_hash,updated=excluded.updated',
               (gid, uid, name_, emblem, logo, logo_type, logo_hash, time.time()))
    return _public((name_, emblem, logo_hash, logo_type))


def reset(db, gid, uid, what='logo'):
    ensure(db)
    if what == 'all':
        db.execute('DELETE FROM league_teams WHERE gid=? AND uid=?', (gid, str(uid)))
    else:
        db.execute('UPDATE league_teams SET logo=NULL,logo_type=NULL,logo_hash=NULL,updated=? WHERE gid=? AND uid=?', (time.time(), gid, str(uid)))


def logo(db, logo_hash):
    if not re.fullmatch(r'[0-9a-f]{24}', logo_hash or ''):
        return None
    try:
        return db.execute('SELECT logo,logo_type FROM league_teams WHERE logo_hash=? AND logo IS NOT NULL LIMIT 1', (logo_hash,)).fetchone()
    except sqlite3.OperationalError:
        return None
