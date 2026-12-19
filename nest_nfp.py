#!/usr/bin/env python3
"""
nest_nfp.py - Lõi Hình học Vector Chính xác & No-Fit Polygon (NFP) tối ưu (v2) cho 2D Irregular Nesting.

Thành phần chính:
  1. Phân tách lồi Hertel-Mehlhorn bất biến phép quay (chỉ tính 1 lần ở góc 0° rồi xoay sang các góc khác).
  2. Tổng Minkowski lồi tiền tính toán (precomputed edge angles) + định lý (A ⊕ (-B)) ⊕ D_g
     (đệm SAFE_GAP 1 lần duy nhất sau union_all, bảo đảm khe cắt >= 1.00010 mm ở mọi góc nhọn).
  3. Tái sử dụng NFP đối xứng NFP(B, A) = -NFP(A, B), tự đối xứng NFP(A, A), xử lý hình tròn trực tiếp
     (không dùng Minkowski trên đa giác ngoại tiếp thô), và cắt tỉa AABB + PES / Right-side PIT.
  4. Monotonic Strip-Slice NFP-BLF với Cached-First Incremental Subtraction + Lazy AABB Pruning.
  5. Exact Vector Compaction, Local Angle Refinement & IOOP Contact-Maximising Refine.
"""
import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.affinity import affine_transform, translate
from shapely.errors import GEOSException
from shapely.geometry import Point, Polygon, box

from nest_common import PieceType, Problem, rotate_pts

SAFE_GAP = 1.00010       # khe cắt khi tạo NFP (lớn hơn 1.0 + 1e-6 gấp 100x)
EXACT_VERT_LIMIT = 150   # đa giác <= ngưỡng này ưu tiên phân rã lồi chính xác
EXACT_PART_CAP = 14      # số mảnh lồi tối đa mỗi mẫu (giữ khả năng lồng hõm ở cả ngân sách ngắn & dài)
COMPACT_GAP = 1.00005    # khe cắt khi trượt ép sát chính xác (lớn hơn SELF_GAP = 1.00001)
ROUND_COS8 = math.cos(math.pi / 8.0)
NFP_PAD_QS = 4           # quad_segs=4 khi đệm 1 lần lên kết quả NFP
# Với quad_segs=4, góc bước pi/8; ngay cả khi GEOS làm tròn 1.49*pi/8 xuống 1 đoạn (nửa góc ~16.8°),
# cos(pi/10) = 0.9510 < cos(16.8°) đảm bảo khoảng cách thực >= SAFE_GAP ở mọi góc nhọn.
NFP_PAD_ADJ = SAFE_GAP / math.cos(math.pi / 10.0) + 1e-4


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


# Kiểu dữ liệu mảnh lồi tiền tính toán:
# (x0, y0, edges[(ang, dx, dy)], minx, miny, maxx, maxy)
PrepPart = Tuple[float, float, List[Tuple[float, float, float]], float, float, float, float]


def prep_convex_part(pts: np.ndarray) -> PrepPart:
    """
    Tiền tính toán đỉnh gốc, danh sách cạnh (góc, dx, dy) CCW tăng đơn điệu tuyệt đối trong [0, 2*pi)
    (gộp các cạnh thẳng hàng liên tiếp) và hộp bao AABB.
    """
    pts = ensure_ccw(pts)
    n = len(pts)
    two_pi = 2.0 * math.pi
    raw_v: List[Tuple[float, float]] = []
    raw_e: List[Tuple[float, float, float]] = []
    for i in range(n):
        j = (i + 1) % n
        dx = float(pts[j, 0] - pts[i, 0])
        dy = float(pts[j, 1] - pts[i, 1])
        if dx * dx + dy * dy <= 1e-18:
            continue
        ang = math.atan2(dy, dx)
        if ang < 0.0:
            ang += two_pi
        if ang >= two_pi - 1e-12:
            ang = 0.0
        raw_v.append((float(pts[i, 0]), float(pts[i, 1])))
        raw_e.append((ang, dx, dy))

    # Gộp các cạnh thẳng hàng liên tiếp (cùng góc)
    m = len(raw_e)
    merged_v: List[Tuple[float, float]] = []
    merged_e: List[Tuple[float, float, float]] = []
    for i in range(m):
        ang, dx, dy = raw_e[i]
        if merged_e and abs(ang - merged_e[-1][0]) <= 1e-11:
            pa, pdx, pdy = merged_e[-1]
            merged_e[-1] = (pa, pdx + dx, pdy + dy)
        else:
            merged_v.append(raw_v[i])
            merged_e.append((ang, dx, dy))
    # Kiểm tra cạnh cuối có thẳng hàng với cạnh đầu không
    if len(merged_e) > 1 and abs(merged_e[-1][0] - merged_e[0][0]) <= 1e-11:
        pa, pdx, pdy = merged_e.pop()
        _, fdx, fdy = merged_e[0]
        merged_e[0] = (pa, pdx + fdx, pdy + fdy)
        merged_v[0] = merged_v.pop()

    # Chọn đỉnh bắt đầu là đỉnh đứng NGAY TRƯỚC cạnh có góc nhỏ nhất trong [0, 2*pi)
    # -> đảm bảo dãy góc cạnh tăng đơn điệu tuyệt đối dù có nhiễu dấu phẩy động ở cạnh nằm ngang!
    k0 = min(range(len(merged_e)), key=lambda i: merged_e[i][0])
    edges = merged_e[k0:] + merged_e[:k0]
    x0, y0 = merged_v[k0]
    return (
        x0,
        y0,
        edges,
        float(pts[:, 0].min()),
        float(pts[:, 1].min()),
        float(pts[:, 0].max()),
        float(pts[:, 1].max()),
    )


def minkowski_fast_coords(pa: PrepPart, pb: PrepPart) -> List[Tuple[float, float]]:
    """Tổng Minkowski của hai mảnh lồi CCW đã tiền tính toán trong O(|A| + |B|) thuần Python."""
    ax0, ay0, ea, _, _, _, _ = pa
    bx0, by0, eb, _, _, _, _ = pb
    na, nb = len(ea), len(eb)
    ia = ib = 0
    cx = ax0 + bx0
    cy = ay0 + by0
    pts: List[Tuple[float, float]] = [(cx, cy)]
    while ia < na and ib < nb:
        aa, adx, ady = ea[ia]
        ba, bdx, bdy = eb[ib]
        if abs(aa - ba) <= 1e-12:
            cx += adx + bdx
            cy += ady + bdy
            ia += 1
            ib += 1
        elif aa < ba:
            cx += adx
            cy += ady
            ia += 1
        else:
            cx += bdx
            cy += bdy
            ib += 1
        pts.append((cx, cy))
    while ia < na:
        _, adx, ady = ea[ia]
        cx += adx
        cy += ady
        ia += 1
        pts.append((cx, cy))
    while ib < nb:
        _, bdx, bdy = eb[ib]
        cx += bdx
        cy += bdy
        ib += 1
        pts.append((cx, cy))
    pts[-1] = pts[0]
    return pts


def _right_side_pit(hull_ring: Sequence[Tuple[float, float]], test_pts: Sequence[Tuple[float, float]]) -> bool:
    """
    Right-side test / Point Inclusion Test (PIT):
    Trả về True nếu mọi điểm trong test_pts đều nằm bên trái (hoặc trên biên) mọi cạnh của đa giác lồi CCW hull_ring.
    """
    m = len(hull_ring) - 1
    for i in range(m):
        x0, y0 = hull_ring[i]
        dx = hull_ring[i + 1][0] - x0
        dy = hull_ring[i + 1][1] - y0
        for px, py in test_pts:
            if dx * (py - y0) - dy * (px - x0) < -1e-9:
                return False
    return True


def minkowski_convex(A: np.ndarray, B: np.ndarray) -> Polygon:
    """Giữ hàm tương thích ngược: Tổng Minkowski của hai đa giác lồi CCW."""
    return Polygon(minkowski_fast_coords(prep_convex_part(A), prep_convex_part(B)))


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


def build_base_convex_parts(exact_poly: Polygon, part_cap: int) -> Tuple[List[np.ndarray], bool]:
    """
    Phân rã lồi CHÍNH XÁC (chưa đệm) cho đa giác ở góc gốc 0°.
    - Nếu đa giác <= EXACT_VERT_LIMIT đỉnh và Hertel-Mehlhorn cho <= part_cap mảnh lồi -> giữ 100% chính xác.
    - Nếu nhiều mảnh lồi hơn (do đường cong mịn có hàng chục đỉnh lõm nhỏ), tìm mức đơn giản hóa bao ngoài
      BẢO THỦ (luôn chứa exact_poly) nhỏ nhất sao cho số mảnh lồi <= part_cap, giữ nguyên các hõm sâu.
    """
    if not exact_poly.is_valid:
        exact_poly = exact_poly.buffer(0)
    nv = len(exact_poly.exterior.coords) - 1
    if nv <= EXACT_VERT_LIMIT:
        try:
            hm = hertel_mehlhorn(exact_poly)
        except Exception:
            hm = []
        if 1 <= len(hm) <= part_cap:
            return hm, True

    x0, y0, x1, y1 = exact_poly.bounds
    diam = math.hypot(x1 - x0, y1 - y0)
    tols = [
        max(0.15, 0.0012 * diam),
        max(0.40, 0.0030 * diam),
        max(1.00, 0.0070 * diam),
        max(2.50, 0.0160 * diam),
        max(5.50, 0.0380 * diam),
    ]
    for tol in tols:
        margin = tol / ROUND_COS8 + 0.03
        src = (
            exact_poly
            if tol < 0.012 * diam
            else exact_poly.buffer(tol, join_style="round", quad_segs=1).buffer(-tol * 0.85, join_style="round", quad_segs=1)
        )
        cand = src.buffer(margin, join_style="round", quad_segs=2).simplify(tol, preserve_topology=True)
        if not cand.is_valid:
            cand = cand.buffer(0)
        if cand.is_empty or not hasattr(cand, "exterior"):
            continue
        if len(cand.exterior.coords) - 1 > part_cap * 5:
            continue
        if not cand.buffer(1e-5).contains(exact_poly):
            cand = cand.buffer(tol * 0.6 + 0.08, join_style="round", quad_segs=2).simplify(tol, preserve_topology=True)
            if not cand.is_valid or not hasattr(cand, "exterior") or not cand.buffer(1e-5).contains(exact_poly):
                continue
        if len(cand.exterior.coords) - 1 > part_cap * 5:
            continue
        parts = hertel_mehlhorn(cand)
        if 1 <= len(parts) <= part_cap:
            return parts, False

    ch = exact_poly.convex_hull
    return [ensure_ccw(np.array(ch.exterior.coords[:-1], dtype=float))], False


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
    __slots__ = (
        "t", "angle", "is_circle", "radius", "loc", "w", "h", "t0",
        "exact_poly", "pa", "pb", "pa_bounds", "pb_bounds",
    )

    def __init__(
        self,
        t: int,
        angle: float,
        is_circle: bool,
        radius: float,
        loc: np.ndarray,
        t0: np.ndarray,
        exact_poly: Polygon,
        pa: List[PrepPart],
        pb: List[PrepPart],
    ):
        self.t = t
        self.angle = angle
        self.is_circle = is_circle
        self.radius = radius
        self.loc = loc
        self.w = float(loc[:, 0].max())
        self.h = float(loc[:, 1].max())
        self.t0 = t0          # cộng vào (x, y) để ra tx, ty (với hình tròn là center)
        self.exact_poly = exact_poly
        self.pa = pa          # các mảnh lồi tiền tính toán của A (chưa đệm)
        self.pb = pb          # các mảnh lồi tiền tính toán của (-A) (chưa đệm)
        if is_circle:
            self.pa_bounds = (0.0, 0.0, 2.0 * radius, 2.0 * radius)
            self.pb_bounds = (-2.0 * radius, -2.0 * radius, 0.0, 0.0)
        else:
            self.pa_bounds = (
                min(p[3] for p in pa),
                min(p[4] for p in pa),
                max(p[5] for p in pa),
                max(p[6] for p in pa),
            )
            self.pb_bounds = (
                min(p[3] for p in pb),
                min(p[4] for p in pb),
                max(p[5] for p in pb),
                max(p[6] for p in pb),
            )


class NFPEngine:
    def __init__(self, prob: Problem, angle_mode: str = "cardinal", max_parts: int = 16):
        self.prob = prob
        self.L = prob.L
        self.W = prob.W
        self.angle_mode = angle_mode
        self.max_parts = max_parts
        self.part_cap = min(max_parts, EXACT_PART_CAP) if max_parts > 0 else EXACT_PART_CAP
        self.tmpls: Dict[Tuple[int, float], Tmpl] = {}
        self.pools: List[List[float]] = []
        self.base_parts: List[Optional[List[np.ndarray]]] = []
        self.nfp_cache: Dict[Tuple[Tuple[int, float], Tuple[int, float]], Tuple[Any, Tuple[float, float, float, float]]] = {}
        # Cache theo góc tương đối (t_a, t_b, rel_ang_key) -> (u_ref, ang_a0, off_x0, off_y0)
        # Nhờ tính bất biến quay: NFP(A(a), B(b)) = R(a - a0) * (u_ref - off0) + off1 (~0.04 ms, giảm 4x-16x union_all)
        self.rel_nfp_cache: Dict[Tuple[int, int, Optional[float]], Tuple[Any, float, float, float]] = {}
        self.max_piece_w = 0.0
        # Thống kê hiệu năng nội bộ
        self.nfp_computed = 0
        self.nfp_sym_hits = 0
        self.nfp_rot_hits = 0
        self.pairs_pruned = 0
        self.pairs_total = 0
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

    def _make_poly_tmpl(self, pt: PieceType, ang: float, base_cparts: List[np.ndarray]) -> Optional[Tmpl]:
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
        # Xoay trực tiếp các mảnh lồi gốc -> bất biến phép quay, không phải gọi lại Hertel-Mehlhorn!
        rot_parts = [rotate_pts(c, ang) - mn for c in base_cparts]
        pa = [prep_convex_part(c) for c in rot_parts]
        pb = [prep_convex_part(-c) for c in rot_parts]
        return Tmpl(pt.idx, ang, False, 0.0, loc, -mn, ep, pa, pb)

    def _init_templates(self):
        min_dim = min(self.L, self.W)
        for pt in self.prob.pieces:
            if pt.is_circle:
                self.base_parts.append(None)
                r = pt.radius
                if 2.0 * r > min_dim + 1e-9:
                    self.pools.append([])
                    continue
                th = np.linspace(0.0, 2.0 * math.pi, 32, endpoint=False)
                loc = np.stack([r + r * np.cos(th), r + r * np.sin(th)], axis=1)
                ep = Point(r, r).buffer(r, quad_segs=16)
                tm = Tmpl(pt.idx, 0.0, True, r, loc, np.array([r, r]), ep, [], [])
                self.tmpls[(pt.idx, 0.0)] = tm
                self.pools.append([0.0])
                self.max_piece_w = max(self.max_piece_w, tm.w)
                continue

            # Phân rã lồi ĐÚNG 1 LẦN ở góc gốc 0° cho mỗi loại đa giác
            ep0 = Polygon(pt.verts)
            if not ep0.is_valid:
                ep0 = ep0.buffer(0)
            bparts, _ = build_base_convex_parts(ep0, self.part_cap)
            self.base_parts.append(bparts)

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
                dup = False
                for sw, sh, sp in seen_polys:
                    if abs(bw - sw) < 0.05 and abs(bh - sh) < 0.05:
                        if ep.symmetric_difference(sp).area < 1e-3 * pt.area:
                            dup = True
                            break
                if dup:
                    continue
                seen_polys.append((bw, bh, ep))
                rot_parts = [rotate_pts(c, ang) - mn for c in bparts]
                pa = [prep_convex_part(c) for c in rot_parts]
                pb = [prep_convex_part(-c) for c in rot_parts]
                tm = Tmpl(pt.idx, ang, False, 0.0, loc, -mn, ep, pa, pb)
                self.tmpls[(pt.idx, ang)] = tm
                pool.append(ang)
                self.max_piece_w = max(self.max_piece_w, bw)
            self.pools.append(pool)

    def _compute_poly_poly_nfp(self, ta: Tmpl, tb: Tmpl, is_same: bool) -> Any:
        pa_list = ta.pa
        pb_list = tb.pb
        na, nb = len(pa_list), len(pb_list)
        n_pairs = na * nb
        self.pairs_total += n_pairs

        if is_same:
            # Tự đối xứng NFP(A, A): chỉ tính tam giác trên a <= b rồi phản chiếu (-x, -y) cho a < b
            if n_pairs < 16:
                rings: List[List[Tuple[float, float]]] = []
                for i in range(na):
                    rings.append(minkowski_fast_coords(pa_list[i], pb_list[i]))
                    for j in range(i + 1, nb):
                        r = minkowski_fast_coords(pa_list[i], pb_list[j])
                        rings.append(r)
                        rings.append([(-x, -y) for x, y in r])
            else:
                # Lọc AABB + PES/Right-side PIT trên các cặp tam giác trên
                pairs = []
                for i in range(na):
                    a = pa_list[i]
                    for j in range(i, nb):
                        b = pb_list[j]
                        x0 = a[3] + b[3]
                        y0 = a[4] + b[4]
                        x1 = a[5] + b[5]
                        y1 = a[6] + b[6]
                        pairs.append(((x1 - x0) * (y1 - y0), x0, y0, x1, y1, i, j))
                pairs.sort(key=lambda t: -t[0])
                rings = []
                kept_meta: List[Tuple[float, float, float, float, List[Tuple[float, float]]]] = []
                for _, x0, y0, x1, y1, i, j in pairs:
                    cands = [
                        k for k in kept_meta
                        if k[0] <= x0 + 1e-9 and k[1] <= y0 + 1e-9 and k[2] >= x1 - 1e-9 and k[3] >= y1 - 1e-9
                    ]
                    if cands:
                        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
                        if any(_right_side_pit(k[4], corners) for k in cands):
                            self.pairs_pruned += 1 if i == j else 2
                            continue
                        r = minkowski_fast_coords(pa_list[i], pb_list[j])
                        if any(_right_side_pit(k[4], r[:-1]) for k in cands):
                            self.pairs_pruned += 1 if i == j else 2
                            continue
                    else:
                        r = minkowski_fast_coords(pa_list[i], pb_list[j])
                    rings.append(r)
                    kept_meta.append((x0, y0, x1, y1, r))
                    if i != j:
                        r_neg = [(-x, -y) for x, y in r]
                        rings.append(r_neg)
                        kept_meta.append((-x1, -y1, -x0, -y0, r_neg))
        elif n_pairs < 12:
            rings = [minkowski_fast_coords(a, b) for a in pa_list for b in pb_list]
        else:
            # Lọc AABB + PES (4 góc AABB) + Right-side PIT (mọi đỉnh) bỏ các cặp bị bao trọn
            pairs = []
            for a in pa_list:
                for b in pb_list:
                    x0 = a[3] + b[3]
                    y0 = a[4] + b[4]
                    x1 = a[5] + b[5]
                    y1 = a[6] + b[6]
                    pairs.append(((x1 - x0) * (y1 - y0), x0, y0, x1, y1, a, b))
            pairs.sort(key=lambda t: -t[0])
            rings = []
            kept_meta = []
            for _, x0, y0, x1, y1, a, b in pairs:
                cands = [
                    k for k in kept_meta
                    if k[0] <= x0 + 1e-9 and k[1] <= y0 + 1e-9 and k[2] >= x1 - 1e-9 and k[3] >= y1 - 1e-9
                ]
                if cands:
                    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
                    if any(_right_side_pit(k[4], corners) for k in cands):
                        self.pairs_pruned += 1
                        continue
                    r = minkowski_fast_coords(a, b)
                    if any(_right_side_pit(k[4], r[:-1]) for k in cands):
                        self.pairs_pruned += 1
                        continue
                else:
                    r = minkowski_fast_coords(a, b)
                rings.append(r)
                kept_meta.append((x0, y0, x1, y1, r))

        geoms = shapely.polygons([shapely.linearrings(r) for r in rings])
        u_raw = safe_union_all(geoms)
        # Định lý: {p : dist(A, B+p) <= g} == (A ⊕ (-B)).buffer(g) -> chỉ đệm 1 lần duy nhất!
        u = u_raw.buffer(NFP_PAD_ADJ, join_style="round", quad_segs=NFP_PAD_QS)
        if not u.is_valid:
            u = u.buffer(0)
        return u

    def _rel_key(self, ta: Tmpl, tb: Tmpl, ang_a: float, ang_b: float) -> Optional[float]:
        if ta.is_circle or tb.is_circle:
            return None
        rk = round((ang_b - ang_a) % 360.0, 3)
        return 0.0 if rk >= 360.0 - 1e-4 else rk

    def _has_fast_nfp(self, ka: Tuple[int, float], kb: Tuple[int, float]) -> bool:
        if (ka, kb) in self.nfp_cache or (kb, ka) in self.nfp_cache:
            return True
        ta, tb = self.tmpls[ka], self.tmpls[kb]
        rk = self._rel_key(ta, tb, ka[1], kb[1])
        if (ka[0], kb[0], rk) in self.rel_nfp_cache:
            return True
        rk_rev = None if rk is None else (0.0 if rk == 0.0 else round((360.0 - rk) % 360.0, 3))
        if (kb[0], ka[0], rk_rev) in self.rel_nfp_cache:
            return True
        return False

    def get_nfp(self, ka: Tuple[int, float], kb: Tuple[int, float]) -> Tuple[Any, Tuple[float, float, float, float]]:
        k = (ka, kb)
        res = self.nfp_cache.get(k)
        if res is not None:
            return res

        # 1) Tái sử dụng NFP đối xứng trực tiếp: NFP(A, B) == -NFP(B, A)
        k_rev = (kb, ka)
        res_rev = self.nfp_cache.get(k_rev)
        if res_rev is not None:
            u_rev, (rx0, ry0, rx1, ry1) = res_rev
            u = shapely.transform(u_rev, lambda c: -c)
            res = (u, (-rx1, -ry1, -rx0, -ry0))
            self.nfp_cache[k] = res
            self.nfp_sym_hits += 1
            return res

        ta = self.tmpls[ka]
        tb = self.tmpls[kb]
        rk = self._rel_key(ta, tb, ka[1], kb[1])

        # 2) Tái sử dụng NFP cùng góc tương đối (bất biến quay: chỉ 1 phép affine_transform ~0.04 ms)
        ref = self.rel_nfp_cache.get((ka[0], kb[0], rk))
        if ref is not None and not (ta.is_circle and tb.is_circle):
            u0, ang_a0, ox0, oy0 = ref
            # Nếu ta là hình tròn, góc xoay lấy theo tb; ngược lại lấy theo ta
            d_deg = (kb[1] - ang_a0) if ta.is_circle else (ka[1] - ang_a0)
            d = math.radians(d_deg)
            c, s = math.cos(d), math.sin(d)
            ox1 = float(ta.t0[0] - tb.t0[0])
            oy1 = float(ta.t0[1] - tb.t0[1])
            tx = ox1 - (c * ox0 - s * oy0)
            ty = oy1 - (s * ox0 + c * oy0)
            u = affine_transform(u0, [c, -s, s, c, tx, ty])
            res = (u, u.bounds)
            self.nfp_cache[k] = res
            self.nfp_rot_hits += 1
            return res

        # 3) Tái sử dụng NFP góc tương đối đảo chiều (t_b, t_a) -> xoay thêm 180°
        rk_rev = None if rk is None else (0.0 if rk == 0.0 else round((360.0 - rk) % 360.0, 3))
        ref_rev = self.rel_nfp_cache.get((kb[0], ka[0], rk_rev))
        if ref_rev is not None and not (ta.is_circle and tb.is_circle):
            u0, ang_b0, ox0, oy0 = ref_rev
            # u0 là NFP(B(ang_b0), A(ang_a0)) với off0 = t0_b0 - t0_a0
            # NFP(A(ka[1]), B(kb[1])) = -NFP(B(kb[1]), A(ka[1]))
            #   = -[ R(d) * (u0 - off0) + (t0_b1 - t0_a1) ]
            #   = R(d + pi) * (u0 - off0) + (t0_a1 - t0_b1)
            d_deg = (ka[1] - ang_b0) if tb.is_circle else (kb[1] - ang_b0)
            d = math.radians(d_deg) + math.pi
            c, s = math.cos(d), math.sin(d)
            ox1 = float(ta.t0[0] - tb.t0[0])
            oy1 = float(ta.t0[1] - tb.t0[1])
            tx = ox1 - (c * ox0 - s * oy0)
            ty = oy1 - (s * ox0 + c * oy0)
            u = affine_transform(u0, [c, -s, s, c, tx, ty])
            res = (u, u.bounds)
            self.nfp_cache[k] = res
            self.nfp_rot_hits += 1
            return res

        self.nfp_computed += 1

        if ta.is_circle and tb.is_circle:
            # Hình tròn - hình tròn: trực tiếp từ tâm và tổng bán kính thật + SAFE_GAP
            ra, rb = ta.radius, tb.radius
            rad_eff = (ra + rb + SAFE_GAP) / math.cos(math.pi / 48.0) + 1e-4
            u = Point(ra - rb, ra - rb).buffer(rad_eff, quad_segs=16)
        elif tb.is_circle:
            # Đa giác - hình tròn: buffer chính xác trên exact_poly theo bán kính thật (giữ 100% hõm lõm)
            rb = tb.radius
            qs = 12 if rb <= 60.0 else 16
            rad_eff = (rb + SAFE_GAP) / math.cos(math.pi / (2.5 * qs)) + 1e-4
            u = translate(ta.exact_poly.buffer(rad_eff, join_style="round", quad_segs=qs), xoff=-rb, yoff=-rb)
            self.rel_nfp_cache[(ka[0], kb[0], None)] = (u, ka[1], float(ta.t0[0] - tb.t0[0]), float(ta.t0[1] - tb.t0[1]))
        elif ta.is_circle:
            # Hình tròn - đa giác: tính ngược đa giác - hình tròn rồi phản chiếu đối xứng
            ra = ta.radius
            qs = 12 if ra <= 60.0 else 16
            rad_eff = (ra + SAFE_GAP) / math.cos(math.pi / (2.5 * qs)) + 1e-4
            u_rev = translate(tb.exact_poly.buffer(rad_eff, join_style="round", quad_segs=qs), xoff=-ra, yoff=-ra)
            self.nfp_cache[k_rev] = (u_rev, u_rev.bounds)
            self.rel_nfp_cache[(kb[0], ka[0], None)] = (u_rev, kb[1], float(tb.t0[0] - ta.t0[0]), float(tb.t0[1] - ta.t0[1]))
            u = shapely.transform(u_rev, lambda c: -c)
        else:
            u = self._compute_poly_poly_nfp(ta, tb, is_same=(ka == kb))
            self.rel_nfp_cache[(ka[0], kb[0], rk)] = (u, ka[1], float(ta.t0[0] - tb.t0[0]), float(ta.t0[1] - tb.t0[1]))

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
        Monotonic Strip-Slice Exact NFP-BLF với Cached-First Incremental Subtraction + Lazy AABB Pruning.
        Trả về danh sách (t, angle, x, y) hoặc None (hoặc (placed, step_idx) nếu return_partial=True).
        """
        L = self.L if L is None else L
        W = self.W if W is None else W
        n_sl = int(math.ceil(L / slice_w)) + 1
        # (t, ang, x, y, wx0, wy0, wx1, wy1) với (wx0..wy1) là AABB thực của pa ở tọa độ vải
        placed: List[Tuple[int, float, float, float, float, float, float, float]] = []
        buckets: List[List[int]] = [[] for _ in range(n_sl)]
        first_open: Dict[Tuple[int, float], int] = {}

        if initial_placed:
            for (t, ang, x, y) in initial_placed:
                tm = self.tmpls[(t, ang)]
                ax0, ay0, ax1, ay1 = tm.pa_bounds
                idx_new = len(placed)
                placed.append((t, ang, x, y, x + ax0, y + ay0, x + ax1, y + ay1))
                b0 = max(0, int(x // slice_w))
                b1 = min(n_sl - 1, int((x + tm.w) // slice_w))
                for bi in range(b0, b1 + 1):
                    buckets[bi].append(idx_new)

        pad_search = self.max_piece_w + 4.0
        pad_bb = NFP_PAD_ADJ + 0.5
        nfp_cache = self.nfp_cache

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

                pbx0, pby0, pbx1, pby1 = tm.pb_bounds
                kb = (t, ang)
                s0 = first_open.get(kb, 0)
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
                    cached_nfps: List[Any] = []
                    uncached: List[Tuple[float, Tuple[int, float], float, float, float, float, float, float]] = []

                    for bi in range(b_lo, b_hi + 1):
                        for idx_p in buckets[bi]:
                            if idx_p in seen:
                                continue
                            seen.add(idx_p)
                            pt_i, ang_i, xi, yi, wx0, wy0, wx1, wy1 = placed[idx_p]
                            # Bộ lọc AABB chính xác theo cả X và Y TRƯỚC KHI gọi get_nfp
                            nx0_e = wx0 + pbx0 - pad_bb
                            nx1_e = wx1 + pbx1 + pad_bb
                            if nx1_e < xa - 1e-6 or nx0_e > xb + 1e-6:
                                continue
                            ny0_e = wy0 + pby0 - pad_bb
                            ny1_e = wy1 + pby1 + pad_bb
                            if ny1_e < -1e-6 or ny0_e > max_y + 1e-6:
                                continue
                            ka = (pt_i, ang_i)
                            if self._has_fast_nfp(ka, kb):
                                u, (nx0, ny0, nx1, ny1) = self.get_nfp(ka, kb)
                                if xi + nx1 < xa - 1e-6 or xi + nx0 > xb + 1e-6:
                                    continue
                                if yi + ny1 < -1e-6 or yi + ny0 > max_y + 1e-6:
                                    continue
                                cached_nfps.append(translate(u, xoff=xi, yoff=yi))
                            else:
                                ov_area = (min(xb, nx1_e) - max(xa, nx0_e)) * (min(max_y, ny1_e) - max(0.0, ny0_e))
                                uncached.append((ov_area, ka, xi, yi, nx0_e, ny0_e, nx1_e, ny1_e))

                    if not cached_nfps and not uncached:
                        x = xa
                        y = max_y if score_mode in ("top_left", "right_top") else 0.0
                        sc = _score(x, y, bw, bh, W, score_mode)
                        if best is None or sc < best[0]:
                            best = (sc, ang, x, y)
                            best_bound = _x_bound(sc, bw, score_mode)
                        break

                    # Bước 1: Trừ tất cả NFP đã có trong cache trước để thu hẹp nhanh miền khả thi feas
                    if cached_nfps:
                        feas = safe_difference(sbox, safe_union_all(cached_nfps))
                    else:
                        feas = sbox

                    # Bước 2: Lazy NFP cho các mảnh chưa cache — chỉ tính khi AABB thực sự chạm feas.bounds
                    if not feas.is_empty and uncached:
                        if len(uncached) > 1:
                            uncached.sort(key=lambda r: -r[0])
                        fx0, fy0, fx1, fy1 = feas.bounds
                        for _, ka, xi, yi, nx0_e, ny0_e, nx1_e, ny1_e in uncached:
                            if nx1_e < fx0 - 1e-6 or nx0_e > fx1 + 1e-6 or ny1_e < fy0 - 1e-6 or ny0_e > fy1 + 1e-6:
                                continue
                            u, (nx0, ny0, nx1, ny1) = self.get_nfp(ka, kb)
                            if xi + nx1 < fx0 - 1e-6 or xi + nx0 > fx1 + 1e-6 or yi + ny1 < fy0 - 1e-6 or yi + ny0 > fy1 + 1e-6:
                                continue
                            ut = translate(u, xoff=xi, yoff=yi)
                            if not shapely.intersects(feas, ut):
                                continue
                            feas = safe_difference(feas, ut)
                            if feas.is_empty:
                                break
                            fx0, fy0, fx1, fy1 = feas.bounds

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
                    first_open[kb] = s0

            if best is None:
                return ([(r[0], r[1], r[2], r[3]) for r in placed], step_idx) if return_partial else None
            _, ang, x, y = best
            tm = self.tmpls[(t, ang)]
            ax0, ay0, ax1, ay1 = tm.pa_bounds
            idx_new = len(placed)
            placed.append((t, ang, x, y, x + ax0, y + ay0, x + ax1, y + ay1))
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
        bparts = self.base_parts[t]
        if bparts is None:
            ep0 = Polygon(pt.verts)
            if not ep0.is_valid:
                ep0 = ep0.buffer(0)
            bparts, _ = build_base_convex_parts(ep0, self.part_cap)
            self.base_parts[t] = bparts
        tm = self._make_poly_tmpl(pt, ang, bparts)
        if tm is None:
            return None
        self.tmpls[(t, ang)] = tm
        self.max_piece_w = max(self.max_piece_w, tm.w)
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


# ------------------------------------------------------------------ IOOP: áp sát biên vùng đệm (tối ưu hậu xử lý)
def ioop_refine(
    prob: Problem,
    recs: List[Dict[str, Any]],
    gap: float = COMPACT_GAP,
    deadline: float = 1e18,
    max_pieces: Optional[int] = None,
    rounds: int = 1,
    steps: Sequence[float] = (8.0, 2.5, 0.6),
    dthetas: Sequence[float] = (-1.5, -0.5, 0.5, 1.5),
    mu: float = 2.0,
    zone: float = 6.0,
) -> List[Dict[str, Any]]:
    """
    Tinh chỉnh cục bộ IOOP trên hình học vector gốc (dùng ở bước hậu xử lý cuối cùng):
      E(i) = x_phải(i) + 0.15*y_dưới(i) - mu * Contact(i)
    Tối ưu tốc độ: không gọi lại rotate_pts cho bước tịnh tiến (dùng translate trực tiếp)
    và lọc biên trước khi tạo đối tượng Shapely.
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

    for i in range(n):
        if is_c[i]:
            r = rad[i]
            geoms[i] = Point(tx[i], ty[i])
            bb[i] = (tx[i] - r, ty[i] - r, tx[i] + r, ty[i] + r)
        else:
            v = rotate_pts(prob.pieces[ts[i]].verts, ang[i])
            rv[i] = v
            w = v + np.array([tx[i], ty[i]])
            geoms[i] = Polygon(w)
            bb[i] = (float(w[:, 0].min()), float(w[:, 1].min()), float(w[:, 0].max()), float(w[:, 1].max()))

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
        con = 0.0
        for j in neigh(b, i, gap + zone):
            d = dist(i, g, x, y, j)
            if d < gap:
                return None
            con += max(0.0, 1.0 - (d - gap) / zone)
        for e in (b[0], b[1], L - b[2], W - b[3]):
            if e < zone:
                con += max(0.0, 1.0 - e / zone)
        return con

    def energy(b, con):
        return b[2] + 0.15 * b[1] - mu * con

    order = sorted(range(n), key=lambda i: -bb[i, 2])
    if max_pieces:
        order = order[:max_pieces]
    # 6 hướng chính (ưu tiên kéo về trái/xuống và lách vào hõm theo +-y)
    dirs = ((-1.0, 0.0), (0.0, -1.0), (-1.0, -1.0), (-1.0, 1.0), (0.0, 1.0), (1.0, -1.0))

    for _ in range(rounds):
        moved = False
        for i in order:
            if time.time() > deadline:
                break
            max_x_cap = float(bb[i, 2]) + 1e-9  # không bao giờ làm phình x_phải của mảnh
            con0 = evaluate(i, geoms[i], tuple(bb[i]), tx[i], ty[i])
            if con0 is None:
                continue
            e0 = energy(bb[i], con0)
            improved = True
            while improved and time.time() <= deadline:
                improved = False
                best = None
                bi0, bi1, bi2, bi3 = float(bb[i, 0]), float(bb[i, 1]), float(bb[i, 2]), float(bb[i, 3])
                # 1) Thử tịnh tiến thuần (không gọi rotate_pts)
                for s in steps:
                    for dxu, dyu in dirs:
                        dx, dy = dxu * s, dyu * s
                        nb = (bi0 + dx, bi1 + dy, bi2 + dx, bi3 + dy)
                        if nb[0] < 0.0 or nb[1] < 0.0 or nb[2] > L or nb[3] > W or nb[2] > max_x_cap:
                            continue
                        cx_, cy_ = tx[i] + dx, ty[i] + dy
                        g = Point(cx_, cy_) if is_c[i] else translate(geoms[i], xoff=dx, yoff=dy)
                        con = evaluate(i, g, nb, cx_, cy_)
                        if con is None:
                            continue
                        e = energy(nb, con)
                        if e < e0 - 1e-4 and (best is None or e < best[0]):
                            best = (e, cx_, cy_, ang[i], g, rv[i], nb)
                # 2) Thử xoay nhỏ quanh trọng tâm
                if not is_c[i]:
                    cur_v = rv[i]
                    ctr_x = float(cur_v[:, 0].mean()) + tx[i]
                    ctr_y = float(cur_v[:, 1].mean()) + ty[i]
                    verts_orig = prob.pieces[ts[i]].verts
                    for dt in dthetas:
                        ca_ = ang[i] + dt
                        v2 = rotate_pts(verts_orig, ca_)
                        cx_ = ctr_x - float(v2[:, 0].mean())
                        cy_ = ctr_y - float(v2[:, 1].mean())
                        nb = (
                            float(v2[:, 0].min()) + cx_,
                            float(v2[:, 1].min()) + cy_,
                            float(v2[:, 0].max()) + cx_,
                            float(v2[:, 1].max()) + cy_,
                        )
                        if nb[0] < 0.0 or nb[1] < 0.0 or nb[2] > L or nb[3] > W or nb[2] > max_x_cap:
                            continue
                        g = Polygon(v2 + np.array([cx_, cy_]))
                        con = evaluate(i, g, nb, cx_, cy_)
                        if con is None:
                            continue
                        e = energy(nb, con)
                        if e < e0 - 1e-4 and (best is None or e < best[0]):
                            best = (e, cx_, cy_, ca_, g, v2, nb)
                if best is not None:
                    e0, tx[i], ty[i], ang[i], geoms[i], rv[i], bb_i = best
                    bb[i] = bb_i
                    max_x_cap = float(bb_i[2]) + 1e-9
                    improved = True
                    moved = True
        if not moved:
            break
    return [
        {"set_id": recs[i]["set_id"], "t": ts[i], "angle": (ang[i] % 360.0) if not is_c[i] else 0.0, "tx": tx[i], "ty": ty[i]}
        for i in range(n)
    ]


