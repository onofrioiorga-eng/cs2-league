"""System.Random (.NET legacy Knuth subtractive generator), bit-exact with the reference
implementation in spec/movement.md §9.1.  State is a plain list so it can be copied."""

_MBIG = 2147483647
_MSEED = 161803398


class NetRandom:
    __slots__ = ("a", "i", "j")

    def __init__(self, seed):
        seed = int(seed)
        a = [0] * 56
        sub = 2147483647 if seed == -2147483648 else abs(seed)
        mj = _MSEED - sub
        a[55] = mj
        mk = 1
        for i in range(1, 55):
            ii = (21 * i) % 55
            a[ii] = mk
            mk = mj - mk
            if mk < 0:
                mk += _MBIG
            mj = a[ii]
        for _ in range(4):
            for i in range(1, 56):
                v = a[i] - a[1 + (i + 30) % 55]
                v = ((v + 2147483648) % 4294967296) - 2147483648   # int32 wrap
                if v < 0:
                    v += _MBIG
                a[i] = v
        self.a = a
        self.i = 0
        self.j = 21

    def _ints(self):
        i = self.i + 1
        if i >= 56:
            i = 1
        j = self.j + 1
        if j >= 56:
            j = 1
        a = self.a
        r = a[i] - a[j]
        if r == _MBIG:
            r -= 1
        if r < 0:
            r += _MBIG
        a[i] = r
        self.i = i
        self.j = j
        return r

    def NextDouble(self):
        return self._ints() * (1.0 / _MBIG)

    def Next(self, lo, hi):
        """Next(minValue, maxValue): upper bound exclusive; lo == hi returns lo."""
        # .NET always draws a sample, even when lo == hi
        return int(self._ints() * (1.0 / _MBIG) * (hi - lo)) + lo

    # helpers matching the game's float wrappers ((float)NextDouble())
    def f(self):
        return self._ints() * (1.0 / _MBIG)

    def range_f(self, lo, hi):
        return lo + self._ints() * (1.0 / _MBIG) * (hi - lo)
