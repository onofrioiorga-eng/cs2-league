"""One paid reserve per main squad, with a limit on appearances per person."""
from . import economy as eco

LIMIT = 9
PENALTY = 0.1
SCHEMA = """
CREATE TABLE IF NOT EXISTS league_reserves(
    gid TEXT NOT NULL, uid TEXT NOT NULL, pid TEXT NOT NULL, role TEXT, placed REAL NOT NULL,
    PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS league_reserve_uses(
    gid TEXT NOT NULL, uid TEXT NOT NULL, person TEXT NOT NULL, day TEXT NOT NULL, source TEXT NOT NULL,
    PRIMARY KEY(gid,uid,source));
CREATE INDEX IF NOT EXISTS reserve_uses_day ON league_reserve_uses(gid,uid,person,day);
"""


def slot(db,gid,uid):
    return db.execute('SELECT pid,role,placed FROM league_reserves WHERE gid=? AND uid=?',(gid,uid)).fetchone()


def wage_ref(day,pid):
    return f'{day}:替补:{pid}'


def paid(db,gid,uid,day,pid):
    row=db.execute("SELECT delta FROM league_ledger WHERE gid=? AND uid=? AND kind='salary' AND ref=?",
                   (gid,uid,wage_ref(day,pid))).fetchone()
    return -row[0] if row else 0


def due(store,db,gid,uid,day,pid):
    if db.execute("SELECT 1 FROM league_ledger WHERE gid=? AND uid=? AND kind='salary' AND ref=?",
                  (gid,uid,f'{day}:{pid}')).fetchone():
        return 0
    return max(0,eco.SALARY[store.tier(pid)]//2-paid(db,gid,uid,day,pid))


def pay(db,gid,uid,pid,day,now,amount):
    if amount and db.execute("INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,'salary',?,?)",
                             (gid,uid,-amount,wage_ref(day,pid),now)).rowcount:
        db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(amount,gid,uid))


def count(db,gid,uid,person,now=None):
    return db.execute('SELECT count(*) FROM league_reserve_uses WHERE gid=? AND uid=? AND person=? AND day=?',
                      (gid,uid,person,eco.today(now))).fetchone()[0]


def use(db,gid,uid,person,source,now):
    row=db.execute('SELECT person FROM league_reserve_uses WHERE gid=? AND uid=? AND source=?',
                   (gid,uid,source)).fetchone()
    if row:
        return row[0]==person
    if count(db,gid,uid,person,now)>=LIMIT:
        return False
    db.execute('INSERT INTO league_reserve_uses VALUES(?,?,?,?,?)',(gid,uid,person,eco.today(now),source))
    return True


def public(store,db,gid,uid,now=None):
    from . import card_versions
    row=slot(db,gid,uid)
    if not row:
        return None
    pid,role,_=row
    return {'pid':pid,'role':role,'copy_id':card_versions.selected(db,gid,uid,pid),
            'used':count(db,gid,uid,store.person(pid),now),'limit':LIMIT,
            'salary':eco.SALARY[store.tier(pid)]//2}
