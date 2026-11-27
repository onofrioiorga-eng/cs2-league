"""Group announcements produced by league-core (tournament rounds, bet settlements).

league-core's tournament loop runs TourneyStore.tick out of this process and stores what tick() returned in
league_core_outbox (same transaction-free order as main.run_tourneys would have sent them).  The plugin, which
owns the QQ connection, sends every row once - picture + short text when the row has a card - and records it.
"""
import json
import time

SCHEMA = """CREATE TABLE IF NOT EXISTS league_core_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, gid TEXT NOT NULL,
  text TEXT NOT NULL, short TEXT, card TEXT, source TEXT NOT NULL, created REAL NOT NULL, sent REAL, delivered INTEGER)"""


def ensure(store):
    with store.connect() as db:
        db.execute(SCHEMA)


def pending(store, limit=20):
    """[(id, gid, note)] not sent yet, oldest first; note is a tournaments.Note when the row has a picture."""
    from .tournaments import _note
    with store.connect() as db:
        rows = db.execute('SELECT id,gid,text,short,card FROM league_core_outbox WHERE sent IS NULL ORDER BY id LIMIT ?',
                          (limit,)).fetchall()
    return [(rid, gid, _note(text, short or '', json.loads(card)) if card else text) for rid, gid, text, short, card in rows]


def done(store, rid, delivered):
    with store.connect() as db:
        db.execute('UPDATE league_core_outbox SET sent=?,delivered=? WHERE id=? AND sent IS NULL', (time.time(), int(bool(delivered)), rid))
