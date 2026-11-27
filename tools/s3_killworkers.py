"""SIGKILL every league-core worker (or, with argument "runner", every long-lived round runner) in this container.  Prints the count."""
import os, signal
n = 0
for p in os.listdir('/proc'):
    if p.isdigit():
        try:
            argv = open(f'/proc/{p}/cmdline', 'rb').read().split(b'\0')
            # python -B -u /lc/league_worker.py ...  (not league-core itself, whose --worker argument names the script)
            import sys
            hit = argv[0].endswith(b'coach-seven-serve') if sys.argv[1:] == ['runner'] else (b'python' in argv[0] and any(a.endswith(b'league_worker.py') for a in argv[1:4]))
            if hit:
                os.kill(int(p), signal.SIGKILL); n += 1
        except OSError:
            pass
print(n)
