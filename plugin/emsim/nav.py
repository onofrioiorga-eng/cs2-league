"""AStarPathfinder + node queries (spec/movement.md §7).

Paths are lists of node indices (including the start node, like the original).  All path
queries are pure functions of the static graph, so they are memoised per map (process wide).
"""
import heapq
import math

FLT_MAX = 3.4028234663852886e38


class Nav:
    def __init__(self, mj):
        P = [tuple(p) for p in mj["nodes"]]
        self.P = P
        self.n = len(P)
        self.conn = [list(c) for c in mj["conn"]]
        self.conn_set = [set(c) for c in self.conn]
        self.tele = set(mj.get("tele", []))
        self.flag = set(mj.get("flag", []))
        # edge lengths
        self.elen = []
        for i, c in enumerate(self.conn):
            a = P[i]
            self.elen.append([math.sqrt((a[0] - P[k][0]) ** 2 + (a[1] - P[k][1]) ** 2 + (a[2] - P[k][2]) ** 2) for k in c])
        self.adj = [[(k, self.elen[i][j], P[k][0], P[k][1], P[k][2]) for j, k in enumerate(c)] for i, c in enumerate(self.conn)]
        # spatial hash (xy) for nearest queries
        self.hc = 4.0
        xs = [p[0] for p in P]; ys = [p[1] for p in P]
        self.hx0 = min(xs) - 1.0; self.hy0 = min(ys) - 1.0
        self.hnx = int((max(xs) - self.hx0) / self.hc) + 2
        self.hny = int((max(ys) - self.hy0) / self.hc) + 2
        self.hash = {}
        for i, p in enumerate(P):
            k = (int((p[0] - self.hx0) // self.hc), int((p[1] - self.hy0) // self.hc))
            self.hash.setdefault(k, []).append(i)
        self._rings = {}
        self._path_cache = {}
        self._smart_cache = {}
        self._zmin = min(p[2] for p in P); self._zmax = max(p[2] for p in P)

    # ------------------------------------------------------------------ nearest queries
    def _ring_cells(self, ring):
        rc = self._rings.get(ring)
        if rc is None:
            if ring == 0:
                rc = [(0, 0)]
            else:
                rc = [(d, -ring) for d in range(-ring, ring + 1)] + [(d, ring) for d in range(-ring, ring + 1)] +                      [(-ring, d) for d in range(-ring + 1, ring)] + [(ring, d) for d in range(-ring + 1, ring)]
            self._rings[ring] = rc
        return rc

    def nearest2(self, x, y, z):
        """(nearest index, d1, d2): FindNearestNode (strict min, ties -> lowest index) plus the
        distance to the second nearest node (used for exact incremental caching)."""
        hc = self.hc
        cx = int((x - self.hx0) // hc); cy = int((y - self.hy0) // hc)
        P = self.P; h = self.hash
        best = -1; bd = FLT_MAX; sd = FLT_MAX
        ring = 0
        maxring = max(self.hnx, self.hny) + 2
        while ring <= maxring:
            for ox, oy in self._ring_cells(ring):
                lst = h.get((cx + ox, cy + oy))
                if lst is None:
                    continue
                for i in lst:
                    p = P[i]
                    d = (p[0] - x) ** 2 + (p[1] - y) ** 2 + (p[2] - z) ** 2
                    if d < bd or (d == bd and i < best):
                        if best >= 0:
                            sd = bd if bd < sd else sd
                        bd = d; best = i
                    elif d < sd:
                        sd = d
            if best >= 0:
                lim = ring * hc
                if lim * lim >= sd:
                    break
            ring += 1
        import math as _m
        return best, _m.sqrt(bd), (_m.sqrt(sd) if sd < FLT_MAX else FLT_MAX)

    def nearest(self, x, y, z):
        """FindNearestNode: strictly smallest 3D distance, ties -> lowest index."""
        hc = self.hc
        cx = int((x - self.hx0) // hc); cy = int((y - self.hy0) // hc)
        P = self.P; h = self.hash
        best = -1; bd = FLT_MAX
        ring = 0
        maxring = max(self.hnx, self.hny) + 2
        while ring <= maxring:
            for ox, oy in self._ring_cells(ring):
                lst = h.get((cx + ox, cy + oy))
                if lst is None:
                    continue
                for i in lst:
                    p = P[i]
                    d = (p[0] - x) ** 2 + (p[1] - y) ** 2 + (p[2] - z) ** 2
                    if d < bd or (d == bd and i < best):
                        bd = d; best = i
            if best >= 0:
                lim = ring * hc
                if lim * lim >= bd:
                    return best
            ring += 1
        return best

    def nodes_within(self, x, y, z, r):
        """Indices (ascending) with dist < r."""
        hc = self.hc
        x0 = int((x - r - self.hx0) // hc); x1 = int((x + r - self.hx0) // hc)
        y0 = int((y - r - self.hy0) // hc); y1 = int((y + r - self.hy0) // hc)
        P = self.P; h = self.hash; r2 = r * r
        out = []
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                lst = h.get((cx, cy))
                if lst is None:
                    continue
                for i in lst:
                    p = P[i]
                    if (p[0] - x) ** 2 + (p[1] - y) ** 2 + (p[2] - z) ** 2 < r2:
                        out.append(i)
        out.sort()
        return out

    def nearest_nodes(self, pos, r):
        """FindNearestNodes: all dist < r in nodes[] order; empty -> [nearest]."""
        out = self.nodes_within(pos[0], pos[1], pos[2], r)
        if not out:
            out = [self.nearest(pos[0], pos[1], pos[2])]
        return out

    def escape_nodes(self, cur, search, frm, danger):
        """FindEscapeNodes: dist(n,cur) < search and dist(n,frm) > danger, nodes[] order."""
        cand = self.nodes_within(cur[0], cur[1], cur[2], search)
        P = self.P; d2 = danger * danger
        return [i for i in cand if (P[i][0] - frm[0]) ** 2 + (P[i][1] - frm[1]) ** 2 + (P[i][2] - frm[2]) ** 2 > d2]

    # ------------------------------------------------------------------ A*
    def _astar(self, start, end, pen, avoid_oneway, avoid_flagged):
        """A* as in GeneratePath / AStarWithPenalties (no closed set: a node can be re-opened when
        its g improves).  Open-list ties: the original takes the first minimal entry of its list;
        here ties are broken by insertion order (identical except for exact float ties)."""
        P = self.P; adj = self.adj; cs = self.conn_set; flag = self.flag
        ex, ey, ez = P[end]
        n = self.n
        g = [FLT_MAX] * n
        came = [-1] * n
        g[start] = 0.0
        sx, sy, sz = P[start]
        heap = [(math.sqrt((sx - ex) ** 2 + (sy - ey) ** 2 + (sz - ez) ** 2), 0, start, 0.0)]
        cnt = 1
        push = heapq.heappush; pop = heapq.heappop; sqrt = math.sqrt
        while heap:
            f, _, cur, gp = pop(heap)
            gc = g[cur]
            if gp != gc:
                continue                      # stale entry
            if cur == end:
                path = [end]
                k = came[end]
                while k != -1:
                    path.append(k)
                    k = came[k]
                path.reverse()
                return path
            for nb, el, qx, qy, qz in adj[cur]:
                if avoid_flagged and nb in flag:
                    continue
                if avoid_oneway and cur not in cs[nb]:
                    continue
                ng = gc + el
                if pen is not None:
                    pv = pen.get(nb)
                    if pv is not None:
                        ng += pv
                if ng < g[nb]:
                    g[nb] = ng
                    came[nb] = cur
                    dx = qx - ex; dy = qy - ey; dz = qz - ez
                    push(heap, (ng + sqrt(dx * dx + dy * dy + dz * dz), cnt, nb, ng))
                    cnt += 1
        if avoid_flagged:
            return self._astar(start, end, pen, avoid_oneway, False)
        return None

    def generate_path(self, start, end, avoid_oneway=False, avoid_flagged=False):
        key = (start, end, avoid_oneway, avoid_flagged and bool(self.flag))
        r = self._path_cache.get(key)
        if r is None:
            r = self._astar(start, end, None, avoid_oneway, avoid_flagged and bool(self.flag))
            r = tuple(r) if r is not None else False
            self._path_cache[key] = r
        return list(r) if r else None

    def path_length(self, path):
        P = self.P
        L = 0.0
        for a, b in zip(path, path[1:]):
            pa = P[a]; pb = P[b]
            L += math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + (pa[2] - pb[2]) ** 2)
        return L

    def smart_paths(self, start, end, avoid_oneway=False, avoid_flagged=False):
        """GetSmartAlternativePaths -> (paths, lens) or (None, None).  Returned path tuples are
        shared (cached): callers must copy before mutating."""
        af = avoid_flagged and bool(self.flag)
        key = (start, end, avoid_oneway, af)
        r = self._smart_cache.get(key)
        if r is not None:
            return r
        P = self.P
        pen = {}
        sp = P[start]; ep = P[end]
        D = math.sqrt((sp[0] - ep[0]) ** 2 + (sp[1] - ep[1]) ** 2 + (sp[2] - ep[2]) ** 2)
        paths = []
        for _ in range(3):
            p = self._astar(start, end, pen, avoid_oneway, af)
            if not p:
                break
            paths.append(tuple(p))
            for n in p:
                if n == start or n == end:
                    continue
                pen[n] = pen.get(n, 0.0) + 2.0 * D
                for nb in self.conn[n]:
                    if nb != start and nb != end:
                        pen[nb] = pen.get(nb, 0.0) + 2.0 * 0.5 * D
        if not paths:
            r = (None, None)
        else:
            lens = [self.path_length(p) for p in paths]
            keep = [(p, L) for p, L in zip(paths, lens) if L <= lens[0] * 1.8]
            r = ([p for p, _ in keep], [L for _, L in keep])
        self._smart_cache[key] = r
        return r


_nav_cache = {}


def get_nav(name, mj):
    n = _nav_cache.get(name)
    if n is None:
        n = Nav(mj)
        _nav_cache[name] = n
    return n
