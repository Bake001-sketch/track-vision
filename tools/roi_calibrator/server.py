#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轨道现场验证工具本地服务：ROI 标定 + 虚拟/真实相机 + 检测 + 历史记录。

只用标准库启动 HTTP 服务；检测直接调用仓库根目录的 detect_core.py。
资源（页面/默认 ROI）与数据（ROI 副本、会话、输出）分离，便于打包成 EXE。

用法：
    python server.py
    python server.py --open          # 打开 ROI 标定页
    python server.py --open-field    # 打开现场操作台
    python server.py --data-dir D:\\RailData

页面：
    http://127.0.0.1:8765/            ROI 标定
    http://127.0.0.1:8765/field.html  现场操作台（操作/历史/工程）
"""
import argparse
import base64
import csv
import shutil
import io
import json
import mimetypes
import os
import shutil
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # PyInstaller one-folder：_MEIPASS 下是只读资源
    RESOURCE_DIR = os.path.join(sys._MEIPASS, "tools", "roi_calibrator")
    REPO_ROOT = sys._MEIPASS
else:
    TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_DIR = TOOL_DIR
    REPO_ROOT = os.path.dirname(os.path.dirname(TOOL_DIR))

for _p in (RESOURCE_DIR, REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from camera import CameraManager  # noqa: E402
from detect_core import detect as core_detect, imread_u as core_imread  # noqa: E402

GROUPS = ("1", "2", "3", "4", "5", "6", "7")
APP_NAME = "RailResidualTool"
APP_BUILD = 5
MAX_BODY = 4 * 1024 * 1024
SAMPLE_MAX_BODY = 64 * 1024 * 1024
SAMPLE_MAX_IMAGE = 8 * 1024 * 1024
SAMPLE_MAX_CURS = 10
DEFAULT_BURST_FRAMES = 3
DEFAULT_BURST_INTERVAL = 0.2
DEFAULT_CONFIRM_HITS = 2
DEFAULT_DETECT_PARAMS = {
    "polarity": "dark",
    "min_hits": DEFAULT_CONFIRM_HITS,
    "burst_frames": DEFAULT_BURST_FRAMES,
    "burst_interval": DEFAULT_BURST_INTERVAL,
    "scales": [8.0, 16.0, 32.0, 64.0],
    "auto_k": 8.0,
    "auto_floor": 2.0,
    "min_area": 100,
    "morph": 5,
    "max_area_ratio": 0.2,
    "match_radius": 40.0,
    "abs_k": 6.0,
    "abs_floor": 40.0,
}
HISTORY_LIMIT = 50
HISTORY_MAX = 500


def default_data_root():
    """数据默认放在应用内部：EXE 为可执行文件旁的 data/，开发态为仓库根目录。"""
    env = os.environ.get("RAIL_FIELD_DATA")
    if env:
        return os.path.abspath(env)
    if FROZEN:
        return os.path.join(os.path.dirname(sys.executable), "data")
    return REPO_ROOT


def legacy_data_root():
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "RailResidualTool") if base else None


def dir_writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except Exception:
        return False


def migrate_legacy_data():
    """EXE 首次升级时，把旧的 LOCALAPPDATA 数据搬到应用目录。"""
    if not FROZEN:
        return
    legacy = legacy_data_root()
    if not legacy or not os.path.isdir(legacy):
        return
    if os.path.abspath(legacy) == os.path.abspath(DATA_ROOT):
        return
    if os.path.isdir(os.path.join(DATA_ROOT, "outputs")) or \
            os.path.exists(os.path.join(DATA_ROOT, "roi_per_group.json")):
        return
    try:
        shutil.copytree(legacy, DATA_ROOT, dirs_exist_ok=True)
        print("已迁移旧数据：%s -> %s" % (legacy, DATA_ROOT))
    except Exception as exc:
        print("旧数据迁移失败（忽略）：%s" % exc)


DATA_ROOT = default_data_root()
# 开发态 ROI 仍放在工具目录（与已有标定流程一致）；EXE/指定数据目录时放数据目录
ROI_PATH = os.path.join(DATA_ROOT if FROZEN else RESOURCE_DIR, "roi_per_group.json")
BACKUP_PATH = ROI_PATH + ".bak"
OUTPUTS_ROOT = os.path.join(DATA_ROOT, "outputs")
SESSIONS_DIR = os.path.join(OUTPUTS_ROOT, "field_sessions")

CAMERA = None
SESSION_LOCK = threading.RLock()
ROI_LOCK = threading.RLock()
DETECT_PARAMS_LOCK = threading.RLock()
DETECT_PARAMS_PATH = None
SESSION = {
    "id": None, "dir": None, "group": None, "source": "virtual",
    "ref": None, "curs": [], "created_at": None, "detect": None,
}


def samples_base():
    """虚拟相机样例图所在目录（数据目录优先，其次打包资源/仓库）。"""
    for base in (DATA_ROOT, REPO_ROOT, RESOURCE_DIR):
        if os.path.isdir(os.path.join(base, "视觉识别")):
            return base
    return DATA_ROOT


def seed_roi():
    """首次运行时把随包的默认 ROI 复制到数据目录。"""
    if os.path.exists(ROI_PATH):
        return
    src = os.path.join(RESOURCE_DIR, "roi_per_group.json")
    if os.path.isfile(src):
        os.makedirs(os.path.dirname(ROI_PATH), exist_ok=True)
        shutil.copy2(src, ROI_PATH)


def configure(data_root=None, webcam_index=0):
    global DATA_ROOT, ROI_PATH, BACKUP_PATH, OUTPUTS_ROOT, SESSIONS_DIR, CAMERA
    global DETECT_PARAMS_PATH
    if data_root:
        DATA_ROOT = os.path.abspath(data_root)
    elif FROZEN:
        DATA_ROOT = default_data_root()
        if not dir_writable(DATA_ROOT):
            fallback = legacy_data_root()
            print("应用目录不可写，数据改存：%s" % fallback)
            DATA_ROOT = fallback
    migrate_legacy_data()
    # 开发态默认沿用工具目录里的 ROI；打包/显式数据目录时随数据走
    roi_root = DATA_ROOT if (FROZEN or data_root) else RESOURCE_DIR
    ROI_PATH = os.path.join(roi_root, "roi_per_group.json")
    BACKUP_PATH = ROI_PATH + ".bak"
    DETECT_PARAMS_PATH = os.path.join(roi_root, "detect_params.json")
    OUTPUTS_ROOT = os.path.join(DATA_ROOT, "outputs")
    SESSIONS_DIR = os.path.join(OUTPUTS_ROOT, "field_sessions")
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    seed_roi()
    if CAMERA is None:
        CAMERA = CameraManager(samples_base(), GROUPS, webcam_index=webcam_index)
    else:
        CAMERA.repo_root = samples_base()
        CAMERA.webcam_index = webcam_index


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------- ROI ----------------
def normalize_roi(raw, label="roi"):
    if not isinstance(raw, str):
        raise ValueError("%s 必须是字符串" % label)
    try:
        vals = [float(v) for v in raw.split(",")]
    except ValueError:
        raise ValueError("%s 不是数字" % label)
    if len(vals) != 8:
        raise ValueError("%s 需要 8 个数" % label)
    if any(v < 0.0 or v > 1.0 for v in vals):
        raise ValueError("%s 的坐标必须在 0~1" % label)
    return ",".join("%.6f" % v for v in vals)


def roi_payload(obj):
    """解析 POST /api/roi：完整 roi_map 或单组 {group, roi}。

    返回 (updates, metas)：updates 是 {组: 归一化 ROI 字符串}。
    """
    if not isinstance(obj, dict):
        raise ValueError("payload 必须是 JSON 对象")
    updates, metas = {}, {}
    if obj.get("group") is not None:
        g = str(obj["group"])
        if g not in GROUPS:
            raise ValueError("未知组: %s" % g)
        if "roi" not in obj:
            raise ValueError("缺少 roi")
        updates[g] = normalize_roi(obj.get("roi"), "roi")
        metas[g] = {
            "image_size": obj.get("image_size"),
            "calibrated_by": obj.get("calibrated_by"),
        }
        return updates, metas
    roi_map = obj.get("roi_map")
    if not isinstance(roi_map, dict):
        raise ValueError("缺少 roi_map")
    meta_map = obj.get("groups") if isinstance(obj.get("groups"), dict) else {}
    for g, raw in roi_map.items():
        g = str(g)
        if g not in GROUPS:
            continue
        updates[g] = normalize_roi(raw, "roi_map[%s]" % g)
        meta = meta_map.get(g)
        if isinstance(meta, dict):
            metas[g] = {
                "image_size": meta.get("image_size"),
                "calibrated_by": meta.get("calibrated_by"),
            }
    if not updates:
        raise ValueError("没有可保存的 ROI")
    return updates, metas


def _clean_image_size(size):
    if isinstance(size, (list, tuple)) and len(size) == 2:
        try:
            w, h = int(size[0]), int(size[1])
            if w > 0 and h > 0:
                return [w, h]
        except (TypeError, ValueError):
            pass
    return None


def save_roi(obj):
    """按组合并保存 ROI，保留未提交的组，原子写入并备份。"""
    updates, metas = roi_payload(obj)
    single = isinstance(obj, dict) and obj.get("group") is not None
    with ROI_LOCK:
        current = {}
        if os.path.exists(ROI_PATH):
            try:
                current = load_json(ROI_PATH)
            except Exception:
                current = {}
        if not isinstance(current, dict):
            current = {}
        roi_map = current.get("roi_map")
        if not isinstance(roi_map, dict):
            roi_map = {}
        groups_meta = current.get("groups")
        if not isinstance(groups_meta, dict):
            groups_meta = {}
        now = now_iso()
        for g, roi in updates.items():
            old_roi = roi_map.get(g)
            changed = (old_roi is None or old_roi != roi)
            roi_map[g] = roi
            vals = [float(v) for v in roi.split(",")]
            meta = groups_meta.get(g)
            if not isinstance(meta, dict):
                meta = {}
            meta["roi"] = roi
            meta["points"] = [[vals[i], vals[i + 1]] for i in range(0, 8, 2)]
            # 样本页会整表提交；未改动的组保留原标定来源，避免把现场标定误标成 sample
            if single or changed:
                provided = metas.get(g) or {}
                size = _clean_image_size(provided.get("image_size"))
                if size:
                    meta["image_size"] = size
                by = provided.get("calibrated_by")
                if by in ("engineering", "sample"):
                    meta["calibrated_by"] = by
                meta["calibrated_at"] = provided.get("calibrated_at") or now
            groups_meta[g] = meta
        current["tool"] = "roi_calibrator"
        current["version"] = 2
        current["saved_at"] = now
        current["saved_by"] = "tools/roi_calibrator/server.py"
        current["roi_map"] = roi_map
        current["groups"] = groups_meta
        if os.path.exists(ROI_PATH):
            try:
                shutil.copy2(ROI_PATH, BACKUP_PATH)
            except Exception:
                pass
        os.makedirs(os.path.dirname(ROI_PATH), exist_ok=True)
        tmp = "%s.tmp.%d.%d" % (ROI_PATH, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ROI_PATH)
        return {
            "ok": True, "saved_at": now, "path": ROI_PATH,
            "backup": BACKUP_PATH if os.path.exists(BACKUP_PATH) else None,
            "roi_map": roi_map, "groups": groups_meta,
        }


def roi_meta(group):
    if not os.path.exists(ROI_PATH):
        return {}
    try:
        obj = load_json(ROI_PATH)
    except Exception:
        return {}
    meta = (obj.get("groups") or {}).get(str(group))
    return meta if isinstance(meta, dict) else {}


def roi_status():
    """按组返回 ROI 就绪情况与标定来源。"""
    groups = {g: {"ready": False} for g in GROUPS}
    if not os.path.exists(ROI_PATH):
        return {"ready": False, "saved_at": None, "groups": groups}
    try:
        obj = load_json(ROI_PATH)
    except Exception as exc:
        return {"ready": False, "saved_at": None, "error": str(exc),
                "groups": groups}
    roi_map = obj.get("roi_map") or {}
    meta_map = obj.get("groups") or {}
    for g in GROUPS:
        roi = roi_map.get(g)
        if not roi:
            continue
        meta = meta_map.get(g) if isinstance(meta_map, dict) else {}
        if not isinstance(meta, dict):
            meta = {}
        groups[g] = {
            "ready": True,
            "calibrated_by": meta.get("calibrated_by") or "unknown",
            "calibrated_at": meta.get("calibrated_at"),
            "image_size": _clean_image_size(meta.get("image_size")),
        }
    return {
        "ready": any(v.get("ready") for v in groups.values()),
        "saved_at": obj.get("saved_at") or obj.get("generated_at"),
        "groups": groups,
    }


def roi_warnings(group, ref_path=None):
    """现场任务启动时的 ROI 质量提示（不阻断）。"""
    warnings = []
    meta = roi_meta(group)
    by = meta.get("calibrated_by")
    if by != "engineering":
        warnings.append("ROI 还没有用现场画面复核，建议到工程设置重新标定")
    size = _clean_image_size(meta.get("image_size"))
    if size and ref_path:
        try:
            h, w = core_imread(ref_path).shape[:2]
            ref_ratio = float(w) / max(1, h)
            roi_ratio = float(size[0]) / max(1, float(size[1]))
            if abs(ref_ratio - roi_ratio) / max(1e-6, roi_ratio) > 0.02:
                warnings.append(
                    "ROI 标定画面 %dx%d 与当前空轨 %dx%d 比例不一致，请复核"
                    % (size[0], size[1], w, h))
        except Exception:
            pass
    return warnings



def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------- 检测参数 ----------------
def _num_field(obj, key, lo, hi):
    if key not in obj:
        return None
    try:
        v = float(obj[key])
    except (TypeError, ValueError):
        raise ValueError("%s 必须是数字" % key)
    if not (lo <= v <= hi):
        raise ValueError("%s 必须在 %g ~ %g 之间" % (key, lo, hi))
    return v


def normalize_detect_params(obj, base=None):
    """校验检测参数；未提供的字段沿用 base（默认采用出厂值）。"""
    if isinstance(obj, dict) and isinstance(obj.get("params"), dict):
        obj = obj["params"]
    if not isinstance(obj, dict):
        raise ValueError("params 必须是 JSON 对象")
    out = dict(base or DEFAULT_DETECT_PARAMS)

    polarity = obj.get("polarity", out["polarity"])
    if polarity not in ("dark", "bright", "both"):
        raise ValueError("polarity 只能是 dark / bright / both")
    out["polarity"] = polarity

    fields = (
        ("min_hits", 1, 9, int), ("burst_frames", 1, 9, int),
        ("burst_interval", 0.0, 5.0, float),
        ("auto_k", 1.0, 30.0, float), ("auto_floor", 0.0, 100.0, float),
        ("min_area", 10, 50000, int), ("morph", 3, 31, int),
        ("max_area_ratio", 0.01, 1.0, float), ("match_radius", 1.0, 500.0, float),
        ("abs_k", 1.0, 30.0, float), ("abs_floor", 0.0, 120.0, float),
    )
    for key, lo, hi, kind in fields:
        v = _num_field(obj, key, lo, hi)
        if v is None:
            continue
        if kind is int:
            v = int(round(v))
            if key == "morph" and v % 2 == 0:
                v += 1
        out[key] = v

    if "scales" in obj:
        raw = obj["scales"]
        if isinstance(raw, str):
            parts = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
        elif isinstance(raw, (list, tuple)):
            parts = list(raw)
        else:
            raise ValueError("scales 必须是数组或逗号分隔字符串")
        if not parts:
            raise ValueError("scales 不能为空")
        if len(parts) > 6:
            raise ValueError("scales 最多 6 个尺度")
        vals = []
        for p in parts:
            try:
                v = float(p)
            except (TypeError, ValueError):
                raise ValueError("scales 里的值必须是数字")
            if not (2.0 <= v <= 256.0):
                raise ValueError("scales 每个值必须在 2 ~ 256 之间")
            vals.append(round(v, 1))
        out["scales"] = sorted(set(vals))
    return out


def load_detect_params():
    if DETECT_PARAMS_PATH and os.path.exists(DETECT_PARAMS_PATH):
        try:
            obj = load_json(DETECT_PARAMS_PATH)
            return normalize_detect_params(
                obj.get("params") if isinstance(obj, dict) else obj)
        except Exception:
            pass
    return dict(DEFAULT_DETECT_PARAMS)


def save_detect_params(obj):
    with DETECT_PARAMS_LOCK:
        params = normalize_detect_params(obj, load_detect_params())
        payload = {"params": params, "saved_at": now_iso()}
        os.makedirs(os.path.dirname(DETECT_PARAMS_PATH), exist_ok=True)
        tmp = "%s.tmp.%s.%s" % (DETECT_PARAMS_PATH, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DETECT_PARAMS_PATH)
    return params


def roi_for(group):
    if not os.path.exists(ROI_PATH):
        raise RuntimeError("项目里还没有 roi_per_group.json，请先在标定页保存")
    roi = (load_json(ROI_PATH).get("roi_map") or {}).get(str(group))
    if not roi:
        raise RuntimeError("还没有保存 ROI，请先在工程设置或样本测试中完成标定")
    return roi


# ---------------- 会话 ----------------
def outputs_url(abs_path):
    if not abs_path:
        return None
    rel = os.path.relpath(abs_path, OUTPUTS_ROOT).replace("\\", "/")
    return "/outputs/" + quote(rel, safe="/")


def session_public():
    with SESSION_LOCK:
        return {
            "id": SESSION["id"],
            "group": SESSION["group"],
            "source": SESSION["source"],
            "ref": SESSION["ref"],
            "curs": list(SESSION["curs"]),
            "created_at": SESSION["created_at"],
            "dir_url": outputs_url(SESSION["dir"]) if SESSION["dir"] else None,
            "detect": SESSION["detect"],
            "phase": task_phase_locked(),
        }


def task_phase_locked():
    if SESSION["detect"]:
        return "result"
    if SESSION["ref"]:
        return "running"
    return "idle"


def write_session_locked():
    if not SESSION["dir"]:
        return
    data = {
        "id": SESSION["id"],
        "group": SESSION["group"],
        "source": SESSION["source"],
        "created_at": SESSION["created_at"],
        "ref": SESSION["ref"],
        "curs": list(SESSION["curs"]),
        "detect": SESSION["detect"],
    }
    path = os.path.join(SESSION["dir"], "session.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def new_session(group):
    group = str(group or CAMERA.status()["group"])
    if group not in GROUPS:
        raise ValueError("未知组: %s" % group)
    sid = datetime.now().strftime("%Y%m%d_%H%M%S") + "_g" + group
    d = os.path.join(SESSIONS_DIR, sid)
    suffix = 1
    while os.path.exists(d):
        suffix += 1
        d = os.path.join(SESSIONS_DIR, sid + "_%d" % suffix)
        sid = os.path.basename(d)
    os.makedirs(d, exist_ok=True)
    with SESSION_LOCK:
        SESSION.update({
            "id": sid, "dir": d, "group": group,
            "source": CAMERA.mode,
            "ref": None, "curs": [], "detect": None,
            "created_at": now_iso(),
        })
        write_session_locked()
    return session_public()


def capture(role):
    role = "ref" if role == "ref" else "cur"
    with SESSION_LOCK:
        d = SESSION["dir"]
    if not d:
        raise RuntimeError("请先开始任务")
    CAMERA.select(auto=False)
    data, mime, name, group, index = CAMERA.frame_bytes(
        advance=False, wait_new=(CAMERA.mode == "webcam"))
    ext = ".png" if mime == "image/png" else ".jpg"
    with SESSION_LOCK:
        if role == "ref":
            fn = "ref" + ext
            SESSION["ref"] = fn
            SESSION["curs"] = []
            SESSION["detect"] = None
        else:
            fn = "cur_%02d%s" % (len(SESSION["curs"]) + 1, ext)
            SESSION["curs"].append(fn)
        SESSION["source"] = CAMERA.mode
        with open(os.path.join(d, fn), "wb") as f:
            f.write(data)
        write_session_locked()
        info = session_public()
    info["captured"] = {"role": role, "file": fn, "source": name,
                        "group": group, "index": index}
    return info


def capture_burst(count=DEFAULT_BURST_FRAMES, interval=DEFAULT_BURST_INTERVAL):
    try:
        count = max(1, min(9, int(count)))
    except (TypeError, ValueError):
        count = DEFAULT_BURST_FRAMES
    try:
        interval = max(0.0, min(2.0, float(interval)))
    except (TypeError, ValueError):
        interval = DEFAULT_BURST_INTERVAL
    info = None
    for i in range(count):
        info = capture("cur")
        if i < count - 1:
            # 虚拟相机逐帧取不同样例；真实相机靠时间间隔取不同画面
            if CAMERA.mode == "virtual":
                CAMERA.step()
            time.sleep(interval)
    return info


def run_core(ref_path, cur_paths, det_dir, roi, polarity, min_hits, params=None):
    """统一的检测调用与可视化图片 URL 组装。"""
    if os.path.isdir(det_dir):
        shutil.rmtree(det_dir)
    p = dict(load_detect_params())
    if isinstance(params, dict):
        p.update(params)
    started = time.perf_counter()
    res = core_detect(
        ref_path, cur_paths, det_dir,
        roi=roi, scales=p["scales"], polarity=polarity, min_hits=min_hits,
        verbose=False,
        auto_k=p["auto_k"], auto_floor=p["auto_floor"],
        min_area=p["min_area"], morph=p["morph"],
        max_area_ratio=p["max_area_ratio"], match_radius=p["match_radius"],
        abs_k=p["abs_k"], abs_floor=p["abs_floor"],
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    images = []
    for f in res.get("frames", []):
        stem = os.path.splitext(f["file"])[0]
        boxes = os.path.join(det_dir, stem + "_boxes.png")
        heat = os.path.join(det_dir, stem + "_heat.png")
        images.append({
            "file": f["file"],
            "boxes_url": outputs_url(boxes) if os.path.isfile(boxes) else None,
            "heat_url": outputs_url(heat) if os.path.isfile(heat) else None,
        })
    return res, elapsed_ms, images


def run_detection(min_hits=DEFAULT_CONFIRM_HITS, polarity="dark"):
    try:
        min_hits = max(1, int(min_hits))
    except (TypeError, ValueError):
        min_hits = 1
    if polarity not in ("dark", "bright", "both"):
        polarity = "dark"
    with SESSION_LOCK:
        d = SESSION["dir"]
        ref = SESSION["ref"]
        curs = list(SESSION["curs"])
        group = SESSION["group"]
    if not d:
        raise RuntimeError("请先开始任务")
    if not ref:
        raise RuntimeError("还没有拍空轨参照")
    if not curs:
        raise RuntimeError("还没有拍出药后的待检帧")
    roi = roi_for(group)

    det_dir = os.path.join(d, "detect")
    res, elapsed_ms, images = run_core(
        os.path.join(d, ref), [os.path.join(d, c) for c in curs],
        det_dir, roi, polarity, min_hits)

    payload = {
        "ok": True,
        "alarm": bool(res.get("alarm")),
        "confirmed": res.get("confirmed", []),
        "residuals": res.get("residuals", []),
        "frames": res.get("frames", []),
        "roi": roi,
        "roi_px": res.get("roi_px"),
        "roi_calibrated_by": roi_meta(group).get("calibrated_by") or "unknown",
        "params": res.get("params"),
        "min_hits": min_hits,
        "polarity": polarity,
        "elapsed_ms": elapsed_ms,
        "images": images,
        "ref_url": outputs_url(os.path.join(d, ref)),
        "cur_urls": [outputs_url(os.path.join(d, c)) for c in curs],
        "session": None,
    }
    record = {
        "id": SESSION["id"],
        "group": group,
        "created_at": SESSION["created_at"],
        "finished_at": now_iso(),
        "source": SESSION["source"],
        "ref": ref,
        "curs": curs,
        "roi": roi,
        "roi_px": payload["roi_px"],
        "roi_calibrated_by": payload["roi_calibrated_by"],
        "params": res.get("params"),
        "alarm": payload["alarm"],
        "confirmed": payload["confirmed"],
        "residuals": payload["residuals"],
        "frames": payload["frames"],
        "elapsed_ms": elapsed_ms,
    }
    with SESSION_LOCK:
        SESSION["detect"] = {
            "alarm": payload["alarm"],
            "confirmed": payload["confirmed"],
            "elapsed_ms": elapsed_ms,
            "at": record["finished_at"],
        }
        write_session_locked()
        with open(os.path.join(d, "record.json"), "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
    payload["session"] = session_public()
    payload["record"] = record_summary(record, d)
    return payload


def auto_run(group, min_hits=DEFAULT_CONFIRM_HITS, polarity="dark"):
    """虚拟相机一键模拟：组内第一张当空轨，其余当出药后，直接跑检测。"""
    group = str(group or CAMERA.status()["group"])
    frames = CAMERA.list_frames(group)
    if len(frames) < 2:
        raise RuntimeError("G%s 至少需要 2 张样例图才能模拟任务" % group)
    new_session(group)
    with SESSION_LOCK:
        d = SESSION["dir"]
    src_dir = os.path.join(samples_base(), "视觉识别", group)
    shutil.copyfile(os.path.join(src_dir, frames[0]), os.path.join(d, "ref.jpg"))
    curs = []
    for i, name in enumerate(frames[1:], 1):
        fn = "cur_%02d.jpg" % i
        shutil.copyfile(os.path.join(src_dir, name), os.path.join(d, fn))
        curs.append(fn)
    with SESSION_LOCK:
        SESSION["ref"] = "ref.jpg"
        SESSION["curs"] = curs
        SESSION["source"] = "virtual"
        write_session_locked()
    return run_detection(min_hits, polarity)


def restore_latest_session():
    if not os.path.isdir(SESSIONS_DIR):
        return
    candidates = []
    for name in os.listdir(SESSIONS_DIR):
        sp = os.path.join(SESSIONS_DIR, name, "session.json")
        if os.path.isfile(sp):
            candidates.append((os.path.getmtime(sp), sp))
    if not candidates:
        return
    for _, sp in sorted(candidates, reverse=True):
        try:
            obj = load_json(sp)
        except Exception:
            continue
        with SESSION_LOCK:
            SESSION.update({
                "id": obj.get("id"), "dir": os.path.dirname(sp),
                "group": obj.get("group"), "source": obj.get("source", "virtual"),
                "ref": obj.get("ref"), "curs": obj.get("curs") or [],
                "created_at": obj.get("created_at"), "detect": obj.get("detect"),
            })
        return


# ---------------- 历史 ----------------
def ts_key(rec):
    return rec.get("finished_at") or rec.get("created_at") or rec.get("id") or ""


def load_record(d):
    """读取一条完整记录；兼容只有 session.json + detect/result.json 的旧目录。"""
    rp = os.path.join(d, "record.json")
    if os.path.isfile(rp):
        try:
            rec = load_json(rp)
        except Exception:
            return None
        rec.setdefault("id", os.path.basename(d))
        return rec
    sp = os.path.join(d, "session.json")
    dp = os.path.join(d, "detect", "result.json")
    if not (os.path.isfile(sp) and os.path.isfile(dp)):
        return None
    try:
        s = load_json(sp)
        r = load_json(dp)
    except Exception:
        return None
    params = r.get("params") or {}
    return {
        "id": s.get("id") or os.path.basename(d),
        "group": s.get("group"),
        "created_at": s.get("created_at"),
        "finished_at": datetime.fromtimestamp(os.path.getmtime(dp)).astimezone()
        .isoformat(timespec="seconds"),
        "source": s.get("source", "virtual"),
        "ref": s.get("ref"),
        "curs": s.get("curs") or [],
        "roi": params.get("roi"),
        "roi_px": r.get("roi_px"),
        "params": params,
        "alarm": bool(r.get("alarm")),
        "confirmed": r.get("confirmed", []),
        "residuals": r.get("residuals", []),
        "frames": r.get("frames", []),
        "elapsed_ms": None,
    }


def all_records():
    if not os.path.isdir(SESSIONS_DIR):
        return []
    out = []
    for name in os.listdir(SESSIONS_DIR):
        d = os.path.join(SESSIONS_DIR, name)
        if not os.path.isdir(d):
            continue
        rec = load_record(d)
        if not rec:
            continue
        rec["_dir"] = d
        out.append(rec)
    out.sort(key=ts_key, reverse=True)
    return out


def record_summary(rec, d=None):
    d = d or rec.get("_dir")
    frames = rec.get("frames") or []
    thumb = None
    if d and frames:
        stem = os.path.splitext(frames[0].get("file", ""))[0]
        p = os.path.join(d, "detect", stem + "_boxes.png")
        if os.path.isfile(p):
            thumb = outputs_url(p)
    if not thumb and d and rec.get("ref"):
        p = os.path.join(d, rec["ref"])
        if os.path.isfile(p):
            thumb = outputs_url(p)
    return {
        "id": rec.get("id"),
        "group": rec.get("group"),
        "created_at": rec.get("created_at"),
        "finished_at": rec.get("finished_at"),
        "source": rec.get("source"),
        "alarm": bool(rec.get("alarm")),
        "confirmed_count": len(rec.get("confirmed") or []),
        "frame_count": len(frames),
        "elapsed_ms": rec.get("elapsed_ms"),
        "thumb_url": thumb,
        "dir_url": outputs_url(d) if d else None,
    }


def record_detail(rec):
    d = rec.get("_dir")
    images = []
    for f in rec.get("frames") or []:
        stem = os.path.splitext(f.get("file", ""))[0]
        boxes = os.path.join(d, "detect", stem + "_boxes.png")
        heat = os.path.join(d, "detect", stem + "_heat.png")
        images.append({
            "file": f.get("file"),
            "boxes_url": outputs_url(boxes) if os.path.isfile(boxes) else None,
            "heat_url": outputs_url(heat) if os.path.isfile(heat) else None,
        })
    out = {k: v for k, v in rec.items() if not k.startswith("_")}
    out["images"] = images
    out["ref_url"] = outputs_url(os.path.join(d, rec["ref"])) if rec.get("ref") else None
    out["cur_urls"] = [outputs_url(os.path.join(d, c)) for c in rec.get("curs") or []]
    out["dir_url"] = outputs_url(d) if d else None
    out["summary"] = record_summary(rec, d)
    return out


def filter_records(records, group, result, date_from, date_to):
    out = []
    for rec in records:
        if group and str(rec.get("group")) != str(group):
            continue
        if result == "alarm" and not rec.get("alarm"):
            continue
        if result == "normal" and rec.get("alarm"):
            continue
        day = (rec.get("created_at") or rec.get("finished_at") or "")[:10]
        if date_from and day and day < date_from:
            continue
        if date_to and day and day > date_to:
            continue
        out.append(rec)
    return out


def history_payload(query):
    limit = query.get("limit", [str(HISTORY_LIMIT)])[0]
    offset = query.get("offset", ["0"])[0]
    try:
        limit = max(1, min(HISTORY_MAX, int(limit)))
    except ValueError:
        limit = HISTORY_LIMIT
    try:
        offset = max(0, int(offset))
    except ValueError:
        offset = 0
    records = filter_records(
        all_records(),
        (query.get("group") or [""])[0],
        (query.get("result") or [""])[0],
        (query.get("from") or [""])[0],
        (query.get("to") or [""])[0],
    )
    total = len(records)
    alarms = sum(1 for r in records if r.get("alarm"))
    items = [record_summary(r) for r in records[offset:offset + limit]]
    return {
        "ok": True,
        "total": total,
        "offset": offset,
        "limit": limit,
        "stats": {
            "total": total,
            "normal": total - alarms,
            "alarm": alarms,
            "alarm_rate": round(alarms / total, 4) if total else 0.0,
        },
        "items": items,
    }


def history_csv(query):
    records = filter_records(
        all_records(),
        (query.get("group") or [""])[0],
        (query.get("result") or [""])[0],
        (query.get("from") or [""])[0],
        (query.get("to") or [""])[0],
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["任务ID", "组", "开始时间", "结束时间", "来源", "帧数",
                "确认残留数", "结论", "耗时ms"])
    for r in records:
        w.writerow([
            r.get("id"), r.get("group"), r.get("created_at"), r.get("finished_at"),
            r.get("source"), len(r.get("frames") or []),
            len(r.get("confirmed") or []),
            "有残留" if r.get("alarm") else "正常",
            r.get("elapsed_ms"),
        ])
    return "\ufeff" + buf.getvalue()


# ---------------- 样本测试 ----------------
def decode_image(item, label):
    if not isinstance(item, dict):
        raise ValueError(label + " 格式不正确")
    name = os.path.basename(str(item.get("name") or "image.jpg")) or "image.jpg"
    data = item.get("data")
    if not isinstance(data, str) or not data:
        raise ValueError(label + " 缺少图像数据")
    if data.startswith("data:") and "," in data:
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        raise ValueError(label + " base64 解码失败")
    if not raw:
        raise ValueError(label + " 内容为空")
    if len(raw) > SAMPLE_MAX_IMAGE:
        raise ValueError(label + " 超过 8MB，请压缩后再传")
    return name, raw


def image_ext(name):
    ext = os.path.splitext(name)[1].lower()
    return ext if ext in IMG_EXTS else ".jpg"


IMG_EXTS = (".jpg", ".jpeg", ".jfif", ".png", ".bmp", ".webp")


def resolve_sample_roi(body, group, fallback=None, fallback_default=False):
    """样本检测 ROI：本次显式传入优先；否则沿用该记录或工程 ROI。

    返回 (roi, source)，source 为 sample / record / engineering / default。
    样本页调整只作用于当前这次样本，不会写回工程 ROI。
    """
    raw = body.get("roi")
    if isinstance(raw, str):
        raw = raw.strip()
        if raw == "default":
            return None, "default"
        if raw:
            return normalize_roi(raw, "roi"), "sample"
    if fallback:
        return normalize_roi(fallback, "roi"), "record"
    if fallback_default:
        return None, "default"
    try:
        return roi_for(group), "engineering"
    except Exception:
        return None, "default"


def sample_test(body):
    """上传参照图 + 若干待检图，独立检测，不进入现场任务历史。"""
    group = str(body.get("group") or "1")
    if group not in GROUPS:
        raise ValueError("未知组: %s" % group)
    try:
        min_hits = max(1, int(body.get("min_hits", 1)))
    except (TypeError, ValueError):
        min_hits = 1
    polarity = body.get("polarity", "dark")
    if polarity not in ("dark", "bright", "both"):
        polarity = "dark"
    extra = None
    if body.get("params") is not None:
        if not isinstance(body.get("params"), dict):
            raise ValueError("params 必须是 JSON 对象")
        extra = normalize_detect_params(body["params"], load_detect_params())

    curs = body.get("curs")
    if not isinstance(curs, list) or not curs:
        raise ValueError("至少上传一张待检图")
    if len(curs) > SAMPLE_MAX_CURS:
        raise ValueError("待检图最多 %d 张" % SAMPLE_MAX_CURS)

    sid = datetime.now().strftime("%Y%m%d_%H%M%S") + "_sample_g" + group
    d = os.path.join(OUTPUTS_ROOT, "sample_tests", sid)
    det_dir = os.path.join(d, "detect")
    os.makedirs(det_dir, exist_ok=True)

    ref_name, ref_raw = decode_image(body.get("ref"), "空轨参照图")
    ref_path = os.path.join(d, "ref" + image_ext(ref_name))
    with open(ref_path, "wb") as f:
        f.write(ref_raw)

    cur_paths = []
    for i, item in enumerate(curs, 1):
        name, raw = decode_image(item, "待检图 %d" % i)
        p = os.path.join(d, "%02d_%s" % (i, name))
        with open(p, "wb") as f:
            f.write(raw)
        cur_paths.append(p)

    roi, roi_source = resolve_sample_roi(body, group)

    res, elapsed_ms, images = run_core(
        ref_path, cur_paths, det_dir, roi, polarity, min_hits, params=extra)
    with open(os.path.join(d, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    rec = {
        "ok": True,
        "id": sid,
        "type": "sample",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "uploads": 1,
        "polarity": polarity,
        "min_hits": min_hits,
        "sample_id": sid,
        "group": group,
        "alarm": bool(res.get("alarm")),
        "confirmed": res.get("confirmed", []),
        "frames": res.get("frames", []),
        "images": images,
        "params": res.get("params"),
        "elapsed_ms": elapsed_ms,
        "roi": roi,
        "roi_default": roi is None,
        "roi_source": roi_source,
        "roi_calibrated_by": ("sample" if roi_source == "sample"
                              else roi_meta(group).get("calibrated_by") or "unknown"),
        "ref_url": outputs_url(ref_path),
        "dir_url": outputs_url(d),
    }
    with open(os.path.join(d, "record.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    return rec


def samples_root():
    return os.path.join(OUTPUTS_ROOT, "sample_tests")


def sample_dir_of(sid):
    sid = str(sid or "")
    if not sid or "/" in sid or "\\" in sid or sid.startswith("."):
        raise ValueError("样本 ID 不合法")
    d = os.path.join(samples_root(), sid)
    if not os.path.isdir(d):
        raise ValueError("样本记录不存在: " + sid)
    return d


def sample_ref_path(d):
    for name in sorted(os.listdir(d)):
        stem, ext = os.path.splitext(name)
        if stem == "ref" and ext.lower() in IMG_EXTS:
            return os.path.join(d, name)
    return None


def sample_cur_paths(d):
    out = []
    for name in sorted(os.listdir(d)):
        stem, ext = os.path.splitext(name)
        if ext.lower() in IMG_EXTS and stem != "ref":
            out.append(os.path.join(d, name))
    return out


def sample_images(d, frames):
    det_dir = os.path.join(d, "detect")
    images = []
    for fr in frames:
        stem = os.path.splitext(fr["file"])[0]
        images.append({
            "file": fr["file"],
            "boxes_url": outputs_url(os.path.join(det_dir, stem + "_boxes.png")),
            "heat_url": outputs_url(os.path.join(det_dir, stem + "_heat.png")),
        })
    return images


def load_sample_record(d):
    sid = os.path.basename(d)
    rp = os.path.join(d, "record.json")
    if os.path.isfile(rp):
        try:
            with open(rp, encoding="utf-8") as f:
                rec = json.load(f)
            rec.setdefault("id", sid)
            rec.setdefault("sample_id", sid)
            rec["dir_url"] = outputs_url(d)
            return rec
        except (OSError, ValueError):
            pass
    # 兼容只有 result.json 的旧样本目录
    res = {}
    try:
        with open(os.path.join(d, "result.json"), encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        pass
    frames = res.get("frames", [])
    ref = sample_ref_path(d)
    return {
        "id": sid,
        "sample_id": sid,
        "type": "sample",
        "group": res.get("group") or sid.rsplit("_g", 1)[-1],
        "created_at": datetime.fromtimestamp(os.path.getctime(d)).isoformat(timespec="seconds"),
        "updated_at": datetime.fromtimestamp(os.path.getmtime(d)).isoformat(timespec="seconds"),
        "uploads": 1,
        "alarm": bool(res.get("alarm")),
        "confirmed": res.get("confirmed", []),
        "frames": frames,
        "images": sample_images(d, frames),
        "params": res.get("params"),
        "elapsed_ms": res.get("elapsed_ms"),
        "polarity": (res.get("params") or {}).get("polarity", "dark"),
        "min_hits": 1,
        "ref_url": outputs_url(ref) if ref else "",
        "dir_url": outputs_url(d),
    }


def sample_list(query):
    q = query or {}
    try:
        limit = min(200, max(1, int(q.get("limit", ["50"])[0])))
    except (TypeError, ValueError):
        limit = 50
    try:
        offset = max(0, int(q.get("offset", ["0"])[0]))
    except (TypeError, ValueError):
        offset = 0
    group = (q.get("group", [""])[0] or "").strip()
    result = (q.get("result", [""])[0] or "").strip()

    root = samples_root()
    items = []
    if os.path.isdir(root):
        names = sorted([n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n))], reverse=True)
        for name in names:
            try:
                rec = load_sample_record(os.path.join(root, name))
            except Exception:
                continue
            if group and str(rec.get("group")) != group:
                continue
            if result == "alarm" and not rec.get("alarm"):
                continue
            if result == "normal" and rec.get("alarm"):
                continue
            images = rec.get("images") or []
            items.append({
                "id": rec.get("id") or name,
                "created_at": rec.get("created_at"),
                "updated_at": rec.get("updated_at"),
                "group": rec.get("group"),
                "alarm": bool(rec.get("alarm")),
                "frames_count": len(rec.get("frames") or []),
                "confirmed_count": len(rec.get("confirmed") or []),
                "elapsed_ms": rec.get("elapsed_ms"),
                "uploads": rec.get("uploads", 1),
                "thumb": images[0].get("boxes_url") if images else (rec.get("ref_url") or ""),
                "dir_url": rec.get("dir_url"),
            })
    total = len(items)
    return {"ok": True, "total": total, "offset": offset, "limit": limit,
            "items": items[offset:offset + limit]}


def sample_append(sid, body):
    """向已有样本记录追加待检图（可顺便改参数），并用全部待检图重新分析。"""
    d = sample_dir_of(sid)
    rec = load_sample_record(d)
    group = str(rec.get("group") or "1")
    polarity = body.get("polarity") or rec.get("polarity") or "dark"
    if polarity not in ("dark", "bright", "both"):
        polarity = "dark"
    try:
        min_hits = max(1, int(body.get("min_hits", rec.get("min_hits") or 1)))
    except (TypeError, ValueError):
        min_hits = 1

    curs = body.get("curs") or []
    if not isinstance(curs, list):
        raise ValueError("curs 必须是数组")
    if len(curs) > SAMPLE_MAX_CURS:
        raise ValueError("单次最多追加 %d 张" % SAMPLE_MAX_CURS)
    existing = sample_cur_paths(d)
    if len(existing) + len(curs) > 30:
        raise ValueError("单条样本记录最多 30 张待检图")

    idx = len(existing)
    for item in curs:
        idx += 1
        name, raw = decode_image(item, "待检图 %d" % idx)
        p = os.path.join(d, "%02d_%s" % (idx, name))
        with open(p, "wb") as f:
            f.write(raw)

    cur_paths = sample_cur_paths(d)
    if not cur_paths:
        raise ValueError("没有待检图，请先上传")
    ref_path = sample_ref_path(d)
    if not ref_path:
        raise ValueError("缺少空轨参照图")
    det_dir = os.path.join(d, "detect")
    os.makedirs(det_dir, exist_ok=True)
    roi, roi_source = resolve_sample_roi(
        body, group, rec.get("roi"), bool(rec.get("roi_default")))

    extra = None
    if body.get("params") is not None:
        if not isinstance(body.get("params"), dict):
            raise ValueError("params 必须是 JSON 对象")
        extra = normalize_detect_params(body["params"], load_detect_params())

    res, elapsed_ms, images = run_core(
        ref_path, cur_paths, det_dir, roi, polarity, min_hits, params=extra)
    with open(os.path.join(d, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)

    if roi_source == "sample":
        roi_by = "sample"
    elif roi_source == "record":
        roi_by = rec.get("roi_calibrated_by") or "sample"
    elif roi_source == "engineering":
        roi_by = roi_meta(group).get("calibrated_by") or "unknown"
    else:
        roi_by = rec.get("roi_calibrated_by") or "unknown"

    rec.update({
        "alarm": bool(res.get("alarm")),
        "confirmed": res.get("confirmed", []),
        "frames": res.get("frames", []),
        "images": images,
        "params": res.get("params"),
        "elapsed_ms": elapsed_ms,
        "polarity": polarity,
        "min_hits": min_hits,
        "roi": roi,
        "roi_default": roi is None,
        "roi_source": roi_source,
        "roi_calibrated_by": roi_by,
        "ref_url": outputs_url(ref_path),
        "uploads": int(rec.get("uploads", 1)) + 1,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "dir_url": outputs_url(d),
    })
    with open(os.path.join(d, "record.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    rec["ok"] = True
    return rec


def sample_delete(sid):
    d = sample_dir_of(sid)
    shutil.rmtree(d)
    return {"ok": True, "deleted": sid}


# ---------------- HTTP ----------------
class LocalHTTPServer(ThreadingHTTPServer):
    """Windows 默认允许 SO_REUSEADDR 重复绑定同一端口，会掩盖端口占用，
    导致新实例和旧实例同时监听、页面行为不可预期。这里在 Windows 上禁用端口复用。"""
    allow_reuse_address = os.name != "nt"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=RESOURCE_DIR, **kwargs)

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/") or self.path.startswith("/outputs/"):
            super().log_message(fmt, *args)

    def end_headers(self):
        # 页面/脚本/样式禁止缓存，避免升级 EXE 后仍加载旧界面
        path = urlparse(self.path).path.lower()
        if path.endswith((".html", ".js", ".css")) or path in ("/", "/field", "/field/"):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def json_response(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def bytes_response(self, data, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json_body(self, max_size=MAX_BODY):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > max_size:
            raise ValueError("请求体大小不合法")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def serve_output_file(self, rel):
        root = os.path.realpath(OUTPUTS_ROOT)
        target = os.path.realpath(os.path.join(root, rel))
        if target != root and not target.startswith(root + os.sep):
            self.json_response(403, {"ok": False, "error": "forbidden"})
            return
        if not os.path.isfile(target):
            self.json_response(404, {"ok": False, "error": "not_found"})
            return
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        with open(target, "rb") as f:
            self.bytes_response(f.read(), ctype)

    def serve_camera_stream(self):
        """MJPEG 预览流：只推新帧；设备断开时推 NO SIGNAL 占位画面。"""
        boundary = "railframe"
        self.send_response(200)
        self.send_header("Content-Type",
                         "multipart/x-mixed-replace; boundary=%s" % boundary)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            # 浏览器断开后写入会阻塞，超时即退出，避免线程泄漏
            self.connection.settimeout(10.0)
        except Exception:
            pass
        token = None
        last_sent = time.time()
        try:
            while True:
                data, ctype, token = CAMERA.stream_frame(token, timeout=0.8)
                if data is None:
                    if CAMERA.mode != "webcam" or time.time() - last_sent < 1.2:
                        continue
                    data = CAMERA.placeholder_jpeg()
                    ctype = "image/jpeg"
                    if data is None:
                        time.sleep(0.2)
                        continue
                head = ("--%s\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n"
                        % (boundary, ctype, len(data))).encode("ascii")
                self.wfile.write(head)
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                last_sent = time.time()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self.json_response(200, {
                "ok": True, "tool": "rail_field_tool",
                "app": APP_NAME, "app_build": APP_BUILD,
                "camera_mode": CAMERA.mode,
            })
            return
        if path == "/api/tool/status":
            roi = roi_status()
            self.json_response(200, {
                "ok": True,
                "app": APP_NAME,
                "app_build": APP_BUILD,
                "tool": "rail_field_tool",
                "camera": CAMERA.status(),
                "session": session_public(),
                "roi_ready": roi.get("ready"),
                "roi": roi,
                "params": load_detect_params(),
                "data_root": DATA_ROOT,
                "roi_path": ROI_PATH,
                "server_time": now_iso(),
            })
            return
        if path == "/api/params":
            self.json_response(200, {
                "ok": True,
                "params": load_detect_params(),
                "defaults": DEFAULT_DETECT_PARAMS,
                "path": DETECT_PARAMS_PATH,
            })
            return
        if path == "/api/camera/frames":
            group = (parse_qs(parsed.query).get("group") or [CAMERA.status()["group"]])[0]
            self.json_response(200, {
                "ok": True, "group": str(group),
                "frames": CAMERA.list_frames(group),
            })
            return
        if path == "/api/camera/stream":
            self.serve_camera_stream()
            return
        if path == "/api/camera/frame":
            try:
                q = parse_qs(parsed.query)
                wait = (q.get("wait", ["0"])[0] or "").lower() in ("1", "true", "yes")
                data, ctype, name, group, index = CAMERA.frame_bytes(wait_new=wait)
                self.bytes_response(data, ctype)
            except Exception as exc:
                self.json_response(503, {"ok": False, "error": str(exc)})
            return
        if path == "/api/roi":
            if not os.path.exists(ROI_PATH):
                self.json_response(404, {"ok": False, "error": "not_saved"})
                return
            try:
                self.json_response(200, load_json(ROI_PATH))
            except Exception as exc:
                self.json_response(500, {"ok": False, "error": str(exc)})
            return
        if path == "/api/history":
            self.json_response(200, history_payload(parse_qs(parsed.query)))
            return
        if path == "/api/history/export.csv":
            data = history_csv(parse_qs(parsed.query)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition",
                             "attachment; filename=rail_history.csv")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/api/history/"):
            rid = unquote(path[len("/api/history/"):])
            for rec in all_records():
                if rec.get("id") == rid:
                    self.json_response(200, {"ok": True, "record": record_detail(rec)})
                    return
            self.json_response(404, {"ok": False, "error": "not_found"})
            return
        if path == "/api/samples":
            self.json_response(200, sample_list(parse_qs(parsed.query)))
            return
        if path.startswith("/api/samples/"):
            sid = unquote(path[len("/api/samples/"):])
            try:
                self.json_response(200, {"ok": True, "record": load_sample_record(sample_dir_of(sid))})
            except ValueError as e:
                self.json_response(404, {"ok": False, "error": str(e)})
            return
        if path.startswith("/outputs/"):
            self.serve_output_file(unquote(path[len("/outputs/"):]))
            return
        if path in ("/field", "/field/"):
            self.path = "/field.html"
            super().do_GET()
            return
        super().do_GET()

    def do_DELETE(self):
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/samples/"):
                sid = unquote(path[len("/api/samples/"):])
                self.json_response(200, sample_delete(sid))
                return
            self.json_response(404, {"ok": False, "error": "not_found"})
        except ValueError as e:
            self.json_response(400, {"ok": False, "error": str(e)})
        except Exception as e:
            self.json_response(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e))})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.read_json_body(SAMPLE_MAX_BODY if path == "/api/sample/test" or path.startswith("/api/samples/") else MAX_BODY)
            if path == "/api/sample/test":
                self.json_response(200, sample_test(body))
                return
            if path.startswith("/api/samples/") and path.endswith("/append"):
                sid = unquote(path[len("/api/samples/"):-len("/append")])
                self.json_response(200, sample_append(sid, body))
                return
            if path == "/api/roi":
                self.json_response(200, save_roi(body))
                return
            if path == "/api/params":
                self.json_response(200, {
                    "ok": True, "params": save_detect_params(body)
                })
                return
            if path == "/api/camera/select":
                keys = ("group", "index", "mode", "auto", "interval", "webcam_index")
                kwargs = {k: body[k] for k in keys if k in body}
                self.json_response(200, {"ok": True, "camera": CAMERA.select(**kwargs)})
                return
            if path == "/api/camera/reconnect":
                self.json_response(200, {"ok": True, "camera": CAMERA.reconnect_webcam()})
                return
            if path == "/api/task/start":
                group = str(body.get("group") or CAMERA.status()["group"])
                if group not in GROUPS:
                    raise ValueError("未知组: %s" % group)
                roi_for(group)  # 没有 ROI 时直接拒绝，避免出药后才发现
                session = new_session(group)
                if CAMERA.mode == "virtual":
                    CAMERA.step()
                session = capture("ref")
                with SESSION_LOCK:
                    d, ref = SESSION["dir"], SESSION["ref"]
                ref_path = os.path.join(d, ref) if d and ref else None
                self.json_response(200, {
                    "ok": True, "session": session, "phase": "running",
                    "warnings": roi_warnings(group, ref_path),
                })
                return
            if path == "/api/task/complete":
                saved = load_detect_params()
                capture_burst(body.get("frames", saved["burst_frames"]),
                              body.get("interval", saved["burst_interval"]))
                payload = run_detection(body.get("min_hits", saved["min_hits"]),
                                        body.get("polarity", saved["polarity"]))
                payload["phase"] = "result"
                self.json_response(200, payload)
                return
            if path == "/api/session/start":
                self.json_response(200, {"ok": True, "session": new_session(body.get("group"))})
                return
            if path == "/api/session/capture":
                self.json_response(200, {"ok": True, "session": capture(body.get("role"))})
                return
            if path == "/api/session/detect":
                self.json_response(200, run_detection(body.get("min_hits", 1),
                                                      body.get("polarity", "dark")))
                return
            if path == "/api/session/auto-run":
                self.json_response(200, auto_run(body.get("group"),
                                                 body.get("min_hits", DEFAULT_CONFIRM_HITS),
                                                 body.get("polarity", "dark")))
                return
            self.json_response(404, {"ok": False, "error": "not_found"})
        except Exception as exc:
            self.json_response(400, {"ok": False, "error": str(exc)})


def main(argv=None, on_ready=None):
    ap = argparse.ArgumentParser(description="轨道现场验证工具本地服务")
    ap.add_argument("--port", type=int, default=8765, help="起始端口，默认 8765")
    ap.add_argument("--camera", choices=["virtual", "webcam", "auto"], default="virtual",
                    help="启动相机模式：virtual 样例回放，webcam 本机摄像头，auto 有真机就用真机")
    ap.add_argument("--camera-index", type=int, default=0, help="本机摄像头索引，默认 0")
    ap.add_argument("--data-dir", default=None,
                    help="数据目录（ROI/输出）；默认仓库根目录，EXE 下为 %%LOCALAPPDATA%%\\RailResidualTool")
    ap.add_argument("--open", action="store_true", help="启动后打开 ROI 标定页")
    ap.add_argument("--open-field", action="store_true", help="启动后打开现场操作台")
    args = ap.parse_args(argv)

    configure(args.data_dir, max(0, args.camera_index))
    restore_latest_session()

    if args.camera in ("webcam", "auto") and CAMERA.probe_webcam():
        CAMERA.select(mode="webcam")
        camera_text = "本机摄像头（索引 %d）" % CAMERA.webcam_index
    elif args.camera == "webcam":
        camera_text = "虚拟相机（本机摄像头不可用，自动回退）"
    elif args.camera == "auto":
        camera_text = "虚拟相机（未检测到本机摄像头）"
    else:
        camera_text = "虚拟相机"

    server = None
    port = args.port
    for candidate in range(args.port, args.port + 20):
        try:
            server = LocalHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        print("端口 %d-%d 都被占用，退出。" % (args.port, args.port + 19), file=sys.stderr)
        return 1

    base = "http://127.0.0.1:%d" % port
    print("轨道现场验证工具")
    print("  操作台: %s/field.html" % base)
    print("  标定页: %s/" % base)
    print("  相机:   %s" % camera_text)
    print("  数据:   %s" % DATA_ROOT)
    print("  会话:   %s" % SESSIONS_DIR)
    print("  Ctrl+C 退出")

    if on_ready is not None:
        try:
            on_ready(port, base)
        except Exception as exc:
            print("启动回调失败: %s" % exc, file=sys.stderr)
    elif args.open or args.open_field:
        target = base + "/field.html" if args.open_field else base + "/"
        threading.Timer(0.8, lambda: webbrowser.open(target)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        CAMERA.close()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
