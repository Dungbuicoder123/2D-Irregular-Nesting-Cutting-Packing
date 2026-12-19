#!/usr/bin/env python3
"""
nest_common.py - Đọc/kiểm tra input, tính A_bộ, xuất JSON, Self-Checker vector chính xác, xuất SVG.

Định dạng output JSON chuẩn đề thi:
{
  "placements": [
     {"set_id": 1, "piece_id": "piece0", "vertices": [[x,y],...]},   # đa giác (giữ nguyên số đỉnh & thứ tự)
     {"set_id": 1, "piece_id": "piece7", "center": [x,y]}             # hình tròn
  ]
}
"""
import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree

CUT_GAP = 1.0            # khe dao cắt g
SELF_GAP = 1.00001       # ngưỡng tự kiểm tra (> g + eps)
EPS = 1e-6
DECIMALS = 10
BOUND_TOL = 1e-7


# ------------------------------------------------------------------ dữ liệu
@dataclass
class PieceType:
    idx: int
    pid: str
    qty: int
    is_circle: bool
    verts: Optional[np.ndarray] = None    # (m,2) đúng thứ tự đầu vào
    radius: float = 0.0
    area: float = 0.0
    hull_area: float = 0.0
    ccw: bool = True

    @property
    def concavity(self) -> float:
        return max(0.0, 1.0 - self.area / self.hull_area) if self.hull_area > 0 else 0.0


@dataclass
class Problem:
    L: float
    W: float
    pieces: List[PieceType]
    path: str = ""
    warnings: List[str] = field(default_factory=list)

    @property
    def set_area(self) -> float:
        return sum(p.area * p.qty for p in self.pieces)

    @property
    def max_n(self) -> int:
        a = self.set_area
        return int((self.L * self.W) // a) if a > 0 else 0

    @property
    def n_pieces(self) -> int:
        return sum(p.qty for p in self.pieces)


def shoelace(v: np.ndarray) -> float:
    x, y = v[:, 0], v[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


# ------------------------------------------------------------------ validate
def validate_data(data: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Trả về (errors, warnings). errors = vi phạm cứng; warnings = bất thường mềm (vd CW)."""
    errs: List[str] = []
    warns: List[str] = []
    if not isinstance(data, dict) or "pieces" not in data:
        return ["thiếu khóa 'pieces'"], warns
    for k in ("L", "W"):
        if k not in data or isinstance(data[k], bool) or float(data[k]) <= 0:
            errs.append(f"thiếu/sai '{k}'")
    pcs = data["pieces"]
    if not isinstance(pcs, list) or not (1 <= len(pcs) <= 30):
        errs.append(f"số loại mảnh {len(pcs) if isinstance(pcs, list) else '?'} ngoài [1,30]")
        return errs, warns
    ids = set()
    total = 0
    for it in pcs:
        pid = it.get("id")
        if not pid or not isinstance(pid, str):
            errs.append("piece thiếu 'id' chuỗi hợp lệ")
        if pid in ids:
            errs.append(f"id trùng: {pid}")
        ids.add(pid)
        q = it.get("quantity")
        if isinstance(q, bool) or not isinstance(q, int) or q < 1:
            errs.append(f"{pid}: quantity phải là số nguyên >= 1")
            continue
        total += q
        if "radius" in it:
            r = it["radius"]
            if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(float(r)) or float(r) != int(float(r)) or float(r) < 1:
                errs.append(f"{pid}: bán kính phải nguyên >= 1 (={r})")
        else:
            vs = it.get("vertices")
            if not vs or not (3 <= len(vs) <= 256):
                errs.append(f"{pid}: số đỉnh phải trong [3,256]")
                continue
            arr = np.array(vs, dtype=float)
            if arr.ndim != 2 or arr.shape[1] != 2 or not np.all(np.isfinite(arr)):
                errs.append(f"{pid}: toạ độ sai định dạng")
                continue
            poly = Polygon(arr)
            if not poly.is_valid:
                errs.append(f"{pid}: đa giác không đơn (tự cắt)")
            if shoelace(arr) < 0:
                warns.append(f"{pid}: đỉnh theo chiều kim đồng hồ (giữ nguyên thứ tự khi xuất)")
    if total > 40:
        errs.append(f"tổng số mảnh/bộ {total} > 40")
    return errs, warns


def load_problem(path: str, strict: bool = True) -> Problem:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    errs, warns = validate_data(data)
    if errs and strict:
        raise ValueError(f"{os.path.basename(path)}: " + "; ".join(errs))
    pieces: List[PieceType] = []
    for i, it in enumerate(data["pieces"]):
        q = int(it["quantity"])
        if "radius" in it:
            r = float(it["radius"])
            pieces.append(PieceType(i, it["id"], q, True, None, r, math.pi * r * r, math.pi * r * r))
        else:
            v = np.array(it["vertices"], dtype=float)
            a = shoelace(v)
            hull = Polygon(v).convex_hull.area
            pieces.append(PieceType(i, it["id"], q, False, v, 0.0, abs(a), hull, a > 0))
    return Problem(float(data["L"]), float(data["W"]), pieces, path, warns)


# ------------------------------------------------------------------ hình học đặt mảnh
def rotate_pts(v: np.ndarray, angle_deg: float) -> np.ndarray:
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    return np.stack([v[:, 0] * c - v[:, 1] * s, v[:, 0] * s + v[:, 1] * c], axis=1)


def count_sets(out: Dict[str, Any]) -> int:
    pls = out.get("placements", [])
    return len({int(p["set_id"]) for p in pls}) if pls else 0


# ------------------------------------------------------------------ xuất output
def build_output(prob: Problem, placements: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    placements: danh sách dict(set_id, t, angle, tx, ty)
      - Đa giác: đỉnh = R(angle) * v + (tx, ty)
      - Hình tròn: tâm = (tx, ty)
    Xuất đúng chuẩn {"placements": [...]} với set_id đánh số từ 1..n.
    """
    if not placements:
        return {"placements": []}
    unique_sids = sorted({int(p["set_id"]) for p in placements})
    sid_map = {old: idx + 1 for idx, old in enumerate(unique_sids)}
    out: List[Dict[str, Any]] = []
    L, W = prob.L, prob.W
    eps_round = 10.0 ** (-DECIMALS)

    for pl in sorted(placements, key=lambda p: (sid_map[int(p["set_id"])], p["t"])):
        pt = prob.pieces[pl["t"]]
        sid = sid_map[int(pl["set_id"])]
        rec: Dict[str, Any] = {"set_id": sid, "piece_id": pt.pid}
        if pt.is_circle:
            r = pt.radius
            cx = min(max(float(pl["tx"]), r), L - r)
            cy = min(max(float(pl["ty"]), r), W - r)
            rcx = round(cx, DECIMALS)
            rcy = round(cy, DECIMALS)
            if rcx - r < 0.0:
                rcx = round(r + eps_round, DECIMALS)
            elif rcx + r > L:
                rcx = round(L - r - eps_round, DECIMALS)
            if rcy - r < 0.0:
                rcy = round(r + eps_round, DECIMALS)
            elif rcy + r > W:
                rcy = round(W - r - eps_round, DECIMALS)
            rec["center"] = [rcx, rcy]
        else:
            w = rotate_pts(pt.verts, pl["angle"]) + np.array([pl["tx"], pl["ty"]])
            minx, miny = float(w[:, 0].min()), float(w[:, 1].min())
            maxx, maxy = float(w[:, 0].max()), float(w[:, 1].max())
            dx = 0.0
            dy = 0.0
            if minx < 0.0:
                dx = -minx
            elif maxx > L:
                dx = L - maxx
            if miny < 0.0:
                dy = -miny
            elif maxy > W:
                dy = W - maxy
            if dx != 0.0 or dy != 0.0:
                w = w + np.array([dx, dy])
            rw = [[round(float(x), DECIMALS), round(float(y), DECIMALS)] for x, y in w]
            # Kẹp lại sau làm tròn nếu vừa chạm biên [0, L] x [0, W] bị nhảy 1e-10 ra ngoài
            xs = [pt_xy[0] for pt_xy in rw]
            ys = [pt_xy[1] for pt_xy in rw]
            sx = 0.0
            sy = 0.0
            if min(xs) < 0.0:
                sx = -min(xs)
            elif max(xs) > L:
                sx = L - max(xs)
            if min(ys) < 0.0:
                sy = -min(ys)
            elif max(ys) > W:
                sy = W - max(ys)
            if sx != 0.0 or sy != 0.0:
                rw = [[round(x + sx, DECIMALS), round(y + sy, DECIMALS)] for x, y in rw]
            rec["vertices"] = rw
        out.append(rec)
    return {"placements": out}


def write_output(out: Dict[str, Any], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))


# ------------------------------------------------------------------ SELF-CHECKER
def check_solution(prob: Problem, out: Dict[str, Any], gap: float = SELF_GAP) -> Tuple[bool, Dict[str, Any]]:
    """
    Kiểm tra độc lập bằng hình học vector chính xác trên chính dữ liệu đã làm tròn:
      1. Đủ bộ hoàn chỉnh (set_id liên tiếp 1..n, đúng quantity từng mảnh).
      2. Mọi đỉnh & hình tròn nằm trọn trong [0, L] x [0, W].
      3. Bảo toàn hình học cứng & thứ tự đỉnh (không lật gương, độ dài cạnh & vị trí xoay khớp <= 5e-7).
      4. Khoảng cách Euclid nhỏ nhất giữa mọi cặp mảnh >= gap (1.00001 mm).
    """
    rep: Dict[str, Any] = {"min_dist": float("inf"), "msg": "PASS", "n": 0}
    if not isinstance(out, dict) or "placements" not in out:
        rep["msg"] = "thiếu khóa 'placements'"
        return False, rep

    by_id = {p.pid: p for p in prob.pieces}
    pls = out.get("placements", [])
    L, W = prob.L, prob.W

    def fail(msg: str):
        rep["msg"] = msg
        return False, rep

    if not pls:
        return True, rep

    # 1) đủ bộ hoàn chỉnh & set_id hợp lệ (1..n)
    sets: Dict[int, Dict[str, int]] = {}
    for p in pls:
        if "set_id" not in p or "piece_id" not in p:
            return fail("placement thiếu set_id hoặc piece_id")
        sid = p["set_id"]
        if isinstance(sid, bool) or not isinstance(sid, int) or sid < 1:
            return fail(f"set_id={sid} phải là số nguyên >= 1")
        if p["piece_id"] not in by_id:
            return fail(f"piece_id lạ {p['piece_id']}")
        d = sets.setdefault(sid, {})
        d[p["piece_id"]] = d.get(p["piece_id"], 0) + 1

    need = {p.pid: p.qty for p in prob.pieces}
    n_sets = len(sets)
    if set(sets.keys()) != set(range(1, n_sets + 1)):
        return fail(f"set_id không liên tiếp 1..{n_sets}")
    for sid, c in sets.items():
        if c != need:
            return fail(f"bộ set_id={sid} không đủ mảnh")
    rep["n"] = n_sets

    # 2) kiểm tra biên & biến dạng/lật + tạo proxy STRtree an toàn cho cả hình tròn lớn
    exact_geoms: List[Any] = []
    index_geoms: List[Any] = []
    circles: List[Optional[Tuple[float, float, float]]] = []

    for p in pls:
        pt = by_id[p["piece_id"]]
        if pt.is_circle:
            if "center" not in p or len(p["center"]) != 2:
                return fail(f"{pt.pid}: thiếu center hợp lệ")
            cx, cy = float(p["center"][0]), float(p["center"][1])
            if not (math.isfinite(cx) and math.isfinite(cy)):
                return fail(f"{pt.pid}: tâm không hữu hạn")
            r = pt.radius
            if cx - r < -BOUND_TOL or cy - r < -BOUND_TOL or cx + r > L + BOUND_TOL or cy + r > W + BOUND_TOL:
                return fail(f"{pt.pid}: tròn vượt biên")
            pt_geom = Point(cx, cy)
            exact_geoms.append(pt_geom)
            # Bao hình tròn bằng buffer(r + 0.5) để STRtree.query(dwithin) không bao giờ bỏ sót hình tròn r > 1 mm
            index_geoms.append(pt_geom.buffer(r + 0.5, quad_segs=8))
            circles.append((cx, cy, r))
        else:
            vs = p.get("vertices")
            if vs is None:
                return fail(f"{pt.pid}: thiếu vertices")
            v = np.array(vs, dtype=float)
            if v.shape != pt.verts.shape or not np.all(np.isfinite(v)):
                return fail(f"{pt.pid}: sai số lượng/định dạng đỉnh")
            if v.min() < -BOUND_TOL or v[:, 0].max() > L + BOUND_TOL or v[:, 1].max() > W + BOUND_TOL:
                return fail(f"{pt.pid}: đa giác vượt biên")

            # Bảo toàn độ dài cạnh & phép xoay cứng không lật
            b = pt.verts
            eb = np.hypot(*(np.roll(b, -1, axis=0) - b).T)
            ev = np.hypot(*(np.roll(v, -1, axis=0) - v).T)
            if float(np.max(np.abs(ev - eb))) > 1e-6:
                return fail(f"{pt.pid}: biến dạng độ dài cạnh")

            j = int(np.argmax(np.hypot(*(b - b[0]).T)))
            ang = math.atan2(v[j, 1] - v[0, 1], v[j, 0] - v[0, 0]) - math.atan2(b[j, 1] - b[0, 1], b[j, 0] - b[0, 0])
            c, s = math.cos(ang), math.sin(ang)
            R = np.array([[c, -s], [s, c]])
            pred = b @ R.T
            pred += v[0] - pred[0]
            res = float(np.max(np.abs(pred - v)))
            if res > 5e-7:
                return fail(f"{pt.pid}: biến dạng/lật (sai số {res:.2e})")
            if (shoelace(v) > 0) != (shoelace(b) > 0):
                return fail(f"{pt.pid}: đảo chiều đỉnh (lật)")
            poly = Polygon(v)
            if not poly.is_valid:
                return fail(f"{pt.pid}: đa giác sau xoay không hợp lệ")
            exact_geoms.append(poly)
            index_geoms.append(poly)
            circles.append(None)

    # 3) khoảng cách Euclid chính xác giữa mọi cặp mảnh
    if exact_geoms:
        tree = STRtree(index_geoms)
        q = tree.query(index_geoms, predicate="dwithin", distance=gap + 1.0)
        mind = float("inf")
        for i, j in zip(q[0], q[1]):
            if i >= j:
                continue
            ci, cj = circles[i], circles[j]
            if ci and cj:
                d = math.hypot(ci[0] - cj[0], ci[1] - cj[1]) - ci[2] - cj[2]
            elif ci:
                d = exact_geoms[j].distance(exact_geoms[i]) - ci[2]
            elif cj:
                d = exact_geoms[i].distance(exact_geoms[j]) - cj[2]
            else:
                d = exact_geoms[i].distance(exact_geoms[j])
            mind = min(mind, d)
            if d < gap:
                rep["min_dist"] = d
                return fail(f"khe cắt {d:.7f} < {gap} giữa {pls[i]['piece_id']}#{pls[i]['set_id']} và {pls[j]['piece_id']}#{pls[j]['set_id']}")
        rep["min_dist"] = mind
    return True, rep


def stats(prob: Problem, n: int) -> Dict[str, float]:
    wa = prob.L * prob.W - n * prob.set_area
    return {"n": n, "WA": wa, "util": n * prob.set_area / (prob.L * prob.W)}


# ------------------------------------------------------------------ SVG
def write_svg(prob: Problem, out: Dict[str, Any], path: str, width_px: int = 1800) -> None:
    """Trục y đề thi hướng lên, SVG hướng xuống => y_svg = (W - y) * scale."""
    s = width_px / prob.L
    H = prob.W * s
    by_id = {p.pid: p for p in prob.pieces}
    idx = {p.pid: i for i, p in enumerate(prob.pieces)}
    nt = max(1, len(prob.pieces))
    n = count_sets(out)
    st = stats(prob, n)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{H + 24:.1f}" '
        f'viewBox="0 0 {width_px} {H + 24:.1f}">',
        f'<rect x="0" y="0" width="{width_px}" height="{H:.2f}" fill="#fafafa" stroke="#000" stroke-width="1.5"/>'
    ]
    for p in out.get("placements", []):
        pt = by_id[p["piece_id"]]
        hue = int(360 * idx[p["piece_id"]] / nt)
        col = f'hsl({hue},65%,60%)'
        if pt.is_circle:
            cx, cy = p["center"]
            lines.append(
                f'<circle cx="{cx * s:.2f}" cy="{(prob.W - cy) * s:.2f}" r="{pt.radius * s:.2f}" '
                f'fill="{col}" stroke="#222" stroke-width="0.6"/>'
            )
        else:
            pts = " ".join(f"{x * s:.2f},{(prob.W - y) * s:.2f}" for x, y in p["vertices"])
            lines.append(f'<polygon points="{pts}" fill="{col}" stroke="#222" stroke-width="0.6"/>')
    lines.append(
        f'<text x="4" y="{H + 16:.1f}" font-size="13" font-family="monospace">'
        f'n={n}/{prob.max_n}  util={st["util"] * 100:.2f}%  WA={st["WA"]:.1f} mm2  '
        f'({os.path.basename(prob.path)})</text></svg>'
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
