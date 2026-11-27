"""Synthetic card_overrides rows on a COPY (attributes / tier / position, legends, coaches, unknown ids).
Usage: catalog_fuzz.py DB SEED N"""
import json, random, sqlite3, sys, time
db = sqlite3.connect(sys.argv[1]); rng = random.Random(int(sys.argv[2])); n = int(sys.argv[3])
players = json.load(open('/plugins/astrbot_plugin_daily_player/players.json', encoding='utf8'))
coaches = json.load(open('/plugins/astrbot_plugin_daily_player/coaches.json', encoding='utf8'))
coach_ids = [c['id'] for c in (coaches if isinstance(coaches, list) else coaches.get('coaches', []))]
ATTRS = ["Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch", "Tactic", "Leader", "Teamwork", "Morale",
         "Conflict", "Productivity", "StressResistance", "Loyalty", "Reaction", "Eyesight", "Immunity", "Strength", "Endurance"]
db.execute('DELETE FROM card_overrides')
pids = rng.sample([p['id'] for p in players], n) + rng.sample(coach_ids, min(3, len(coach_ids))) + ['no-such-card']
for pid in pids:
    attrs = {a: rng.choice([1, 5, 10, 13.5, 17, 20]) for a in rng.sample(ATTRS, rng.randint(1, 8))} if rng.random() < 0.7 else None
    tier = rng.choice(['S', 'A', 'B', 'C', None, None])
    pos = rng.choice(['IGL', 'AWPer', 'Entry', 'Lurker', 'Support', None, None, 'bogus'])
    db.execute('INSERT OR REPLACE INTO card_overrides(pid,tier,attrs,pos,updated) VALUES(?,?,?,?,?)',
               (pid, tier, json.dumps(attrs) if attrs else None, pos, time.time()))
db.commit()
print(len(pids), 'override rows')
