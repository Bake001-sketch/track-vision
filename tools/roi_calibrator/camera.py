# -*- coding: utf-8 -*-
"""相机源：虚拟相机（样例图回放）与本机摄像头。

虚拟相机不依赖硬件：按组读取 `视觉识别/<组>/` 下的样例图。
本机摄像头由后台采集线程持续读取最新帧，HTTP 请求只取缓存，
预览用 MJPEG 推送，因此设备变慢不会让请求排队、画面越拖越晚。

拔插处理：
- 连续读帧失败或超过 READ_TIMEOUT 没有新帧 → 看门狗强制释放设备；
- 每 OPEN_RETRY_SECONDS 自动重开，插回后自动恢复，页面无需刷新；
- 打开摄像头带超时，设备不存在时不会长时间卡住服务线程。
"""
import os
import re
import threading
import time

try:
    import cv2
except Exception:  # 只做虚拟相机时不需要 OpenCV
    cv2 = None

IMAGE_EXTS = (".jpg", ".jpeg", ".jfif", ".png", ".bmp", ".webp")
MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}

WEB_FRAME_TTL = 2.0       # 超过该秒数没有新帧就视为断开
READ_TIMEOUT = 3.0        # 单次 read 卡住超过该秒数，看门狗释放设备
OPEN_RETRY_SECONDS = 1.2  # 断开后重连间隔
TARGET_FPS = 25
JPEG_QUALITY = 80
MAX_READ_FAILS = 3


def _natural_key(name):
    """按数字自然排序，保证 1-2 排在 1-10 前面。"""
    parts = re.split(r"(\d+)", name)
    return [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts]


class CameraManager:
    def __init__(self, repo_root, groups, webcam_index=0):
        self.repo_root = repo_root
        self.groups = tuple(groups)
        self.webcam_index = webcam_index
        self.lock = threading.RLock()
        self._frame_cond = threading.Condition(self.lock)
        self._open_lock = threading.Lock()
        self.mode = "virtual"
        self.group = self.groups[0]
        self.index = 0
        self.auto = False
        self.interval = 1.5
        self._last_advance = time.time()

        # 最近一帧（真机）
        self._latest_jpeg = None
        self._latest_at = 0.0
        self._seq = 0
        self._cam_ok = False
        self._webcam_error = None
        self._webcam_available = None
        self._frame_w = 0
        self._frame_h = 0
        self._fourcc = ""
        self._fps_est = 0.0
        self._last_frame_at = 0.0

        # 采集线程状态
        self._active_cap = None
        self._read_started_at = 0.0
        self._backend = None
        self._force_reopen = False
        self._placeholder = None

        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._grab_loop, daemon=True, name="camera-grab")
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="camera-watchdog")
        self._thread.start()
        self._watchdog.start()

    # ---------- 虚拟相机 ----------
    def _group_dir(self, group):
        return os.path.join(self.repo_root, "视觉识别", str(group))

    def list_frames(self, group=None):
        group = str(group or self.group)
        d = self._group_dir(group)
        if not os.path.isdir(d):
            return []
        names = [n for n in os.listdir(d) if os.path.splitext(n)[1].lower() in IMAGE_EXTS]
        return sorted(names, key=_natural_key)

    def _frames_locked(self):
        return self.list_frames(self.group)

    def _advance_locked(self):
        if not (self.auto and self.mode == "virtual"):
            return
        now = time.time()
        elapsed = now - self._last_advance
        if elapsed < self.interval:
            return
        frames = self._frames_locked()
        if frames:
            steps = max(1, int(elapsed // self.interval))
            self.index = (self.index + steps) % len(frames)
        self._last_advance = now

    # ---------- 本机摄像头 ----------
    @staticmethod
    def _release(cap):
        if cap is None:
            return
        try:
            cap.release()
        except Exception:
            pass

    @staticmethod
    def _apply_open_timeouts(cap):
        """在 open 之前设置超时，避免设备异常时阻塞几秒。"""
        if cv2 is None:
            return
        for name in ("CAP_PROP_OPEN_TIMEOUT_MSEC", "CAP_PROP_READ_TIMEOUT_MSEC"):
            prop = getattr(cv2, name, None)
            if prop is None:
                continue
            try:
                cap.set(prop, int(OPEN_RETRY_SECONDS * 1000))
            except Exception:
                pass

    @staticmethod
    def _fourcc_text(value):
        try:
            raw = int(value & 0xFFFFFFFF).to_bytes(4, "little")
            return raw.decode("ascii", "replace").strip("\x00 ") or ""
        except Exception:
            return ""

    def _remember_metrics(self, cap):
        try:
            with self.lock:
                self._frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                self._frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                fmt = self._fourcc_text(cap.get(cv2.CAP_PROP_FOURCC))
                self._fourcc = fmt or ("MJPG" if os.name == "nt" else "")
                self._fps_est = 0.0
                self._last_frame_at = 0.0
        except Exception:
            pass

    def _open_capture(self, index):
        """打开摄像头并确认真的能读到画面，返回 (cap, error, backend)。"""
        if cv2 is None:
            return None, "未安装 opencv-python", None
        with self._open_lock:
            if os.name == "nt":
                backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF]
            else:
                backends = [cv2.CAP_ANY]
            if self._backend in backends:
                backends = [self._backend] + [b for b in backends if b != self._backend]
            last = "无法打开摄像头（索引 %s）" % index
            for backend in backends:
                cap = None
                try:
                    cap = cv2.VideoCapture()
                    self._apply_open_timeouts(cap)
                    if not cap.open(int(index), backend):
                        self._release(cap)
                        continue
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    # 必须先定分辨率再设 MJPG：部分 DSHOW 相机在改分辨率时
                    # 会把像素格式重置回 YUY2，720p 下只能跑到 7fps。
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                    cap.set(cv2.CAP_PROP_FPS, 30)
                    if os.name == "nt":
                        cap.set(cv2.CAP_PROP_FOURCC,
                                cv2.VideoWriter_fourcc(*"MJPG"))
                    ok, frame = False, None
                    for _ in range(2):  # 刚打开的前几帧可能为空，丢掉
                        ok, frame = cap.read()
                        if not ok or frame is None:
                            break
                    if ok and frame is not None:
                        self._backend = backend
                        self._remember_metrics(cap)
                        return cap, None, backend
                    last = "摄像头没有返回画面（索引 %s）" % index
                except Exception as exc:
                    last = "%s（索引 %s）" % (exc, index)
                self._release(cap)
            return None, last, None

    def _set_error(self, msg):
        with self._frame_cond:
            self._cam_ok = False
            self._webcam_error = msg
            self._webcam_available = False
            self._frame_cond.notify_all()

    def _clear_latest_locked(self):
        self._latest_jpeg = None
        self._latest_at = 0.0
        self._frame_cond.notify_all()

    def _watchdog_loop(self):
        """read 卡死时强制释放设备，让采集线程能重开。"""
        while not self._stop_event.wait(0.5):
            with self.lock:
                if self.mode != "webcam":
                    continue
                cap = self._active_cap
                started = self._read_started_at
            if cap is None or not started:
                continue
            if time.time() - started < READ_TIMEOUT:
                continue
            self._release(cap)
            with self._frame_cond:
                if self._active_cap is cap:
                    self._active_cap = None
                self._read_started_at = 0.0
                self._cam_ok = False
                self._webcam_available = False
                self._latest_jpeg = None
                self._latest_at = 0.0
                self._fps_est = 0.0
                self._last_frame_at = 0.0
                self._webcam_error = "摄像头无响应，正在重连…"
                self._frame_cond.notify_all()

    def _grab_loop(self):
        cap = None
        cap_index = None
        fail = 0
        last_open = 0.0
        while not self._stop_event.is_set():
            try:
                with self.lock:
                    mode = self.mode
                    index = int(self.webcam_index)
                    force = self._force_reopen
                    self._force_reopen = False
                    orphan = cap is not None and self._active_cap is not cap
                if orphan:
                    # 看门狗已经释放过旧设备
                    cap = None
                    cap_index = None
                    fail = 0

                if mode != "webcam":
                    if cap is not None:
                        self._release(cap)
                        cap = None
                        cap_index = None
                    with self._frame_cond:
                        self._active_cap = None
                        self._read_started_at = 0.0
                        self._cam_ok = False
                        self._latest_jpeg = None
                        self._latest_at = 0.0
                        self._fps_est = 0.0
                        self._last_frame_at = 0.0
                        self._webcam_error = None
                    time.sleep(0.2)
                    continue

                if cap is not None and (force or cap_index != index):
                    self._release(cap)
                    cap = None
                    cap_index = None
                    fail = 0
                    with self._frame_cond:
                        self._active_cap = None
                        self._clear_latest_locked()

                if cap is None:
                    now = time.time()
                    if not force and now - last_open < OPEN_RETRY_SECONDS:
                        time.sleep(0.1)
                        continue
                    last_open = now
                    with self._frame_cond:
                        self._webcam_error = "正在连接摄像头（索引 %s）…" % index
                    cap, err, _ = self._open_capture(index)
                    if cap is None:
                        self._set_error(err or "摄像头不可用")
                        time.sleep(0.2)
                        continue
                    cap_index = index
                    fail = 0
                    with self.lock:
                        self._active_cap = cap

                with self.lock:
                    self._read_started_at = time.time()
                ok, frame = False, None
                try:
                    ok, frame = cap.read()
                except Exception:
                    ok, frame = False, None
                with self.lock:
                    self._read_started_at = 0.0

                if not ok or frame is None:
                    fail += 1
                    if fail >= MAX_READ_FAILS:
                        self._release(cap)
                        cap = None
                        cap_index = None
                        last_open = time.time()
                        with self._frame_cond:
                            self._active_cap = None
                            self._cam_ok = False
                            self._webcam_available = False
                            self._latest_jpeg = None
                            self._latest_at = 0.0
                            self._fps_est = 0.0
                            self._last_frame_at = 0.0
                            self._webcam_error = "摄像头无画面，正在重连…"
                            self._frame_cond.notify_all()
                    else:
                        time.sleep(0.03)
                    continue

                fail = 0
                try:
                    ok, buf = cv2.imencode(
                        ".jpg", frame, (cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY))
                except Exception:
                    ok = False
                if ok:
                    now = time.time()
                    with self._frame_cond:
                        if self._last_frame_at:
                            dt = now - self._last_frame_at
                            if 0.005 < dt < 2.0:
                                inst = 1.0 / dt
                                self._fps_est = (inst if self._fps_est <= 0
                                                 else self._fps_est * 0.85 + inst * 0.15)
                        self._last_frame_at = now
                        self._latest_jpeg = buf.tobytes()
                        self._latest_at = now
                        self._seq += 1
                        self._cam_ok = True
                        self._webcam_error = None
                        self._webcam_available = True
                        self._frame_cond.notify_all()
                time.sleep(max(0.0, 1.0 / TARGET_FPS - 0.01))
            except Exception as exc:  # 采集线程不能死
                self._set_error("摄像头线程异常：%s" % exc)
                time.sleep(0.5)
        if cap is not None:
            self._release(cap)

    def _latest_fresh(self, ttl=WEB_FRAME_TTL):
        with self.lock:
            if self._latest_jpeg and (time.time() - self._latest_at) <= ttl:
                return self._latest_jpeg, self._webcam_error
            return None, self._webcam_error

    def probe_webcam(self):
        """探测摄像头是否可用；不改变当前模式。"""
        if cv2 is None:
            self._set_error("未安装 opencv-python")
            return False
        if self.mode == "webcam":
            data, _ = self._latest_fresh()
            return data is not None
        cap, err, _ = self._open_capture(self.webcam_index)
        if cap is None:
            self._set_error(err or "摄像头不可用")
            return False
        self._release(cap)
        with self._frame_cond:
            self._webcam_available = True
            self._webcam_error = None
            self._cam_ok = False
            self._frame_cond.notify_all()
        return True

    def reconnect_webcam(self):
        with self._frame_cond:
            self._force_reopen = True
            self._latest_jpeg = None
            self._latest_at = 0.0
            self._cam_ok = False
            self._webcam_error = "正在重新连接摄像头…"
            self._frame_cond.notify_all()
        return self.status()

    def _webcam_bytes(self, wait_new=False):
        deadline = time.time() + max(1.0, WEB_FRAME_TTL)
        with self.lock:
            start_seq = self._seq
        while time.time() < deadline:
            with self.lock:
                fresh = (self._latest_jpeg is not None and
                         (time.time() - self._latest_at) <= 1.2)
                seq = self._seq
                data = self._latest_jpeg
                err = self._webcam_error
            if fresh and (not wait_new or seq > start_seq):
                return data, "image/jpeg", "webcam", self.group, self.webcam_index
            time.sleep(0.02)
        raise RuntimeError(err or "摄像头无画面，正在重连…")

    # ---------- 预览流 ----------
    def _stream_snapshot_locked(self):
        """返回 (token, data, ctype)；没有新画面时 data 为 None。"""
        if self.mode == "webcam":
            token = "w:%d" % self._seq
            if (self._latest_jpeg is not None and
                    (time.time() - self._latest_at) <= WEB_FRAME_TTL):
                return token, self._latest_jpeg, "image/jpeg"
            return token, None, "image/jpeg"
        if self.auto:
            self._advance_locked()
        frames = self._frames_locked()
        if not frames:
            return "v:none", None, "image/jpeg"
        self.index = min(self.index, len(frames) - 1)
        name = frames[self.index]
        token = "v:%s:%d:%s" % (self.group, self.index, name)
        path = os.path.join(self._group_dir(self.group), name)
        ext = os.path.splitext(name)[1].lower()
        with open(path, "rb") as f:
            return token, f.read(), MIME.get(ext, "image/jpeg")

    def stream_frame(self, last_token=None, timeout=0.8):
        """等待并返回一帧新画面；timeout 内没有新帧则返回 (None, None, 当前 token)。"""
        deadline = time.time() + timeout
        with self._frame_cond:
            while True:
                token, data, ctype = self._stream_snapshot_locked()
                if token != last_token:
                    return data, ctype, token
                remain = deadline - time.time()
                if remain <= 0:
                    return None, None, token
                self._frame_cond.wait(min(remain, 0.2))

    def placeholder_jpeg(self):
        """摄像头断开时给前端推送的 NO SIGNAL 画面，避免预览冻结。"""
        with self.lock:
            if self._placeholder is not None:
                return self._placeholder
        if cv2 is None:
            return None
        try:
            import numpy as np
            w, h = 640, 360
            img = np.zeros((h, w, 3), dtype=np.uint8)
            img[:] = (14, 12, 10)
            img[::3, :, :] = (19, 16, 14)
            accent = (32, 176, 255)  # BGR: #ffb020
            line = (58, 50, 43)
            cv2.rectangle(img, (14, 14), (w - 15, h - 15), line, 1)
            for x, y, dx, dy in ((14, 14, 1, 1), (w - 15, 14, -1, 1),
                                 (14, h - 15, 1, -1), (w - 15, h - 15, -1, -1)):
                cv2.line(img, (x, y), (x + dx * 34, y), accent, 3)
                cv2.line(img, (x, y), (x, y + dy * 34), accent, 3)
            label = "NO SIGNAL"
            size, _ = cv2.getTextSize(
                label, cv2.FONT_HERSHEY_DUPLEX, 1.4, 3)
            cv2.putText(img, label, ((w - size[0]) // 2, 160),
                        cv2.FONT_HERSHEY_DUPLEX, 1.4, accent, 3, cv2.LINE_AA)
            sub = "CAMERA RECONNECTING"
            ssize, _ = cv2.getTextSize(
                sub, cv2.FONT_HERSHEY_SIMPLEX, 0.54, 1)
            cv2.putText(img, sub, ((w - ssize[0]) // 2, 196),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.54, (200, 160, 90),
                        1, cv2.LINE_AA)
            ok, buf = cv2.imencode(
                ".jpg", img, (cv2.IMWRITE_JPEG_QUALITY, 82))
            if not ok:
                return None
            data = buf.tobytes()
        except Exception:
            return None
        with self.lock:
            self._placeholder = data
        return data

    # ---------- 对外 ----------
    def select(self, group=None, index=None, mode=None, auto=None, interval=None,
               webcam_index=None):
        if webcam_index is not None:
            with self._frame_cond:
                self.webcam_index = max(0, int(webcam_index))
                self._force_reopen = True
                self._latest_jpeg = None
                self._latest_at = 0.0
                self._cam_ok = False
                self._frame_cond.notify_all()
        if mode is not None:
            if mode not in ("virtual", "webcam"):
                raise ValueError("mode 只能是 virtual 或 webcam")
            if mode == "webcam" and cv2 is None:
                raise RuntimeError("未安装 opencv-python，无法使用本机摄像头")
            with self._frame_cond:
                self.mode = mode
                self._last_advance = time.time()
                if mode == "webcam":
                    self._latest_jpeg = None
                    self._latest_at = 0.0
                    self._cam_ok = False
                    self._webcam_error = "正在连接摄像头…"
                else:
                    self._webcam_error = None
                self._frame_cond.notify_all()
            if mode == "webcam":
                deadline = time.time() + 4.0
                while time.time() < deadline:
                    data, _ = self._latest_fresh(2.0)
                    if data:
                        break
                    time.sleep(0.05)
        with self._frame_cond:
            if group is not None:
                group = str(group)
                if group not in self.groups:
                    raise ValueError("未知组: %s" % group)
                if group != self.group:
                    self.group = group
                    self.index = 0
            if index is not None:
                frames = self._frames_locked()
                if not frames:
                    raise ValueError("该组没有样例图")
                self.index = int(index) % len(frames)
            if auto is not None:
                self.auto = bool(auto)
                self._last_advance = time.time()
            if interval is not None:
                self.interval = max(0.2, float(interval))
            self._frame_cond.notify_all()
            return self.status()

    def step(self, delta=1):
        """虚拟相机前进/后退若干帧；真实相机无操作。"""
        with self._frame_cond:
            if self.mode != "virtual":
                return
            frames = self._frames_locked()
            if frames:
                self.index = (self.index + int(delta)) % len(frames)
                self._last_advance = time.time()
                self._frame_cond.notify_all()

    def status(self):
        with self.lock:
            frames = self._frames_locked()
            index = min(self.index, max(0, len(frames) - 1))
            fresh = self._cam_ok and (time.time() - self._latest_at) <= WEB_FRAME_TTL
            if self.mode == "webcam":
                available = bool(fresh)
            else:
                available = self._webcam_available
            return {
                "mode": self.mode,
                "group": self.group,
                "groups": list(self.groups),
                "frames": frames,
                "index": index,
                "frame": frames[index] if frames else None,
                "total": len(frames),
                "auto": self.auto,
                "interval": self.interval,
                "webcam_index": self.webcam_index,
                "webcam_available": available,
                "webcam_error": self._webcam_error,
                "webcam_size": ([self._frame_w, self._frame_h]
                                if self._frame_w and self._frame_h else None),
                "webcam_fps": round(self._fps_est, 1) if available else 0,
                "webcam_format": self._fourcc or "",
            }

    def frame_bytes(self, advance=True, wait_new=False):
        if self.mode == "webcam":
            return self._webcam_bytes(wait_new)
        with self.lock:
            if advance:
                self._advance_locked()
            frames = self._frames_locked()
            if not frames:
                raise RuntimeError("G%s 下没有样例图" % self.group)
            self.index = min(self.index, len(frames) - 1)
            name = frames[self.index]
            path = os.path.join(self._group_dir(self.group), name)
            ext = os.path.splitext(name)[1].lower()
            with open(path, "rb") as f:
                data = f.read()
            return data, MIME.get(ext, "image/jpeg"), name, self.group, self.index

    def close(self):
        self._stop_event.set()
        for th in (self._thread, self._watchdog):
            try:
                th.join(timeout=1.0)
            except Exception:
                pass
