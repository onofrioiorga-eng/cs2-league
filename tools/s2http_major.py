"""Production league-major app on the test copy, without the PGL poller / system-bet seeding (no writes)."""
import sys
sys.path[:0] = ['/plugins', '/app']
from pathlib import Path
from aiohttp import web
from standalone.service import WalletAccounts, application
accounts = WalletAccounts(Path('/league'), Path('/plugins/astrbot_plugin_daily_player/players.json'))
web.run_app(application(accounts, poll=False), host='0.0.0.0', port=6194, access_log=None)
