#!/usr/bin/env python3
"""
nest_nfp.py - Lõi Hình học Vector Chính xác & No-Fit Polygon (NFP) cho 2D Irregular Nesting.

Thành phần chính:
  1. Phân tách lồi Hertel-Mehlhorn + tổng Minkowski lồi -> Exact Vector NFP (tự động có lỗ cho vùng lõm).
  2. Xấp xỉ ngoài bảo thủ (strictly conservative outer approx) cho đa giác > 20 đỉnh & đa giác ngoại tiếp hình tròn.
  3. Monotonic Strip-Slice NFP-BLF: xẻ lát theo trục x + spatial buckets + định lý đơn điệu first_open_slice.
  4. Exact Vector Compaction & Local Angle Refinement trên hình học gốc (không rút gọn).
"""
import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.affinity import translate
from shapely.errors import GEOSException
from shapely.geometry import Point, Polygon, box

from nest_common import PieceType, Problem, rotate_pts

SAFE_GAP = 1.00010       # khe cắt khi tạo NFP (lớn hơn 1.0 + 1e-6 gấp 100x)
EXACT_VERT_LIMIT = 150   # đa giác <= ngưỡng này dùng phân rã lồi CHÍNH XÁC (không bao ngoài bảo thủ)
EXACT_PART_CAP = 4       # số mảnh lồi tối đa mỗi mẫu (A hoặc B) để số cặp Minkowski <= ~800
CIRCLE_SEG_SMALL = 48    # số cạnh ngoại tiếp hình tròn r <= 80 (sai số bán kính 0.2%)
CIRCLE_SEG_LARGE = 96
COMPACT_GAP = 1.00005    # khe cắt khi trượt ép sát chính xác (lớn hơn SELF_GAP = 1.00001)
ROUND_COS8 = math.cos(math.pi / 8.0)   # quad_segs=2 -> 8 cạnh/góc tròn


# ------------------------------------------------------------------ hình học lồi & Minkowski
def ensure_ccw(c: np.ndarray) -> np.ndarray:
    s = 0.5 * float(np.sum(c[:, 0] * np.roll(c[:, 1], -1) - np.roll(c[:, 0], -1) * c[:, 1]))
    return c if s > 0.0 else c[::-1].copy()


def is_convex_ccw(pts: np.ndarray) -> bool:
    n = len(pts)
    if n < 3:
        return False
    e1 = np.roll(pts, -1, axis=0) - pts
    e2 = np.roll(pts, -2, axis=0) - np.roll(pts, -1, axis=0)
    cross = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    if not bool(np.all(cross >= -1e-9)):
        return False
    dot = e1[:, 0] * e2[:, 0] + e1[:, 1] * e2[:, 1]
    return abs(float(np.sum(np.arctan2(cross, dot))) - 2.0 * math.pi) < 0.05


def hertel_mehlhorn(poly: Polygon) -> List[np.ndarray]:
    """Phân tách đa giác đơn thành ít đa giác lồi CCW nhất có thể (Hertel-Mehlhorn)."""
    if poly.is_empty:
        return []
    if not poly.is_valid:
        poly = poly.buffer(0)
    if hasattr(poly, "geoms"):
        res: List[np.ndarray] = []
        for g in poly.geoms:
            if isinstance(g, Polygon) and g.area > 1e-9:
                res.extend(hertel_mehlhorn(g))
        return res
    coords = ensure_ccw(np.array(poly.exterior.coords[:-1], dtype=float))
    if len(coords) <= 3 or (len(poly.interiors) == 0 and is_convex_ccw(coords)):
        return [coords]
    try:
        tris = list(shapely.constrained_delaunay_triangles(poly).geoms)
    except GEOSException:
        tris = []
    if not tris:
        ch = ensure_ccw(np.array(poly.convex_hull.exterior.coords[:-1], dtype=float))
        return [ch]
    polys: List[Optional[np.ndarray]] = [
        ensure_ccw(np.array(t.exterior.coords[:-1], dtype=float)) for t in tris if t.area > 1e-10
    ]

    def ek(p1: np.ndarray, p2: np.ndarray):
        a = (round(float(p1[0]), 5), round(float(p1[1]), 5))
        b = (round(float(p2[0]), 5), round(float(p2[1]), 5))
        return (a, b) if a < b else (b, a)

    merged = True
    while merged:
        merged = False
        emap: Dict[Any, Tuple[int, int]] = {}
        touched = set()
        for idx in range(len(polys)):
            p = polys[idx]
            if p is None or idx in touched:
                continue
            n = len(p)
            for i in range(n):
                k = ek(p[i], p[(i + 1) % n])
                if k in emap:
                    jdx, ji = emap[k]
                    q = polys[jdx]
                    if q is None or jdx == idx or jdx in touched:
                        continue
                    # Phải cùng cạnh nhưng ngược chiều nhau (p[i]->p[i+1] == q[ji+1]->q[ji])
                    if (np.linalg.norm(p[i] - q[(ji + 1) % len(q)]) > 1e-4 or
                            np.linalg.norm(p[(i + 1) % n] - q[ji]) > 1e-4):
                        continue
                    ring = np.vstack([np.roll(p, -(i + 1), axis=0)[:-1], np.roll(q, -(ji + 1), axis=0)[:-1]])
                    if is_convex_ccw(ring):
                        polys[idx] = ring
                        polys[jdx] = None
                        touched.add(idx)
                        touched.add(jdx)
                        merged = True
                        break
                else:
                    emap[k] = (idx, i)
        polys = [p for p in polys if p is not None]
    return [p for p in polys if p is not None]


def minkowski_convex(A: np.ndarray, B: np.ndarray) -> Polygon:
    """Tổng Minkowski của hai đa giác lồi CCW trong O(|A| + |B|)."""
    ia0 = int(np.lexsort((A[:, 0], A[:, 1]))[0])
    ib0 = int(np.lexsort((B[:, 0], B[:, 1]))[0])
    A = np.roll(A, -ia0, axis=0)
    B = np.roll(B, -ib0, axis=0)
    na, nb = len(A), len(B)
    ea = np.roll(A, -1, axis=0) - A
    eb = np.roll(B, -1, axis=0) - B
    ia = ib = 0
    res = []
    cur = A[0] + B[0]
    while ia < na or ib < nb:
        res.append(cur.copy())
        if ia == na:
            cur = cur + eb[ib]
            ib += 1
        elif ib == nb:
            cur = cur + ea[ia]
            ia += 1
        else:
            cross = float(ea[ia, 0] * eb[ib, 1] - ea[ia, 1] * eb[ib, 0])
            if cross > 1e-12:
                cur = cur + ea[ia]
                ia += 1
            elif cross < -1e-12:
                cur = cur + eb[ib]
                ib += 1
            else:
                cur = cur + ea[ia] + eb[ib]
                ia += 1
                ib += 1
    return Polygon(res)


def safe_union_all(geoms: Sequence[Any]) -> Any:
    if len(geoms) == 1:
        return geoms[0]
    try:
        u = shapely.union_all(geoms)
        if not u.is_valid:
            u = u.buffer(0)
        return u
    except GEOSException:
        try:
            clean = [g if g.is_valid else g.buffer(0) for g in geoms]
            return shapely.union_all(clean, grid_size=1e-6)
        except GEOSException:
            acc = geoms[0]
            for g in geoms[1:]:
                acc = acc.union(g)
            return acc


def safe_difference(a: Any, b: Any) -> Any:
    try:
        return shapely.difference(a, b)
    except GEOSException:
        try:
            return shapely.difference(a.buffer(0), b.buffer(0), grid_size=1e-6)
        except GEOSException:
            return Polygon()


def conservative_outer_parts(exact_poly: Polygon, pad: float, max_parts: int = 16) -> List[np.ndarray]:
    """
    Phân tách lồi bảo thủ bao ngoài exact_poly.buffer(pad).
    Đảm bảo không bao giờ lấn vào trong vùng đệm an toàn (kiểm tra contains rõ ràng).
    """
    if pad > 0.0:
        pad_adj = pad / ROUND_COS8 + 1e-6
        req = exact_poly.buffer(pad, join_style="round", quad_segs=3)
        base = exact_poly.buffer(pad_adj, join_style="round", quad_segs=2)
    else:
        req = exact_poly
        base = exact_poly

    n_v = len(exact_poly.exterior.coords) - 1
    if n_v <= 20:
        parts = hertel_mehlhorn(base)
        if 1 <= len(parts) <= max_parts:
            return parts

    x0, y0, x1, y1 = exact_poly.bounds
    diam = math.hypot(x1 - x0, y1 - y0)
    tols = [max(0.25, 0.002 * diam), max(0.8, 0.006 * diam), max(2.0, 0.015 * diam), max(5.0, 0.04 * diam)]
    for tol in tols:
        margin = tol / ROUND_COS8 + 0.05
        # Đóng hình thái học ở mức lớn để khử răng cưa nhỏ nhưng vẫn bao ngoài 100%
        src = base if tol < 0.01 * diam else base.buffer(tol, join_style="round", quad_segs=1).buffer(-tol * 0.85, join_style="round", quad_segs=1)
        cand = src.buffer(margin, join_style="round", quad_segs=2).simplify(tol, preserve_topology=True)
        if not cand.is_valid:
            cand = cand.buffer(0)
        if cand.is_empty or not hasattr(cand, "exterior"):
            continue
        if len(cand.exterior.coords) - 1 > max_parts * 4:
            continue
        if not cand.buffer(1e-5).contains(req):
            cand = cand.buffer(tol * 0.6 + 0.1, join_style="round", quad_segs=2).simplify(tol, preserve_topology=True)
            if not cand.is_valid or not hasattr(cand, "exterior") or not cand.buffer(1e-5).contains(req):
                continue
        if len(cand.exterior.coords) - 1 > max_parts * 4:
            continue
        parts = hertel_mehlhorn(cand)
        if 1 <= len(parts) <= max_parts:
            return parts

    # Dự phòng cuối cùng: bao lồi của vùng đệm (1 mảnh lồi duy nhất -> NFP siêu nhanh)
    ch = base.convex_hull
    return [ensure_ccw(np.array(ch.exterior.coords[:-1], dtype=float))]


def convex_parts_padded(parts: Sequence[np.ndarray], pad: float) -> List[np.ndarray]:
    """
    Đệm từng mảnh lồi CHÍNH XÁC của đa giác bằng bát giác ngoại tiếp bán kính `pad`
    (mỗi mảnh vẫn lồi). Hợp các mảnh này luôn phủ kín exact_poly.buffer(pad) nhưng KHÔNG
    lấp hõm lõm như bao ngoài bảo thủ => NFP giữ nguyên các lỗ/hốc lồng nhau (interlocking).
    """
    pad_adj = pad / ROUND_COS8 + 1e-6
    res: List[np.ndarray] = []
    for c in parts:
        b = Polygon(c).buffer(pad_adj, join_style="round", quad_segs=2)
        res.append(ensure_ccw(np.array(b.exterior.coords[:-1], dtype=float)))
    return res


def build_template_parts(ep: Polygon, max_parts: int) -> Tuple[List[np.ndarray], List[np.ndarray], bool]:
    """
    Trả về (ca, cb_pos, exact). Ưu tiên phân rã lồi chính xác cho đa giác <= EXACT_VERT_LIMIT đỉnh;
    chỉ khi quá phức tạp mới rơi về bao ngoài bảo thủ.
    """
    nv = len(ep.exterior.coords) - 1
    if nv <= EXACT_VERT_LIMIT:
        try:
            cb_pos = hertel_mehlhorn(ep)
        except Exception:
            cb_pos = []
        if 1 <= len(cb_pos) <= EXACT_PART_CAP:
            return convex_parts_padded(cb_pos, SAFE_GAP), cb_pos, True
    return conservative_outer_parts(ep, SAFE_GAP, max_parts), conservative_outer_parts(ep, 0.0, max_parts), False


def _extract_pts(geom: Any) -> Optional[np.ndarray]:
    coords: List[np.ndarray] = []
    stack = [geom]
    while stack:
        g = stack.pop()
        if g.is_empty:
            continue
        gtype = g.geom_type
        if gtype == "Polygon":
            coords.append(np.array(g.exterior.coords, dtype=float))
            for intr in g.interiors:
                coords.append(np.array(intr.coords, dtype=float))
        elif gtype in ("LineString", "LinearRing"):
            coords.append(np.array(g.coords, dtype=float))
        elif gtype == "Point":
            coords.append(np.array([[g.x, g.y]], dtype=float))
        elif hasattr(g, "geoms"):
            stack.extend(g.geoms)
    return np.vstack(coords) if coords else None


# ------------------------------------------------------------------ Template & NFP Engine
class Tmpl:
    __slots__ = ("t", "angle", "is_circle", "radius", "loc", "w", "h", "t0", "exact_poly", "ca", "cb")

    def __init__(self, t: int, angle: float, is_circle: bool, radius: float,
                 loc: np.ndarray, t0: np.ndarray, exact_poly: Polygon,
                 ca: List[np.ndarray], cb: List[np.ndarray]):
        self.t = t
        self.angle = angle
        self.is_circle = is_circle
        self.radius = radius
        self.loc = loc
        self.w = float(loc[:, 0].max())
        self.h = float(loc[:, 1].max())
        self.t0 = t0          # cộng vào (x, y) để ra tx, ty (với hình tròn là center)
        self.exact_poly = exact_poly
        self.ca = ca          # phân tách lồi của mảnh A được đệm SAFE_GAP
        self.cb = cb          # phân tách lồi của (-B)


class NFPEngine:
    def __init__(self, prob: Problem, angle_mode: str = "cardinal", max_parts: int = 16):
        self.prob = prob
        self.L = prob.L
        self.W = prob.W
        self.angle_mode = angle_mode
        self.max_parts = max_parts
        self.tmpls: Dict[Tuple[int, float], Tmpl] = {}
        self.pools: List[List[float]] = []
        self.nfp_cache: Dict[Tuple[Tuple[int, float], Tuple[int, float]], Tuple[Any, Tuple[float, float, float, float]]] = {}
        self.max_piece_w = 0.0
        self._init_templates()

    def _raw_angles(self, pt: PieceType) -> List[float]:
        if pt.is_circle:
            return [0.0]
        if self.angle_mode == "cardinal":
            angs = [0.0, 90.0, 180.0, 270.0]
            top_edges = 1 if len(self.prob.pieces) >= 14 else 2
        elif self.angle_mode == "rich8":
            angs = [k * 45.0 for k in range(8)]
            top_edges = 2
        else:
            angs = [k * 22.5 for k in range(16)]
            top_edges = 3
        hull = Polygon(pt.verts).convex_hull
        c = np.array(hull.exterior.coords, dtype=float)
        e = c[1:] - c[:-1]
        ln = np.hypot(e[:, 0], e[:, 1])
        for i in np.argsort(-ln)[:top_edges]:
            if ln[i] < 1e-6:
                continue
            phi = math.degrees(math.atan2(e[i, 1], e[i, 0]))
            for off in (0.0, 90.0, 180.0, 270.0):
                angs.append((-phi + off) % 360.0)
        angs.sort()
        dedup: List[float] = []
        for a in angs:
            if not dedup or abs(a - dedup[-1]) > 1.5:
                dedup.append(a)
        if len(dedup) > 1 and abs(dedup[0] + 360.0 - dedup[-1]) <= 1.5:
            dedup.pop()
        return dedup

    def _init_templates(self):
        min_dim = min(self.L, self.W)
        for pt in self.prob.pieces:
            if pt.is_circle:
                r = pt.radius
                if 2.0 * r > min_dim + 1e-9:
                    self.pools.append([])
                    continue
                m = CIRCLE_SEG_SMALL if r <= 80.0 else CIRCLE_SEG_LARGE
                r_out = r / math.cos(math.pi / m)
                th = np.linspace(0.0, 2.0 * math.pi, m, endpoint=False)
                loc = np.stack([r + r * np.cos(th), r + r * np.sin(th)], axis=1)
                loc_out = np.stack([r + r_out * np.cos(th), r + r_out * np.sin(th)], axis=1)
                ep = Polygon(loc)
                ep_out = Polygon(loc_out)
                inf_a = ep_out.buffer(SAFE_GAP / math.cos(math.pi / m) + 1e-6, join_style="round", quad_segs=2)
                ca = [ensure_ccw(np.array(inf_a.convex_hull.exterior.coords[:-1], dtype=float))]
                cb = [ensure_ccw(-loc_out)]
                tm = Tmpl(pt.idx, 0.0, True, r, loc, np.array([r, r]), ep, ca, cb)
                self.tmpls[(pt.idx, 0.0)] = tm
                self.pools.append([0.0])
                self.max_piece_w = max(self.max_piece_w, tm.w)
                continue

            pool: List[float] = []
            seen_polys: List[Tuple[float, float, Polygon]] = []
            for ang in self._raw_angles(pt):
                rv = rotate_pts(pt.verts, ang)
                mn = rv.min(axis=0)
                loc = rv - mn
                bw = float(loc[:, 0].max())
                bh = float(loc[:, 1].max())
                if bw > self.L + 1e-9 or bh > self.W + 1e-9:
                    continue
                ep = Polygon(loc)
                if not ep.is_valid:
                    ep = ep.buffer(0)
                # Khử trùng góc đối xứng (hình vuông, chữ nhật, v.v.)
                dup = False
                for sw, sh, sp in seen_polys:
                    if abs(bw - sw) < 0.05 and abs(bh - sh) < 0.05:
                        if ep.symmetric_difference(sp).area < 1e-3 * pt.area:
                            dup = True
                            break
                if dup:
                    continue
                seen_polys.append((bw, bh, ep))
                ca, cb_pos, _ = build_template_parts(ep, self.max_parts)
                cb = [ensure_ccw(-c) for c in cb_pos]
                tm = Tmpl(pt.idx, ang, False, 0.0, loc, -mn, ep, ca, cb)
                self.tmpls[(pt.idx, ang)] = tm
                pool.append(ang)
                self.max_piece_w = max(self.max_piece_w, bw)
            self.pools.append(pool)

    def get_nfp(self, ka: Tuple[int, float], kb: Tuple[int, float]) -> Tuple[Any, Tuple[float, float, float, float]]:
        k = (ka, kb)
        res = self.nfp_cache.get(k)
        if res is None:
            ca = self.tmpls[ka].ca
            cb = self.tmpls[kb].cb
            parts = [minkowski_convex(a, b) for a in ca for b in cb]
            u = safe_union_all(parts)
            res = (u, u.bounds)
            self.nfp_cache[k] = res
        return res

    def pack_items(
        self,
        items: Sequence[int],
        L: Optional[float] = None,
        W: Optional[float] = None,
        score_mode: str = "right",
        angle_overrides: Optional[Dict[int, Sequence[float]]] = None,
        inst_angle_overrides: Optional[Dict[int, Sequence[float]]] = None,
        initial_placed: Optional[Sequence[Tuple[int, float, float, float]]] = None,
        slice_w: float = 300.0,
        deadline: float = 1e18,
        return_partial: bool = False,
    ) -> Any:
        """
        Monotonic Strip-Slice Exact NFP-BLF.
        Trả về danh sách (t, angle, x, y) hoặc None (hoặc (placed, step_idx) nếu return_partial=True).
        """
        L = self.L if L is None else L
        W = self.W if W is None else W
        n_sl = int(math.ceil(L / slice_w)) + 1
        placed: List[Tuple[int, float, float, float, float, float]] = []
        buckets: List[List[int]] = [[] for _ in range(n_sl)]
        first_open: Dict[Tuple[int, float], int] = {}

        if initial_placed:
            for (t, ang, x, y) in initial_placed:
                tm = self.tmpls[(t, ang)]
                idx_new = len(placed)
                placed.append((t, ang, x, y, x, x + tm.w))
                b0 = max(0, int(x // slice_w))
                b1 = min(n_sl - 1, int((x + tm.w) // slice_w))
                for bi in range(b0, b1 + 1):
                    buckets[bi].append(idx_new)

        pad_search = self.max_piece_w + 4.0
        for step_idx, t in enumerate(items):
            if (step_idx & 7) == 0 and time.time() > deadline:
                return ([(r[0], r[1], r[2], r[3]) for r in placed], step_idx) if return_partial else None
            if inst_angle_overrides and step_idx in inst_angle_overrides:
                angs = inst_angle_overrides[step_idx]
            elif angle_overrides and t in angle_overrides:
                angs = angle_overrides[t]
            else:
                angs = self.pools[t]
            if not angs:
                return ([(r[0], r[1], r[2], r[3]) for r in placed], step_idx) if return_partial else None

            best = None
            best_bound = L + 1e9
            for ang in angs:
                tm = self.tmpls.get((t, ang))
                if tm is None:
                    continue
                bw, bh = tm.w, tm.h
                if bw > L + 1e-9 or bh > W + 1e-9:
                    continue
                max_x = max(0.0, L - bw)
                max_y = max(0.0, W - bh)

                if not placed:
                    x = 0.0
                    y = max_y if score_mode in ("top_left", "right_top") else 0.0
                    sc = _score(x, y, bw, bh, W, score_mode)
                    if best is None or sc < best[0]:
                        best = (sc, ang, x, y)
                        best_bound = _x_bound(sc, bw, score_mode)
                    continue

                s0 = first_open.get((t, ang), 0)
                while True:
                    xa = s0 * slice_w
                    if xa > max_x + 1e-9:
                        break
                    xb_lim = xa + bw if score_mode in ("right", "right_top") else (xa + 0.5 * bw if score_mode == "hybrid" else xa)
                    if xb_lim >= best_bound - 1e-6:
                        break
                    xb = min(max_x, xa + slice_w)
                    sbox = box(xa, 0.0, xb, max_y)
                    b_lo = max(0, int((xa - pad_search) // slice_w))
                    b_hi = min(n_sl - 1, int((xb + bw + pad_search) // slice_w))
                    seen = set()
                    nfps = []
                    for bi in range(b_lo, b_hi + 1):
                        for idx_p in buckets[bi]:
                            if idx_p in seen:
                                continue
                            seen.add(idx_p)
                            pt_i, ang_i, xi, yi, bx0, bx1 = placed[idx_p]
                            if bx1 + 2.0 < xa or bx0 - bw - 2.0 > xb:
                                continue
                            u, (nx0, ny0, nx1, ny1) = self.get_nfp((pt_i, ang_i), (t, ang))
                            if xi + nx1 < xa - 1e-6 or xi + nx0 > xb + 1e-6:
                                continue
                            if yi + ny1 < -1e-6 or yi + ny0 > max_y + 1e-6:
                                continue
                            nfps.append(translate(u, xoff=xi, yoff=yi))

                    if not nfps:
                        x = xa
                        y = max_y if score_mode in ("top_left", "right_top") else 0.0
                        sc = _score(x, y, bw, bh, W, score_mode)
                        if best is None or sc < best[0]:
                            best = (sc, ang, x, y)
                            best_bound = _x_bound(sc, bw, score_mode)
                        break

                    feas = safe_difference(sbox, safe_union_all(nfps))
                    if not feas.is_empty:
                        pts = _extract_pts(feas)
                        if pts is not None and len(pts):
                            px = np.clip(pts[:, 0], xa, xb)
                            py = np.clip(pts[:, 1], 0.0, max_y)
                            scores = _score_vec(px, py, bw, bh, W, score_mode)
                            bi_min = int(np.argmin(scores))
                            x, y, sc = float(px[bi_min]), float(py[bi_min]), float(scores[bi_min])
                            if best is None or sc < best[0]:
                                best = (sc, ang, x, y)
                                best_bound = _x_bound(sc, bw, score_mode)
                            break
                    # lát s0 đã kín hoàn toàn đối với (t, ang)
                    s0 += 1
                    first_open[(t, ang)] = s0

            if best is None:
                return ([(r[0], r[1], r[2], r[3]) for r in placed], step_idx) if return_partial else None
            _, ang, x, y = best
            tm = self.tmpls[(t, ang)]
            idx_new = len(placed)
            placed.append((t, ang, x, y, x, x + tm.w))
            b0 = max(0, int(x // slice_w))
            b1 = min(n_sl - 1, int((x + tm.w) // slice_w))
            for bi in range(b0, b1 + 1):
                buckets[bi].append(idx_new)

        res_list = [(r[0], r[1], r[2], r[3]) for r in placed]
        return (res_list, len(items)) if return_partial else res_list

    def ensure_template(self, t: int, angle: float) -> Optional[Tmpl]:
        ang = 0.0 if self.prob.pieces[t].is_circle else (angle % 360.0)
        tm = self.tmpls.get((t, ang))
        if tm is not None:
            return tm
        pt = self.prob.pieces[t]
        if pt.is_circle:
            return self.tmpls.get((t, 0.0))
        rv = rotate_pts(pt.verts, ang)
        mn = rv.min(axis=0)
        loc = rv - mn
        bw = float(loc[:, 0].max())
        bh = float(loc[:, 1].max())
        if bw > self.L + 1e-9 or bh > self.W + 1e-9:
            return None
        ep = Polygon(loc)
        if not ep.is_valid:
            ep = ep.buffer(0)
        ca, cb_pos, _ = build_template_parts(ep, self.max_parts)
        cb = [ensure_ccw(-c) for c in cb_pos]
        tm = Tmpl(t, ang, False, 0.0, loc, -mn, ep, ca, cb)
        self.tmpls[(t, ang)] = tm
        self.max_piece_w = max(self.max_piece_w, bw)
        return tm

    def to_records(self, placed: Sequence[Tuple[int, float, float, float]], set_ids: Sequence[int]) -> List[Dict[str, Any]]:
        recs = []
        for (t, ang, x, y), sid in zip(placed, set_ids):
            tm = self.tmpls[(t, ang)]
            recs.append({
                "set_id": int(sid),
                "t": t,
                "angle": ang,
                "tx": float(x + tm.t0[0]),
                "ty": float(y + tm.t0[1]),
            })
        return recs

    def records_to_placed(self, recs: Sequence[Dict[str, Any]]) -> List[Tuple[int, float, float, float]]:
        placed: List[Tuple[int, float, float, float]] = []
        for r in recs:
            t = int(r["t"])
            ang = 0.0 if self.prob.pieces[t].is_circle else (float(r["angle"]) % 360.0)
            tm = self.ensure_template(t, ang)
            if tm is None:
                continue
            x = float(r["tx"]) - float(tm.t0[0])
            y = float(r["ty"]) - float(tm.t0[1])
            placed.append((t, tm.angle, x, y))
        return placed


def _score(x: float, y: float, bw: float, bh: float, W: float, mode: str) -> float:
    if mode == "right":
        return x + bw + 0.0005 * y
    if mode == "left":
        return x + 0.0005 * y
    if mode == "hybrid":
        return x + 0.5 * bw + 0.0005 * y
    if mode == "top_left":
        return x + 0.0005 * (W - bh - y)
    return x + bw + 0.0005 * (W - bh - y)


def _x_bound(sc: float, bw: float, mode: str) -> float:
    return sc


def _score_vec(px: np.ndarray, py: np.ndarray, bw: float, bh: float, W: float, mode: str) -> np.ndarray:
    if mode == "right":
        return px + bw + 0.0005 * py
    if mode == "left":
        return px + 0.0005 * py
    if mode == "hybrid":
        return px + 0.5 * bw + 0.0005 * py
    if mode == "top_left":
        return px + 0.0005 * (W - bh - py)
    return px + bw + 0.0005 * (W - bh - py)


# ------------------------------------------------------------------ Exact Vector Compaction & Local Angle Refine
def compact_layout(
    prob: Problem,
    recs: List[Dict[str, Any]],
    gap: float = COMPACT_GAP,
    passes: int = 2,
    deadline: float = 1e18,
    L_limit: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """
    Ép sát trái (-x), xuống (-y) trên hình học vector gốc (không rút gọn)
    bằng NumPy bbox prefilter + GEOS distance chính xác >= gap.
    """
    n = len(recs)
    if n == 0:
        return recs
    L = prob.L if L_limit is None else L_limit
    W = prob.W

    geoms: List[Any] = []
    bboxes = np.zeros((n, 4), dtype=float)
    radii = np.zeros(n, dtype=float)
    is_circ = np.zeros(n, dtype=bool)
    txs = np.zeros(n, dtype=float)
    tys = np.zeros(n, dtype=float)
    angles = np.zeros(n, dtype=float)
    ts = np.zeros(n, dtype=int)
    base_verts: List[Optional[np.ndarray]] = [None] * n

    for i, r in enumerate(recs):
        t = int(r["t"])
        pt = prob.pieces[t]
        ts[i] = t
        txs[i] = float(r["tx"])
        tys[i] = float(r["ty"])
        angles[i] = float(r["angle"])
        if pt.is_circle:
            is_circ[i] = True
            radii[i] = pt.radius
            geoms.append(Point(txs[i], tys[i]))
            bboxes[i] = [txs[i] - pt.radius, tys[i] - pt.radius, txs[i] + pt.radius, tys[i] + pt.radius]
        else:
            rv = rotate_pts(pt.verts, angles[i])
            base_verts[i] = rv
            w = rv + np.array([txs[i], tys[i]])
            geoms.append(Polygon(w))
            bboxes[i] = [w[:, 0].min(), w[:, 1].min(), w[:, 0].max(), w[:, 1].max()]

    def is_ok(idx: int, dx: float, dy: float) -> bool:
        b = bboxes[idx]
        x0, y0, x1, y1 = b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy
        if x0 < 0.0 or y0 < 0.0 or x1 > L or y1 > W:
            return False
        if is_circ[idx]:
            g = Point(txs[idx] + dx, tys[idx] + dy)
        else:
            g = translate(geoms[idx], xoff=dx, yoff=dy)
        cand = np.flatnonzero(
            (bboxes[:, 2] >= x0 - gap - 0.01) & (bboxes[:, 0] <= x1 + gap + 0.01) &
            (bboxes[:, 3] >= y0 - gap - 0.01) & (bboxes[:, 1] <= y1 + gap + 0.01)
        )
        ri = radii[idx]
        for j in cand:
            if j == idx:
                continue
            if is_circ[idx] and is_circ[j]:
                d = math.hypot((txs[idx] + dx) - txs[j], (tys[idx] + dy) - tys[j]) - ri - radii[j]
            elif is_circ[idx]:
                d = geoms[j].distance(g) - ri
            elif is_circ[j]:
                d = g.distance(geoms[j]) - radii[j]
            else:
                d = g.distance(geoms[j])
            if d < gap:
                return False
        return True

    def slide_axis(idx: int, axis: int, iters: int = 12) -> float:
        cur_shift = -bboxes[idx, axis]
        if cur_shift >= -1e-6:
            return 0.0
        dx0, dy0 = (cur_shift, 0.0) if axis == 0 else (0.0, cur_shift)
        if is_ok(idx, dx0, dy0):
            return cur_shift
        lo, hi = cur_shift, 0.0
        for _ in range(iters):
            mid = 0.5 * (lo + hi)
            dx, dy = (mid, 0.0) if axis == 0 else (0.0, mid)
            if is_ok(idx, dx, dy):
                hi = mid
            else:
                lo = mid
        return hi

    def commit_move(idx: int, dx: float, dy: float):
        if dx == 0.0 and dy == 0.0:
            return
        txs[idx] += dx
        tys[idx] += dy
        bboxes[idx, 0] += dx
        bboxes[idx, 2] += dx
        bboxes[idx, 1] += dy
        bboxes[idx, 3] += dy
        if is_circ[idx]:
            geoms[idx] = Point(txs[idx], tys[idx])
        else:
            geoms[idx] = Polygon(base_verts[idx] + np.array([txs[idx], tys[idx]]))

    for p_idx in range(passes):
        order = np.argsort(bboxes[:, 0], kind="stable") if (p_idx % 2 == 0) else np.argsort(bboxes[:, 1], kind="stable")
        moved_any = False
        for idx in order:
            if time.time() > deadline:
                break
            dx = slide_axis(idx, 0, 11)
            if dx < -1e-4:
                commit_move(idx, dx, 0.0)
                moved_any = True
            dy = slide_axis(idx, 1, 11)
            if dy < -1e-4:
                commit_move(idx, 0.0, dy)
                moved_any = True
            dx2 = slide_axis(idx, 0, 10)
            if dx2 < -1e-4:
                commit_move(idx, dx2, 0.0)
                moved_any = True
        if not moved_any:
            break

    out_recs = []
    for i in range(n):
        out_recs.append({
            "set_id": recs[i]["set_id"],
            "t": int(ts[i]),
            "angle": float(angles[i]),
            "tx": float(txs[i]),
            "ty": float(tys[i]),
        })
    return out_recs


def local_angle_refine(
    prob: Problem,
    recs: List[Dict[str, Any]],
    gap: float = COMPACT_GAP,
    deadline: float = 1e18,
    max_pieces: int = 6,
) -> List[Dict[str, Any]]:
    """
    Tinh chỉnh góc liên tục cục bộ (+-3.0, +-1.5 độ) cho tối đa max_pieces mảnh đa giác
    nằm gần mép phải nhất của khối nhằm thu hẹp thêm chiều dài khối.
    """
    n = len(recs)
    if n == 0:
        return recs
    L, W = prob.L, prob.W
    work = [dict(r) for r in recs]

    def build_geom(r: Dict[str, Any]):
        pt = prob.pieces[int(r["t"])]
        if pt.is_circle:
            cx, cy = float(r["tx"]), float(r["ty"])
            rad = pt.radius
            return Point(cx, cy), np.array([cx - rad, cy - rad, cx + rad, cy + rad]), True, rad
        w = rotate_pts(pt.verts, float(r["angle"])) + np.array([float(r["tx"]), float(r["ty"])])
        return Polygon(w), np.array([w[:, 0].min(), w[:, 1].min(), w[:, 0].max(), w[:, 1].max()]), False, 0.0

    geoms = []
    bboxes = np.zeros((n, 4), dtype=float)
    is_circ = np.zeros(n, dtype=bool)
    radii = np.zeros(n, dtype=float)
    for i, r in enumerate(work):
        g, b, ic, rad = build_geom(r)
        geoms.append(g)
        bboxes[i] = b
        is_circ[i] = ic
        radii[i] = rad

    cur_L = float(bboxes[:, 2].max())
    poly_idxs = [i for i in range(n) if not is_circ[i]]
    poly_idxs.sort(key=lambda i: -bboxes[i, 2])
    targets = poly_idxs[:max_pieces]

    def valid_cand(idx: int, g_cand: Polygon, b_cand: np.ndarray) -> bool:
        x0, y0, x1, y1 = b_cand
        if x0 < 0.0 or y0 < 0.0 or x1 > L or y1 > W:
            return False
        cand = np.flatnonzero(
            (bboxes[:, 2] >= x0 - gap - 0.01) & (bboxes[:, 0] <= x1 + gap + 0.01) &
            (bboxes[:, 3] >= y0 - gap - 0.01) & (bboxes[:, 1] <= y1 + gap + 0.01)
        )
        for j in cand:
            if j == idx:
                continue
            if is_circ[j]:
                d = g_cand.distance(geoms[j]) - radii[j]
            else:
                d = g_cand.distance(geoms[j])
            if d < gap:
                return False
        return True

    for idx in targets:
        if time.time() > deadline:
            break
        pt = prob.pieces[int(work[idx]["t"])]
        orig_ang = float(work[idx]["angle"])
        orig_tx, orig_ty = float(work[idx]["tx"]), float(work[idx]["ty"])
        orig_w = rotate_pts(pt.verts, orig_ang) + np.array([orig_tx, orig_ty])
        orig_cx, orig_cy = float(orig_w[:, 0].mean()), float(orig_w[:, 1].mean())
        best_move = None
        for delta in (-3.0, -1.5, 1.5, 3.0):
            if time.time() > deadline:
                break
            ang = (orig_ang + delta) % 360.0
            rv = rotate_pts(pt.verts, ang)
            tx = orig_cx - float(rv[:, 0].mean())
            ty = orig_cy - float(rv[:, 1].mean())
            w = rv + np.array([tx, ty])
            b = np.array([w[:, 0].min(), w[:, 1].min(), w[:, 0].max(), w[:, 1].max()])
            if b[0] < 0.0:
                tx -= b[0]
            if b[1] < 0.0:
                ty -= b[1]
            elif b[3] > W:
                ty -= (b[3] - W)
            w = rv + np.array([tx, ty])
            b = np.array([w[:, 0].min(), w[:, 1].min(), w[:, 0].max(), w[:, 1].max()])
            g = Polygon(w)
            if not valid_cand(idx, g, b):
                continue
            lo, hi = -b[0], 0.0
            if valid_cand(idx, translate(g, xoff=lo), b + np.array([lo, 0.0, lo, 0.0])):
                hi = lo
            else:
                for _ in range(10):
                    mid = 0.5 * (lo + hi)
                    if valid_cand(idx, translate(g, xoff=mid), b + np.array([mid, 0.0, mid, 0.0])):
                        hi = mid
                    else:
                        lo = mid
            tx += hi
            b2 = b + np.array([hi, 0.0, hi, 0.0])
            if b2[2] < bboxes[idx, 2] - 0.05:
                if best_move is None or b2[2] < best_move[0]:
                    best_move = (float(b2[2]), ang, tx, ty, translate(g, xoff=hi), b2)
        if best_move is not None:
            _, ang, tx, ty, g_new, b_new = best_move
            work[idx]["angle"] = ang
            work[idx]["tx"] = tx
            work[idx]["ty"] = ty
            geoms[idx] = g_new
            bboxes[idx] = b_new
            new_L = float(bboxes[:, 2].max())
            if new_L < cur_L:
                cur_L = new_L
    return work


# ------------------------------------------------------------------ IOOP: áp sát biên vùng đệm (contact-maximising local search)
def ioop_refine(
    prob: Problem,
    recs: List[Dict[str, Any]],
    gap: float = COMPACT_GAP,
    deadline: float = 1e18,
    max_pieces: Optional[int] = None,
    rounds: int = 2,
    steps: Sequence[float] = (12.0, 4.0, 1.2, 0.35),
    dthetas: Sequence[float] = (-2.0, -0.7, 0.7, 2.0),
    mu: float = 3.0,
    zone: float = 6.0,
) -> List[Dict[str, Any]]:
    """
    Tinh chỉnh cục bộ trong không gian vector (hình học gốc, khe >= gap kiểm tra bằng GEOS distance):
      E(i) = x_phải(i) + 0.25*y_dưới(i) - mu * Contact(i)
      Contact(i) = tổng_j max(0, 1 - (d_ij - gap)/zone) + tiếp xúc 4 mép vải  (độ áp sát vùng đệm g/2 + zone)
    Thử 8 hướng tịnh tiến (đa bước) + xoay nhỏ quanh trọng tâm; nhận nước đi nếu khả thi, giảm E và
    không làm dài thêm phạm vi x của toàn bố cục. Cho phép mảnh chui sâu vào hõm quay ngược hướng
    (các hướng +y, +x ngắn), điều mà trượt thuần -x/-y không làm được.
    """
    n = len(recs)
    if n == 0:
        return recs
    L, W = prob.L, prob.W
    ts = [int(r["t"]) for r in recs]
    is_c = [prob.pieces[t].is_circle for t in ts]
    rad = [prob.pieces[t].radius if is_c[i] else 0.0 for i, t in enumerate(ts)]
    tx = [float(r["tx"]) for r in recs]
    ty = [float(r["ty"]) for r in recs]
    ang = [float(r["angle"]) for r in recs]
    rv: List[Optional[np.ndarray]] = [None] * n
    geoms: List[Any] = [None] * n
    bb = np.zeros((n, 4))

    def make(i: int, x: float, y: float, a: float):
        if is_c[i]:
            r = rad[i]
            return Point(x, y), None, (x - r, y - r, x + r, y + r)
        v = rotate_pts(prob.pieces[ts[i]].verts, a)
        w = v + np.array([x, y])
        return Polygon(w), v, (float(w[:, 0].min()), float(w[:, 1].min()), float(w[:, 0].max()), float(w[:, 1].max()))

    for i in range(n):
        g, v, b = make(i, tx[i], ty[i], ang[i])
        geoms[i], rv[i], bb[i] = g, v, b

    def neigh(b, i, m):
        x0, y0, x1, y1 = b
        c = np.flatnonzero((bb[:, 2] >= x0 - m) & (bb[:, 0] <= x1 + m) & (bb[:, 3] >= y0 - m) & (bb[:, 1] <= y1 + m))
        return [j for j in c if j != i]

    def dist(i, g, x, y, j):
        if is_c[i] and is_c[j]:
            return math.hypot(x - tx[j], y - ty[j]) - rad[i] - rad[j]
        if is_c[i]:
            return geoms[j].distance(g) - rad[i]
        if is_c[j]:
            return g.distance(geoms[j]) - rad[j]
        return g.distance(geoms[j])

    def evaluate(i, g, b, x, y):
        """None nếu vi phạm; ngược lại (contact, ds)."""
        if b[0] < 0.0 or b[1] < 0.0 or b[2] > L or b[3] > W:
            return None
        con = 0.0
        for j in neigh(b, i, gap + zone):
            d = dist(i, g, x, y, j)
            if d < gap:
                return None
            con += max(0.0, 1.0 - (d - gap) / zone)
        for e in (b[0], b[1], L - b[2], W - b[3]):
            con += max(0.0, 1.0 - e / zone) if e < zone else 0.0
        return con

    def energy(b, con):
        return b[2] + 0.25 * b[1] - mu * con

    order = sorted(range(n), key=lambda i: -bb[i, 2])
    if max_pieces:
        order = order[:max_pieces]
    dirs = [(-1, 0), (0, -1), (-1, -1), (-1, 1), (0, 1), (1, 0), (1, -1), (1, 1)]
    for _ in range(rounds):
        moved = False
        for i in order:
            if time.time() > deadline:
                break
            others_max = max([bb[j, 2] for j in range(n) if j != i] or [0.0])
            con0 = evaluate(i, geoms[i], tuple(bb[i]), tx[i], ty[i])
            if con0 is None:
                continue
            e0 = energy(bb[i], con0)
            improved = True
            while improved and time.time() <= deadline:
                improved = False
                cands = []
                for s in steps:
                    for dxu, dyu in dirs:
                        cands.append((tx[i] + dxu * s, ty[i] + dyu * s, ang[i]))
                if not is_c[i]:
                    for dt in dthetas:
                        cands.append((tx[i], ty[i], ang[i] + dt))
                best = None
                for (cx_, cy_, ca_) in cands:
                    if is_c[i]:
                        g, v, b = make(i, cx_, cy_, ca_)
                    else:
                        if ca_ != ang[i]:
                            # xoay quanh trọng tâm hiện tại
                            cur = rotate_pts(prob.pieces[ts[i]].verts, ang[i]) + np.array([tx[i], ty[i]])
                            ctr = cur.mean(axis=0)
                            v2 = rotate_pts(prob.pieces[ts[i]].verts, ca_)
                            cx_, cy_ = float(ctr[0] - v2[:, 0].mean()), float(ctr[1] - v2[:, 1].mean())
                        g, v, b = make(i, cx_, cy_, ca_)
                    if b[2] > max(bb[i, 2] + 1e-9, others_max) + 1e-9:
                        continue
                    con = evaluate(i, g, b, cx_, cy_)
                    if con is None:
                        continue
                    e = energy(b, con)
                    if e < e0 - 1e-4 and (best is None or e < best[0]):
                        best = (e, cx_, cy_, ca_, g, v, b)
                if best is not None:
                    e0, tx[i], ty[i], ang[i], geoms[i], rv[i], bb_i = best
                    bb[i] = bb_i
                    improved = True
                    moved = True
        if not moved:
            break
    return [
        {"set_id": recs[i]["set_id"], "t": ts[i], "angle": (ang[i] % 360.0) if not is_c[i] else 0.0, "tx": tx[i], "ty": ty[i]}
        for i in range(n)
    ]


