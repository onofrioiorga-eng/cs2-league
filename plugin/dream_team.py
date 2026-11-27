import json
import re
import sqlite3
import time
import math
from contextlib import contextmanager, closing
from pathlib import Path

ROLES = {'IGL': '指挥', 'AWPer': '狙击手', 'Entry': '突破手', 'Lurker': '自由人', 'Support': '辅助'}
ALIASES = {'igl': 'IGL', '指挥': 'IGL', 'awper': 'AWPer', 'awp': 'AWPer', '狙击手': 'AWPer', '狙击': 'AWPer',
           '主狙': 'AWPer', 'entry': 'Entry', '突破手': 'Entry', '突破': 'Entry', 'lurker': 'Lurker',
           '自由人': 'Lurker', 'lurking': 'Lurker', '断后': 'Lurker', 'support': 'Support', '辅助': 'Support'}
ROLE_PATTERN = '|'.join(re.escape(k) for k in ALIASES)
ASSIGNMENT_PATTERN = rf'(?i)^(?:#梦之队\s+.+|(?:{ROLE_PATTERN})\s*[:：]\s*[^\n]+|[^\n:：]+\s*[:：]\s*(?:{ROLE_PATTERN})(?:\s*[,，;；\n].*)?)\s*$'
HELP = ('梦之队玩法\n'
        '#cs今日选手：每人滚动一分钟最多抽 2 次，跨群共用，自动加入收藏\n'
        '#我的选手：查看收藏；#我的选手 2：下一页\n'
        '#梦之队：查看阵容\n'
        '#选手雷达 NiKo：查看近期比赛表现，不消耗抽取次数\n'
        '设置：apEX：IGL 或 AWPer：m0NESY\n'
        '批量：#梦之队 apEX:IGL，AWPer:m0NESY\n'
        '五个位置：IGL / AWPer / Entry（突破手）/ Lurker（自由人）/ Support（辅助）\n'
        '#梦之队 下阵 IGL：腾出该位置\n'
        '#梦之队 清空：清空阵容，保留收藏\n'
        '仅能安排自己抽到的选手，一人一个位置；再次设置同一位置即可换人。跨群共用，长期保留。')


def normalize(value):
    return re.sub(r'[\s_-]', '', value).casefold()


def resolve_player(name, players):
    needle = normalize(name)
    needle = {'monesy': 'm0nesy', 'apex': 'apex', 'zywwo': 'zywoo', '载物': 'zywoo'}.get(needle, needle)
    matches = [p for p in players if needle in (normalize(p['name']), normalize(p['id']))]
    if not matches:  # 600-card pool: same nick on two teams -> name 'Lucky(Envy)'; the bare nick lists both
        matches = [p for p in players if normalize(re.sub(r'\(.*\)$', '', p['name'])) == needle]
    if len(matches) > 1:
        raise ValueError(f'“{name}”有重名：' + '、'.join(p['name'] for p in matches) + '，请写完整名字（含括号里的战队）。')
    if len(matches) != 1:
        raise ValueError(f'未找到选手“{name}”，请使用 #我的选手 中的昵称。')
    return matches[0]


def parse_assignments(text, players):
    parts = re.split(r'[,，;；\n]+', text.strip())
    result = []
    for part in parts:
        pair = re.split(r'[:：]', part.strip())
        if len(pair) != 2:
            raise ValueError('格式：apEX：IGL 或 AWPer：m0NESY；多项用逗号分隔。')
        a, b = [s.strip() for s in pair]
        if a.casefold() in ALIASES:
            role, name = ALIASES[a.casefold()], b
        elif b.casefold() in ALIASES:
            role, name = ALIASES[b.casefold()], a
        else:
            raise ValueError('位置请选择 IGL、AWPer、Entry、Lurker 或 Support。')
        result.append((role, resolve_player(name, players)['id']))
    if len({r for r, _ in result}) != len(result) or len({p for _, p in result}) != len(result):
        raise ValueError('一次设置中位置和选手均不能重复。')
    return result


class RateLimited(ValueError):
    def __init__(self, seconds):
        self.seconds = max(1, math.ceil(seconds))
        super().__init__(f'一分钟最多抽 2 次，请 {self.seconds} 秒后再试。')


class TeamStore:
    def __init__(self, state, players):
        self.state = Path(state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.path = self.state / 'dream_team.db'
        self.players = players
        self.by_id = {p['id']: p for p in players}
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS collection (user_id TEXT, player_id TEXT, draw_count INTEGER NOT NULL, PRIMARY KEY(user_id,player_id))')
            db.execute('CREATE TABLE IF NOT EXISTS lineup (user_id TEXT, role TEXT, player_id TEXT, PRIMARY KEY(user_id,role), UNIQUE(user_id,player_id))')
            db.execute('CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE IF NOT EXISTS draw_events (user_id TEXT NOT NULL, at REAL NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS draw_events_user_time ON draw_events(user_id,at)')
            if not db.execute("SELECT 1 FROM migrations WHERE name='legacy_draws'").fetchone():
                old = self.state / 'draws.db'
                if old.exists():
                    with closing(sqlite3.connect(f'file:{old}?mode=ro', uri=True)) as src:
                        rows = src.execute('SELECT user_id, player FROM draws').fetchall()
                    for uid, raw in rows:
                        pid = json.loads(raw)['id']
                        if pid in self.by_id:
                            db.execute('INSERT INTO collection VALUES (?,?,1) ON CONFLICT(user_id,player_id) DO UPDATE SET draw_count=draw_count+1', (str(uid), pid))
                db.execute("INSERT INTO migrations VALUES ('legacy_draws')")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def check_rate(self, uid, now=None, db=None):
        now = time.time() if now is None else now
        if db is None:
            with self.connect() as connection:
                return self.check_rate(uid, now, connection)
        rows = db.execute('SELECT at FROM draw_events WHERE user_id=? AND at>? ORDER BY at', (str(uid), now-60)).fetchall()
        if len(rows) >= 2:
            raise RateLimited(rows[-2][0]+60-now)

    def record(self, uid, pid, now=None):
        if pid not in self.by_id:
            raise ValueError('选手不在当前池中')
        with self.connect() as db:
            now = time.time() if now is None else now
            db.execute('BEGIN IMMEDIATE')
            self.check_rate(uid, now, db)
            db.execute('DELETE FROM draw_events WHERE at<=?', (now-60,))
            db.execute('INSERT INTO draw_events VALUES (?,?)', (str(uid), now))
            db.execute('INSERT INTO collection VALUES (?,?,1) ON CONFLICT(user_id,player_id) DO UPDATE SET draw_count=draw_count+1', (str(uid), pid))
            return db.execute('SELECT draw_count FROM collection WHERE user_id=? AND player_id=?', (str(uid), pid)).fetchone()[0]

    def assign(self, uid, pairs):
        uid = str(uid)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owned = {r[0] for r in db.execute('SELECT player_id FROM collection WHERE user_id=?', (uid,))}
            for role, pid in pairs:
                if role not in ROLES or pid not in self.by_id:
                    raise ValueError('位置或选手无效。')
                if pid not in owned:
                    raise ValueError(f'你还没抽到 {self.by_id[pid]["name"]}，先用 #cs今日选手 抽取。')
            # Remove all affected slots first so batch swaps are atomic.
            for role, pid in pairs:
                db.execute('DELETE FROM lineup WHERE user_id=? AND (role=? OR player_id=?)', (uid, role, pid))
            db.executemany('INSERT INTO lineup VALUES (?,?,?)', [(uid, role, pid) for role, pid in pairs])

    def roster(self, uid):
        with self.connect() as db:
            rows = dict(db.execute('SELECT role, player_id FROM lineup WHERE user_id=?', (str(uid),)))
        lines = ['你的 CS2 梦之队']
        for role, label in ROLES.items():
            p = self.by_id.get(rows.get(role))
            lines.append(f'{role}（{label}）：' + (f'{p["name"]} · {p["team"]}' if p else '空位'))
        count = sum(pid in self.by_id for pid in rows.values())
        lines.append(f'已就位 {count}/5' + ('，梦之队集结！' if count == 5 else '；用“选手：位置”安排阵容。'))
        return '\n'.join(lines)

    def collection(self, uid, page=1):
        with self.connect() as db:
            rows = [(self.by_id[pid], n) for pid, n in db.execute('SELECT player_id,draw_count FROM collection WHERE user_id=? ORDER BY player_id', (str(uid),)) if pid in self.by_id]
        if not rows:
            return '你还没有收藏的选手，发送 #cs今日选手 开始抽取。'
        pages = (len(rows)+19)//20
        if page < 1 or page > pages:
            return f'页码范围：1–{pages}。'
        lines = [f'我的选手 · {len(rows)} 人 · 第 {page}/{pages} 页']
        lines.extend(f'{p["name"]} · {p["team"]} ×{n}' for p, n in rows[(page-1)*20:page*20])
        lines.append('设置阵容：apEX：IGL / AWPer：m0NESY')
        return '\n'.join(lines)

    def command(self, uid, text):
        text = text.strip().removeprefix('#').strip()
        if text in ('梦之队', '我的梦之队', '梦之队 查看'):
            return self.roster(uid)
        if text in ('梦之队 帮助', '梦之队 玩法'):
            return HELP
        if text.startswith('我的选手'):
            match = re.fullmatch(r'我的选手(?:\s+(\d+))?', text)
            if not match:
                return '用法：#我的选手 或 #我的选手 2'
            return self.collection(uid, int(match.group(1) or 1))
        if text == '梦之队 清空':
            with self.connect() as db:
                db.execute('DELETE FROM lineup WHERE user_id=?', (str(uid),))
            return '梦之队阵容已清空，抽到的选手仍保留。'
        if text.startswith('梦之队 下阵 '):
            role = ALIASES.get(text[len('梦之队 下阵 '):].strip().casefold())
            if role is None:
                return '请指定位置，例如 #梦之队 下阵 IGL'
            with self.connect() as db:
                db.execute('DELETE FROM lineup WHERE user_id=? AND role=?', (str(uid), role))
            return self.roster(uid)
        if text.startswith('梦之队 '):
            text = text[len('梦之队 '):].strip()
        try:
            self.assign(uid, parse_assignments(text, self.players))
            return self.roster(uid)
        except ValueError as e:
            return str(e)
