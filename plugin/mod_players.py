"""Whole iamgri mod database (mod-players-db.json, built by tools/build_mod_players_db.py): lookup and radar statistics.

Read-only reference data for `#选手雷达` and the web player search.  The card pool (players.json) and everything that
uses it (draws, dream teams, ranked games, matches) is unaffected.

Baseline: radar percentiles and the dashed same-role average are computed over the in-team players (Retired != 1,
Team set; 1422 rows), for cards and non-card players alike.
"""
import bisect
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from . import mod_ratings

PATH = Path(__file__).with_name('mod-players-db.json')
NAME_ALIASES = {'monesy': 'm0nesy', 'zywwo': 'zywoo', '载物': 'zywoo', 'dev1ce': 'device'}
# mod short names <-> names used by the card pool / common writing
TEAM_ALIASES = {'natusvincere': 'navi', 'navi': 'navi', 'parivision': 'pari', 'pari': 'pari', 'faze': 'faze',
                'fazeclan': 'faze', 'teamliquid': 'liquid', 'teamvitality': 'vitality', 'teamspirit': 'spirit',
                'mousesports': 'mouz', 'g2esports': 'g2', 'heroic': 'heroic', 'ninjasinpyjamas': 'nip'}
_LEET = str.maketrans({'0': 'o', '1': 'i', '3': 'e', '4': 'a', '5': 's', '7': 't', '$': 's', '@': 'a', '!': 'i'})


def norm(value):
    """Case/accents/punctuation-insensitive key: 'huNter-' -> 'hunter', 'Zé' -> 'ze', '载物' kept."""
    s = unicodedata.normalize('NFKD', str(value or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c)).casefold()
    return re.sub(r'[^0-9a-z一-鿿]', '', s)


def loose(value):
    """Second-level key that also folds common digit-for-letter spellings (m0NESY / monesy, dev1ce / device)."""
    s = unicodedata.normalize('NFKD', str(value or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c)).casefold().translate(_LEET)
    return re.sub(r'[^0-9a-z一-鿿]', '', s)


def team_key(value):
    k = norm(value)
    return TEAM_ALIASES.get(k, k)


@lru_cache(maxsize=1)
def load():
    doc = json.loads(PATH.read_text(encoding='utf-8'))
    fields, names = doc['fields'], doc['attributes']
    rows = []
    for raw in doc['players']:
        e = dict(zip(fields, raw))
        e['attributes'] = {a: float(v) for a, v in zip(names, e.pop('attrs'))}
        for k in ('igl', 'faceit', 'lc', 'in_team'):
            e[k] = bool(e[k])
        e['dims'] = mod_ratings.dimension_values(e['attributes'])
        rows.append(e)
    by_id = {e['id']: e for e in rows}
    by_card = {e['card']: e for e in rows if e['card']}
    return {'doc': doc, 'rows': rows, 'by_id': by_id, 'by_card': by_card, 'photo_hosts': frozenset(doc['photo_hosts'])}


def entries():
    return load()['rows']


def get(pid):
    return load()['by_id'].get(pid)


def for_card(card_id):
    return load()['by_card'].get(card_id)


def photo_hosts():
    return load()['photo_hosts']


@lru_cache(maxsize=1)
def baseline():
    pool = [e for e in entries() if e['in_team']]
    keys = [k for k, _, _ in mod_ratings.DIMENSIONS]
    sorted_vals = {k: sorted(e['dims'][k] for e in pool) for k in keys}
    by_role = {}
    for e in pool:
        by_role.setdefault(e['role'], []).append(e['dims'])
    role_avg = {r: {k: round(sum(d[k] for d in ds) / len(ds), 2) for k in keys} for r, ds in by_role.items()}
    return {'count': len(pool), 'sorted': sorted_vals, 'role_avg': role_avg,
            'role_count': {r: len(ds) for r, ds in by_role.items()}}


def percentiles(dims, member):
    """Mid-rank percentile of `dims` among the in-team players.  member=True: the row itself is part of the
    baseline and is left out of the comparison (same convention as the v7.0 107-card table)."""
    b = baseline()
    out = {}
    for k, v in dims.items():
        xs = b['sorted'][k]
        below = bisect.bisect_left(xs, v)
        equal = bisect.bisect_right(xs, v) - below
        n = len(xs)
        if member:
            equal -= 1
            n -= 1
        out[k] = round(100.0 * (below + 0.5 * max(0, equal)) / max(1, n), 1)
    return out


def stats(e):
    return {'dims': e['dims'], 'pct': percentiles(e['dims'], e['in_team']), 'stars': e['stars'], 'role': e['role'],
            'is_igl': e['igl']}


def summary(e):
    return {'id': e['id'], 'nick': e['nick'], 'team': e['team'], 'country': e['country'], 'role': e['role'],
            'role_zh': mod_ratings.ROLE_ZH.get(e['role'], e['role']), 'igl': e['igl'], 'stars': e['stars'],
            'card': e['card'] or None, 'lc': e['lc'], 'faceit': e['faceit']}


def public(e):
    """Detail block for the web player search (no photo URL: third-party images are not hot-linked)."""
    s = stats(e)
    b = baseline()
    return dict(summary(e), name=e['name'], birth=e['birth'], attributes=e['attributes'], potential=e['potential'],
                pr=e['pr'], hltv=e['hltv'] or None, dims=s['dims'], pct=s['pct'], role_avg=b['role_avg'].get(e['role']),
                role_count=b['role_count'].get(e['role'], 0), in_team=e['in_team'])


def meta():
    b = baseline()
    return {'source': mod_ratings.SOURCE, 'count': b['count'], 'dimensions': mod_ratings.dimension_meta(),
            'role_zh': mod_ratings.ROLE_ZH, 'attr_zh': mod_ratings.ATTR_ZH,
            'attr_groups': [[t, list(ns)] for t, ns in mod_ratings.ATTR_GROUPS]}


@lru_cache(maxsize=1)
def _search_index():
    return [(e, norm(e['nick']), norm(e['id']), norm(e['name']), norm(e['team']), loose(e['nick']), team_key(e['team']))
            for e in entries()]


def search(q='', page=1, size=24):
    """Web search: substring of nick / id / real name / team (accent-, case- and punctuation-insensitive).
    Exact nick matches first, then by stars.  Empty query lists the whole database by stars."""
    qn = norm(q)[:40]
    ql = loose(q)[:40]
    tq = team_key(q[:40])
    if qn:
        hits = []
        for e, nick, pid, name, team, lnick, tkey in _search_index():
            if qn in nick or qn in pid or qn in name or qn in team or tq == tkey or (ql and ql in lnick):
                rank = 0 if qn == nick or ql == lnick else (1 if tq == tkey else 2)
                hits.append((rank, e))
    else:
        hits = [(2, e) for e in entries()]
    hits.sort(key=lambda x: (x[0], not x[1]['in_team'], -x[1]['stars'], x[1]['nick'].casefold()))
    total = len(hits)
    pages = max(1, -(-total // size))
    page = max(1, min(int(page), pages))
    items = [summary(e) for _, e in hits[(page - 1) * size: page * size]]
    return {'q': q[:40], 'total': total, 'page': page, 'pages': pages, 'size': size, 'items': items}
