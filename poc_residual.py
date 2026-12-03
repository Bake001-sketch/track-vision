#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轨道滞留物检测 PoC（方案②空轨参照减除 + 方案③前景连通域判定）

用法示例：
  python poc_residual.py --ref empty.jpg --cur with_drug.jpg --out out
  python poc_residual.py --ref empty.jpg --cur f1.jpg f2.jpg f3.jpg --min-hits 2 --out out
  python poc_residual.py --ref empty.jpg --cur with.jpg --polarity both --threshold 2.5

依赖：opencv-python (pip install opencv-python)
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

# 默认 ROI：按图像宽高比例给出的梯形，覆盖轨道面中心带
DEFAULT_ROI = [(0.0996, 0.9992), (0.7093, 0.9992), (0.4543, 0.5942), (0.3136, 0.5942)]


def imread_u(path):
    """支持中文路径的读取。"""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise IOError(f"无法读取图像: {path}")
    return img


def imwrite_u(path, img):
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise IOError(f"无法写入图像: {path}")
    buf.tofile(path)


def build_roi(spec, W, H):
    """spec: None / 'x1,y1,...,x4,y4'（像素或 0~1 相对值）。"""
    if not spec:
        pts = [(x * W, y * H) for x, y in DEFAULT_ROI]
    else:
        vals = [float(v) for v in spec.split(",")]
        if len(vals) != 8:
            raise ValueError("--roi 需要 8 个数：x1,y1,x2,y2,x3,y3,x4,y4")
        if max(vals) <= 1.5:  # 视为相对坐标
            vals = [v * (W if i % 2 == 0 else H) for i, v in enumerate(vals)]
        pts = [(vals[i], vals[i + 1]) for i in range(0, 8, 2)]
    return np.array(pts, np.int32)


def register(cur, ref, args):
    """返回把 cur 对齐到 ref 的单应矩阵。"""
    if args.align == "none":
        return np.eye(3, dtype=np.float64), {"method": "none"}

    g1 = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    sift = cv2.SIFT_create(nfeatures=args.nfeatures)
    k1, d1 = sift.detectAndCompute(g1, None)
    k2, d2 = sift.detectAndCompute(g2, None)
    if d1 is None or d2 is None:
        return None, {"method": "sift", "error": "no descriptors"}

    matches = cv2.BFMatcher().knnMatch(d1, d2, k=2)
    good = [m for m, n in matches if m.distance < args.feature_ratio * n.distance]
    info = {"method": "sift", "matches": len(good), "inliers": 0}
    if len(good) < args.min_matches:
        info["error"] = "too few matches"
        return None, info

    src = np.float32([k1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([k2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    Hm, inl = cv2.findHomography(src, dst, cv2.RANSAC, args.ransac_px)
    if Hm is None or inl is None:
        info["error"] = "homography failed"
        return None, info

    inl = inl.ravel().astype(bool)
    info["inliers"] = int(inl.sum())
    if info["inliers"] < args.min_inliers:
        info["error"] = "too few inliers"
        return None, info
    pred = cv2.perspectiveTransform(src[inl], Hm).reshape(-1, 2)
    info["residual_px"] = float(
        np.mean(np.linalg.norm(pred - dst[inl].reshape(-1, 2), axis=1))
    )
    return Hm, info


def local_contrast(gray, sigma, eps):
    """局部对比度归一化：去掉光照/反光的低频分量。"""
    g = gray.astype(np.float32)
    d = g - cv2.GaussianBlur(g, (0, 0), sigma)
    scale = cv2.GaussianBlur(np.abs(d), (0, 0), sigma) + eps
    return d / scale


def detect_components(score, roi_mask, args):
    """阈值 + 形态学 + 连通域，返回候选框列表。"""
    roi_px = int((roi_mask > 0).sum())
    m = (score > args.threshold).astype(np.uint8) * 255
    m[roi_mask == 0] = 0
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (args.morph, args.morph))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)

    n, labels, stats, cents = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area < args.min_area:
            continue
        if args.max_area_ratio > 0 and area > args.max_area_ratio * roi_px:
            continue
        aspect = w / max(h, 1)
        if not (args.min_aspect <= aspect <= args.max_aspect):
            continue
        out.append({
            "x": x, "y": y, "w": w, "h": h, "area": area,
            "aspect": round(aspect, 2),
            "cx": round(float(cents[i][0]), 1), "cy": round(float(cents[i][1]), 1),
            "peak": round(float(score[y:y + h, x:x + w].max()), 2),
        })
    out.sort(key=lambda c: c["area"], reverse=True)
    return out, m


def cluster_hits(per_frame, radius):
    """把多帧检测到的框按中心距离聚成簇，统计每个簇出现的帧数。"""
    clusters = []
    for fi, comps in enumerate(per_frame):
        for c in comps:
            placed = False
            for cl in clusters:
                if ((cl["cx"] - c["cx"]) ** 2 + (cl["cy"] - c["cy"]) ** 2) ** 0.5 <= radius:
                    cl["frames"].add(fi)
                    if c["area"] > cl["area"]:
                        cl.update(cx=c["cx"], cy=c["cy"], area=c["area"],
                                  x=c["x"], y=c["y"], w=c["w"], h=c["h"], peak=c["peak"])
                    placed = True
                    break
            if not placed:
                clusters.append({
                    "cx": c["cx"], "cy": c["cy"], "area": c["area"],
                    "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"], "peak": c["peak"],
                    "frames": {fi},
                })
    res = []
    for cl in clusters:
        res.append({
            "cx": cl["cx"], "cy": cl["cy"], "area": cl["area"],
            "x": cl["x"], "y": cl["y"], "w": cl["w"], "h": cl["h"], "peak": cl["peak"],
            "hits": len(cl["frames"]), "frame_idx": sorted(cl["frames"]),
        })
    res.sort(key=lambda c: (c["hits"], c["area"]), reverse=True)
    return res


def main():
    ap = argparse.ArgumentParser(description="轨道滞留物检测 PoC")
    ap.add_argument("--ref", required=True, help="空轨参照图")
    ap.add_argument("--cur", required=True, nargs="+", help="待检测图，可多张（多帧）")
    ap.add_argument("--out", default="poc_out", help="输出目录")
    ap.add_argument("--roi", default=None, help="梯形 ROI：x1,y1,...,x4,y4（像素或 0~1）")

    ap.add_argument("--align", choices=["sift", "none"], default="sift")
    ap.add_argument("--feature-ratio", type=float, default=0.75)
    ap.add_argument("--ransac-px", type=float, default=3.0)
    ap.add_argument("--nfeatures", type=int, default=4000)
    ap.add_argument("--min-matches", type=int, default=20)
    ap.add_argument("--min-inliers", type=int, default=30)

    ap.add_argument("--sigma", type=float, default=21.0, help="局部背景尺度，越小越敏感于小目标")
    ap.add_argument("--eps", type=float, default=3.0)
    ap.add_argument("--polarity", choices=["dark", "bright", "both"], default="dark")
    ap.add_argument("--threshold", type=float, default=2.0, help="归一化响应阈值")
    ap.add_argument("--morph", type=int, default=7, help="形态学核尺寸（奇数）")

    ap.add_argument("--min-area", type=int, default=120, help="最小连通域面积(px)")
    ap.add_argument("--max-area-ratio", type=float, default=0.2, help="最大面积占 ROI 比例")
    ap.add_argument("--min-aspect", type=float, default=0.1)
    ap.add_argument("--max-aspect", type=float, default=10.0)

    ap.add_argument("--min-hits", type=int, default=1, help="多帧确认所需命中的帧数")
    ap.add_argument("--match-radius", type=float, default=40.0, help="多帧聚类中心距离(px)")
    args = ap.parse_args()

    ref = imread_u(args.ref)
    H, W = ref.shape[:2]
    roi_poly = build_roi(args.roi, W, H)
    roi_mask = np.zeros((H, W), np.uint8)
    cv2.fillPoly(roi_mask, [roi_poly], 255)
    roi_px = int((roi_mask > 0).sum())

    ref_lc = local_contrast(cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY), args.sigma, args.eps)
    os.makedirs(args.out, exist_ok=True)

    per_frame, frame_reports = [], []
    for idx, path in enumerate(args.cur):
        cur = imread_u(path)
        if cur.shape[:2] != (H, W):
            cur = cv2.resize(cur, (W, H))

        Hm, info = register(cur, ref, args)
        rep = {"file": os.path.basename(path), "align": info}
        if Hm is None:
            rep["error"] = info.get("error", "registration failed")
            frame_reports.append(rep)
            per_frame.append([])
            print(f"[{idx}] {rep['file']}: 配准失败 ({rep['error']})")
            continue

        warped = cv2.warpPerspective(cur, Hm, (W, H))
        cur_lc = local_contrast(cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY), args.sigma, args.eps)

        if args.polarity == "dark":
            score = np.clip(ref_lc - cur_lc, 0, None)
        elif args.polarity == "bright":
            score = np.clip(cur_lc - ref_lc, 0, None)
        else:
            score = np.abs(cur_lc - ref_lc)
        score = cv2.GaussianBlur(score, (5, 5), 0)
        score[roi_mask == 0] = 0

        comps, mask = detect_components(score, roi_mask, args)
        per_frame.append(comps)

        peak = float(score[roi_mask > 0].max())
        rep.update({
            "candidates": len(comps),
            "peak": round(peak, 2),
            "top": comps[:3],
        })
        frame_reports.append(rep)
        print(f"[{idx}] {rep['file']}: 内点={info.get('inliers', 0)} "
              f"峰値={peak:.2f} 候选={len(comps)}")

        vis = warped.copy()
        cv2.polylines(vis, [roi_poly], True, (0, 255, 255), 2)
        for c in comps[:8]:
            cv2.rectangle(vis, (c["x"], c["y"]), (c["x"] + c["w"], c["y"] + c["h"]), (0, 0, 255), 2)
            cv2.putText(vis, str(c["area"]), (c["x"], max(14, c["y"] - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        stem = os.path.splitext(os.path.basename(path))[0]
        imwrite_u(os.path.join(args.out, f"{stem}_boxes.png"), vis)

        hm = cv2.applyColorMap(np.clip(score / max(args.threshold * 3, 1e-6) * 255, 0, 255).astype(np.uint8),
                               cv2.COLORMAP_JET)
        hm[roi_mask == 0] = 0
        imwrite_u(os.path.join(args.out, f"{stem}_heat.png"), cv2.addWeighted(warped, 0.55, hm, 0.45, 0))

    clusters = cluster_hits(per_frame, args.match_radius)
    confirmed = [c for c in clusters if c["hits"] >= args.min_hits]
    alarm = len(confirmed) > 0

    result = {
        "reference": os.path.basename(args.ref),
        "roi_px": roi_px,
        "params": vars(args),
        "frames": frame_reports,
        "residuals": clusters,
        "confirmed": confirmed,
        "alarm": alarm,
    }
    with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("\n=== 结果 ===")
    print(f"确认残留: {'是' if alarm else '否'}（需命中 {args.min_hits} 帧）")
    for c in confirmed[:5]:
        print(f"  中心=({c['cx']:.0f},{c['cy']:.0f}) 面积={c['area']} "
              f"尺寸={c['w']}x{c['h']} 命中帧={c['hits']}")
    print(f"输出目录: {os.path.abspath(args.out)}")
    return 0 if not alarm else 2


if __name__ == "__main__":
    sys.exit(main())
