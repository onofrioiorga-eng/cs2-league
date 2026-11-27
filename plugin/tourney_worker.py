"""Worker process of a tournament 3D series (started by tourney3d.Runner; not a plugin entry point).

    python -I -B tourney_worker.py <sqlite path>     stdin: {"spec": {...}, "path": [parent sys.path]}

Loads this plugin directory as a private package, simulates the series (tourney3d.simulate) at the lowest CPU
priority and writes it to the staging tables in one short transaction.  Exit code 0 = staged.
"""
import importlib
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import sys
from contextlib import contextmanager


def main():
    sys.dont_write_bytecode = True
    payload = json.loads(sys.stdin.buffer.read())
    for p in payload.get('path') or []:
        if p not in sys.path:
            sys.path.append(p)                 # same site-packages (numpy) as the bot process
    if hasattr(os, 'nice'):
        try:
            os.nice(19)
        except OSError:
            pass
    name = '_tourney_worker_plugin'
    spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
    spec.submodule_search_locations = [os.path.dirname(os.path.abspath(__file__))]
    sys.modules[name] = importlib.util.module_from_spec(spec)
    t3 = importlib.import_module(name + '.tourney3d')
    path = sys.argv[1]

    @contextmanager
    def connect():
        db = sqlite3.connect(path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    s = t3.run(connect, payload['spec'])
    sys.stdout.write(json.dumps({'ok': True, 'series': s['series']}))


if __name__ == '__main__':
    main()
