"""Python reference of the card catalog grading as AstrBot has it after start-up (LeagueStore, then
card_overrides.init).  Usage: catalog_ref.py STATE > ref.json"""
import json, os, sys
os.environ['LR_OVERRIDES'] = '1'
from restart_common import stores
league, ms = stores(sys.argv[1])
print(json.dumps({'tiers': league.tiers, 'positions': league.positions, 'fit': league.fit, 'cuts': league.cuts,
                  'lineup_fit': {p['id']: league.lineup_fit(p['id']) for p in league.players}}, ensure_ascii=False))
