#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轨道滞留物检测核心（可被服务/脚本直接调用）。

算法与 `poc_residual.py` 的 CLI 完全一致：
空轨参照 + SIFT 配准 + 局部对比度多尺度差分 + 连通域 + 多帧聚类确认。

服务端直接 import 本模块，避免打包成 EXE 后子进程路径失效。
"""
import os

import cv2
import numpy as np

# 默认 ROI：按图像宽高比例给出的梯形，覆盖轨道面中心带
DEFAULT_ROI = [(0.0996, 0.9992), (0.7093, 0.9992), (0.4543, 0.5942), (0.3136, 0.5942)]

# 现场默认多尺度：小尺度管远端小药盒，大尺度管近端大药盒
FIELD_SCALES = [8.0, 16.0, 32.0, 64.0]

DEFAULTS = {
    "align": "sift",
    "feature_ratio": 0.75,
    "ransac_px": 3.0,
    "nfeatures": 4000,
    "min_matches": 20,
    "min_inliers": 30,
    "sigma": 21.0,
    "eps": 3.0,
    "polarity": "dark",
    "threshold": None,
    "auto_threshold": True,
    "auto_k": 8.0,
    "auto_floor": 2.0,
    "morph": 5,
    "min_area": 100,
    "max_area_ratio": 0.2,
    "min_aspect": 0.1,
    "max_aspect": 10.0,
    "min_hits": 1,
    "match_radius": 40.0,
    # 绝对灰度差分通道：抓大面积、低纹理目标（如整包糖块）
    "abs_k": 6.0,
    "abs_floor": 40.0,
}


def imread_u(path):
    """支持中文路径的读取。"""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise IOError("无法读取图像: %s" % path)
    return img


def imwrite_u(path, img):
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise IOError("无法写入图像: %s" % path)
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
    if args["align"] == "none":
        return np.eye(3, dtype=np.float64), {"method": "none"}

    g1 = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    sift = cv2.SIFT_create(nfeatures=args["nfeatures"])
    k1, d1 = sift.detectAndCompute(g1, None)
    k2, d2 = sift.detectAndCompute(g2, None)
    if d1 is None or d2 is None or len(d1) == 0 or len(d2) == 0:
        return None, {"method": "sift", "error": "no descriptors"}

    matches = cv2.BFMatcher().knnMatch(d1, d2, k=2)
    good = []
    for pair in matches:
        # 画面被遮挡时 knnMatch 可能返回空列表或只有一个匹配，不能直接解包
        if len(pair) < 2:
            continue
        m, n = pair
        if m.distance < args["feature_ratio"] * n.distance:
            good.append(m)
    info = {"method": "sift", "matches": len(good), "inliers": 0}
    if len(good) < args["min_matches"]:
        info["error"] = "too few matches"
        return None, info

    src = np.float32([k1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([k2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    Hm, inl = cv2.findHomography(src, dst, cv2.RANSAC, args["ransac_px"])
    if Hm is None or inl is None:
        info["error"] = "homography failed"
        return None, info

    inl = inl.ravel().astype(bool)
    info["inliers"] = int(inl.sum())
    if info["inliers"] < args["min_inliers"]:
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


def robust_threshold(diff, roi_mask, k, floor):
    """用 ROI 内残差分布的鲁棒统计量估计阈值（迭代截尾，避免目标污染）。

    diff 是未截断的有符号残差；目标通常只占 ROI 很小一部分，median/MAD 对其不敏感。
    """
    vals = diff[roi_mask > 0].astype(np.float64)
    if vals.size == 0:
        return float(floor), {"median": 0.0, "mad": 0.0, "noise_sigma": 0.0,
                              "auto_k": k, "floor": floor}
    med = float(np.median(vals))
    sigma = 0.0
    for _ in range(3):
        mad = float(np.median(np.abs(vals - med)))
        sigma = 1.4826 * mad
        keep = np.abs(vals - med) <= 2.0 * sigma + 1e-9
        if keep.sum() < 0.3 * vals.size:
            break
        new_med = float(np.median(vals[keep]))
        if abs(new_med - med) < 1e-9:
            med = new_med
            break
        med = new_med
    thr = max(med + k * sigma, float(floor))
    return thr, {
        "median": round(med, 3),
        "mad": round(float(np.median(np.abs(vals - med))), 3),
        "noise_sigma": round(sigma, 3),
        "auto_k": k,
        "floor": floor,
    }


def annotate_scale(comps, ratio_maps, sigmas):
    """给每个候选框标注贡献最大的尺度。"""
    for c in comps:
        box = (slice(c["y"], c["y"] + c["h"]), slice(c["x"], c["x"] + c["w"]))
        best = max(range(len(sigmas)), key=lambda i: float(ratio_maps[i][box].mean()))
        c["scale"] = sigmas[best]


def detect_components(mask, roi_mask, args, peak_map):
    """形态学 + 连通域（输入已是二值候选掩膜），返回候选框列表。"""
    roi_px = int((roi_mask > 0).sum())
    m = (mask.astype(np.uint8)) * 255
    m[roi_mask == 0] = 0
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (args["morph"], args["morph"]))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)

    n, labels, stats, cents = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area < args["min_area"]:
            continue
        if args["max_area_ratio"] > 0 and area > args["max_area_ratio"] * roi_px:
            continue
        aspect = w / max(h, 1)
        if not (args["min_aspect"] <= aspect <= args["max_aspect"]):
            continue
        out.append({
            "x": x, "y": y, "w": w, "h": h, "area": area,
            "aspect": round(aspect, 2),
            "cx": round(float(cents[i][0]), 1), "cy": round(float(cents[i][1]), 1),
            "peak": round(float(peak_map[y:y + h, x:x + w].max()), 2),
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


def detect(ref_path, cur_paths, out_dir, roi=None, scales=None, multi_scale=True,
           verbose=True, **overrides):
    """执行一次检测，返回与 result.json 相同的 dict。

    ref_path: 空轨参照图路径
    cur_paths: 待检图路径列表（多帧）
    out_dir: 输出目录（result.json、*_boxes.png、*_heat.png）
    roi: 'x1,y1,...,x4,y4'，相对或像素坐标；None 用默认 ROI
    其余参数见 DEFAULTS，可通过关键字覆盖。
    """
    unknown = set(overrides) - set(DEFAULTS)
    if unknown:
        raise TypeError("未知参数: %s" % ", ".join(sorted(unknown)))
    args = dict(DEFAULTS)
    args.update(overrides)
    if not cur_paths:
        raise ValueError("至少需要一张待检图")
    if args["polarity"] not in ("dark", "bright", "both"):
        raise ValueError("polarity 只能是 dark / bright / both")
    min_hits = max(1, int(args["min_hits"]))
    args["min_hits"] = min_hits

    ref = imread_u(ref_path)
    H, W = ref.shape[:2]
    roi_poly = build_roi(roi, W, H)
    roi_mask = np.zeros((H, W), np.uint8)
    cv2.fillPoly(roi_mask, [roi_poly], 255)
    roi_px = int((roi_mask > 0).sum())

    if scales:
        sigmas = sorted({float(s) for s in scales})
    elif multi_scale:
        sigmas = list(FIELD_SCALES)
    else:
        sigmas = [float(args["sigma"])]
    threshold = args["threshold"]
    use_auto = bool(args["auto_threshold"] and threshold is None)
    fixed_thr = float(threshold) if threshold is not None else 2.0
    ref_gray = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    ref_lc = {
        s: local_contrast(ref_gray, s, args["eps"])
        for s in sigmas
    }
    os.makedirs(out_dir, exist_ok=True)

    per_frame, frame_reports = [], []
    for idx, path in enumerate(cur_paths):
        cur = imread_u(path)
        if cur.shape[:2] != (H, W):
            cur = cv2.resize(cur, (W, H))

        Hm, info = register(cur, ref, args)
        rep = {"file": os.path.basename(path), "align": info}
        if Hm is None:
            # 固定相机下，手指/异物遮挡可能让 SIFT 配准失败；
            # 退化为不平移继续做差分，避免整帧被跳过而漏报。
            info = dict(info)
            info["fallback"] = "identity"
            rep["align"] = info
            rep["fallback"] = True
            if verbose:
                print("[%d] %s: 配准失败 (%s)，按原图继续"
                      % (idx, rep["file"], info.get("error", "registration failed")))
            Hm = np.eye(3, dtype=np.float64)

        warped = cv2.warpPerspective(cur, Hm, (W, H))
        gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)

        ratio_maps, score_maps, scale_reports = [], [], []
        for s in sigmas:
            cur_lc = local_contrast(gray, s, args["eps"])
            if args["polarity"] == "dark":
                diff = ref_lc[s] - cur_lc
            elif args["polarity"] == "bright":
                diff = cur_lc - ref_lc[s]
            else:
                diff = np.abs(cur_lc - ref_lc[s])
            diff = cv2.GaussianBlur(diff.astype(np.float32), (5, 5), 0)
            diff[roi_mask == 0] = 0

            entry = {"sigma": s}
            if use_auto:
                thr, stats = robust_threshold(diff, roi_mask, args["auto_k"], args["auto_floor"])
                entry.update(stats)
            else:
                thr = fixed_thr
            score = np.clip(diff, 0, None)
            ratio = score / max(thr, 1e-6)
            entry.update({
                "threshold": round(float(thr), 2),
                "peak": round(float(score[roi_mask > 0].max()), 2),
            })
            ratio_maps.append(ratio)
            score_maps.append(score)
            scale_reports.append(entry)

        # 各尺度按自身阈值归一化后取最大，避免大/小目标互相妥协
        combined = np.max(np.stack(ratio_maps, axis=0), axis=0)
        peak_map = np.max(np.stack(score_maps, axis=0), axis=0)

        comps, _ = detect_components(combined > 1.0, roi_mask, args, peak_map)
        annotate_scale(comps, ratio_maps, sigmas)

        # 大面积高对比目标（如包装糖块）在局部对比度里可能只表现为弱边缘，
        # 补一条绝对灰度差分通道，避免整块物体被判成“无残留”。
        gross = cv2.GaussianBlur(
            cv2.absdiff(gray, ref_gray).astype(np.float32), (5, 5), 0)
        # 排除过曝/死黑区域：高光轻微移动会产生很大的绝对差，但不是目标
        sat = (((ref_gray >= 245) | (gray >= 245)) |
               ((ref_gray <= 8) | (gray <= 8))).astype(np.uint8)
        sat = cv2.dilate(sat, np.ones((9, 9), np.uint8))
        gross[sat > 0] = 0
        gross[roi_mask == 0] = 0
        gthr, gstats = robust_threshold(
            gross, roi_mask, args["abs_k"], args["abs_floor"])
        gargs = dict(args)
        gargs["min_area"] = max(300, int(args["min_area"]) * 3)
        gargs["morph"] = max(9, int(args["morph"]) * 2 + 1)
        gcomps, _ = detect_components(gross > gthr, roi_mask, gargs, gross)
        for c in gcomps:
            c["scale"] = "abs"
            c["kind"] = "abs"
        comps = comps + gcomps
        per_frame.append(comps)

        peak = float(peak_map[roi_mask > 0].max())
        rep.update({
            "candidates": len(comps),
            "peak": round(peak, 2),
            "scales": scale_reports,
            "gross_threshold": round(float(gthr), 2),
            "gross_candidates": len(gcomps),
            "top": comps[:3],
        })
        frame_reports.append(rep)
        if verbose:
            thr_str = ",".join("%g" % e["threshold"] for e in scale_reports)
            print("[%d] %s: 内点=%s 阈值=%s 峰值=%.2f 候选=%d" % (
                idx, rep["file"], info.get("inliers", 0), thr_str, peak, len(comps)))

        vis = warped.copy()
        cv2.polylines(vis, [roi_poly], True, (0, 255, 255), 2)
        for c in comps[:8]:
            cv2.rectangle(vis, (c["x"], c["y"]),
                          (c["x"] + c["w"], c["y"] + c["h"]), (0, 0, 255), 2)
            cv2.putText(vis, "%s@%s" % (c["area"], c["scale"]),
                        (c["x"], max(14, c["y"] - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        stem = os.path.splitext(os.path.basename(path))[0]
        imwrite_u(os.path.join(out_dir, "%s_boxes.png" % stem), vis)

        hm = cv2.applyColorMap(np.clip(combined / 3.0 * 255, 0, 255).astype(np.uint8),
                               cv2.COLORMAP_JET)
        hm[roi_mask == 0] = 0
        imwrite_u(os.path.join(out_dir, "%s_heat.png" % stem),
                  cv2.addWeighted(warped, 0.55, hm, 0.45, 0))

    clusters = cluster_hits(per_frame, args["match_radius"])
    confirmed = [c for c in clusters if c["hits"] >= min_hits]

    params = {
        "ref": ref_path,
        "cur": list(cur_paths),
        "out": out_dir,
        "roi": roi,
        "align": args["align"],
        "feature_ratio": args["feature_ratio"],
        "ransac_px": args["ransac_px"],
        "nfeatures": args["nfeatures"],
        "min_matches": args["min_matches"],
        "min_inliers": args["min_inliers"],
        "sigma": args["sigma"],
        "scales": sigmas,
        "multi_scale": bool(multi_scale),
        "eps": args["eps"],
        "polarity": args["polarity"],
        "threshold": threshold,
        "auto_threshold": bool(args["auto_threshold"]),
        "auto_k": args["auto_k"],
        "auto_floor": args["auto_floor"],
        "morph": args["morph"],
        "min_area": args["min_area"],
        "max_area_ratio": args["max_area_ratio"],
        "min_aspect": args["min_aspect"],
        "max_aspect": args["max_aspect"],
        "min_hits": min_hits,
        "match_radius": args["match_radius"],
        "abs_k": args["abs_k"],
        "abs_floor": args["abs_floor"],
    }
    return {
        "reference": os.path.basename(ref_path),
        "roi_px": roi_px,
        "params": params,
        "frames": frame_reports,
        "residuals": clusters,
        "confirmed": confirmed,
        "alarm": len(confirmed) > 0,
    }
