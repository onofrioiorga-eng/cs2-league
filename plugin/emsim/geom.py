"""Line of sight: Physics.Linecast / Physics.CheckSphere emulation (spec/geometry.md).

Runtime strategy (pure Python + numpy):
  1. coarse class from the precomputed node table (data/maps/los_<map>.npz):
       nearest node of observer i, of target j;  over the 2.5 m node neighbourhoods
       N(i) x N(j) of the exact raw-Linecast table:
         none clear  -> blocked   (no exact test)
         otherwise   -> exact one-sided Moller-Trumbore test on the reduced triangle grid
     Only the "none clear" shortcut is used (approximation, ~0.05% of pairs disagree with the
     exact test); all other pairs get the exact test, which reproduces losfast.py semantics
     (front-face only, convex hull faces outward) on a reduced triangle set.
  2. per directed player pair (Manager.visible_exact) results are reused only when provably
     unchanged: clear -> both endpoints moved less than a clearance margin mu; blocked -> within
     the crossing margin, or the previously blocking front face still blocks (tri_blocks).  Both
     directions are evaluated in one pass (linecast_pair).  Verified 0 mismatches vs fresh tests.
  3. CheckSphere(view, 0.1): exact (triangle distance <= 0.1 or inside a convex collider),
     memoised with a conservative clearance radius so that a moving player re-tests only
     after moving further than (clearance - 0.1).
"""
import math
import os
try:
    if os.environ.get("EMSIM_NO_NUMPY"):
        raise ImportError("numpy disabled by EMSIM_NO_NUMPY")
    import numpy as np
    HAVE_NUMPY = True
except ImportError:            # pure-Python fallback (much slower), see LOSPy
    np = None
    HAVE_NUMPY = False
from .data import DATA

VIEW_DZ = -2.0
SPHERE_R = 0.1
EPS = 1e-7
MU_CAP = 0.5        # reuse margin cap (< build-time z margin 0.75 of the reduced triangle set)


class LOS:
    def __init__(self, name):
        z = np.load(DATA / "maps" / f"los_{name}.npz")
        N = int(z["n"])
        self.n = N
        anyc = np.unpackbits(z["cls_any"], axis=1)[:, :N]
        allc = np.unpackbits(z["cls_all"], axis=1)[:, :N]
        cls = (anyc.astype(np.uint8) + allc.astype(np.uint8))      # 0 blocked, 1 mixed, 2 clear
        self.cls = [bytes(r) for r in cls]
        self.in_wall_nodes = z["in_wall"]
        lox, loy, cell, nx, ny = z["grid"]
        self.lox = float(lox); self.loy = float(loy); self.cell = float(cell)
        self.nx = int(nx); self.ny = int(ny)
        self.start = z["start"].astype(np.int64)
        self.items = z["items"].astype(np.int64)
        self._start_l = self.start.tolist()
        T = z["tris"].astype(np.float64)
        self.v0 = np.ascontiguousarray(T[:, 0])
        self.e1 = np.ascontiguousarray(T[:, 1] - T[:, 0])
        self.e2 = np.ascontiguousarray(T[:, 2] - T[:, 0])
        self.nrm = np.cross(self.e1, self.e2)
        self.tmin = T.min(1); self.tmax = T.max(1)
        self.bbxy = np.ascontiguousarray(np.stack([(self.tmin[:, 0] + self.tmax[:, 0]) * 0.5, (self.tmin[:, 1] + self.tmax[:, 1]) * 0.5,
                                                   (self.tmax[:, 0] - self.tmin[:, 0]) * 0.5, (self.tmax[:, 1] - self.tmin[:, 1]) * 0.5], 1))
        # per triangle: plane (N, d0=N.v0) and barycentric planes C_i, c_i with lambda_i = C_i.X - c_i
        n2 = (self.nrm * self.nrm).sum(1)
        n2 = np.where(n2 > 0, n2, 1.0)
        v1 = self.v0 + self.e1; v2 = self.v0 + self.e2
        C0 = np.cross(self.nrm, v2 - v1) / n2[:, None]; c0 = (C0 * v1).sum(1)
        C1 = np.cross(self.nrm, self.v0 - v2) / n2[:, None]; c1 = (C1 * v2).sum(1)
        C2 = np.cross(self.nrm, v1 - self.v0) / n2[:, None]; c2 = (C2 * self.v0).sum(1)
        d0 = (self.nrm * self.v0).sum(1)
        self.planes = np.ascontiguousarray(np.hstack([self.nrm, d0[:, None]]))           # (T,4)
        self.bary = np.ascontiguousarray(np.hstack([C0, -c0[:, None], C1, -c1[:, None], C2, -c2[:, None]]))  # (T,12)
        def _h(C):
            g = np.sqrt((C * C).sum(1))
            return np.where(g > 0, 1.0 / np.where(g > 0, g, 1.0), 0.0)
        self.heights = np.ascontiguousarray(np.stack([_h(C0), _h(C1), _h(C2)], 1))      # (T,3)
        self.bary3 = np.ascontiguousarray(self.bary.reshape(-1, 3, 4))
        self._cell_planes = {}
        self._band_cache = {}
        self._cs_cache = {}
        self._tri_py = {}
        nl = np.sqrt((self.nrm * self.nrm).sum(1)); nl = np.where(nl > 0, nl, 1.0)
        self.uplanes = np.ascontiguousarray(np.hstack([self.nrm / nl[:, None], (d0 / nl)[:, None]]))
        self.cbox = z["cbox"].astype(np.float64)
        self.cplanes = z["cplanes"].astype(np.float64)
        self.cstart = z["cstart"].astype(np.int64)
        self._cell_cache = {}
        self.cache = {}
        self.n_exact = 0
        self.n_cached = 0

    # ------------------------------------------------------------------ grid helpers
    def _cell_tris(self, c):
        a = self._cell_cache.get(c)
        if a is None:
            s = self._start_l
            a = self.items[s[c]:s[c + 1]]
            self._cell_cache[c] = a
        return a

    def _seg_cells(self, ax, ay, bx, by):
        cell = self.cell; lox = self.lox; loy = self.loy; nx = self.nx; ny = self.ny
        fx = (ax - lox) / cell; fy = (ay - loy) / cell
        gx = (bx - lox) / cell; gy = (by - loy) / cell
        ix = int(math.floor(fx)); iy = int(math.floor(fy))
        jx = int(math.floor(gx)); jy = int(math.floor(gy))
        sx = 1 if gx > fx else -1; sy = 1 if gy > fy else -1
        ddx = gx - fx; ddy = gy - fy
        tdx = abs(1.0 / ddx) if ddx != 0 else 1e30
        tdy = abs(1.0 / ddy) if ddy != 0 else 1e30
        if ddx != 0:
            tmx = ((ix + 1 - fx) if sx > 0 else (fx - ix)) * tdx
        else:
            tmx = 1e30
        if ddy != 0:
            tmy = ((iy + 1 - fy) if sy > 0 else (fy - iy)) * tdy
        else:
            tmy = 1e30
        out = []
        for _ in range(abs(jx - ix) + abs(jy - iy) + 1):
            if 0 <= ix < nx and 0 <= iy < ny:
                out.append(ix * ny + iy)
            if tmx < tmy:
                tmx += tdx; ix += sx
            else:
                tmy += tdy; iy += sy
        return out

    # ------------------------------------------------------------------ exact Linecast
    def _cell_data(self, c):
        d = self._cell_planes.get(c)
        if d is None:
            t = self._cell_tris(c)
            d = (t, self.uplanes[t], self.tmin[t, 2], self.tmax[t, 2])
            self._cell_planes[c] = d
        return d

    def _band(self, ca, cb):
        """Triangles of every cell that any segment from cell ca to cell cb can cross: DDA of the
        centre line dilated by one cell (a superset; extra triangles cannot change the result)."""
        key = (ca, cb) if ca <= cb else (cb, ca)
        d = self._band_cache.get(key)
        if d is None:
            ny = self.ny; nx = self.nx; cell = self.cell
            ix0, iy0 = divmod(key[0], ny); ix1, iy1 = divmod(key[1], ny)
            cl = self._seg_cells(self.lox + (ix0 + 0.5) * cell, self.loy + (iy0 + 0.5) * cell,
                                 self.lox + (ix1 + 0.5) * cell, self.loy + (iy1 + 0.5) * cell)
            cs = set()
            for c in cl:
                cx, cy = divmod(c, ny)
                for ox in (-1, 0, 1):
                    x = cx + ox
                    if 0 <= x < nx:
                        for oy in (-1, 0, 1):
                            y = cy + oy
                            if 0 <= y < ny:
                                cs.add(x * ny + y)
            parts = [self._cell_tris(c) for c in sorted(cs)]
            parts = [p for p in parts if len(p)]
            if parts:
                tri = np.concatenate(parts)
                d = (tri, self.uplanes[tri], self.tmin[tri, 2], self.tmax[tri, 2])
            else:
                d = (np.zeros(0, np.int64), np.zeros((0, 4)), np.zeros(0), np.zeros(0))
            if len(self._band_cache) > 4000:
                self._band_cache.clear()
            self._band_cache[key] = d
        return d

    def _band_for(self, ax, ay, bx, by):
        cell = self.cell
        ix = int((ax - self.lox) // cell); iy = int((ay - self.loy) // cell)
        jx = int((bx - self.lox) // cell); jy = int((by - self.loy) // cell)
        nx = self.nx; ny = self.ny
        if not (0 <= ix < nx and 0 <= iy < ny and 0 <= jx < nx and 0 <= jy < ny):
            cells = self._seg_cells(ax, ay, bx, by)
            if not cells:
                return None, None, None, None, -1, -1
            ds = [self._cell_data(c) for c in cells]
            return (np.concatenate([d[0] for d in ds]), np.concatenate([d[1] for d in ds]),
                    np.concatenate([d[2] for d in ds]), np.concatenate([d[3] for d in ds]), -1, -1)
        ca = ix * ny + iy; cb = jx * ny + jy
        tri, UP, zl, zh = self._band(ca, cb)
        return tri, UP, zl, zh, ca, cb

    def _zcut(self, tri, UP, zl, zh, az, bz):
        """Drop triangles whose z-range is more than MU_CAP away from the segment's z-range: they
        can neither be crossed nor lower the reuse margin below MU_CAP."""
        lo = (az if az < bz else bz) - MU_CAP; hi = (az if az > bz else bz) + MU_CAP
        k = (zh >= lo) & (zl <= hi)
        return tri[k], UP[k]

    def linecast_mu(self, ax, ay, az, bx, by, bz, want_mu=True):
        """Exact one-sided Linecast on the reduced triangle grid (losfast semantics: Moller-Trumbore,
        front faces only, barycentric eps 1e-7).  Returns (blocked, mu, ca, cb).

        mu is a reuse margin (exact, no approximation):
          clear   : lower bound of the distance between the segment and every candidate triangle;
                    a segment whose endpoints stay in the same grid cells (ca, cb) and moved less
                    than mu is also clear.
          blocked : a segment whose endpoints moved less than mu still crosses the same front face
                    strictly inside it (bound derived from the plane distances of both endpoints and
                    the in-plane margin of the crossing point), so it is still blocked."""
        tri, UP, zl, zh, ca, cb = self._band_for(ax, ay, bx, by)
        if tri is None or not len(tri):
            return False, MU_CAP, ca, cb
        tri, UP = self._zcut(tri, UP, zl, zh, az, bz)
        if not len(tri):
            return False, MU_CAP, ca, cb
        Q = UP @ np.array([[ax, bx], [ay, by], [az, bz], [-1.0, -1.0]])
        sA = Q[:, 0]; sB = Q[:, 1]                       # signed plane distances of A and B
        # front face crossing (dn = sB - sA < 0) with t in [0,1]:  sA >= 0 >= sB, sA != sB
        cross = ((sA >= 0.0) & (sB <= 0.0)) | ((sA <= 0.0) & (sB >= 0.0))
        idx = np.nonzero(cross)[0]
        mu = MU_CAP
        dx = bx - ax; dy = by - ay; dz = bz - az
        L = math.sqrt(dx * dx + dy * dy + dz * dz)
        if len(idx):
            sa = sA[idx]; sb = sB[idx]
            den = sa - sb
            ok = den != 0.0
            t = np.where(ok, sa / np.where(ok, den, 1.0), 0.0)
            X = np.empty((len(idx), 4))
            X[:, 0] = ax + t * dx; X[:, 1] = ay + t * dy; X[:, 2] = az + t * dz; X[:, 3] = 1.0
            ti = tri[idx]
            B = self.bary[ti]
            l0 = (B[:, 0:4] * X).sum(1); l1 = (B[:, 4:8] * X).sum(1); l2 = (B[:, 8:12] * X).sum(1)
            inside = (l0 >= -EPS) & (l1 >= -EPS) & (l2 >= -EPS)
            front = (sa > sb) & ok
            hitm = inside & front
            if hitm.any():
                if not want_mu:
                    return True, 0.0, ca, cb
                # blocked: keep if both endpoints stay on their sides and the crossing point stays inside
                H = self.heights[ti[hitm]]
                dIn = np.minimum(np.minimum(l0[hitm] * H[:, 0], l1[hitm] * H[:, 1]), l2[hitm] * H[:, 2])
                P = sa[hitm]; Qd = -sb[hitm]; S = P + Qd
                eps = np.minimum(np.minimum(P, Qd), S * 0.25)
                eps = np.minimum(eps, dIn / (1.0 + 4.0 * L / np.where(S > 0, S, 1e-30)))
                return True, max(0.0, min(MU_CAP, float(eps.max()))), ca, cb
            if not want_mu:
                return False, 0.0, ca, cb
            if inside.any():
                mu = 0.0                                  # passes through a back face: no reuse
            else:
                H = self.heights[ti]
                dX = np.maximum(np.maximum(-l0 * H[:, 0], -l1 * H[:, 1]), -l2 * H[:, 2])
                cth = np.abs(den) / L if L > 0 else np.zeros(len(idx))
                bnd = dX * cth
                low = bnd < mu
                if low.any():
                    b2 = bnd[low]
                    lxy = self._lb_xy(tri[idx[low]], ax, ay, dx, dy)
                    if lxy is not None:
                        b2 = np.maximum(b2, lxy)
                    mu = min(mu, float(b2.min()))
        elif not want_mu:
            return False, 0.0, ca, cb
        if mu > 0.0:
            nc = ~cross
            lb = np.minimum(np.abs(sA), np.abs(sB))
            low = nc & (lb < mu)
            if low.any():
                l2 = lb[low]
                lxy = self._lb_xy(tri[low], ax, ay, dx, dy)
                if lxy is not None:
                    l2 = np.maximum(l2, lxy)
                mu = min(mu, float(l2.min()))
        return False, max(0.0, mu), ca, cb

    def linecast_pair(self, ax, ay, az, bx, by, bz):
        """Both directions in one pass: (blocked_ab, mu_ab, blocked_ba, mu_ba, ca, cb).
        A->B is blocked by front faces crossed from their front side, B->A by the faces A->B
        crosses from behind.  Reuse margins as documented in linecast_mu."""
        tri, UP, zl, zh, ca, cb = self._band_for(ax, ay, bx, by)
        if tri is None or not len(tri):
            return False, MU_CAP, False, MU_CAP, ca, cb, -1, -1
        tri, UP = self._zcut(tri, UP, zl, zh, az, bz)
        if not len(tri):
            return False, MU_CAP, False, MU_CAP, ca, cb, -1, -1
        Q = UP @ np.array([[ax, bx], [ay, by], [az, bz], [-1.0, -1.0]])
        sA = Q[:, 0]; sB = Q[:, 1]
        cross = sA * sB <= 0.0                          # opposite sides (or touching)
        idx = np.nonzero(cross)[0]
        mu = MU_CAP
        dx = bx - ax; dy = by - ay; dz = bz - az
        L = math.sqrt(dx * dx + dy * dy + dz * dz)
        if len(idx):
            Qc = Q[idx]
            sa = Qc[:, 0]; sb = Qc[:, 1]
            den = sa - sb
            ok = den != 0.0
            t = np.where(ok, sa / np.where(ok, den, 1.0), 0.0)
            X = np.empty((len(idx), 4))
            X[:, 0] = ax + t * dx; X[:, 1] = ay + t * dy; X[:, 2] = az + t * dz; X[:, 3] = 1.0
            ti = tri[idx]
            Lm = np.einsum('kij,kj->ki', self.bary3[ti], X)          # barycentrics (k,3)
            inside = (Lm >= -EPS).all(1)
            H = self.heights[ti]
            if inside.any():
                hab = inside & (den > 0.0)
                hba = inside & (den < 0.0)
                bab = bool(hab.any()); bba = bool(hba.any())
                dIn = (Lm * H).min(1)
                P = np.abs(sa); Qd = np.abs(sb); S = P + Qd
                eps = np.minimum(np.minimum(P, Qd), S * 0.25)
                eps = np.minimum(eps, dIn / (1.0 + 4.0 * L / np.where(S > 0, S, 1e-30)))
                mab = max(0.0, min(MU_CAP, float(eps[hab].max()))) if bab else 0.0
                mba = max(0.0, min(MU_CAP, float(eps[hba].max()))) if bba else 0.0
                kab = int(ti[np.argmax(np.where(hab, eps, -1.0))]) if bab else -1
                kba = int(ti[np.argmax(np.where(hba, eps, -1.0))]) if bba else -1
                # a clear direction that passes through a face (from behind) is not reused
                return bab, mab, bba, mba, ca, cb, kab, kba
            if L > 0:
                bnd = (-Lm * H).max(1) * (np.abs(den) * (1.0 / L))
            else:
                bnd = np.zeros(len(idx))
            low = bnd < mu
            if low.any():
                b2 = bnd[low]
                lxy = self._lb_xy(ti[low], ax, ay, dx, dy)
                if lxy is not None:
                    b2 = np.maximum(b2, lxy)
                mu = min(mu, float(b2.min()))
        if mu > 0.0:
            lb = np.minimum(np.abs(sA), np.abs(sB))
            lb[idx] = np.inf
            low = lb < mu
            if low.any():
                l2_ = lb[low]
                lxy = self._lb_xy(tri[low], ax, ay, dx, dy)
                if lxy is not None:
                    l2_ = np.maximum(l2_, lxy)
                mu = min(mu, float(l2_.min()))
        mu = max(0.0, mu)
        return False, mu, False, mu, ca, cb, -1, -1

    def tri_blocks(self, k, ax, ay, az, bx, by, bz):
        """Exact single-triangle test (same arithmetic as the batched one): does segment A->B cross
        triangle k from its front side inside the triangle?"""
        t_ = self._tri_py.get(k)
        if t_ is None:
            t_ = tuple(self.uplanes[k].tolist()) + tuple(self.bary[k].tolist())
            self._tri_py[k] = t_
        n0, n1, n2, d = t_[0], t_[1], t_[2], t_[3]
        sa = n0 * ax + n1 * ay + n2 * az - d
        sb = n0 * bx + n1 * by + n2 * bz - d
        if not (sa * sb <= 0.0 and sa > sb):
            return False
        t = sa / (sa - sb)
        x = ax + t * (bx - ax); y = ay + t * (by - ay); z = az + t * (bz - az)
        return (t_[4] * x + t_[5] * y + t_[6] * z + t_[7] >= -EPS and
                t_[8] * x + t_[9] * y + t_[10] * z + t_[11] >= -EPS and
                t_[12] * x + t_[13] * y + t_[14] * z + t_[15] >= -EPS)

    def _lb_xy(self, ti, ax, ay, dx, dy):
        """Lower bound of the xy distance between the segment and each triangle's xy bounding box
        (lateral and along-axis separation)."""
        Lxy = math.sqrt(dx * dx + dy * dy)
        if Lxy < 1e-9:
            return None
        ux = dx / Lxy; uy = dy / Lxy
        BX = self.bbxy[ti]                                # cx, cy, hx, hy
        rx = BX[:, 0] - ax; ry = BX[:, 1] - ay
        hx = BX[:, 2]; hy = BX[:, 3]
        lat = np.abs(rx * uy - ry * ux) - (np.abs(uy) * hx + np.abs(ux) * hy)
        s = rx * ux + ry * uy
        ext = np.abs(ux) * hx + np.abs(uy) * hy
        along = np.maximum(s - ext - Lxy, -(s + ext))
        return np.maximum(np.maximum(lat, along), 0.0)

    def linecast(self, ax, ay, az, bx, by, bz):
        return self.linecast_mu(ax, ay, az, bx, by, bz, False)[0]

    def linecast_many(self, segs):
        """segs: list of (ax,ay,az,bx,by,bz) view points. Returns list of bool (True = blocked)."""
        return [self.linecast(*sg) for sg in segs]

    # ------------------------------------------------------------------ public queries
    def clear_between(self, ni, nj, a, b):
        """Linecast(a+view -> b+view) NOT blocked by static geometry.  a,b ground positions,
        ni/nj their nearest nodes.  Node-neighbourhood pairs that are blocked for every node pair
        (class 0) are answered from the table [近似]; everything else is tested exactly."""
        if self.cls[ni][nj] == 0:
            return False
        self.n_exact += 1
        return not self.linecast_mu(a[0], a[1], a[2] + VIEW_DZ, b[0], b[1], b[2] + VIEW_DZ, False)[0]

    def check_sphere(self, x, y, z):
        """Physics.CheckSphere(view point, 0.1, wallMask) for ground position (x,y,z).
        Returns (hit, clearance) where clearance is a conservative distance the point may move
        without the result changing."""
        vx, vy, vz = x, y, z + VIEW_DZ
        R = 0.75                      # search radius (bounded by the build-time z margin)
        cell = self.cell; nx = self.nx; ny = self.ny
        i0 = max(0, int(math.floor((vx - R - self.lox) / cell))); i1 = min(nx - 1, int(math.floor((vx + R - self.lox) / cell)))
        j0 = max(0, int(math.floor((vy - R - self.loy) / cell))); j1 = min(ny - 1, int(math.floor((vy + R - self.loy) / cell)))
        key = (i0, i1, j0, j1)
        cd = self._cs_cache.get(key)
        if cd is None:
            parts = [self._cell_tris(ix * ny + iy) for ix in range(i0, i1 + 1) for iy in range(j0, j1 + 1)]
            parts = [p for p in parts if len(p)]
            if parts:
                tri = np.concatenate(parts) if len(parts) > 1 else parts[0]
                cd = (tri, self.tmin[tri], self.tmax[tri], self.uplanes[tri])
            else:
                cd = (None, None, None, None)
            if len(self._cs_cache) > 20000:
                self._cs_cache.clear()
            self._cs_cache[key] = cd
        inside = self._inside_convex(vx, vy, vz)
        tri, tmn, tmx, pu = cd
        if tri is None:
            return inside, R
        P = np.array([vx, vy, vz])
        # two cheap lower bounds of the point-triangle distance: AABB distance and plane distance
        dlo = np.maximum(tmn - P, 0.0) + np.maximum(P - tmx, 0.0)
        lb = np.sqrt((dlo * dlo).sum(1))
        pdist = np.abs(pu[:, :3] @ P - pu[:, 3])
        lb = np.maximum(lb, pdist)
        lbmin = float(lb.min())
        if lbmin > SPHERE_R:
            return inside, min(lbmin, R)
        near = lb <= SPHERE_R
        t = tri[near]
        d2 = _pt_tri_dist2(P, self.v0[t], self.e1[t], self.e2[t])
        dmin = float(math.sqrt(max(0.0, d2.min())))
        hit = inside or dmin <= SPHERE_R
        # clearance: lower bound of the distance to every candidate triangle
        far = lb[~near]
        clr = min(dmin, float(far.min()) if len(far) else R, R)
        return hit, clr

    def _inside_convex(self, x, y, z):
        cb = self.cbox
        if not len(cb):
            return False
        m = (x >= cb[:, 0]) & (y >= cb[:, 1]) & (z >= cb[:, 2]) & (x <= cb[:, 3]) & (y <= cb[:, 4]) & (z <= cb[:, 5])
        if not m.any():
            return False
        for c in np.nonzero(m)[0].tolist():
            pl = self.cplanes[self.cstart[c]:self.cstart[c + 1]]
            if np.all(pl[:, 0] * x + pl[:, 1] * y + pl[:, 2] * z + pl[:, 3] <= 0.0):
                return True
        return False


def _pt_tri_dist2(P, A, AB, AC):
    """Squared distance from point P to triangles (A, A+AB, A+AC), vectorised Ericson."""
    AP = P - A
    d1 = (AB * AP).sum(1); d2 = (AC * AP).sum(1)
    BP = AP - AB
    d3 = (AB * BP).sum(1); d4 = (AC * BP).sum(1)
    CP = AP - AC
    d5 = (AB * CP).sum(1); d6 = (AC * CP).sum(1)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4
    den = va + vb + vc
    den = np.where(np.abs(den) < 1e-30, 1e-30, den)
    v = vb / den; w = vc / den
    Q = A + AB * v[:, None] + AC * w[:, None]                     # interior
    # region tests (applied in reverse priority so earlier ones win)
    with np.errstate(divide='ignore', invalid='ignore'):
        t_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        m = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
        Q = np.where(m[:, None], A + AB + (AC - AB) * t_bc[:, None], Q)
        t_ac = d2 / (d2 - d6)
        m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
        Q = np.where(m[:, None], A + AC * t_ac[:, None], Q)
        m = (d6 >= 0) & (d5 <= d6)
        Q = np.where(m[:, None], A + AC, Q)
        t_ab = d1 / (d1 - d3)
        m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
        Q = np.where(m[:, None], A + AB * t_ab[:, None], Q)
        m = (d3 >= 0) & (d4 <= d3)
        Q = np.where(m[:, None], A + AB, Q)
        m = (d1 <= 0) & (d2 <= 0)
        Q = np.where(m[:, None], A, Q)
    R = P - Q
    return (R * R).sum(1)


class LOSPy:
    """Pure-Python fallback with the same semantics as LOS (used when numpy is unavailable)."""

    def __init__(self, name):
        from . import _npz
        z = _npz.load(str(DATA / "maps" / f"los_{name}.npz"))
        N = int(z["n"][1][0])
        self.n = N
        rb = z["cls_any"][0][1]
        any_b = z["cls_any"][1]
        all_b = z["cls_all"][1]
        rows = []
        for i in range(N):
            ra = any_b[i * rb:(i + 1) * rb]
            rl = all_b[i * rb:(i + 1) * rb]
            row = bytearray(N)
            for j in range(N):
                sh = 7 - (j & 7)
                row[j] = ((ra[j >> 3] >> sh) & 1) + ((rl[j >> 3] >> sh) & 1)
            rows.append(bytes(row))
        self.cls = rows
        lox, loy, cell, nx, ny = z["grid"][1]
        self.lox = float(lox); self.loy = float(loy); self.cell = float(cell)
        self.nx = int(nx); self.ny = int(ny)
        self.start = z["start"][1]
        self.items = z["items"][1]
        T = z["tris"][1]
        nt = len(T) // 9
        self.tri = []
        for k in range(nt):
            ax, ay, az, bx, by, bz, cx, cy, cz = T[9 * k:9 * k + 9]
            e1 = (bx - ax, by - ay, bz - az)
            e2 = (cx - ax, cy - ay, cz - az)
            n = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
            nl = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2) or 1.0
            un = (n[0] / nl, n[1] / nl, n[2] / nl)
            d = un[0] * ax + un[1] * ay + un[2] * az
            n2 = nl * nl
            A = (ax, ay, az); B = (bx, by, bz); Cc = (cx, cy, cz)
            b0 = _bary(n, n2, B, Cc); b1 = _bary(n, n2, Cc, A); b2 = _bary(n, n2, A, B)
            self.tri.append((un, d, b0, b1, b2, A, e1, e2,
                             (min(ax, bx, cx), min(ay, by, cy), min(az, bz, cz)),
                             (max(ax, bx, cx), max(ay, by, cy), max(az, bz, cz))))
        cb = z["cbox"][1]; cp = z["cplanes"][1]
        self.cbox = [cb[6 * i:6 * i + 6] for i in range(len(cb) // 6)]
        self.cplanes = [cp[4 * i:4 * i + 4] for i in range(len(cp) // 4)]
        self.cstart = z["cstart"][1]
        self._band_cache = {}
        self.n_exact = 0

    _seg_cells = LOS._seg_cells
    clear_between = LOS.clear_between

    def _cell_tris(self, c):
        return self.items[self.start[c]:self.start[c + 1]]

    def _band(self, ca, cb):
        key = (ca, cb) if ca <= cb else (cb, ca)
        d = self._band_cache.get(key)
        if d is None:
            ny = self.ny; nx = self.nx; cell = self.cell
            ix0, iy0 = divmod(key[0], ny); ix1, iy1 = divmod(key[1], ny)
            cl = self._seg_cells(self.lox + (ix0 + 0.5) * cell, self.loy + (iy0 + 0.5) * cell,
                                 self.lox + (ix1 + 0.5) * cell, self.loy + (iy1 + 0.5) * cell)
            cs = set()
            for c in cl:
                cx, cy = divmod(c, ny)
                for ox in (-1, 0, 1):
                    for oy in (-1, 0, 1):
                        x = cx + ox; y = cy + oy
                        if 0 <= x < nx and 0 <= y < ny:
                            cs.add(x * ny + y)
            d = []
            for c in sorted(cs):
                d.extend(self._cell_tris(c))
            if len(self._band_cache) > 4000:
                self._band_cache.clear()
            self._band_cache[key] = d
        return d

    def linecast_mu(self, ax, ay, az, bx, by, bz, want_mu=True):
        cell = self.cell
        ix = int((ax - self.lox) // cell); iy = int((ay - self.loy) // cell)
        jx = int((bx - self.lox) // cell); jy = int((by - self.loy) // cell)
        nx = self.nx; ny = self.ny
        if not (0 <= ix < nx and 0 <= iy < ny and 0 <= jx < nx and 0 <= jy < ny):
            tris = []
            for c in self._seg_cells(ax, ay, bx, by):
                tris.extend(self._cell_tris(c))
            ca = cb = -1
        else:
            ca = ix * ny + iy; cb = jx * ny + jy
            tris = self._band(ca, cb)
        dx = bx - ax; dy = by - ay; dz = bz - az
        L = math.sqrt(dx * dx + dy * dy + dz * dz)
        mu = MU_CAP
        T = self.tri
        for k in tris:
            t_ = T[k]
            un = t_[0]; d = t_[1]
            sa = un[0] * ax + un[1] * ay + un[2] * az - d
            sb = un[0] * bx + un[1] * by + un[2] * bz - d
            if (sa >= 0.0 and sb <= 0.0) or (sa <= 0.0 and sb >= 0.0):
                b0 = t_[2]; b1 = t_[3]; b2 = t_[4]
                den = sa - sb
                t = sa / den if den != 0.0 else 0.0
                x = ax + t * dx; y = ay + t * dy; z = az + t * dz
                l0 = b0[0][0] * x + b0[0][1] * y + b0[0][2] * z - b0[1]
                l1 = b1[0][0] * x + b1[0][1] * y + b1[0][2] * z - b1[1]
                l2 = b2[0][0] * x + b2[0][1] * y + b2[0][2] * z - b2[1]
                if l0 >= -EPS and l1 >= -EPS and l2 >= -EPS:
                    if den > 0.0:
                        return True, 0.0, ca, cb
                    mu = 0.0
                elif want_mu and mu > 0.0:
                    dX = max(-l0 * b0[2], -l1 * b1[2], -l2 * b2[2])
                    v = dX * (abs(den) / L if L > 0 else 0.0)
                    if v < mu:
                        mu = v
            elif want_mu:
                v = min(abs(sa), abs(sb))
                if v < mu:
                    mu = v
        return False, (mu if want_mu else 0.0), ca, cb

    def linecast_pair(self, ax, ay, az, bx, by, bz):
        """(blocked_ab, mu_ab, blocked_ba, mu_ba, ca, cb) in one pass; fallback: no reuse margin
        for blocked results."""
        cell = self.cell
        ix = int((ax - self.lox) // cell); iy = int((ay - self.loy) // cell)
        jx = int((bx - self.lox) // cell); jy = int((by - self.loy) // cell)
        nx = self.nx; ny = self.ny
        if not (0 <= ix < nx and 0 <= iy < ny and 0 <= jx < nx and 0 <= jy < ny):
            tris = []
            for c in self._seg_cells(ax, ay, bx, by):
                tris.extend(self._cell_tris(c))
            ca = cb = -1
        else:
            ca = ix * ny + iy; cb = jx * ny + jy
            tris = self._band(ca, cb)
        dx = bx - ax; dy = by - ay; dz = bz - az
        L = math.sqrt(dx * dx + dy * dy + dz * dz)
        mu = MU_CAP
        bab = bba = False
        T = self.tri
        for k in tris:
            t_ = T[k]
            un = t_[0]; d = t_[1]
            sa = un[0] * ax + un[1] * ay + un[2] * az - d
            sb = un[0] * bx + un[1] * by + un[2] * bz - d
            if (sa >= 0.0 and sb <= 0.0) or (sa <= 0.0 and sb >= 0.0):
                b0 = t_[2]; b1 = t_[3]; b2 = t_[4]
                den = sa - sb
                t = sa / den if den != 0.0 else 0.0
                x = ax + t * dx; y = ay + t * dy; z = az + t * dz
                l0 = b0[0][0] * x + b0[0][1] * y + b0[0][2] * z - b0[1]
                l1 = b1[0][0] * x + b1[0][1] * y + b1[0][2] * z - b1[1]
                l2 = b2[0][0] * x + b2[0][1] * y + b2[0][2] * z - b2[1]
                if l0 >= -EPS and l1 >= -EPS and l2 >= -EPS:
                    mu = 0.0
                    if den > 0.0:
                        bab = True
                    elif den < 0.0:
                        bba = True
                    if bab and bba:
                        break
                elif mu > 0.0:
                    dX = max(-l0 * b0[2], -l1 * b1[2], -l2 * b2[2])
                    v = dX * (abs(den) / L if L > 0 else 0.0)
                    if v < mu:
                        mu = v
            elif mu > 0.0:
                v = min(abs(sa), abs(sb))
                if v < mu:
                    mu = v
        return bab, mu, bba, mu, ca, cb, -1, -1

    def tri_blocks(self, k, ax, ay, az, bx, by, bz):
        return False

    def linecast(self, ax, ay, az, bx, by, bz):
        return self.linecast_mu(ax, ay, az, bx, by, bz, False)[0]

    def check_sphere(self, x, y, z):
        vx, vy, vz = x, y, z + VIEW_DZ
        R = 0.75
        cell = self.cell; nx = self.nx; ny = self.ny
        i0 = max(0, int(math.floor((vx - R - self.lox) / cell))); i1 = min(nx - 1, int(math.floor((vx + R - self.lox) / cell)))
        j0 = max(0, int(math.floor((vy - R - self.loy) / cell))); j1 = min(ny - 1, int(math.floor((vy + R - self.loy) / cell)))
        hit = self._inside_convex(vx, vy, vz)
        clr = R
        for ix in range(i0, i1 + 1):
            for iy in range(j0, j1 + 1):
                for k in self._cell_tris(ix * ny + iy):
                    t = self.tri[k]
                    lo = t[8]; hi = t[9]
                    ddx = max(lo[0] - vx, 0.0, vx - hi[0]); ddy = max(lo[1] - vy, 0.0, vy - hi[1])
                    ddz = max(lo[2] - vz, 0.0, vz - hi[2])
                    lb = math.sqrt(ddx * ddx + ddy * ddy + ddz * ddz)
                    un = t[0]
                    pd = abs(un[0] * vx + un[1] * vy + un[2] * vz - t[1])
                    if pd > lb:
                        lb = pd
                    if lb > SPHERE_R:
                        if lb < clr:
                            clr = lb
                        continue
                    dd = math.sqrt(max(0.0, _pt_tri_dist2_py((vx, vy, vz), t[5], t[6], t[7])))
                    if dd < clr:
                        clr = dd
                    if dd <= SPHERE_R:
                        hit = True
        return hit, clr

    def _inside_convex(self, x, y, z):
        for c, b in enumerate(self.cbox):
            if x < b[0] or y < b[1] or z < b[2] or x > b[3] or y > b[4] or z > b[5]:
                continue
            ok = True
            for k in range(self.cstart[c], self.cstart[c + 1]):
                p = self.cplanes[k]
                if p[0] * x + p[1] * y + p[2] * z + p[3] > 0.0:
                    ok = False
                    break
            if ok:
                return True
        return False


def _bary(n, n2, p, q):
    """C = n x (q - p) / |n|^2 (barycentric gradient of the vertex opposite edge p->q),
    offset C.p, and the height 1/|C|."""
    ex, ey, ez = q[0] - p[0], q[1] - p[1], q[2] - p[2]
    C = ((n[1] * ez - n[2] * ey) / n2, (n[2] * ex - n[0] * ez) / n2, (n[0] * ey - n[1] * ex) / n2)
    g = math.sqrt(C[0] ** 2 + C[1] ** 2 + C[2] ** 2)
    return C, C[0] * p[0] + C[1] * p[1] + C[2] * p[2], (1.0 / g if g > 0 else 0.0)


def _dot(u, v):
    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]


def _sub(u, v):
    return (u[0] - v[0], u[1] - v[1], u[2] - v[2])


def _add(u, v, s):
    return (u[0] + v[0] * s, u[1] + v[1] * s, u[2] + v[2] * s)


def _pt_tri_dist2_py(P, A, AB, AC):
    B = _add(A, AB, 1.0); C = _add(A, AC, 1.0)
    AP = _sub(P, A)
    d1 = _dot(AB, AP); d2 = _dot(AC, AP)
    if d1 <= 0 and d2 <= 0:
        Q = A
    else:
        BP = _sub(P, B); d3 = _dot(AB, BP); d4 = _dot(AC, BP)
        if d3 >= 0 and d4 <= d3:
            Q = B
        else:
            vc = d1 * d4 - d3 * d2
            if vc <= 0 and d1 >= 0 and d3 <= 0:
                Q = _add(A, AB, d1 / (d1 - d3))
            else:
                CP = _sub(P, C); d5 = _dot(AB, CP); d6 = _dot(AC, CP)
                if d6 >= 0 and d5 <= d6:
                    Q = C
                else:
                    vb = d5 * d2 - d1 * d6
                    if vb <= 0 and d2 >= 0 and d6 <= 0:
                        Q = _add(A, AC, d2 / (d2 - d6))
                    else:
                        va = d3 * d6 - d5 * d4
                        if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
                            Q = _add(B, _sub(C, B), (d4 - d3) / ((d4 - d3) + (d5 - d6)))
                        else:
                            den = va + vb + vc
                            if den == 0:
                                return 1e30
                            v = vb / den; w = vc / den
                            Q = _add(_add(A, AB, v), AC, w)
    R = _sub(P, Q)
    return _dot(R, R)


_los_cache = {}


def get_los(name):
    g = _los_cache.get(name)
    if g is None:
        g = LOS(name) if HAVE_NUMPY else LOSPy(name)
        _los_cache[name] = g
    return g
