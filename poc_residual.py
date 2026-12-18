#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轨道滞留物检测 CLI（核心算法见 detect_core.py）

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

from detect_core import detect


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

    ap.add_argument("--sigma", type=float, default=21.0,
                    help="单尺度局部背景尺度（配合 --no-multi-scale 使用）")
    ap.add_argument("--scales", type=float, nargs="+", default=None,
                    help="显式指定多尺度 sigma（如 8 16 32 64），覆盖默认尺度")
    ap.add_argument("--multi-scale", dest="multi_scale", action="store_true", default=True,
                    help="默认开启：按 8/16/32/64 多尺度检测")
    ap.add_argument("--no-multi-scale", dest="multi_scale", action="store_false",
                    help="关闭多尺度，只用 --sigma 单尺度（复现旧结果时使用）")
    ap.add_argument("--eps", type=float, default=3.0)
    ap.add_argument("--polarity", choices=["dark", "bright", "both"], default="dark")
    ap.add_argument("--threshold", type=float, default=None,
                    help="固定阈值；显式指定后关闭自动阈值，默认 2.0")
    ap.add_argument("--auto-threshold", dest="auto_threshold", action="store_true", default=True,
                    help="默认开启：按每帧残差噪声自动定阈值")
    ap.add_argument("--no-auto-threshold", dest="auto_threshold", action="store_false",
                    help="关闭自动阈值，改用 --threshold（默认 2.0）")
    ap.add_argument("--auto-k", type=float, default=8.0,
                    help="自动阈值 = median + k*噪声sigma；本批数据实测 k=8 最稳")
    ap.add_argument("--auto-floor", type=float, default=2.0,
                    help="自动阈值下限；低于 2.0 会在 G7 等场景引入误报")
    ap.add_argument("--morph", type=int, default=5, help="形态学核尺寸（奇数）")

    ap.add_argument("--min-area", type=int, default=100,
                    help="最小连通域面积(px)；远端小药盒需要 100 左右")
    ap.add_argument("--max-area-ratio", type=float, default=0.2, help="最大面积占 ROI 比例")
    ap.add_argument("--min-aspect", type=float, default=0.1)
    ap.add_argument("--max-aspect", type=float, default=10.0)

    ap.add_argument("--min-hits", type=int, default=1, help="多帧确认所需命中的帧数")
    ap.add_argument("--match-radius", type=float, default=40.0, help="多帧聚类中心距离(px)")
    args = ap.parse_args()

    result = detect(
        args.ref, args.cur, args.out, roi=args.roi,
        scales=args.scales, multi_scale=args.multi_scale,
        align=args.align, feature_ratio=args.feature_ratio,
        ransac_px=args.ransac_px, nfeatures=args.nfeatures,
        min_matches=args.min_matches, min_inliers=args.min_inliers,
        sigma=args.sigma, eps=args.eps, polarity=args.polarity,
        threshold=args.threshold, auto_threshold=args.auto_threshold,
        auto_k=args.auto_k, auto_floor=args.auto_floor, morph=args.morph,
        min_area=args.min_area, max_area_ratio=args.max_area_ratio,
        min_aspect=args.min_aspect, max_aspect=args.max_aspect,
        min_hits=args.min_hits, match_radius=args.match_radius,
    )

    with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("\n=== 结果 ===")
    print("确认残留: %s（需命中 %d 帧）" % ("是" if result["alarm"] else "否",
                                           result["params"]["min_hits"]))
    for c in result["confirmed"][:5]:
        print("  中心=(%.0f,%.0f) 面积=%s 尺寸=%sx%s 命中帧=%s" % (
            c["cx"], c["cy"], c["area"], c["w"], c["h"], c["hits"]))
    print("输出目录: %s" % os.path.abspath(args.out))
    return 0 if not result["alarm"] else 2


if __name__ == "__main__":
    sys.exit(main())
