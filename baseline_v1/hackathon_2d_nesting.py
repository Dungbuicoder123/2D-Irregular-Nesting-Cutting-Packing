#!/usr/bin/env python3
"""
hackathon_2d_nesting.py - CLI cho bài toán 2D Irregular Nesting (IT Hackathon 2026).

Cách dùng:
  Giải 1 file:        python hackathon_2d_nesting.py solve in.json out.json [--time 105] [--workers 4] [--svg out.svg]
  (tương thích cũ):   python hackathon_2d_nesting.py in.json out.json
  Chọn mẫu phân tầng: python hackathon_2d_nesting.py sample train --k 15 --manifest sample_manifest.json
                      (hoặc: --sample train --k 15 --manifest sample_manifest.json)
  Sinh test biên:     python hackathon_2d_nesting.py edge edge_tests
  Benchmark:          python hackathon_2d_nesting.py bench sample_manifest.json --timeout 20 [--extra edge_tests]
                      (hoặc: --benchmark sample_manifest.json --timeout 20)
  Kiểm tra output:    python hackathon_2d_nesting.py check in.json out.json
  Render SVG:         python hackathon_2d_nesting.py svg in.json out.json out.svg

Tuyệt đối không nhận diện/cache kết quả theo tên file: mọi lời giải được tính mới từ hình học đầu vào.
"""
import argparse
import glob
import json
import math
import os
import random
import sys

import numpy as np

from nest_common import check_solution, load_problem, stats, write_output, write_svg

TIME_LIMIT_DEFAULT = 105.0


# ------------------------------------------------------------------ chọn mẫu phân tầng
def features(path: str):
    p = load_problem(path, strict=False)
    nv = [len(t.verts) for t in p.pieces if not t.is_circle]
    return dict(
        file=os.path.basename(path),
        path=os.path.abspath(path),
        types=len(p.pieces),
        pieces=p.n_pieces,
        max_v=max(nv) if nv else 0,
        mean_v=float(np.mean(nv)) if nv else 0.0,
        concavity=float(np.mean([t.concavity for t in p.pieces])),
        max_concavity=float(max(t.concavity for t in p.pieces)),
        circles=sum(t.is_circle for t in p.pieces),
        max_n=p.max_n,
        set_area=p.set_area,
    )


def sample_dataset(d: str, k: int = 15, seed: int = 42, manifest: str = None):
    files = sorted(glob.glob(os.path.join(d, "*.json")))
    feats = []
    for f in files:
        try:
            feats.append(features(f))
        except Exception as e:
            print("bỏ qua", f, e)
    print(f"Đã quét {len(feats)} file")
    X = np.array(
        [[f["types"], f["pieces"], f["max_v"], f["concavity"], f["max_concavity"], f["circles"] > 0, f["max_n"]]
         for f in feats],
        dtype=float,
    )
    Z = (X - X.mean(0)) / (X.std(0) + 1e-9)
    score = Z[:, 0] + Z[:, 1] + 0.5 * Z[:, 2] + Z[:, 3] + 0.5 * Z[:, 4] + Z[:, 5]
    order = np.argsort(score)
    n = len(feats)
    strata = {"Dễ": order[: n // 3], "Trung bình": order[n // 3: 2 * n // 3], "Khó": order[2 * n // 3:]}
    quota = {"Dễ": k // 3, "Trung bình": k // 3 + (k % 3 > 1), "Khó": k // 3 + (k % 3 > 0)}
    rng = random.Random(seed)
    chosen = []
    for name, idx in strata.items():
        idx = list(idx)
        q = quota[name]
        if name == "Khó":
            for key in ("max_concavity", "pieces"):
                top = max(idx, key=lambda i: feats[i][key])
                if top not in [c[0] for c in chosen]:
                    chosen.append((top, name))
        cur = [c[0] for c in chosen if c[1] == name]
        if not cur:
            cur = [rng.choice(idx)]
            chosen.append((cur[0], name))
        while len([c for c in chosen if c[1] == name]) < q:
            best, bd = None, -1.0
            for i in idx:
                dmin = min(float(np.linalg.norm(Z[i] - Z[j])) for j in cur)
                if dmin > bd:
                    best, bd = i, dmin
            cur.append(best)
            chosen.append((best, name))
    out = []
    print(f"{'Tầng':<11}{'File':<18}{'Loại':>5}{'Mảnh':>5}{'MaxĐỉnh':>8}{'Lõm':>7}{'MaxLõm':>7}{'MaxN':>5}")
    for i, name in chosen:
        f = dict(feats[i])
        f["stratum"] = name
        out.append(f)
        print(
            f"{name:<11}{f['file']:<18}{f['types']:>5}{f['pieces']:>5}{f['max_v']:>8}{f['concavity']:>7.3f}"
            f"{f['max_concavity']:>7.3f}{f['max_n']:>5}"
        )
    if manifest:
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump({"dataset": os.path.abspath(d), "samples": out}, fh, indent=1, ensure_ascii=False)
        print("Đã lưu", manifest)
    return out


# ------------------------------------------------------------------ test biên tổng hợp
def _star(nv: int, r0: float, r1: float):
    th = np.linspace(0, 2 * math.pi, nv, endpoint=False)
    r = np.where(np.arange(nv) % 2 == 0, r0, r1) * (1 + 0.02 * np.sin(5 * th))
    pts = np.stack([r * np.cos(th), r * np.sin(th)], 1)
    pts -= pts.min(0)
    return [[round(float(x), 3), round(float(y), 3)] for x, y in pts]


def gen_edge_tests(d: str, seed: int = 7):
    os.makedirs(d, exist_ok=True)
    rng = np.random.default_rng(seed)
    R = lambda w, h: [[0, 0], [w, 0], [w, h], [0, h]]
    Lsh = lambda a, b, t: [[0, 0], [a, 0], [a, t], [t, t], [t, b], [0, b]]
    Tsh = lambda a, b, t: [
        [0, 0], [a, 0], [a, t], [(a + t) / 2, t], [(a + t) / 2, b], [(a - t) / 2, b], [(a - t) / 2, t], [0, t]
    ]
    tests = {}
    tests["edge_circles"] = [
        {"id": "c0", "quantity": 4, "radius": 60},
        {"id": "c1", "quantity": 6, "radius": 25},
        {"id": "c2", "quantity": 3, "radius": 1},
        {"id": "p0", "quantity": 2, "vertices": R(300, 120)},
        {"id": "p1", "quantity": 2, "vertices": Lsh(200, 160, 40)},
    ]
    tests["edge_256v"] = [
        {"id": "big", "quantity": 1, "vertices": _star(256, 260, 230)},
        {"id": "a", "quantity": 2, "vertices": _star(128, 90, 70)},
        {"id": "b", "quantity": 3, "vertices": R(120, 45)},
    ]
    types30 = []
    for i in range(30):
        w, h = float(rng.integers(30, 220)), float(rng.integers(20, 160))
        v = R(w, h) if i % 3 == 0 else (Lsh(w, h, min(w, h) / 3) if i % 3 == 1 else Tsh(w, h, min(w, h) / 3))
        types30.append({"id": f"t{i}", "quantity": 1 if i >= 10 else 2, "vertices": v})
    tests["edge_30types"] = types30
    tests["edge_LT_nest"] = [
        {"id": "L_big", "quantity": 4, "vertices": Lsh(400, 300, 60)},
        {"id": "T_big", "quantity": 3, "vertices": Tsh(350, 250, 50)},
        {"id": "small", "quantity": 8, "vertices": R(55, 55)},
        {"id": "sliver", "quantity": 2, "vertices": [[0, 0], [600, 40], [600, 55], [0, 15]]},
    ]
    tests["edge_mixed_rotate"] = [
        {"id": "diag", "quantity": 4, "vertices": [[0, 0], [500, 300], [520, 330], [20, 40]]},
        {"id": "tri", "quantity": 6, "vertices": [[0, 0], [160, 0], [80, 140]]},
        {"id": "circ", "quantity": 5, "radius": 40},
    ]
    for name, pcs in tests.items():
        fpath = os.path.join(d, name + ".json")
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump({"L": 6000, "W": 1500, "pieces": pcs}, f)
        p = load_problem(fpath, strict=True)
        print(f"{name}: {len(pcs)} loại, {p.n_pieces} mảnh, max_n={p.max_n}")


# ------------------------------------------------------------------ benchmark
def bench(manifest: str, timeout: float, workers: int, extra: str = None, svg_dir: str = "bench_svg", limit: int = None):
    from nest_solver import solve_parallel

    if os.path.isdir(manifest):
        paths = sorted(glob.glob(os.path.join(manifest, "*.json")))
    else:
        data = json.load(open(manifest, encoding="utf-8"))
        paths = [s.get("path") or s.get("filepath") for s in data["samples"]]
    if extra:
        paths += sorted(glob.glob(os.path.join(extra, "*.json")))
    if limit:
        paths = paths[:limit]
    os.makedirs(svg_dir, exist_ok=True)
    rows = []
    print(f"{'File':<24}{'n':>4}{'maxN':>5}{'WA (mm2)':>14}{'Util %':>8}{'Time(s)':>9}{'MinDist':>11}  Checker")
    for path in paths:
        p = load_problem(path)
        r = solve_parallel(path, timeout, workers)
        tmp = os.path.join(svg_dir, os.path.basename(path).replace(".json", ".out.json"))
        write_output(r["out"], tmp)
        out_disk = json.load(open(tmp, encoding="utf-8"))
        ok, rep = check_solution(p, out_disk)
        write_svg(p, out_disk, tmp.replace(".out.json", ".svg"))
        st = stats(p, r["n"])
        md = rep.get("min_dist", float("inf"))
        md_s = f"{md:11.6f}" if math.isfinite(md) else f"{'inf':>11}"
        rows.append((st["WA"], st["util"], r["time"], ok))
        print(
            f"{os.path.basename(path):<24}{r['n']:>4}{p.max_n:>5}{st['WA']:>14.1f}{st['util'] * 100:>8.2f}"
            f"{r['time']:>9.1f}{md_s}  {'PASS' if ok else 'FAIL: ' + rep['msg']}",
            flush=True,
        )
    print(
        f"Trung bình util = {np.mean([r[1] for r in rows]) * 100:.2f}% | "
        f"TG TB = {np.mean([r[2] for r in rows]):.1f}s | PASS {sum(r[3] for r in rows)}/{len(rows)}"
    )


# ------------------------------------------------------------------ main & tương thích cờ cũ
def _convert_legacy_flags(argv):
    if not argv:
        return argv
    if "--sample" in argv:
        out = ["sample"]
        i = 0
        while i < len(argv):
            if argv[i] == "--sample" and i + 1 < len(argv):
                out.append(argv[i + 1]); i += 2
            else:
                out.append(argv[i]); i += 1
        return out
    if "--benchmark" in argv:
        out = ["bench"]
        i = 0
        while i < len(argv):
            if argv[i] == "--benchmark" and i + 1 < len(argv):
                out.append(argv[i + 1]); i += 2
            else:
                out.append(argv[i]); i += 1
        return out
    if argv[0] not in ("solve", "sample", "edge", "bench", "check", "svg", "-h", "--help"):
        return ["solve"] + argv
    return argv


def main():
    a = _convert_legacy_flags(sys.argv[1:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    def_w = max(1, min(4, os.cpu_count() or 1))

    s = sp.add_parser("solve")
    s.add_argument("inp"); s.add_argument("out")
    s.add_argument("--time", type=float, default=TIME_LIMIT_DEFAULT)
    s.add_argument("--workers", type=int, default=def_w)
    s.add_argument("--svg")
    s.add_argument("--verbose", action="store_true")

    s = sp.add_parser("sample")
    s.add_argument("dir"); s.add_argument("--k", type=int, default=15)
    s.add_argument("--seed", type=int, default=42)
    s.add_argument("--manifest", default="sample_manifest.json")

    s = sp.add_parser("edge")
    s.add_argument("dir", nargs="?", default="edge_tests")

    s = sp.add_parser("bench")
    s.add_argument("manifest"); s.add_argument("--timeout", type=float, default=20.0)
    s.add_argument("--workers", type=int, default=def_w)
    s.add_argument("--extra"); s.add_argument("--limit", type=int)

    s = sp.add_parser("check"); s.add_argument("inp"); s.add_argument("out")
    s = sp.add_parser("svg"); s.add_argument("inp"); s.add_argument("out"); s.add_argument("svg")

    args = ap.parse_args(a)
    if args.cmd == "solve":
        from nest_solver import solve_parallel
        p = load_problem(args.inp)
        r = solve_parallel(args.inp, args.time, args.workers, verbose=args.verbose)
        ok, rep = check_solution(p, r["out"])
        if not ok:
            print("CẢNH BÁO: Self-check FAIL (" + rep["msg"] + "), fallback về kết quả rỗng hợp lệ.", file=sys.stderr)
            r["out"] = {"placements": []}
            r["n"] = 0
            ok, rep = check_solution(p, r["out"])
        write_output(r["out"], args.out)
        if args.svg:
            write_svg(p, r["out"], args.svg)
        st = stats(p, r["n"])
        print(f"n={r['n']}/{p.max_n} WA={st['WA']:.2f} util={st['util'] * 100:.2f}% time={r['time']:.1f}s min_dist={rep['min_dist']:.6f}")
    elif args.cmd == "sample":
        sample_dataset(args.dir, args.k, seed=args.seed, manifest=args.manifest)
    elif args.cmd == "edge":
        gen_edge_tests(args.dir)
    elif args.cmd == "bench":
        bench(args.manifest, args.timeout, args.workers, args.extra, limit=args.limit)
    elif args.cmd == "check":
        p = load_problem(args.inp)
        ok, rep = check_solution(p, json.load(open(args.out, encoding="utf-8")))
        print("PASS" if ok else "FAIL", rep)
    elif args.cmd == "svg":
        write_svg(load_problem(args.inp), json.load(open(args.out, encoding="utf-8")), args.svg)


if __name__ == "__main__":
    main()
