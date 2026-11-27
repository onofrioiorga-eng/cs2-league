"""Deterministic hash / RNG helpers.

* fnv1a64 / splitmix / Normal  : HiddenTraits.cs:1053-1078 (mod), identical bit-for-bit.
* NetRandom                    : System.Random(int seed) legacy subtractive generator (mod ConflictDay, AWP/HS style).
* Stream                       : emquick's replacement for every *unseeded* random source of the game and the mod
                                 (System.Random() / ThreadStatic Random(TickCount ^ ...)/ MyRandom).  Each source gets
                                 its own Python `random.Random` seeded from sha256(seed | purpose | ...), so the same
                                 play_series(seed=...) call reproduces exactly.
"""
import hashlib
import math
import random

M64 = (1 << 64) - 1
TWO_PI = 2.0 * math.pi


def fnv1a64(s):
    h = 14695981039346656037
    for ch in s:                       # C# iterates UTF-16 code units; BMP-only ids are the same as ord()
        h ^= ord(ch)
        h = (h * 1099511628211) & M64
    return h


def splitmix_u(state):
    """HiddenTraits.U -> (u in [0,1), new state)."""
    state = (state + 0x9E3779B97F4A7C15) & M64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    z ^= z >> 31
    return (z >> 11) * 1.1102230246251565e-16, state


class SplitNormal:
    """HiddenTraits.Normal(ref x) sequence started from Fnv(key)."""
    __slots__ = ("x",)

    def __init__(self, key):
        self.x = fnv1a64(key)

    def normal(self):
        u1, self.x = splitmix_u(self.x)
        u2, self.x = splitmix_u(self.x)
        return math.sqrt(-2.0 * math.log(1.0 - u1)) * math.cos(TWO_PI * u2)


def normal_det(key):
    return SplitNormal(key).normal()


def fmix_u(key):
    """PlayerForm.Takeover uniform: fnv64 -> murmur fmix half -> 53-bit double."""
    h = fnv1a64(key)
    h ^= h >> 33
    h = (h * 0xFF51AFD7ED558CCD) & M64
    h ^= h >> 33
    return (h >> 11) * 1.1102230246251565e-16


def int_from_fnv64(h):
    v = (h ^ (h >> 32)) & 0xFFFFFFFF
    return v - (1 << 32) if v >= (1 << 31) else v


class NetRandom:
    """System.Random(int seed), Knuth subtractive (.NET Framework / Net5CompatSeedImpl / Il2Cpp mscorlib)."""
    MBIG = 2147483647
    MSEED = 161803398

    def __init__(self, seed):
        sa = [0] * 56
        sub = 2147483647 if seed == -2147483648 else abs(seed)
        mj = self.MSEED - sub
        sa[55] = mj
        mk = 1
        for i in range(1, 55):
            ii = (21 * i) % 55
            sa[ii] = mk
            mk = mj - mk
            if mk < 0:
                mk += self.MBIG
            mj = sa[ii]
        for _ in range(4):
            for i in range(1, 56):
                v = sa[i] - sa[1 + (i + 30) % 55]
                v = (v + 2 ** 31) % 2 ** 32 - 2 ** 31
                if v < 0:
                    v += self.MBIG
                sa[i] = v
        self.sa, self.inext, self.inextp = sa, 0, 21

    def next_double(self):
        self.inext = 1 if self.inext + 1 >= 56 else self.inext + 1
        self.inextp = 1 if self.inextp + 1 >= 56 else self.inextp + 1
        r = self.sa[self.inext] - self.sa[self.inextp]
        if r == self.MBIG:
            r -= 1
        if r < 0:
            r += self.MBIG
        self.sa[self.inext] = r
        return r * (1.0 / self.MBIG)


def net_gauss(key, guard_log=False):
    """new Random((int)(h^(h>>32))) with h=FNV64(key), then one Box-Muller normal.
    ConflictDay uses log(max(1e-9,u1)) (MatchOdds.cs:1399); the AWP/HS styles use log(1-u1)."""
    r = NetRandom(int_from_fnv64(fnv1a64(key)))
    u1 = r.next_double()
    u2 = r.next_double()
    if guard_log:
        return math.sqrt(-2.0 * math.log(max(1e-9, u1))) * math.cos(TWO_PI * u2)
    return math.sqrt(-2.0 * math.log(1.0 - u1)) * math.cos(TWO_PI * u2)


def stream(*parts):
    """A seeded Python RNG for one former unseeded source."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return random.Random(int.from_bytes(h[:16], "little"))


def key_normal(*parts):
    """One deterministic N(0,1) for a keyed draw (used where the mod draws once per key, e.g. TeamEvent)."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    u1 = (int.from_bytes(h[:8], "little") >> 11) * 1.1102230246251565e-16
    u2 = (int.from_bytes(h[8:16], "little") >> 11) * 1.1102230246251565e-16
    return math.sqrt(-2.0 * math.log(1.0 - u1)) * math.cos(TWO_PI * u2)


def gauss(rng):
    """The mod's Gauss(): sqrt(-2 ln(1-U1)) cos(2 pi U2), two uniforms per call (no caching)."""
    r = rng.random
    return math.sqrt(-2.0 * math.log(1.0 - r())) * math.cos(TWO_PI * r())
