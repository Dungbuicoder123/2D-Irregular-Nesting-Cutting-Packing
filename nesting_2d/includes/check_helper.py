#!/usr/bin/env python3
"""
check_helper.py - Cầu nối nhẹ cho PHP gọi trực tiếp nest_common.py mà không sửa lõi Python.
Hỗ trợ:
  python check_helper.py inspect <core_dir> <in.json>
  python check_helper.py check   <core_dir> <in.json> <out.json>
"""
import json
import math
import os
import sys

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree


def _safe_float(v):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    return float(v)


def cmd_inspect(in_path: str):
    from nest_common import load_problem

    try:
        p = load_problem(in_path, strict=True)
        res = {
            "ok": True,
            "L": float(p.L),
            "W": float(p.W),
            "num_types": len(p.pieces),
            "total_pieces_per_set": int(p.n_pieces),
            "set_area": float(p.set_area),
            "max_n": int(p.max_n),
            "warnings": list(p.warnings),
        }
    except Exception as e:
        res = {"ok": False, "error": str(e)}
    print(json.dumps(res, ensure_ascii=False))


def cmd_check(in_path: str, out_path: str):
    from nest_common import BOUND_TOL, CUT_GAP, EPS, SELF_GAP, check_solution, load_problem, shoelace, stats

    try:
        prob = load_problem(in_path, strict=False)
    except Exception as e:
        print(json.dumps({"ok": False, "msg": f"Lỗi đọc input.json: {e}", "n": 0, "wa": 0.0, "util_pct": 0.0,
                          "min_dist": None, "violations": {}, "set_summary": []}, ensure_ascii=False))
        return

    try:
        with open(out_path, "r", encoding="utf-8") as f:
            out_data = json.load(f)
    except Exception as e:
        st0 = stats(prob, 0)
        print(json.dumps({"ok": False, "msg": f"Lỗi đọc output.json: {e}", "n": 0, "wa": float(st0["WA"]),
                          "util_pct": 0.0, "min_dist": None, "violations": {}, "set_summary": []}, ensure_ascii=False))
        return

    ok, rep = check_solution(prob, out_data)
    pls = out_data.get("placements", []) if isinstance(out_data, dict) else []
    by_id = {pt.pid: pt for pt in prob.pieces}
    need = {pt.pid: pt.qty for pt in prob.pieces}
    expected_per_set = int(prob.n_pieces)

    # Phân tích chi tiết từng set_id
    sets_map = {}
    for p in pls:
        if not isinstance(p, dict):
            continue
        sid = p.get("set_id")
        pid = p.get("piece_id")
        if sid is None:
            continue
        d = sets_map.setdefault(sid, {})
        d[pid] = d.get(pid, 0) + 1

    set_summary = []
    def _sort_sid(x):
        try:
            return (0, int(x))
        except Exception:
            return (1, str(x))

    for sid in sorted(sets_map.keys(), key=_sort_sid):
        counts = sets_map[sid]
        total_cnt = sum(counts.values())
        diffs = []
        for pid, req_q in need.items():
            got_q = counts.get(pid, 0)
            if got_q != req_q:
                diffs.append(f"{pid}: {got_q}/{req_q}")
        for pid, got_q in counts.items():
            if pid not in need:
                diffs.append(f"{pid} (lạ): {got_q}")
        set_summary.append({
            "set_id": sid,
            "count": total_cnt,
            "expected": expected_per_set,
            "complete": len(diffs) == 0,
            "note": "Đủ bộ" if not diffs else "; ".join(diffs),
        })

    # Quét toàn bộ mảnh vi phạm (biên, biến dạng, khe < 1.0 mm) để tô viền đỏ trên SVG
    violations = {}  # str(index) -> list of reasons
    def add_v(idx: int, reason: str):
        k = str(idx)
        violations.setdefault(k, [])
        if reason not in violations[k]:
            violations[k].append(reason)

    L, W = prob.L, prob.W
    exact_geoms = []
    index_geoms = []
    circles = []
    geom_idx_map = []  # map geometry list index -> placement index

    for idx, p in enumerate(pls):
        if not isinstance(p, dict):
            continue
        pid = p.get("piece_id")
        if pid not in by_id:
            add_v(idx, f"piece_id không tồn tại ({pid})")
            continue
        pt = by_id[pid]
        if pt.is_circle:
            c = p.get("center")
            if not c or len(c) != 2:
                add_v(idx, "Thiếu center hợp lệ")
                continue
            cx, cy = float(c[0]), float(c[1])
            r = pt.radius
            if cx - r < -EPS or cy - r < -EPS or cx + r > L + EPS or cy + r > W + EPS:
                add_v(idx, "Hình tròn tràn biên vải")
            pt_g = Point(cx, cy)
            exact_geoms.append(pt_g)
            index_geoms.append(pt_g.buffer(r + 0.5, quad_segs=8))
            circles.append((cx, cy, r))
            geom_idx_map.append(idx)
        else:
            vs = p.get("vertices")
            if not vs:
                add_v(idx, "Thiếu vertices")
                continue
            v = np.array(vs, dtype=float)
            if v.shape != pt.verts.shape or not np.all(np.isfinite(v)):
                add_v(idx, "Sai số đỉnh/định dạng tọa độ")
                continue
            if v[:, 0].min() < -EPS or v[:, 1].min() < -EPS or v[:, 0].max() > L + EPS or v[:, 1].max() > W + EPS:
                add_v(idx, "Đa giác tràn biên vải")
            if (shoelace(v) > 0) != (shoelace(pt.verts) > 0):
                add_v(idx, "Đảo chiều đỉnh (bị lật gương)")
            poly = Polygon(v)
            if not poly.is_valid:
                add_v(idx, "Đa giác tự cắt không hợp lệ")
                poly = poly.buffer(0)
            exact_geoms.append(poly)
            index_geoms.append(poly)
            circles.append(None)
            geom_idx_map.append(idx)

    gap_thr = CUT_GAP - EPS
    if exact_geoms:
        tree = STRtree(index_geoms)
        q = tree.query(index_geoms, predicate="dwithin", distance=SELF_GAP + 1.0)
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
            if d < gap_thr:
                pi = geom_idx_map[i]
                pj = geom_idx_map[j]
                msg_ij = f"Khe cắt {d:.5f} mm < 1.0 mm với {pls[pj].get('piece_id')}#{pls[pj].get('set_id')}"
                msg_ji = f"Khe cắt {d:.5f} mm < 1.0 mm với {pls[pi].get('piece_id')}#{pls[pi].get('set_id')}"
                add_v(pi, msg_ij)
                add_v(pj, msg_ji)

    n_valid = int(rep.get("n", 0)) if ok else 0
    st = stats(prob, n_valid)
    res = {
        "ok": bool(ok),
        "msg": str(rep.get("msg", "")),
        "n": n_valid,
        "max_n": int(prob.max_n),
        "wa": float(st["WA"]),
        "util_pct": float(st["util"] * 100.0),
        "min_dist": _safe_float(rep.get("min_dist")),
        "violations": {k: "; ".join(v) for k, v in violations.items()},
        "set_summary": set_summary,
    }
    print(json.dumps(res, ensure_ascii=False))


def main():
    if len(sys.argv) < 4:
        print(json.dumps({"ok": False, "error": "Thiếu tham số"}))
        sys.exit(1)
    cmd = sys.argv[1]
    core_dir = sys.argv[2]
    if core_dir not in sys.path:
        sys.path.insert(0, core_dir)
    if cmd == "inspect":
        cmd_inspect(sys.argv[3])
    elif cmd == "check" and len(sys.argv) >= 5:
        cmd_check(sys.argv[3], sys.argv[4])
    else:
        print(json.dumps({"ok": False, "error": f"Lệnh không hợp lệ: {cmd}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
