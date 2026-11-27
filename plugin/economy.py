"""Gacha economy (2026-11-16): tiered rates with pity, daily free/paid draws, daily salaries for fielded
players, buyout clauses and duplicate decomposition.  All money values are game currency (1万 = 10000)."""
import math
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Shanghai')
# 2026-11-18: L = legend (peak-era cards, players.json pool 'legend'): above S, drawn outside the pity counters.
TIERS = ('L', 'S', 'A', 'B', 'C')
TIER_ZH = {'L': '传说', 'S': 'S', 'A': 'A', 'B': 'B', 'C': 'C'}
# 2026-11-17 (600-card pool): a card is graded within its main position (IGL / AWPer / Entry / Lurker / Support), by
# mod RoleStars at that position, then pr.  Share of each position's cards per tier (rounded up, at least one S).
POSITIONS = ('IGL', 'AWPer', 'Entry', 'Lurker', 'Support')
POSITION_ZH = {'IGL': '指挥', 'AWPer': '狙击', 'Entry': '突破', 'Lurker': '自由人', 'Support': '辅助'}
TIER_SHARE = {'S': 0.015, 'A': 0.05, 'B': 0.20}
# Draw rate per tier.
RATES = {'L': 0.001, 'S': 0.006, 'A': 0.04, 'B': 0.33, 'C': 0.623}  # 2026-11-17: S/A lowered (was 2% / 10%)
# Pity: an A-or-better card at the latest on draw A_PITY without one; S soft pity adds S_SOFT_STEP per
# draw after S_SOFT_START draws without S, S guaranteed on draw S_PITY.
A_PITY = 40
S_SOFT_START = 65
S_SOFT_STEP = 0.02
S_PITY = 80
S_PITY_STEP = 10
S_PITY_MAX = 120
# 2026-11-17: free draws refill instead of a daily 5: one every FREE_EVERY seconds on Beijing even hours
# (0:00, 2:00 … 22:00), unused ones pile up to FREE_CAP, so drawing every 2 hours gives FREE_PER_DAY a day.
FREE_EVERY = 2 * 3600
FREE_PER_SLOT = 2
FREE_CAP = 16
FREE_PER_DAY = 24 * 3600 // FREE_EVERY * FREE_PER_SLOT
FREE_DRAWS = FREE_CAP   # old name, kept for the league snapshot
# 2026-11-17: lowered (was 3 free + 30万…250万); a paid draw is worth ~6.9万 when decomposed, so it stays a mild sink.
# Paid draws only when no free draw is in stock, at most len(PAID_PRICES) a day (reset at Beijing midnight).
# 2026-11-20 (user): halved (was 10万/15万/20万/30万/40万).
PAID_PRICES = (50_000, 75_000, 100_000, 150_000, 200_000, 250_000, 300_000, 350_000, 400_000, 450_000)
DAILY_DRAWS = FREE_PER_DAY + len(PAID_PRICES)   # most non-voucher draws possible in one day
_BJ = 8 * 3600   # Asia/Shanghai is UTC+8 all year (no DST), so slots are plain arithmetic
# 2026-11-17: cut to ~1/3 (was 50万/20万/6万/1.5万): a typical 1S+2A+2B lineup (31万/day) about breaks even
# with 3 ranked wins + a daily cup; an all-S lineup (75万/day) needs titles.
SALARY = {'L': 200_000, 'S': 150_000, 'A': 60_000, 'B': 20_000, 'C': 5_000}
BUYOUT = {'L': 8_000_000, 'S': 5_000_000, 'A': 2_000_000, 'B': 600_000, 'C': 150_000}
BUYOUT_BURN = 0.10          # share of a buyout that leaves the economy; the rest goes to the previous owner
BUYOUT_PROTECT = 12 * 3600  # seconds a bought-out player cannot be bought out again
# 2026-11-20 (user): doubled (was 150万/80万/25万/6万/1.5万).
DECOMPOSE = {'L': 3_000_000, 'S': 1_600_000, 'A': 500_000, 'B': 120_000, 'C': 30_000}
# Trade price band per tier (2026-11-20, user: stop alt accounts moving money / cards through the market).
# Floor = the decompose value (selling below it only makes sense as a gift), cap ~ the top real prices seen.
# 2026-11-20: floors raised with the doubled decompose values (price_band_v2 in league.py closes what falls below).
PRICE_BAND = {t: (DECOMPOSE[t], hi) for t, hi in
              {'L': 30_000_000, 'S': 15_000_000, 'A': 4_000_000, 'B': 1_500_000, 'C': 500_000}.items()}
# 2026-11-17: draws come only from the first DRAW_POOL cards of players.json (ordered by rating; every S/A card is
# inside).  Cards beyond it stay valid for inventories, lineups, trades and decompose; they just can't be drawn.
DRAW_POOL = 300
MATCH_WIN, MATCH_LOSS = 200_000, 100_000  # 2026-11-20: doubled again (was 10万/5万; 2026-11-17 5万/2.5万; before that 50万/25万)


def listed_copies(db, gid, uid, card_id):
    return db.execute("SELECT count(*) FROM league_listings WHERE gid=? AND seller=? AND pid=? AND status='open'",
                      (gid, uid, card_id)).fetchone()[0]


def listed_inventory(db, gid, uid):
    return dict(db.execute("""SELECT pid,count(*) FROM league_listings
                              WHERE gid=? AND seller=? AND status='open' GROUP BY pid""", (gid, uid)))


def today(now=None):
    return datetime.fromtimestamp(now, TZ).date().isoformat() if now is not None else datetime.now(TZ).date().isoformat()


def main_position(row, fit):
    """A card's main position: IGL flag -> IGL; the mod growth role when it is a lineup position; a sniper -> AWPer;
    a plain rifler -> whichever of Entry / Lurker / Support he is rated highest at."""
    if row.get('is_igl'):
        return 'IGL'
    if row.get('pot_role') in POSITIONS:
        return row['pot_role']
    if row.get('role') == 'sniper':
        return 'AWPer'
    return max(('Entry', 'Lurker', 'Support'), key=lambda r: fit.get(r, 0))


def build_grades(players):
    """Position grading of the card pool.
    tier: {pid: S/A/B/C} within the main position; position: {pid: main position};
    fit: {pid: {position: mod RoleStars there}}; cuts: {position: {tier: lowest stars of that tier}} - used to grade a
    card fielded at another position (grade_at)."""
    from . import mod_ratings
    fit, position, pr = {}, {}, {}
    legend = {p['id'] for p in players if p.get('pool') == 'legend'}   # tier L, kept out of the S/A/B/C ranking
    for p in players:
        row = mod_ratings.get(p['id'])
        fit[p['id']] = {r: mod_ratings.stars(row, r) for r in POSITIONS}
        position[p['id']] = main_position(row or {}, fit[p['id']])
        pr[p['id']] = (row or {}).get('pr') or 0
    tier, cuts = {}, {}
    for pos in POSITIONS:
        ids = sorted((pid for pid in position if position[pid] == pos and pid not in legend), key=lambda pid: (-fit[pid][pos], -pr[pid], pid))
        bounds, total = {}, 0
        for t in ('S', 'A', 'B'):
            total += max(1, math.ceil(TIER_SHARE[t] * len(ids)))
            bounds[t] = total
        for i, pid in enumerate(ids):
            tier[pid] = next((t for t in ('S', 'A', 'B') if i < bounds[t]), 'C')
        cuts[pos] = {t: fit[ids[min(bounds[t], len(ids)) - 1]][pos] if ids else 9 for t in ('S', 'A', 'B')}
    tier.update({pid: 'L' for pid in legend})
    return {'tier': tier, 'position': position, 'fit': fit, 'cuts': cuts}


def grade_at(stars, cuts):
    """Tier a card would have at a position, from his stars there and that position's cuts."""
    return next((t for t in ('S', 'A', 'B') if stars >= cuts[t]), 'C')


def build_tiers(players):
    """{pid: tier} (position grading, see build_grades)."""
    return build_grades(players)['tier']


def day_start(now):
    """Timestamp of the Beijing midnight that starts the day of `now`."""
    return (int(now) + _BJ) // 86400 * 86400 - _BJ


def free_slot(now):
    """Index of the 2-hour free-draw slot `now` falls in (slot k starts at a Beijing even hour)."""
    return (int(now) + _BJ) // FREE_EVERY


def next_free_at(now):
    """Timestamp of the next free-draw grant after `now`."""
    return (free_slot(now) + 1) * FREE_EVERY - _BJ


def free_stock(n, slot, now):
    """Free draws in stock now, given n in stock when slot `slot` was last counted: +FREE_PER_SLOT per new slot, capped."""
    return min(FREE_CAP, n + FREE_PER_SLOT * max(0, free_slot(now) - slot))


def paid_price(paid_today):
    """Cost of the next paid draw given how many were paid today; None once today's paid draws are used up."""
    return PAID_PRICES[paid_today] if paid_today < len(PAID_PRICES) else None


def clock(ts):
    """'14:00' (Beijing time)."""
    return datetime.fromtimestamp(ts, TZ).strftime('%H:%M')


def s_pity_limit(hits):
    return min(S_PITY + hits * S_PITY_STEP, S_PITY_MAX)


def s_soft_start(s_pity):
    return s_pity - (S_PITY - S_SOFT_START)


def s_pity_remaining(since_s, s_pity=S_PITY):
    # Older streaks at or above the new limit receive the guarantee on their next normal draw.
    return max(1, s_pity - since_s)


def roll_tier(since_a, since_s, rng=None, *, s_pity=S_PITY):
    """since_a / since_s: draws already made without an A+/S card.  Returns the tier of this draw."""
    rng = rng or secrets.SystemRandom()
    n_s, n_a = since_s + 1, since_a + 1
    if n_s >= s_pity:
        return 'S'
    x = rng.random()
    if x < RATES['L']:
        return 'L'
    s_rate = RATES['S'] + max(0, n_s - s_soft_start(s_pity)) * S_SOFT_STEP
    if n_a >= A_PITY:
        return 'S' if rng.random() < s_rate / (s_rate + RATES['A']) else 'A'
    x -= RATES['L']
    if x < s_rate:
        return 'S'
    rest = (1 - RATES['L'] - s_rate) / (1 - RATES['L'] - RATES['S'])  # scale A/B/C down while soft pity raises S
    x -= s_rate
    for tier in ('A', 'B'):
        if x < RATES[tier] * rest:
            return tier
        x -= RATES[tier] * rest
    return 'C'


def label(tier):
    return f'【{tier}】'
