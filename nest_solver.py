#!/usr/bin/env python3
"""
nest_solver.py - Kiến trúc Kép Exact Vector NFP cho 2D Irregular Nesting:
  * Động cơ 1 (run_block_tiling): Ghép khối k=1..4 bộ + Tiling lồng nhau (tịnh tiến, so le dy, xoay 180 độ)
    + SA tối ưu bước ghép + Residual Exact NFP-BLF lấp khoảng trống dư.
  * Động cơ 2 (run_global_direct): Strip-Slice NFP-BLF toàn cục + tìm kiếm nhị phân n + SA thứ tự/góc xoay.
  * Điều phối song song (solve_parallel): đa tiến trình bất đồng bộ, anytime, tự dừng sớm nếu đạt max_n.
"""
import math
import multiprocessing as mp
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.affinity import translate
from shapely.geometry import Point, Polygon

from nest_common import Problem, build_output, check_solution, load_problem, rotate_pts
from nest_nfp import (
    COMPACT_GAP,
    ioop_refine,
    SAFE_GAP,
    NFPEngine,
    compact_layout,
    local_angle_refine,
    safe_union_all,
)

TIME_LIMIT_DEFAULT = 100.0    # tổng wall-clock mục tiêu <= 105 s (kể cả spawn + ghi file)
WORKER_MARGIN = 1.5           # worker tự dừng sớm hơn hạn chót này; điều phối viên chờ tối đa time_limit + 0.8
TILING_GAP = SAFE_GAP + 0.005


# ------------------------------------------------------------------ tạo thứ tự xếp
def make_order(prob: Problem, N: int, mode: str, rng: Optional[random.Random] = None) -> Tuple[List[int], List[int]]:
    """Trả về (items_t, item_sids) có độ dài N * n_pieces."""
    entries: List[Tuple[int, int]] = []
    for sid in range(1, N + 1):
        for pt in prob.pieces:
            for _ in range(pt.qty):
                entries.append((pt.idx, sid))

    def max_dim(t: int) -> float:
        pt = prob.pieces[t]
        if pt.is_circle:
            return 2.0 * pt.radius
        w = float(pt.verts[:, 0].max() - pt.verts[:, 0].min())
        h = float(pt.verts[:, 1].max() - pt.verts[:, 1].min())
        return max(w, h)

    if mode == "area_desc":
        entries.sort(key=lambda e: (-prob.pieces[e[0]].area, e[1], e[0]))
    elif mode == "max_dim_desc":
        entries.sort(key=lambda e: (-max_dim(e[0]), -prob.pieces[e[0]].area, e[1]))
    elif mode == "concavity_first":
        entries.sort(key=lambda e: (-(prob.pieces[e[0]].area * (1.0 + 2.0 * prob.pieces[e[0]].concavity)), e[1]))
    elif mode == "set_grouped":
        entries.sort(key=lambda e: (e[1], -prob.pieces[e[0]].area, e[0]))
    elif mode == "jitter" and rng is not None:
        jit = {pt.idx: rng.uniform(0.7, 1.3) for pt in prob.pieces}
        entries.sort(key=lambda e: (-prob.pieces[e[0]].area * jit[e[0]], e[1]))
    return [e[0] for e in entries], [e[1] for e in entries]


# ------------------------------------------------------------------ Interlocked Block Tiling
def _recs_geoms_and_bounds(prob: Problem, recs: Sequence[Dict[str, Any]]):
    geoms = []
    minx, miny = 1e18, 1e18
    maxx, maxy = -1e18, -1e18
    cos32 = math.cos(math.pi / 32.0)
    for r in recs:
        pt = prob.pieces[int(r["t"])]
        if pt.is_circle:
            cx, cy = float(r["tx"]), float(r["ty"])
            rad = pt.radius
            r_out = rad / cos32 + 1e-6
            geoms.append(Point(cx, cy).buffer(r_out, quad_segs=8))
            minx = min(minx, cx - rad)
            miny = min(miny, cy - rad)
            maxx = max(maxx, cx + rad)
            maxy = max(maxy, cy + rad)
        else:
            w = rotate_pts(pt.verts, float(r["angle"])) + np.array([float(r["tx"]), float(r["ty"])])
            p = Polygon(w)
            if not p.is_valid:
                p = p.buffer(0)
            geoms.append(p)
            x0, y0, x1, y1 = float(w[:, 0].min()), float(w[:, 1].min()), float(w[:, 0].max()), float(w[:, 1].max())
            minx, miny = min(minx, x0), min(miny, y0)
            maxx, maxy = max(maxx, x1), max(maxy, y1)
    u = safe_union_all(geoms)
    return u, (minx, miny, maxx, maxy)


def _min_dx(geom_left_inf: Any, geom_right: Any, max_dx: float) -> float:
    lo, hi = 0.0, max_dx
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        if shapely.intersects(translate(geom_right, xoff=mid), geom_left_inf):
            lo = mid
        else:
            hi = mid
    return hi


def _rotate_block_180(prob: Problem, recs: Sequence[Dict[str, Any]], bounds: Tuple[float, float, float, float]) -> List[Dict[str, Any]]:
    """Xoay cứng cả khối 180 độ sao cho (x, y) -> (minx + maxx - x, W - y). Không lật gương."""
    sx = bounds[0] + bounds[2]
    W = prob.W
    out = []
    for r in recs:
        t = int(r["t"])
        pt = prob.pieces[t]
        if pt.is_circle:
            out.append({
                "set_id": r["set_id"],
                "t": t,
                "angle": 0.0,
                "tx": sx - float(r["tx"]),
                "ty": W - float(r["ty"]),
            })
        else:
            out.append({
                "set_id": r["set_id"],
                "t": t,
                "angle": (float(r["angle"]) + 180.0) % 360.0,
                "tx": sx - float(r["tx"]),
                "ty": W - float(r["ty"]),
            })
    return out


def compute_interlock_tiling(prob: Problem, k: int, recs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Tìm kiểu ghép lặp tốt nhất cho khối k bộ:
      - direct: lặp tịnh tiến dx
      - stagger: lặp so le y (0 / W - block_h) nếu còn dư chiều cao
      - alt180: lặp xoay cứng 180 độ luân phiên
    """
    L, W = prob.L, prob.W
    u, bounds = _recs_geoms_and_bounds(prob, recs)
    shift_x0 = -bounds[0]
    if abs(shift_x0) > 1e-6:
        recs = [dict(r, tx=float(r["tx"]) + shift_x0) for r in recs]
        u, bounds = _recs_geoms_and_bounds(prob, recs)
    bw = bounds[2]
    bh = bounds[3] - bounds[1]
    if bw > L:
        return {"copies": 0, "n": 0, "pitch": 1e18, "tiled_recs": []}

    u_inf = u.buffer(TILING_GAP, join_style="mitre", mitre_limit=2.0)
    shapely.prepare(u_inf)
    dx_direct = _min_dx(u_inf, u, bw + 2.0)
    copies_dir = int((L - bw) // dx_direct) + 1 if dx_direct > 1e-6 else 1
    best_mode = "direct"
    best_copies = copies_dir
    best_pitch = dx_direct / k
    best_meta: Dict[str, Any] = {"dx": dx_direct, "bw": bw, "recs1": recs}

    if bh < W - 2.0 and bounds[3] < W - 1.0:
        dy_up = W - bounds[3]
        u_up = translate(u, yoff=dy_up)
        u_up_inf = u_up.buffer(TILING_GAP, join_style="mitre", mitre_limit=2.0)
        shapely.prepare(u_up_inf)
        dx1 = _min_dx(u_inf, u_up, bw + 2.0)
        dx2 = _min_dx(u_up_inf, u, bw + 2.0)
        xs = [0.0]
        cur_x = 0.0
        idx = 1
        while True:
            cur_x += dx1 if (idx % 2 == 1) else dx2
            if cur_x + bw > L - 1e-6:
                break
            xs.append(cur_x)
            idx += 1
        pitch_stg = 0.5 * (dx1 + dx2) / k
        if (len(xs), -pitch_stg) > (best_copies, -best_pitch):
            best_mode = "stagger"
            best_copies = len(xs)
            best_pitch = pitch_stg
            best_meta = {"xs": xs, "dy_up": dy_up, "recs1": recs}

    recs180 = _rotate_block_180(prob, recs, bounds)
    u180, _ = _recs_geoms_and_bounds(prob, recs180)
    u180_inf = u180.buffer(TILING_GAP, join_style="mitre", mitre_limit=2.0)
    shapely.prepare(u180_inf)
    dx1 = _min_dx(u_inf, u180, bw + 2.0)
    dx2 = _min_dx(u180_inf, u, bw + 2.0)
    xs = [0.0]
    cur_x = 0.0
    idx = 1
    while True:
        cur_x += dx1 if (idx % 2 == 1) else dx2
        if cur_x + bw > L - 1e-6:
            break
        xs.append(cur_x)
        idx += 1
    pitch_180 = 0.5 * (dx1 + dx2) / k
    if (len(xs), -pitch_180) > (best_copies, -best_pitch):
        best_mode = "alt180"
        best_copies = len(xs)
        best_pitch = pitch_180
        best_meta = {"xs": xs, "recs1": recs, "recs2": recs180}

    tiled: List[Dict[str, Any]] = []
    if best_mode == "direct":
        dx = best_meta["dx"]
        for c in range(best_copies):
            x_off = c * dx
            sid_base = c * k
            for r in best_meta["recs1"]:
                tiled.append({
                    "set_id": sid_base + r["set_id"],
                    "t": r["t"],
                    "angle": r["angle"],
                    "tx": float(r["tx"]) + x_off,
                    "ty": float(r["ty"]),
                })
    elif best_mode == "stagger":
        dy_up = best_meta["dy_up"]
        for c, x_off in enumerate(best_meta["xs"]):
            y_off = dy_up if (c % 2 == 1) else 0.0
            sid_base = c * k
            for r in best_meta["recs1"]:
                tiled.append({
                    "set_id": sid_base + r["set_id"],
                    "t": r["t"],
                    "angle": r["angle"],
                    "tx": float(r["tx"]) + x_off,
                    "ty": float(r["ty"]) + y_off,
                })
    else:
        for c, x_off in enumerate(best_meta["xs"]):
            src = best_meta["recs2"] if (c % 2 == 1) else best_meta["recs1"]
            sid_base = c * k
            for r in src:
                tiled.append({
                    "set_id": sid_base + r["set_id"],
                    "t": r["t"],
                    "angle": r["angle"],
                    "tx": float(r["tx"]) + x_off,
                    "ty": float(r["ty"]),
                })

    avg_dx = best_pitch * k
    shrink_needed = 1.0 - ((L - bw) / max(1, best_copies)) / avg_dx if avg_dx > 1e-6 else 1.0
    return {
        "copies": best_copies,
        "shrink_needed": shrink_needed,
        "n": best_copies * k,
        "pitch": best_pitch,
        "mode": best_mode,
        "k": k,
        "tiled_recs": tiled,
    }


def _emit_if_valid(
    prob: Problem,
    recs: List[Dict[str, Any]],
    best: Dict[str, Any],
    on_improve: Optional[Callable[[int, Dict[str, Any]], None]],
    compact_passes: int = 1,
    deadline: float = 1e18,
) -> int:
    if compact_passes > 0:
        recs = compact_layout(prob, recs, passes=compact_passes, deadline=deadline)
    out = build_output(prob, recs)
    ok, rep = check_solution(prob, out)
    if not ok:
        return best["n"]
    n = rep["n"]
    if n > best["n"]:
        best["n"] = n
        best["out"] = out
        if on_improve is not None:
            on_improve(n, out)
    return best["n"]


def _pocket_can_host(prob: Problem, recs: Sequence[Dict[str, Any]]) -> bool:
    """
    Lọc khe trống vô ích: diện tích vải còn trống (sau khi đệm g/2 quanh mọi mảnh) phải >= diện tích 1 bộ,
    và phải tồn tại vùng trống liên thông >= diện tích mảnh nhỏ nhất. Nếu không, bỏ qua mọi lần gọi NFP/STRtree.
    """
    try:
        geoms, _ = _recs_geoms_and_bounds(prob, recs)
        occ = geoms.buffer(0.5 * COMPACT_GAP, join_style="mitre", mitre_limit=2.0)
        free = shapely.difference(shapely.box(0.0, 0.0, prob.L, prob.W), occ)
        if free.area < prob.set_area:
            return False
        comps = list(free.geoms) if hasattr(free, "geoms") else [free]
        min_piece = min(p.area for p in prob.pieces)
        return any(c.area >= min_piece for c in comps)
    except Exception:
        return True


def _residual_pack(
    prob: Problem,
    engine: NFPEngine,
    base_recs: List[Dict[str, Any]],
    base_n: int,
    best: Dict[str, Any],
    on_improve: Optional[Callable[[int, Dict[str, Any]], None]],
    deadline: float,
) -> None:
    """Nhét thêm từng bộ hoàn chỉnh vào khoảng trống còn lại trên tấm vải sau khi tiling."""
    cur_recs = list(base_recs)
    cur_n = base_n
    items_1, _ = make_order(prob, 1, "area_desc")
    while cur_n < prob.max_n and time.time() < deadline - 0.35:
        if not _pocket_can_host(prob, cur_recs):
            break
        cur_placed = engine.records_to_placed(cur_recs)
        res = None
        for sm in ("left", "right"):
            if time.time() > deadline - 0.25:
                break
            res = engine.pack_items(items_1, score_mode=sm, initial_placed=cur_placed, deadline=deadline)
            if res is not None:
                break
        if res is None:
            break
        added = res[len(cur_placed):]
        new_recs = engine.to_records(added, [cur_n + 1] * len(added))
        cand_recs = cur_recs + new_recs
        cand_recs = compact_layout(prob, cand_recs, passes=1, deadline=deadline)
        out = build_output(prob, cand_recs)
        ok, rep = check_solution(prob, out)
        if not ok:
            break
        cur_recs = cand_recs
        cur_n = rep["n"]
        if cur_n > best["n"]:
            best["n"] = cur_n
            best["out"] = out
            if on_improve is not None:
                on_improve(cur_n, out)


# ------------------------------------------------------------------ Động cơ 1: Block Tiling + SA + Residual
def run_block_tiling(
    prob: Problem,
    angle_mode: str = "cardinal",
    time_limit: float = 100.0,
    seed: int = 1,
    on_improve: Optional[Callable[[int, Dict[str, Any]], None]] = None,
    t_start: Optional[float] = None,
    engine: Optional[NFPEngine] = None,
) -> Dict[str, Any]:
    t0 = time.time() if t_start is None else t_start
    deadline = t0 + time_limit
    rng = random.Random(seed)
    max_parts = 12 if len(prob.pieces) >= 14 else 16
    if engine is None:
        engine = NFPEngine(prob, angle_mode, max_parts=max_parts)
    best: Dict[str, Any] = {"n": 0, "out": build_output(prob, [])}
    max_n = prob.max_n
    if max_n < 1:
        return best

    ks = [k for k in (1, 2, 3, 4) if k <= max_n and k * prob.n_pieces <= 140]
    if not ks:
        ks = [1]

    best_block = None
    explore_deadline = min(deadline - 0.5, t0 + 0.45 * time_limit)

    for k in ks:
        if time.time() > explore_deadline and best_block is not None:
            break
        configs = [
            ("area_desc", "right"),
            ("area_desc", "left"),
            ("max_dim_desc", "right"),
            ("set_grouped", "right"),
        ]
        if k > 2:
            configs = configs[:2]
        for om, sm in configs:
            if time.time() > explore_deadline and best_block is not None:
                break
            items, sids = make_order(prob, k, om, rng)
            res = engine.pack_items(items, score_mode=sm, deadline=deadline)
            if res is None:
                continue
            recs = engine.to_records(res, sids)
            recs = compact_layout(prob, recs, passes=2, deadline=deadline)
            if time.time() < explore_deadline:
                recs = ioop_refine(prob, recs, deadline=min(explore_deadline, time.time() + 2.5), max_pieces=14, rounds=1)
                recs = local_angle_refine(prob, recs, deadline=explore_deadline)
            tinfo = compute_interlock_tiling(prob, k, recs)
            if tinfo["n"] > 0:
                _emit_if_valid(prob, tinfo["tiled_recs"], best, on_improve, compact_passes=0, deadline=deadline)
                if best["n"] >= max_n:
                    return best
                cand = (tinfo["n"], -tinfo["pitch"], k, items, sids, sm, None, tinfo)
                if best_block is None or (cand[0], cand[1]) > (best_block[0], best_block[1]):
                    best_block = cand

    if best_block is None:
        return best

    sa_deadline = min(deadline - 0.5, t0 + 0.78 * time_limit)
    cur_n_t, cur_neg_p, k, cur_items, cur_sids, cur_sm, cur_ov, cur_tinfo = best_block
    cur_pitch = -cur_neg_p
    cur_ov = dict(cur_ov) if cur_ov else {}
    best_tinfo = cur_tinfo

    avg_pitch = max(10.0, cur_pitch * 0.08)
    T0, T1 = avg_pitch, max(0.5, 0.05 * avg_pitch)
    sa_start = time.time()
    sa_span = max(0.5, sa_deadline - sa_start)
    stall, stall_cap = 0, 220          # Early stopping: số vòng SA liên tiếp không cải thiện
    min_sa_time = 0.12 * time_limit

    while time.time() < sa_deadline and best["n"] < max_n:
        if stall >= stall_cap and time.time() - sa_start > min_sa_time:
            # n+1 cần co pitch > 9% là gần như bất khả thi => dừng sớm; còn không thì kiên nhẫn gấp 3
            if best_tinfo.get("shrink_needed", 1.0) > 0.09 or stall >= 3 * stall_cap:
                break
        stall += 1
        frac = min(1.0, (time.time() - sa_start) / sa_span)
        T = T0 * (T1 / T0) ** frac
        items2 = list(cur_items)
        sids2 = list(cur_sids)
        ov2 = dict(cur_ov)
        sm2 = cur_sm

        op = rng.random()
        if op < 0.45 and len(items2) > 1:
            i, j = rng.sample(range(len(items2)), 2)
            items2[i], items2[j] = items2[j], items2[i]
            sids2[i], sids2[j] = sids2[j], sids2[i]
        elif op < 0.75 and len(items2) > 1:
            i, j = rng.randrange(len(items2)), rng.randrange(len(items2))
            x_t, x_s = items2.pop(i), sids2.pop(i)
            items2.insert(j, x_t)
            sids2.insert(j, x_s)
        elif op < 0.92:
            t_mut = rng.randrange(len(prob.pieces))
            pool = engine.pools[t_mut]
            if len(pool) > 1:
                m = rng.choice([1, 2, min(4, len(pool)), len(pool)])
                sh = rng.randrange(len(pool))
                rot_pool = pool[sh:] + pool[:sh]
                ov2[t_mut] = rot_pool[:m]
        else:
            sm2 = rng.choice(["right", "left", "hybrid"])

        res = engine.pack_items(items2, score_mode=sm2, angle_overrides=ov2 or None, deadline=sa_deadline)
        if res is None:
            continue
        recs = engine.to_records(res, sids2)
        recs = compact_layout(prob, recs, passes=1, deadline=sa_deadline)
        tinfo = compute_interlock_tiling(prob, k, recs)
        if tinfo["n"] <= 0:
            continue
        if tinfo["n"] > best["n"]:
            stall = 0
            recs_ref = local_angle_refine(prob, recs, deadline=sa_deadline)
            tinfo_ref = compute_interlock_tiling(prob, k, recs_ref)
            if tinfo_ref["n"] >= tinfo["n"]:
                tinfo = tinfo_ref
            _emit_if_valid(prob, tinfo["tiled_recs"], best, on_improve, compact_passes=0, deadline=deadline)
            if best["n"] >= max_n:
                return best

        new_pitch = tinfo["pitch"]
        if (tinfo["n"], -new_pitch) > (best_tinfo["n"], -best_tinfo["pitch"]):
            best_tinfo = tinfo
            stall = 0
            # IOOP chỉ cho ứng viên tốt nhất hiện tại (tốn kém) rồi dựng lại tiling
            if time.time() < sa_deadline - 1.0:
                recs_io = ioop_refine(prob, recs, deadline=min(sa_deadline, time.time() + 2.0), max_pieces=10, rounds=1)
                t_io = compute_interlock_tiling(prob, k, recs_io)
                if (t_io["n"], -t_io["pitch"]) > (tinfo["n"], -tinfo["pitch"]):
                    best_tinfo = tinfo = t_io
                    new_pitch = tinfo["pitch"]
                    recs = recs_io
                    if tinfo["n"] > best["n"]:
                        _emit_if_valid(prob, tinfo["tiled_recs"], best, on_improve, compact_passes=0, deadline=deadline)
                        if best["n"] >= max_n:
                            return best
        if new_pitch <= cur_pitch or rng.random() < math.exp((cur_pitch - new_pitch) / max(1e-6, T)):
            cur_items, cur_sids, cur_ov, cur_sm, cur_pitch = items2, sids2, ov2, sm2, new_pitch

    if best["n"] < max_n and time.time() < deadline - 0.5:
        _residual_pack(prob, engine, best_tinfo["tiled_recs"], best_tinfo["n"], best, on_improve, deadline)

    return best


# ------------------------------------------------------------------ Động cơ 2: Direct Global NFP-BLF + BinSearch + SA
def run_global_direct(
    prob: Problem,
    angle_mode: str = "cardinal",
    score_modes: Sequence[str] = ("right", "hybrid", "left"),
    time_limit: float = 100.0,
    seed: int = 1,
    on_improve: Optional[Callable[[int, Dict[str, Any]], None]] = None,
    t_start: Optional[float] = None,
    engine: Optional[NFPEngine] = None,
) -> Dict[str, Any]:
    t0 = time.time() if t_start is None else t_start
    deadline = t0 + time_limit
    rng = random.Random(seed)
    max_parts = 12 if len(prob.pieces) >= 14 else 16
    if engine is None:
        engine = NFPEngine(prob, angle_mode, max_parts=max_parts)
    best: Dict[str, Any] = {"n": 0, "out": build_output(prob, [])}
    max_n = prob.max_n
    if max_n < 1:
        return best

    sm0 = score_modes[0]
    step = 1
    hi_fail = max_n + 1
    while step <= max_n and time.time() < deadline - 0.4:
        items, sids = make_order(prob, step, "area_desc")
        res = engine.pack_items(items, score_mode=sm0, deadline=deadline)
        if res is not None:
            recs = engine.to_records(res, sids)
            _emit_if_valid(prob, recs, best, on_improve, compact_passes=1, deadline=deadline)
            if step == max_n or best["n"] >= max_n:
                return best
            step = min(max_n, step * 2)
        else:
            hi_fail = step
            break

    lo, hi = best["n"] + 1, min(max_n, hi_fail - 1)
    while lo <= hi and time.time() < deadline - 0.4:
        mid = (lo + hi) // 2
        items, sids = make_order(prob, mid, "area_desc")
        res = engine.pack_items(items, score_mode=sm0, deadline=deadline)
        if res is not None:
            recs = engine.to_records(res, sids)
            _emit_if_valid(prob, recs, best, on_improve, compact_passes=1, deadline=deadline)
            lo = mid + 1
        else:
            hi = mid - 1

    for om in ("concavity_first", "max_dim_desc", "set_grouped", "area_desc"):
        for sm in score_modes:
            if best["n"] >= max_n or time.time() > deadline - 0.5:
                break
            while best["n"] < max_n and time.time() < deadline - 0.5:
                N = best["n"] + 1
                items, sids = make_order(prob, N, om)
                res = engine.pack_items(items, score_mode=sm, deadline=deadline)
                if res is not None:
                    recs = engine.to_records(res, sids)
                    old_n = best["n"]
                    _emit_if_valid(prob, recs, best, on_improve, compact_passes=2, deadline=deadline)
                    if best["n"] <= old_n:
                        break
                else:
                    break

    if best["n"] < max_n and time.time() < deadline - 0.5:
        N = best["n"] + 1
        cur_items, cur_sids = make_order(prob, N, "area_desc")
        cur_ov: Dict[int, List[float]] = {}
        cur_sm = sm0
        _, cur_done = engine.pack_items(cur_items, score_mode=cur_sm, deadline=deadline, return_partial=True)
        sa_start = time.time()
        sa_span = max(0.5, deadline - sa_start)
        T0, T1 = max(2.0, len(cur_items) * 0.05), 0.5
        g_stall, g_cap, g_best_done = 0, 450, cur_done
        g_min_time = 0.15 * time_limit

        while time.time() < deadline - 0.4 and best["n"] < max_n:
            if g_stall >= g_cap and time.time() - sa_start > g_min_time:
                # n+1 xếp được < 85% số mảnh dù tìm lâu => xác suất đạt n+1 rất thấp => dừng sớm
                if g_best_done < 0.85 * len(cur_items) or g_stall >= 3 * g_cap:
                    break
            g_stall += 1
            frac = min(1.0, (time.time() - sa_start) / sa_span)
            T = T0 * (T1 / T0) ** frac
            items2 = list(cur_items)
            sids2 = list(cur_sids)
            ov2 = dict(cur_ov)
            sm2 = cur_sm

            r = rng.random()
            if r < 0.40 and len(items2) > 1:
                i, j = rng.sample(range(len(items2)), 2)
                items2[i], items2[j] = items2[j], items2[i]
                sids2[i], sids2[j] = sids2[j], sids2[i]
            elif r < 0.70 and len(items2) > 1:
                i = rng.randrange(len(items2))
                j = rng.randrange(len(items2))
                xt, xs = items2.pop(i), sids2.pop(i)
                items2.insert(j, xt)
                sids2.insert(j, xs)
            elif r < 0.88:
                t_mut = rng.randrange(len(prob.pieces))
                pool = engine.pools[t_mut]
                if len(pool) > 1:
                    m = rng.choice([1, 2, min(4, len(pool)), len(pool)])
                    sh = rng.randrange(len(pool))
                    rot_pool = pool[sh:] + pool[:sh]
                    ov2[t_mut] = rot_pool[:m]
            else:
                sm2 = rng.choice(list(score_modes))

            res, done_cnt = engine.pack_items(
                items2, score_mode=sm2, angle_overrides=ov2 or None, deadline=deadline, return_partial=True
            )
            if done_cnt >= len(items2):
                recs = engine.to_records(res, sids2)
                old_n = best["n"]
                _emit_if_valid(prob, recs, best, on_improve, compact_passes=2, deadline=deadline)
                if best["n"] > old_n:
                    g_stall = 0
                if best["n"] > old_n and best["n"] < max_n:
                    N = best["n"] + 1
                    g_best_done = 0
                    cur_items, cur_sids = make_order(prob, N, "area_desc")
                    cur_ov = ov2
                    _, cur_done = engine.pack_items(
                        cur_items, score_mode=cur_sm, angle_overrides=cur_ov or None, deadline=deadline, return_partial=True
                    )
                continue

            if done_cnt > g_best_done:
                g_best_done = done_cnt
                g_stall = 0
            if done_cnt >= cur_done or rng.random() < math.exp((done_cnt - cur_done) / max(1e-6, T)):
                cur_items, cur_sids, cur_ov, cur_sm, cur_done = items2, sids2, ov2, sm2, done_cnt

    return best


# ------------------------------------------------------------------ Điều phối song song
def _worker_entry(path: str, kind: str, kwargs: Dict[str, Any], time_limit: float, t_start: float, q: mp.Queue) -> None:
    try:
        _set_exact_cap(time_limit)
        prob = load_problem(path)
        def cb(n: int, out: Dict[str, Any]):
            q.put((n, out))
        if kind == "tiling":
            run_block_tiling(prob, time_limit=time_limit, on_improve=cb, t_start=t_start, **kwargs)
        else:
            run_global_direct(prob, time_limit=time_limit, on_improve=cb, t_start=t_start, **kwargs)
    except Exception:
        pass
    finally:
        q.put(None)


def _set_exact_cap(time_limit: float) -> None:
    """Ngân sách ngắn -> ưu tiên tốc độ (ít mảnh lồi); ngân sách dài -> NFP chính xác hơn để lồng hõm."""
    import nest_nfp
    nest_nfp.EXACT_PART_CAP = 8 if time_limit >= 60.0 else 4


def solve_parallel(
    path: str,
    time_limit: float = TIME_LIMIT_DEFAULT,
    workers: int = 4,
    verbose: bool = False,
) -> Dict[str, Any]:
    """
    Chạy song song các chiến lược tiling & global direct, giữ lời giải hợp lệ tốt nhất (anytime).
    Dừng sớm ngay khi đạt cận trên lý thuyết max_n.
    """
    prob = load_problem(path)
    t0 = time.time()
    t_hard = t0 + time_limit                          # hạn chót wall-clock tuyệt đối của toàn bộ lời giải
    time_limit = max(1.0, time_limit - WORKER_MARGIN)  # worker tự dừng sớm hơn để còn nhặt kết quả cuối
    best: Dict[str, Any] = {"n": 0, "out": build_output(prob, [])}
    max_n = prob.max_n
    if max_n < 1:
        return {"n": 0, "out": best["out"], "time": time.time() - t0}

    n_types = len(prob.pieces)
    rich_mode = "cardinal" if n_types >= 18 else ("rich16" if n_types <= 6 else "rich8")
    tile_rich = "cardinal" if n_types >= 18 else "rich8"

    _set_exact_cap(time_limit)
    if workers <= 1:
        eng = NFPEngine(prob, "cardinal", max_parts=12 if n_types >= 14 else 16)
        def cb(n: int, out: Dict[str, Any]):
            if n > best["n"]:
                ok, _ = check_solution(prob, out)
                if ok:
                    best.update(n=n, out=out)
                    if verbose:
                        print(f"  [{time.time() - t0:6.1f}s] n={n}/{max_n}", flush=True)
        run_block_tiling(prob, "cardinal", time_limit * 0.55, seed=1, on_improve=cb, t_start=t0, engine=eng)
        if best["n"] < max_n and time.time() < t0 + time_limit - 0.5:
            rem = (t0 + time_limit) - time.time()
            run_global_direct(prob, "cardinal", ("right", "hybrid", "left"), rem, seed=2, on_improve=cb, t_start=time.time(), engine=eng)
        return {"n": best["n"], "out": best["out"], "time": time.time() - t0}

    specs = [
        ("tiling", {"angle_mode": "cardinal", "seed": 1}),
        ("tiling", {"angle_mode": tile_rich, "seed": 2}),
        ("direct", {"angle_mode": "cardinal", "score_modes": ("right", "hybrid"), "seed": 3}),
        ("direct", {"angle_mode": rich_mode, "score_modes": ("left", "top_left", "right"), "seed": 4}),
    ][:workers]

    q: mp.Queue = mp.Queue()
    procs: List[mp.Process] = []
    for kind, kw in specs:
        p = mp.Process(target=_worker_entry, args=(path, kind, kw, time_limit, t0, q), daemon=True)
        p.start()
        procs.append(p)

    done = 0
    hard_end = t_hard - 0.3
    while done < len(procs) and time.time() < hard_end:
        rem = max(0.05, min(0.4, hard_end - time.time()))
        try:
            item = q.get(timeout=rem)
        except Exception:
            if not any(p.is_alive() for p in procs):
                break
            continue
        if item is None:
            done += 1
            continue
        n, out = item
        if n > best["n"]:
            ok, _ = check_solution(prob, out)
            if ok:
                best.update(n=n, out=out)
                if verbose:
                    print(f"  [{time.time() - t0:6.1f}s] n={n}/{max_n}", flush=True)
                if best["n"] >= max_n:
                    break

    for p in procs:
        if p.is_alive():
            p.terminate()
    for p in procs:
        p.join(timeout=0.3)
    return {"n": best["n"], "out": best["out"], "time": time.time() - t0}



