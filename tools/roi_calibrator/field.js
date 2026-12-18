(function () {
  "use strict";
  var state = {
    view: "console", phase: "idle", busy: false,
    roiReady: false, roi: null, dataRoot: "", roiMap: null,
    session: null, result: null, historyCount: 0
  };
  var cam = { mode: "virtual", group: "1", frames: [], index: 0, auto: false, frame: null,
              webcam_available: null, webcam_error: null,
              webcam_size: null, webcam_fps: 0, webcam_format: "" };
  var hist = { offset: 0, limit: 50, total: 0 };
  var sliderDragging = false;

  function $(id) { return document.getElementById(id); }







  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  async function api(path, data, method) {
    var opts = { cache: "no-store" };
    if (method) opts.method = method;
    if (data !== undefined && data !== null) {
      opts.method = method || "POST";
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(data);
    }
    var r = await fetch(path, opts);
    var j = {};
    try { j = await r.json(); } catch (e) {}
    if (!r.ok || j.ok === false) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }

  function setConn(ok, text) {
    $("connDot").className = "dot" + (ok ? " on" : "");
    $("connText").textContent = text || (ok ? "服务已连接" : "服务未连接");
  }

  function log(msg, kind) {
    var el = $("engLog");
    if (!el) return;
    var t = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    var line = document.createElement("div");
    if (kind) line.className = kind;
    line.textContent = "[" + t + "] " + msg;
    el.appendChild(line);
    el.scrollTop = el.scrollHeight;
  }

  function fmtTime(v) {
    if (!v) return "--";
    return String(v).replace("T", " ").replace(/[+-]\d\d:\d\d$/, "");
  }

  /* ================= 路由 ================= */
  function showView(name) {
    state.view = name;
    ["console", "samples", "history", "detail", "engineering"].forEach(function (v) {
      $("view-" + v).hidden = (v !== name);
    });
    var navKey = name === "detail" ? (detailKind === "sample" ? "samples" : "history") : name;
    Array.prototype.forEach.call(document.querySelectorAll("nav.mainnav a[data-nav]"), function (a) {
      a.classList.toggle("active", a.dataset.nav === navKey);
    });
    if (name === "engineering") {
      requestAnimationFrame(function () {
        drawOverlay();
        refreshEngFrame();
        roiEditorOnShow();
        updateStepBadges();
      });
    } else if (name === "console") {
      requestAnimationFrame(drawConsoleOverlay);
    }
    syncStreams();
  }

  /* 只在当前页面保持 MJPEG 流，切走时断开，避免后台占用相机 */
  function startStream(img) {
    if (!img || img.dataset.stream === "1") return;
    img.dataset.stream = "1";
    img.src = "/api/camera/stream?t=" + Date.now();
  }

  function stopStream(img) {
    if (!img || img.dataset.stream !== "1") return;
    img.dataset.stream = "";
    if (img._retryTimer) { clearTimeout(img._retryTimer); img._retryTimer = null; }
    img.removeAttribute("src");
  }

  function restartStream(img) {
    if (!img || img.dataset.stream !== "1" || img._retryTimer) return;
    img._retryTimer = setTimeout(function () {
      img._retryTimer = null;
      if (img.dataset.stream === "1") {
        img.src = "/api/camera/stream?t=" + Date.now();
      }
    }, 1200);
  }

  function syncStreams() {
    var onConsole = state.view === "console";
    var onEng = state.view === "engineering";
    if (onConsole) startStream($("consolePreview")); else stopStream($("consolePreview"));
    if (onEng) startStream($("engPreview")); else stopStream($("engPreview"));
  }

  async function route() {
    var hash = location.hash.replace(/^#\/?/, "");
    var parts = hash.split("/");
    var view = parts[0] || "console";
    if (view === "history" && parts[1]) {
      detailKind = "history";
      showView("detail");
      await loadDetail(decodeURIComponent(parts[1]), "history");
      return;
    }
    if (view === "history") {
      showView("history");
      await loadHistory(0);
      return;
    }
    if (view === "engineering") {
      showView("engineering");
      return;
    }
    if (view === "samples") {
      showView("samples");
      loadSampleList();
      return;
    }
    if (view === "sample" && parts.length >= 2) {
      detailKind = "sample";
      showView("detail");
      await loadDetail(parts.slice(1).join("/"), "sample");
      return;
    }
    showView("console");
  }

  /* ================= 相机状态 ================= */
  function applyCamera(c) {
    if (!c) return;
    var prevAvailable = cam.webcam_available;
    cam.mode = c.mode; cam.group = c.group; cam.frames = c.frames || [];
    cam.index = c.index || 0; cam.auto = !!c.auto; cam.frame = c.frame || null;
    cam.webcam_available = c.webcam_available;
    cam.webcam_error = c.webcam_error;
    cam.webcam_size = c.webcam_size || null;
    cam.webcam_fps = c.webcam_fps || 0;
    cam.webcam_format = c.webcam_format || "";

    $("engModeVirtual").classList.toggle("active", cam.mode === "virtual");
    $("engModeWebcam").classList.toggle("active", cam.mode === "webcam");
    if (document.activeElement !== $("engCamIndex")) {
      $("engCamIndex").value = (c.webcam_index != null ? c.webcam_index : 0);
    }
    var camState = $("engCamState");
    if (cam.mode === "webcam") {
      if (cam.webcam_available) {
        camState.textContent = "● 采集正常";
        camState.className = "cam-state ok";
        $("engModeHint").textContent = "本机摄像头已连接（编号 " + (c.webcam_index || 0) + "）";
      } else {
        camState.textContent = "● 未连接 / 重连中";
        camState.className = "cam-state err";
        $("engModeHint").textContent = "摄像头不可用：" +
          (cam.webcam_error || "无画面") + "。插好设备后会自动重连，也可点“重连”。";
      }
    } else {
      camState.textContent = cam.webcam_available ? "● 摄像头待机可用" : "● 虚拟相机";
      camState.className = "cam-state" + (cam.webcam_available ? " ok" : "");
      $("engModeHint").textContent =
        "虚拟相机：回放 视觉识别/ 下的样例图（插上真机后点“本机摄像头”切换）";
    }
    $("engAuto").checked = cam.auto;
    var info = $("engCamInfo");
    if (info) {
      if (cam.mode === "webcam") {
        if (cam.webcam_available) {
          var size = cam.webcam_size
            ? (cam.webcam_size[0] + "×" + cam.webcam_size[1]) : "分辨率未知";
          info.textContent = size + " · " +
            (cam.webcam_fps ? cam.webcam_fps.toFixed(1) : "--") + "fps" +
            (cam.webcam_format ? " · " + cam.webcam_format : "");
        } else {
          info.textContent = "无画面 · " + (cam.webcam_error || "正在自动重连…");
        }
      } else {
        info.textContent = "虚拟相机回放 · 也可抓取当前帧标定 ROI";
      }
    }
    var frameRow = $("engFrameRow");
    if (frameRow) frameRow.hidden = (cam.mode === "webcam");
    var lost = cam.mode === "webcam" && !cam.webcam_available;
    ["consoleHint", "engHint"].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      if (lost) {
        el.style.display = "flex";
        el.textContent = "摄像头无信号 · 正在自动重连…";
      } else if (cam.mode === "webcam") {
        el.style.display = "none";
      }
    });
    $("engSlider").max = Math.max(0, cam.frames.length - 1);
    if (!sliderDragging) $("engSlider").value = cam.index;
    var isWebcam = cam.mode === "webcam";
    $("engSlider").disabled = isWebcam;
    $("engPrev").disabled = isWebcam;
    $("engNext").disabled = isWebcam;
    $("engAuto").disabled = isWebcam;
    if (isWebcam) {
      $("engFrameLabel").textContent = cam.webcam_available
        ? "本机摄像头实时画面（编号 " + (c.webcam_index || 0) + "）"
        : "本机摄像头无画面，等待重连…";
      $("engFrameBadge").textContent = cam.webcam_available
        ? "LIVE · USB " + (c.webcam_index || 0) : "NO SIGNAL";
    } else {
      $("engFrameLabel").textContent = cam.frames.length
        ? ("第 " + (cam.index + 1) + "/" + cam.frames.length + " 帧 · " + (cam.frame || ""))
        : "没有样例图";
      $("engFrameBadge").textContent = cam.frames.length
        ? ("样例 · 第 " + (cam.index + 1) + "/" + cam.frames.length + " 帧")
        : "样例";
    }
    drawOverlay();
    drawConsoleOverlay();
    updateReadiness();
    updateStepBadges();
    if (state.view === "engineering" && cam.mode === "webcam" &&
        cam.webcam_available && prevAvailable !== true && !roiEd.img) {
      roiCaptureFrame();
    }
  }

  async function refreshStatus(initial) {
    try {
      var j = await api("/api/tool/status");
      setConn(true, "服务已连接");
      state.roiReady = !!j.roi_ready;
      state.roi = j.roi || null;
      state.dataRoot = j.data_root || "";
      $("engDataDir").textContent = state.dataRoot || "--";
      applyCamera(j.camera);
      if (initial) {
        applyDetectParams(j.params);
        state.session = j.session;
        await restorePhase(j.session);
        updateConsoleChrome();
      }
      return j;
    } catch (e) {
      setConn(false, e.message);
      return null;
    }
  }

  async function restorePhase(s) {
    if (!s) { setPhase("idle"); return; }
    if (s.phase === "result" && s.id) {
      try {
        var d = await api("/api/history/" + encodeURIComponent(s.id));
        state.result = d.record;
        renderConsoleResult(d.record);
      } catch (e) {
        state.result = { alarm: !!(s.detect && s.detect.alarm),
          confirmed: (s.detect && s.detect.confirmed) || [],
          frames: [], images: [], elapsed_ms: s.detect && s.detect.elapsed_ms,
          id: s.id, params: {} };
        renderConsoleResult(state.result);
      }
      setPhase("result");
      return;
    }
    if (s.phase === "running") { setPhase("running"); return; }
    setPhase("idle");
  }

  async function loadRoi() {
    try {
      var j = await api("/api/roi");
      state.roiMap = j.roi_map || {};
    } catch (e) { state.roiMap = null; }
    drawOverlay();
    drawConsoleOverlay();
    updateReadiness();
    updateStepBadges();
    refreshEngRoiList();
    updateSampleRoiHint();
  }

  /* ================= 就绪状态 ================= */
  function roiInfoFor(group) {
    return (state.roi && state.roi.groups && state.roi.groups[group]) || null;
  }

  function roiReadyFor(group) {
    var info = roiInfoFor(group);
    return !!(info && info.ready);
  }

  function cameraReady() {
    return cam.mode === "virtual" || !!cam.webcam_available;
  }

  function updateReadiness() {
    var camEl = $("readyCam"), roiEl = $("readyRoi"), go = $("readyGo");
    if (!camEl || !roiEl) return;
    var camOk = cameraReady();
    var info = roiInfoFor(cam.group);
    var ready = !!(info && info.ready);
    camEl.className = "chip " + (camOk ? "ok" : "err");
    camEl.textContent = cam.mode === "virtual"
      ? "相机 · 虚拟" : (camOk ? "相机 · 在线" : "相机 · 无信号");
    if (!ready) {
      roiEl.className = "chip err";
      roiEl.textContent = "ROI · 未标定";
    } else if (info.calibrated_by === "engineering") {
      roiEl.className = "chip ok";
      roiEl.textContent = "ROI · 现场已校准";
    } else {
      roiEl.className = "chip warn";
      roiEl.textContent = "ROI · 建议复核";
    }
    if (go) go.hidden = ready && camOk &&
      !!(info && info.calibrated_by === "engineering");
  }

  function updateStepBadges() {
    var camBadge = $("stepCamBadge"), roiBadge = $("stepRoiBadge");
    if (!camBadge) return;
    var camOk = cameraReady();
    camBadge.textContent = cam.mode === "virtual" ? "虚拟" : (camOk ? "在线" : "无信号");
    camBadge.className = "step-badge " +
      (cam.mode === "virtual" ? "warn" : (camOk ? "ok" : "err"));
    var info = roiInfoFor(cam.group), ready = !!(info && info.ready);
    roiBadge.textContent = ready ? "已标定" : "未标定";
    roiBadge.className = "step-badge " +
      (ready ? (info.calibrated_by === "engineering" ? "ok" : "warn") : "err");

    var chkCam = $("chkCamera"), chkFrame = $("chkFrame"), chkRoi = $("chkRoi");
    if (chkCam) {
      chkCam.textContent = cam.mode === "virtual" ? "虚拟相机" : (camOk ? "在线" : "无信号");
      chkCam.className = camOk ? "ok" : "err";
    }
    if (chkFrame) {
      var sz = cam.webcam_size;
      if (cam.mode === "webcam" && camOk && sz) {
        var good = sz[0] >= 1280 && cam.webcam_fps >= 15;
        chkFrame.textContent = sz[0] + "×" + sz[1] + " · " +
          cam.webcam_fps.toFixed(1) + "fps";
        chkFrame.className = good ? "ok" : "warn";
      } else {
        chkFrame.textContent = cam.mode === "virtual" ? "样例回放" : "无画面";
        chkFrame.className = cam.mode === "virtual" ? "" : "err";
      }
    }
    if (chkRoi) {
      var info0 = roiInfoFor(cam.group);
      var ready0 = !!(info0 && info0.ready);
      chkRoi.textContent = ready0
        ? (info0.calibrated_by === "engineering" ? "已标定（现场）" : "已标定（待复核）")
        : "未标定";
      chkRoi.className = ready0 ? (info0.calibrated_by === "engineering" ? "ok" : "warn") : "err";
    }
  }

  function refreshEngRoiList() {
    var box = $("engRoiList");
    var saved = $("engRoiSaved");
    var info = roiInfoFor(cam.group);
    if (box) {
      box.innerHTML = "";
      var el = document.createElement("span");
      if (info && info.ready) {
        el.className = info.calibrated_by === "engineering" ? "ok" : "warn";
        el.textContent = info.calibrated_by === "engineering" ? "ROI · 现场已校准" : "ROI · 待现场复核";
        if (info.calibrated_at) el.title = "标定于 " + fmtTime(info.calibrated_at);
      } else {
        el.textContent = "ROI · 未标定";
      }
      box.appendChild(el);
    }
    if (saved) {
      saved.textContent = state.roi && state.roi.saved_at
        ? ("ROI 文件保存于 " + fmtTime(state.roi.saved_at))
        : "ROI 文件尚未保存";
    }
  }

  /* ================= 操作台 ================= */
  function setPhase(phase) {
    state.phase = phase;
    var banner = $("stateBanner");
    banner.className = "state-banner idle";
    var title = $("stateTitle"), sub = $("stateSub");
    var b1 = $("btnPrimary"), b1s = $("btnPrimarySub"), b2 = $("btnSecondary");
    b2.hidden = true;
    b2.disabled = false;
    b1.disabled = state.busy;
    b1.className = "primary-btn";

    if (state.busy) {
      b1.disabled = true;
      b1.innerHTML = "处理中…<small>请稍候</small>";
    } else if (phase === "running") {
      banner.className = "state-banner running";
      title.textContent = "等待出药";
      sub.textContent = "药品出完后点击下方按钮，系统会连拍 " + burstFrames() +
        " 帧并自动判定是否有残留。";
      b1.className = "primary-btn warn";
      b1.innerHTML = "出药完成<small>连拍并自动检测</small>";
      b2.hidden = false;
      b2.textContent = "取消本任务，重新开始";
    } else if (phase === "result") {
      var alarm = !!(state.result && state.result.alarm);
      banner.className = "state-banner " + (alarm ? "result-on" : "result-off");
      var cnt = (state.result && state.result.confirmed || []).length;
      title.textContent = alarm ? ("检测完成：有残留" + (cnt ? "（" + cnt + " 处）" : "")) : "检测完成：无残留";
      sub.textContent = "本次任务已记录。确认无误后点击“下一任务”继续。";
      b1.className = "primary-btn ok";
      b1.innerHTML = "下一任务<small>回到待机状态</small>";
    } else {
      title.textContent = "待机中";
      var ready = roiReadyFor(cam.group);
      var camOk = cameraReady();
      var info = roiInfoFor(cam.group) || {};
      if (!ready) {
        sub.textContent = "还没有保存 ROI，请先在工程设置 → ROI 标定中保存。";
      } else if (!camOk) {
        sub.textContent = "摄像头无信号，正在自动重连；也可以先到工程设置检查相机。";
      } else if (info.calibrated_by && info.calibrated_by !== "engineering") {
        sub.textContent = "当前 ROI 来自样本标定，建议到工程设置用实时画面复核。";
      } else {
        sub.textContent = "先确认画面里没有产品或异物，再点“开始任务”拍摄空轨参照。";
      }
      b1.innerHTML = "开始任务<small>自动拍摄空轨参照</small>";
      if (!ready || !camOk) { b1.disabled = true; }
    }
    updateReadiness();
    updateStepBadges();
  }

  function updateConsoleChrome() {
    var s = state.session;
    $("tId").textContent = s && s.id ? s.id : "未开始";
    $("tPhase").textContent = state.phase === "idle" ? "待机" : (state.phase === "running" ? "等待出药" : "检测完成");
    $("tFrames").textContent = s && s.curs ? s.curs.length : 0;
    $("tSource").textContent = s && s.source ? (s.source === "webcam" ? "真实相机" : "虚拟相机") : "--";
    $("tCreated").textContent = s && s.created_at ? fmtTime(s.created_at) : "--";
    renderConsoleShots();
  }

  function shotUrl(sess, file) {
    if (!sess || !sess.dir_url || !file) return null;
    return sess.dir_url.replace(/\/$/, "") + "/" + encodeURIComponent(file);
  }

  function renderConsoleShots() {
    var box = $("consoleShots");
    if (!box) return;
    var s = state.session;
    if (!s || (state.phase !== "running" && state.phase !== "result")) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    var html = "";
    var ref = shotUrl(s, s.ref);
    if (ref) {
      html += '<figure class="ref"><a href="' + ref + '" target="_blank">' +
        '<img loading="lazy" src="' + ref + '" alt="空轨参照"></a>' +
        '<figcaption>空轨参照' +
        (state.phase === "running" ? " · 请确认无残留" : "") + '</figcaption></figure>';
    }
    (s.curs || []).forEach(function (f, i) {
      var u = shotUrl(s, f);
      if (!u) return;
      html += '<figure><a href="' + u + '" target="_blank">' +
        '<img loading="lazy" src="' + u + '" alt="待检 ' + (i + 1) + '"></a>' +
        '<figcaption>待检 ' + (i + 1) + '</figcaption></figure>';
    });
    box.innerHTML = html;
    box.hidden = !html;
  }

  function burstFrames() {
    var v = parseInt($("engBurst").value, 10);
    return isNaN(v) ? 3 : Math.max(1, Math.min(9, v));
  }

  function numVal(id) {
    var v = parseFloat($(id).value);
    return isNaN(v) ? undefined : v;
  }

  function applyDetectParams(p) {
    if (!p) return;
    if (p.polarity) $("engPolarity").value = p.polarity;
    if (p.min_hits != null) $("engHits").value = p.min_hits;
    if (p.burst_frames != null) $("engBurst").value = p.burst_frames;
    if (p.burst_interval != null) $("engInterval").value = p.burst_interval;
    if (Array.isArray(p.scales)) $("engScales").value = p.scales.join(",");
    [
      ["engAutoK", "auto_k"], ["engAutoFloor", "auto_floor"],
      ["engMinArea", "min_area"], ["engMorph", "morph"],
      ["engMaxArea", "max_area_ratio"], ["engMatchRadius", "match_radius"],
      ["engAbsK", "abs_k"], ["engAbsFloor", "abs_floor"]
    ].forEach(function (pair) {
      if (p[pair[1]] != null) $(pair[0]).value = p[pair[1]];
    });
    $("engParamsStatus").textContent = "参数已加载，改动会自动保存";
    applySampleAdvanced(p);
  }

  var SAMPLE_ADV = [
    ["sampleScales", "scales"],
    ["sampleAutoK", "auto_k"], ["sampleAutoFloor", "auto_floor"],
    ["sampleMinArea", "min_area"], ["sampleMorph", "morph"],
    ["sampleMaxArea", "max_area_ratio"], ["sampleMatchRadius", "match_radius"],
    ["sampleAbsK", "abs_k"], ["sampleAbsFloor", "abs_floor"]
  ];

  function applySampleAdvanced(p) {
    if (!p || !$("sampleScales")) return;
    if (Array.isArray(p.scales)) $("sampleScales").value = p.scales.join(",");
    SAMPLE_ADV.slice(1).forEach(function (pair) {
      if (p[pair[1]] != null) $(pair[0]).value = p[pair[1]];
    });
  }

  function collectSampleAdvanced() {
    var scales = $("sampleScales").value.trim();
    var body = scales ? { scales: scales } : {};
    SAMPLE_ADV.slice(1).forEach(function (pair) {
      var v = numVal(pair[0]);
      if (v !== undefined) body[pair[1]] = v;
    });
    return body;
  }

  var sampleParamsTimer = null;
  function scheduleSaveSampleParams() {
    clearTimeout(sampleParamsTimer);
    sampleParamsTimer = setTimeout(function () {
      var st = $("sampleParamsStatus");
      if (!st) return;
      st.classList.remove("err");
      st.textContent = "仅用于本次样本检测，不影响工程参数";
    }, 300);
  }

  function collectDetectParams() {
    var body = {
      polarity: $("engPolarity").value,
      min_hits: numVal("engHits"),
      burst_frames: numVal("engBurst"),
      burst_interval: numVal("engInterval"),
      scales: $("engScales").value.trim(),
      auto_k: numVal("engAutoK"),
      auto_floor: numVal("engAutoFloor"),
      min_area: numVal("engMinArea"),
      morph: numVal("engMorph"),
      max_area_ratio: numVal("engMaxArea"),
      match_radius: numVal("engMatchRadius"),
      abs_k: numVal("engAbsK"),
      abs_floor: numVal("engAbsFloor")
    };
    Object.keys(body).forEach(function (k) {
      if (body[k] === undefined) delete body[k];
    });
    return body;
  }

  var paramsTimer = null;
  function scheduleSaveParams() {
    clearTimeout(paramsTimer);
    paramsTimer = setTimeout(saveDetectParams, 500);
  }

  async function saveDetectParams() {
    var st = $("engParamsStatus");
    try {
      var j = await api("/api/params", collectDetectParams());
      st.classList.remove("err");
      st.textContent = "已保存 · " + new Date().toLocaleTimeString();
      state.detectParams = j.params;
      applySampleAdvanced(j.params);
    } catch (e) {
      st.classList.add("err");
      st.textContent = "保存失败：" + e.message;
    }
  }

  async function startTask() {
    if (state.busy) return;
    if (!roiReadyFor(cam.group)) {
      alert("还没有保存 ROI，请先到工程设置完成 ROI 标定。");
      location.hash = "#/engineering";
      return;
    }
    if (!cameraReady()) {
      alert("摄像头无信号，正在自动重连；请稍候或到工程设置检查相机。");
      return;
    }
    setBusy(true);
    try {
      var j = await api("/api/task/start", { group: cam.group });
      state.session = j.session;
      state.result = null;
      $("consoleResult").innerHTML = '<div class="empty">已拍空轨参照，等待出药完成后检测。</div>';
      setPhase("running");
      updateConsoleChrome();
      log("开始任务 " + j.session.id + "，已拍空轨", "ok");
      (j.warnings || []).forEach(function (w) { log(w, "warn"); });
    } catch (e) {
      log(e.message, "err");
      alert("开始任务失败：" + e.message);
    } finally {
      setBusy(false);
      updateConsoleChrome();
    }
  }

  async function completeTask() {
    if (state.busy) return;
    setBusy(true);
    try {
      var r = await api("/api/task/complete", {
        frames: burstFrames(),
        interval: parseFloat($("engInterval").value) || 0.2,
        min_hits: parseInt($("engHits").value, 10) || 2,
        polarity: $("engPolarity").value
      });
      state.session = r.session || state.session;
      state.result = r;
      setPhase("result");
      renderConsoleResult(r);
      updateConsoleChrome();
      log("检测完成：" + (r.alarm ? "有残留" : "无残留") + "，耗时 " + r.elapsed_ms + "ms",
          r.alarm ? "warn" : "ok");
    } catch (e) {
      log(e.message, "err");
      alert("检测失败：" + e.message);
    } finally {
      setBusy(false);
    }
  }

  function nextTask() {
    state.result = null;
    $("consoleResult").innerHTML = '<div class="empty">尚未检测。完成出药后点击“出药完成”，这里会显示残留判定。</div>';
    setPhase("idle");
    updateConsoleChrome();
  }

  function setBusy(on) {
    state.busy = on;
    setPhase(state.phase);
    if (on) {
      $("btnPrimary").disabled = true;
      $("btnPrimary").innerHTML = "处理中…<small>请稍候</small>";
      $("btnSecondary").disabled = true;
    } else {
      $("btnSecondary").disabled = false;
    }
  }

  function animateIn(el) {
    if (!el) return;
    el.classList.remove("anim-in");
    void el.offsetWidth;
    el.classList.add("anim-in");
  }

  function renderConsoleResult(r) {
    $("consoleResult").innerHTML = resultHtml(r);
    animateIn($("consoleResult"));
  }

  function resultHtml(r) {
    if (!r) return '<div class="empty">尚未检测。</div>';
    var alarm = !!r.alarm;
    var html = '<div class="alarm ' + (alarm ? "alarm-on" : "alarm-off") + '">' +
      (alarm ? ("有残留：确认 " + (r.confirmed || []).length + " 处")
             : "无残留，轨道可放行") + '</div>';
    var frames = r.frames || [];
    var minHits = (r.params && r.params.min_hits) || (r.min_hits || 1);
    html += '<div class="muted" style="margin-bottom:8px;">共 ' + frames.length + ' 帧 · 确认条件 ' +
      minHits + ' 帧' + (r.elapsed_ms != null ? (" · 检测耗时 " + r.elapsed_ms + " ms") : "") + '</div>';

    (r.confirmed || []).forEach(function (c) {
      html += '<div class="cluster"><b>中心 (' + c.cx + ", " + c.cy + ')</b> · 面积 ' + c.area +
        ' px · 尺寸 ' + c.w + "×" + c.h + ' · 命中 ' + c.hits + "/" + frames.length +
        ' 帧 · 峰值 ' + c.peak + '</div>';
    });

    if (frames.length) {
      var rows = frames.map(function (f) {
        return "<tr><td>" + esc(f.file) + "</td><td>" + (f.peak != null ? f.peak : "-") +
          "</td><td>" + (f.candidates != null ? f.candidates : "-") + "</td><td>" +
          thresholdsOf(f) + "</td></tr>";
      }).join("");
      html += '<table class="frames-table"><thead><tr><th>文件</th><th>峰值</th><th>候选</th><th>阈值</th></tr></thead><tbody>' +
        rows + "</tbody></table>";
    }

    var imgs = r.images || [];
    var curs = r.cur_urls || [];
    if (imgs.length || curs.length || r.ref_url) {
      html += '<div class="gallery">';
      if (r.ref_url) {
        html += '<figure><a href="' + r.ref_url + '" target="_blank">' +
          '<img loading="lazy" src="' + r.ref_url + '" alt="空轨参照"></a>' +
          '<figcaption><span>空轨参照</span><span>' + esc(r.ref || "ref") + '</span></figcaption></figure>';
      }
      var n = Math.max(imgs.length, curs.length);
      for (var i = 0; i < n && i < 4; i++) {
        var im = imgs[i] || {};
        var src = im.boxes_url || curs[i];
        if (!src) continue;
        var heat = im.heat_url;
        html += '<figure><a href="' + (heat || src) + '" target="_blank">' +
          '<img loading="lazy" src="' + src + '" alt="' + esc(im.file || ("待检 " + (i + 1))) + '"></a>' +
          '<figcaption><span>' + esc(im.file || ("待检 " + (i + 1))) + '</span>' +
          (heat ? '<a href="' + heat + '" target="_blank">热力图</a>' : '') +
          '</figcaption></figure>';
      }
      html += "</div>";
    }
    if (r.id) {
      html += '<div class="link-row"><a class="link" href="#/history/' + encodeURIComponent(r.id) +
        '">查看完整详情 →</a></div>';
    }
    return html;
  }

  function thresholdsOf(f) {
    var arr = f.scales || [];
    if (!arr.length) return "-";
    return arr.map(function (s) { return "s" + s.sigma + ":" + s.threshold; }).join(" · ");
  }

  /* ================= 历史列表 ================= */
  async function loadHistory(offset) {
    hist.offset = Math.max(0, offset || 0);
    var q = [];
    q.push("limit=" + hist.limit);
    q.push("offset=" + hist.offset);
    if ($("fFrom").value) q.push("from=" + encodeURIComponent($("fFrom").value));
    if ($("fTo").value) q.push("to=" + encodeURIComponent($("fTo").value));
    if ($("fResult").value) q.push("result=" + encodeURIComponent($("fResult").value));
    try {
      var j = await api("/api/history?" + q.join("&"));
      hist.total = j.total;
      var st = j.stats || {};
      $("statTotal").textContent = st.total || 0;
      $("statNormal").textContent = st.normal || 0;
      $("statAlarm").textContent = st.alarm || 0;
      $("statRate").textContent = Math.round((st.alarm_rate || 0) * 100) + "%";
      renderHistoryList(j.items || []);
      var from = hist.total ? (hist.offset + 1) : 0;
      var to = Math.min(hist.offset + hist.limit, hist.total);
      $("pageInfo").textContent = "共 " + hist.total + " 条 · 当前 " + from + "-" + to;
      $("btnPrev").disabled = hist.offset <= 0;
      $("btnNext").disabled = hist.offset + hist.limit >= hist.total;
    } catch (e) {
      $("historyList").innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  function renderHistoryList(items) {
    var box = $("historyList");
    if (!items.length) {
      box.innerHTML = '<div class="empty">没有符合条件的任务记录。</div>';
      return;
    }
    box.innerHTML = items.map(function (it) {
      var thumb = it.thumb_url
        ? '<img loading="lazy" src="' + it.thumb_url + '" alt="">'
        : '<span class="none">无图</span>';
      var elapsed = it.elapsed_ms != null ? (it.elapsed_ms + " ms") : "--";
      return '<div class="hrow" data-id="' + esc(it.id) + '">' +
        '<div class="thumb">' + thumb + '</div>' +
        '<div class="main"><div class="title">' +
        '<span class="badge ' + (it.alarm ? "on" : "off") + '">' + (it.alarm ? "有残留" : "正常") + '</span>' +
        '<span class="muted">确认 ' + it.confirmed_count + ' 处 · ' + it.frame_count + ' 帧</span></div>' +
        '<div class="meta">' + esc(it.id) + ' · ' + esc(fmtTime(it.created_at)) + '</div></div>' +
        '<div class="right">' + (it.source === "webcam" ? "真实相机" : "虚拟相机") + '<br>' + elapsed + '</div>' +
        '</div>';
    }).join("");
    Array.prototype.forEach.call(box.querySelectorAll(".hrow"), function (row) {
      row.addEventListener("click", function () {
        location.hash = "#/history/" + encodeURIComponent(row.dataset.id);
      });
    });
  }

  /* ================= 历史详情 ================= */
  var detailKind = "history";
  var detailId = "";

  async function loadDetail(id, kind) {
    detailKind = kind || "history";
    detailId = id;
    $("detailBack").href = detailKind === "sample" ? "#/samples" : "#/history";
    $("detailBack").textContent = detailKind === "sample" ? "← 返回样本记录" : "← 返回历史列表";
    $("detailTitle").textContent = detailKind === "sample" ? "样本详情" : "任务详情";
    $("detailMeta").textContent = "";
    $("detailBody").innerHTML = '<div class="empty">加载中…</div>';
    try {
      var url = (detailKind === "sample" ? "/api/samples/" : "/api/history/") + encodeURIComponent(id);
      var d = await api(url);
      renderDetail(d.record);
    } catch (e) {
      $("detailBody").innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  function renderDetail(r) {
    $("detailTitle").textContent = (detailKind === "sample" ? "样本 " : "任务 ") + r.id;
    $("detailMeta").textContent = fmtTime(r.created_at);
    var alarm = !!r.alarm;
    var frames = r.frames || [];
    var imgs = r.images || [];
    var curs = r.cur_urls || [];
    var p = r.params || {};

    var left = "";
    left += '<div class="alarm ' + (alarm ? "alarm-on" : "alarm-off") + '">' +
      (alarm ? ("有残留：确认 " + (r.confirmed || []).length + " 处") : "无残留") + "</div>";

    left += '<div class="muted" style="font-size:12px;">一次完整流程：空轨参照 → ' + frames.length +
      ' 帧待检 → 检测结论（点击图片查看原图）</div>';
    left += '<div class="flow-strip">';
    if (r.ref_url) {
      left += '<figure class="flow-item ref"><a href="' + r.ref_url + '" target="_blank">' +
        '<img loading="lazy" src="' + r.ref_url + '" alt="空轨参照"></a>' +
        '<figcaption><span>空轨参照</span><span>' + esc(r.ref || "ref") + '</span></figcaption></figure>' +
        '<span class="flow-arrow">→</span>';
    }
    var flowN = Math.max(imgs.length, curs.length);
    for (var fi = 0; fi < flowN; fi++) {
      var fim = imgs[fi] || {};
      var fsrc = fim.boxes_url || curs[fi];
      if (!fsrc) continue;
      var frep = frames[fi] || {};
      left += '<figure class="flow-item"><a href="' + (fim.heat_url || fsrc) + '" target="_blank">' +
        '<img loading="lazy" src="' + fsrc + '" alt="' + esc(fim.file || ("待检 " + (fi + 1))) + '"></a>' +
        '<figcaption><span>待检 ' + (fi + 1) + '</span><span>峰值 ' +
        (frep.peak != null ? frep.peak : "-") + '</span></figcaption></figure>';
    }
    left += "</div>";

    if ((r.confirmed || []).length) {
      left += "<h3 style='font-size:13px;color:#c9d4e2;margin:12px 0 8px;'>残留明细</h3>";
      r.confirmed.forEach(function (c, i) {
        left += '<div class="cluster"><b>#' + (i + 1) + ' 中心 (' + c.cx + ", " + c.cy +
          ')</b> · 面积 ' + c.area + ' px · 尺寸 ' + c.w + "×" + c.h + ' · 命中 ' +
          c.hits + "/" + frames.length + ' 帧 · 峰值 ' + c.peak + ' · 尺度 ' + (c.scale != null ? c.scale : "-") + '</div>';
      });
    }

    left += "<h3 style='font-size:13px;color:#c9d4e2;margin:14px 0 8px;'>待检帧与检测结果</h3>";
    if (!imgs.length && !curs.length) left += '<div class="empty">没有采集图像。</div>';
    var cardN = Math.max(imgs.length, curs.length);
    for (var ci = 0; ci < cardN; ci++) {
      var cim = imgs[ci] || {};
      var csrc = cim.boxes_url || curs[ci];
      if (!csrc) continue;
      var crep = frames[ci] || {};
      var detectNote = cim.boxes_url ? '' : '（未生成检测图，显示原始采集帧）';
      left += '<div class="imgcard"><a href="' + (cim.heat_url || csrc) + '" target="_blank">' +
        '<img loading="lazy" src="' + csrc + '" alt="' + esc(cim.file || ("待检 " + (ci + 1))) + '"></a>' +
        '<div class="cap"><span>' + esc(cim.file || ("待检 " + (ci + 1))) + detectNote + '</span><span>峰值 ' +
        (crep.peak != null ? crep.peak : "-") + ' · 候选 ' + (crep.candidates != null ? crep.candidates : "-") +
        ' · ' + (crep.align && crep.align.inliers != null ? ("内点 " + crep.align.inliers) : "") +
        '</span>' + (cim.heat_url ? '<a href="' + cim.heat_url + '" target="_blank">热力图</a>' : '') +
        '</div></div>';
    }

    var right = '<div class="card"><h3>任务信息</h3><div class="kv">' +
      "<b>任务号</b><span>" + esc(r.id) + "</span>" +
      "<b>结论</b><span>" + (alarm ? "有残留" : "正常") + "</span>" +
      "<b>开始</b><span>" + esc(fmtTime(r.created_at)) + "</span>" +
      "<b>结束</b><span>" + esc(fmtTime(r.finished_at)) + "</span>" +
      "<b>来源</b><span>" + (r.source ? (r.source === "webcam" ? "真实相机" : "虚拟相机") : "本地上传") + "</span>" +
      "<b>帧数</b><span>" + frames.length + "</span>" +
      "<b>耗时</b><span>" + (r.elapsed_ms != null ? (r.elapsed_ms + " ms") : "--") + "</span>" +
      (detailKind === "sample" ? ("<b>上传次数</b><span>" + (r.uploads || 1) + "</span>") : "") +
      "</div>";

    right += '<div style="margin-top:12px;"><h3 style="font-size:13px;color:#c9d4e2;margin:0 0 8px;">检测参数</h3>' +
      '<div class="param-chips">' +
      '<span class="chip">极性 ' + esc(p.polarity || "-") + '</span>' +
      '<span class="chip">确认帧数 ' + esc(p.min_hits != null ? p.min_hits : "-") + '</span>' +
      '<span class="chip">尺度 ' + esc((p.scales || []).join("/") || "-") + '</span>' +
      '<span class="chip">自动阈值 ' + (p.auto_threshold === false ? "否" : "是") + '</span>' +
      '<span class="chip">k=' + esc(p.auto_k != null ? p.auto_k : "-") + '</span>' +
      '<span class="chip">floor=' + esc(p.auto_floor != null ? p.auto_floor : "-") + '</span>' +
      "</div>";
    if (r.roi) {
      right += '<div class="muted" style="margin-top:10px;word-break:break-all;">ROI：' + esc(r.roi) + "</div>";
    }
    if (r.dir_url) {
      right += '<div class="link-row"><a class="link" href="' + r.dir_url + '" target="_blank">打开原始文件目录</a></div>';
    }
    right += "</div>";

    if (detailKind === "sample") {
      right += '<div class="card append-box"><h3>追加样本 / 重新分析</h3>' +
        '<p class="muted" style="margin:0 0 10px;font-size:12px;">可再添加待检图（单张 ≤8MB），系统会用全部待检图重新分析；不选文件则仅按新参数重算。</p>' +
        '<input type="file" id="appendCurs" accept="image/*" multiple>' +
        '<div class="muted" id="appendInfo" style="margin:8px 0;">未选择新样本</div>' +
        '<div class="params">' +
        '<label>极性 <select id="appendPolarity"><option value="dark">dark</option><option value="bright">bright</option><option value="both">both</option></select></label>' +
        '<label>确认帧数 <input type="number" id="appendHits" min="1" max="9" value="' + (r.min_hits || 1) + '"></label>' +
        '</div>' +
        '<div style="margin-top:12px;"><button class="primary mini" id="appendRun">追加 / 重新检测</button>' +
        '<button class="mini" id="sampleDeleteBtn" style="margin-left:8px;">删除本记录</button></div>' +
        '<div class="muted" id="appendStatus" style="margin-top:10px;"></div></div>';
    }

    $("detailBody").innerHTML = '<div class="detail-grid"><div>' + left + '</div><div>' + right + "</div></div>";
    animateIn($("detailBody"));

    if (detailKind === "sample") {
      $("appendPolarity").value = r.polarity || "dark";
      $("appendCurs").addEventListener("change", function (e) {
        appendFiles = Array.prototype.slice.call(e.target.files || []).slice(0, 10);
        $("appendInfo").textContent = appendFiles.length ? ("已选 " + appendFiles.length + " 张新样本") : "未选择新样本";
      });
      $("appendRun").addEventListener("click", runAppend);
      $("sampleDeleteBtn").addEventListener("click", function () { deleteSample(detailId, true); });
    }
  }

  /* ================= 工程模式 ================= */
  async function selectMode(mode) {
    try {
      var j = await api("/api/camera/select", { mode: mode });
      applyCamera(j.camera);
      refreshEngFrame();
      updateRoiUi();
      if (state.view === "engineering") {
        if (roiEd.dirty) { clearTimeout(roiEd.timer); roiSaveNow(); }
        roiEditorLoad(cam.group, true);
      }
      if (mode === "webcam" && !j.camera.webcam_available) {
        log("摄像头暂未出图：" + (j.camera.webcam_error || "正在重连"), "warn");
      } else {
        log(mode === "virtual" ? "已切换虚拟相机" : "已切换本机摄像头", "ok");
      }
    } catch (e) {
      log(e.message, "err");
      await refreshStatus(false);
    }
  }

  async function reconnectCam() {
    try {
      var j = await api("/api/camera/reconnect", {});
      applyCamera(j.camera);
      log("已请求重连摄像头", "warn");
      setTimeout(function () {
        api("/api/tool/status").then(function (s) { applyCamera(s.camera); }).catch(function () {});
      }, 1200);
    } catch (e) { log(e.message, "err"); }
  }

  async function selectCamIndex(idx) {
    try {
      var j = await api("/api/camera/select", { webcam_index: idx });
      applyCamera(j.camera);
      log("摄像头编号改为 " + idx, "ok");
    } catch (e) { log(e.message, "err"); }
  }

  async function selectIndex(index) {
    try {
      var j = await api("/api/camera/select", { index: index });
      applyCamera(j.camera);
    } catch (e) { log(e.message, "err"); }
  }

  function refreshEngFrame() {
    startStream($("engPreview"));
  }

  function refreshConsoleFrame() {
    startStream($("consolePreview"));
  }

  function drawOverlay() {
    var im = $("engPreview"), cv = $("engOverlay");
    if (!im || !cv || state.view !== "engineering") return;
    var w = im.clientWidth, h = im.clientHeight;
    if (!w || !h) return;
    cv.width = w; cv.height = h;
    cv.style.width = w + "px"; cv.style.height = h + "px";
    var c = cv.getContext("2d");
    c.clearRect(0, 0, w, h);
    var grid = $("engGrid");
    if (grid && grid.checked) {
      c.save();
      c.strokeStyle = "rgba(255,176,32,.28)";
      c.lineWidth = 1;
      for (var gi = 1; gi < 3; gi++) {
        c.beginPath(); c.moveTo(w * gi / 3, 0); c.lineTo(w * gi / 3, h); c.stroke();
        c.beginPath(); c.moveTo(0, h * gi / 3); c.lineTo(w, h * gi / 3); c.stroke();
      }
      c.strokeStyle = "rgba(255,176,32,.55)";
      c.beginPath(); c.moveTo(w / 2, 0); c.lineTo(w / 2, h); c.stroke();
      c.beginPath(); c.moveTo(0, h / 2); c.lineTo(w, h / 2); c.stroke();
      c.restore();
    }
    drawRoiShape(c, w, h, cam.group);
  }

  function drawRoiShape(c, w, h, group, label) {
    var roi = state.roiMap && state.roiMap[group];
    if (!roi) return false;
    var v = String(roi).split(",").map(Number);
    if (v.length !== 8 || v.some(isNaN)) return false;
    var pts = [];
    for (var i = 0; i < 8; i += 2) pts.push([v[i] * w, v[i + 1] * h]);
    c.beginPath();
    c.moveTo(pts[0][0], pts[0][1]);
    for (var k = 1; k < 4; k++) c.lineTo(pts[k][0], pts[k][1]);
    c.closePath();
    c.fillStyle = "rgba(255,45,85,.14)";
    c.fill();
    c.strokeStyle = "#ff2d55";
    c.lineWidth = 2;
    c.stroke();
    c.font = "600 13px Consolas, monospace";
    c.fillStyle = "#ff8ba0";
    c.fillText(label || "ROI",
      Math.min(pts[3][0], Math.max(6, w - 120)),
      Math.max(14, pts[3][1] - 6));
    return true;
  }

  function drawConsoleOverlay() {
    var im = $("consolePreview"), cv = $("consoleOverlay");
    if (!im || !cv || state.view !== "console") return;
    var w = im.clientWidth, h = im.clientHeight;
    if (!w || !h) return;
    cv.width = w; cv.height = h;
    cv.style.width = w + "px"; cv.style.height = h + "px";
    var c = cv.getContext("2d");
    c.clearRect(0, 0, w, h);
    drawRoiShape(c, w, h, cam.group);
  }

  /* ---------- 现场 ROI 标定 ---------- */
  var ROI_COLORS = ["#ffb020", "#3ddc84", "#4da3ff", "#ff6fcf"];
  var roiEd = {
    img: null, url: null, group: null, points: null,
    imageSize: null, history: [], drag: -1, edge: -1,
    whole: false, start: null, snapshot: null,
    dirty: false, timer: null, saving: false, pending: false
  };

  function clamp01(v) { return Math.min(0.999, Math.max(0.001, v)); }

  function defaultRoi() {
    return [[0.0996, 0.9992], [0.7093, 0.9992],
            [0.4543, 0.5942], [0.3136, 0.5942]];
  }

  function parseRoi(str) {
    if (!str) return null;
    var v = String(str).split(",").map(Number);
    if (v.length !== 8 || v.some(isNaN)) return null;
    var pts = [];
    for (var i = 0; i < 8; i += 2) pts.push([v[i], v[i + 1]]);
    return pts;
  }

  function roiString(pts) {
    var out = [];
    pts.forEach(function (p) {
      out.push(clamp01(p[0]).toFixed(6), clamp01(p[1]).toFixed(6));
    });
    return out.join(",");
  }

  function setRoiStatus(msg, kind) {
    var el = $("roiStatus");
    if (!el) return;
    el.textContent = msg || "";
    el.className = "muted" + (kind ? " " + kind : "");
  }

  function updateRoiUi() {
    var freeze = $("roiFreeze"), save = $("roiSave");
    if (freeze) {
      freeze.disabled = cam.mode !== "webcam";
      freeze.title = cameraReady() ? "" : "等待相机画面";
    }
    if (save) save.disabled = !roiEd.img;
    var info = $("roiValues");
    if (info) {
      if (!roiEd.img || !roiEd.points) {
        info.textContent = "P1–P4 尚未加载";
      } else {
        var W = roiEd.imageSize ? roiEd.imageSize[0] : 0;
        var H = roiEd.imageSize ? roiEd.imageSize[1] : 0;
        info.innerHTML = roiEd.points.map(function (p, i) {
          return "<div>P" + (i + 1) + "  " + p[0].toFixed(4) + ", " + p[1].toFixed(4) +
            (W ? "  · " + Math.round(p[0] * W) + "," + Math.round(p[1] * H) + "px" : "") + "</div>";
        }).join("") + '<div style="margin-top:4px;color:#ffb020;">' +
          roiString(roiEd.points) + "</div>";
      }
    }
    var empty = $("roiEmpty");
    if (empty) empty.hidden = !!roiEd.img;
    var grid = $("roiGrid");
    if (grid) grid.disabled = !roiEd.img;
    var undo = $("roiUndo"), full = $("roiFull");
    if (undo) undo.disabled = !roiEd.history.length;
    if (full) full.disabled = !roiEd.img;
  }

  function roiEditorLoad(group, autoCapture) {
    if (roiEd.group && roiEd.group !== group && roiEd.dirty) {
      clearTimeout(roiEd.timer);
      roiSaveNow();  // 先保存上一组的改动，group 在函数入口同步捕获
    }
    clearTimeout(roiEd.timer);
    roiEd.group = group;
    var saved = state.roiMap && state.roiMap[group];
    roiEd.points = parseRoi(saved) || defaultRoi();
    roiEd.history = [];
    roiEd.dirty = false;
    roiEd.drag = -1; roiEd.edge = -1; roiEd.whole = false;
    updateRoiUi();
    roiDraw();
    if (autoCapture && cameraReady()) {
      roiCaptureFrame(false);
    }
  }

  function roiEditorClear(msg) {
    if (roiEd.url) { URL.revokeObjectURL(roiEd.url); roiEd.url = null; }
    roiEd.img = null;
    roiEd.imageSize = null;
    var cv = $("roiCanvas");
    if (cv) {
      var c = cv.getContext("2d");
      c.clearRect(0, 0, cv.width, cv.height);
    }
    var empty = $("roiEmpty");
    if (empty) {
      empty.hidden = false;
      empty.textContent = msg || "点击“抓取当前画面”开始标定";
    }
    setRoiStatus(msg || "尚未抓取画面");
    updateRoiUi();
  }

  function roiEditorOnShow() {
    if (!roiEd.group || roiEd.group !== cam.group) {
      roiEditorLoad(cam.group, false);
    }
    if (!roiEd.img) {
      if (cameraReady()) roiCaptureFrame(false);
      else roiEditorClear("摄像头无信号，正在自动重连…");
    }
  }

  function roiCanvasPoint(e) {
    var cv = $("roiCanvas");
    var r = cv.getBoundingClientRect();
    return [
      (e.clientX - r.left) * cv.width / Math.max(1, r.width),
      (e.clientY - r.top) * cv.height / Math.max(1, r.height),
      cv.width / Math.max(1, r.width)
    ];
  }

  function pointInPolygon(x, y, pts) {
    var inside = false;
    for (var i = 0, j = 3; i < 4; j = i++) {
      var xi = pts[i][0], yi = pts[i][1], xj = pts[j][0], yj = pts[j][1];
      if (((yi > y) !== (yj > y)) &&
          (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) inside = !inside;
    }
    return inside;
  }

  function distToSegment(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1;
    var len2 = dx * dx + dy * dy;
    if (!len2) return Math.hypot(px - x1, py - y1);
    var t = ((px - x1) * dx + (py - y1) * dy) / len2;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function roiHitTest(p) {
    var cv = $("roiCanvas");
    var W = cv.width, H = cv.height;
    var pts = roiEd.points;
    var threshold = Math.max(5, 14 * p[2]);
    var best = -1, bestD = Infinity;
    for (var i = 0; i < 4; i++) {
      var dx = pts[i][0] * W - p[0];
      var dy = pts[i][1] * H - p[1];
      var d = Math.hypot(dx, dy);
      if (d < bestD) { bestD = d; best = i; }
    }
    if (bestD <= threshold) return { corner: best, edge: -1, inside: true };
    var eth = Math.max(5, 12 * p[2]);
    for (var k = 0; k < 4; k++) {
      var a = pts[k], b = pts[(k + 1) % 4];
      if (distToSegment(p[0], p[1], a[0] * W, a[1] * H,
                        b[0] * W, b[1] * H) <= eth) {
        return { corner: -1, edge: k, inside: true };
      }
    }
    if (pointInPolygon(p[0] / W, p[1] / H, pts)) {
      return { corner: -1, edge: -1, inside: true };
    }
    return { corner: -1, edge: -1, inside: false };
  }

  function drawRoiGrid(c, W, H) {
    c.save();
    c.lineWidth = Math.max(1, W / 900);
    c.font = Math.max(9, W / 90) + "px Consolas, monospace";
    c.textBaseline = "top";
    for (var i = 1; i < 10; i++) {
      var x = i * 0.1 * W;
      c.strokeStyle = i % 2 === 0 ? "rgba(61,220,132,.38)" : "rgba(61,220,132,.16)";
      c.beginPath(); c.moveTo(x, 0); c.lineTo(x, H); c.stroke();
      if (i % 2 === 0) {
        c.fillStyle = "rgba(120,240,170,.85)";
        c.fillText((i * 0.1).toFixed(1), x + 3, 4);
      }
    }
    for (var k = 1; k < 10; k++) {
      var y = k * 0.1 * H;
      c.strokeStyle = k % 2 === 0 ? "rgba(61,220,132,.38)" : "rgba(61,220,132,.16)";
      c.beginPath(); c.moveTo(0, y); c.lineTo(W, y); c.stroke();
      if (k % 2 === 0) {
        c.fillStyle = "rgba(120,240,170,.85)";
        c.fillText((k * 0.1).toFixed(1), 4, y + 2);
      }
    }
    c.restore();
  }

  function roiDraw() {
    var cv = $("roiCanvas");
    if (!cv || !roiEd.img || !roiEd.points) return;
    var W = roiEd.img.naturalWidth, H = roiEd.img.naturalHeight;
    if (!W || !H) return;
    cv.width = W; cv.height = H;
    var c = cv.getContext("2d");
    c.clearRect(0, 0, W, H);
    c.drawImage(roiEd.img, 0, 0, W, H);
    var grid = $("roiGrid");
    if (grid && grid.checked) drawRoiGrid(c, W, H);

    var pts = roiEd.points.map(function (p) { return [p[0] * W, p[1] * H]; });
    c.beginPath();
    c.moveTo(pts[0][0], pts[0][1]);
    for (var i = 1; i < 4; i++) c.lineTo(pts[i][0], pts[i][1]);
    c.closePath();
    c.fillStyle = "rgba(255,176,32,.14)";
    c.fill();
    c.strokeStyle = "#ffb020";
    c.lineWidth = Math.max(2, W / 500);
    c.stroke();

    var font = Math.max(11, W / 80);
    var radius = Math.max(4, W / 160);
    c.font = "600 " + font + "px Consolas, monospace";
    c.textBaseline = "middle";
    for (var j = 0; j < 4; j++) {
      var x = pts[j][0], y = pts[j][1];
      c.beginPath();
      c.arc(x, y, radius, 0, Math.PI * 2);
      c.fillStyle = ROI_COLORS[j];
      c.fill();
      c.strokeStyle = "#08111c";
      c.lineWidth = Math.max(1, W / 900);
      c.stroke();

      var label = "P" + (j + 1) + " " + roiEd.points[j][0].toFixed(3) +
        "," + roiEd.points[j][1].toFixed(3);
      var tw = c.measureText(label).width;
      var lx = Math.min(Math.max(6, x - tw / 2), W - tw - 6);
      var ly = (j >= 2) ? (y - radius - font) : (y + radius + font);
      ly = Math.min(Math.max(font, ly), H - font * 0.6);
      c.fillStyle = "rgba(0,0,0,.68)";
      c.fillRect(lx - 4, ly - font * 0.7, tw + 8, font * 1.4);
      c.fillStyle = ROI_COLORS[j];
      c.fillText(label, lx, ly);
    }
  }

  function pushRoiHistory() {
    if (!roiEd.points) return;
    roiEd.history.push(roiEd.points.map(function (p) { return [p[0], p[1]]; }));
    if (roiEd.history.length > 50) roiEd.history.shift();
  }

  function roiPointerDown(e) {
    if (!roiEd.img || !roiEd.points) return;
    var p = roiCanvasPoint(e);
    var hit = roiHitTest(p);
    if (!hit.inside) return;
    pushRoiHistory();
    roiEd.start = [p[0] / $("roiCanvas").width, p[1] / $("roiCanvas").height];
    roiEd.snapshot = roiEd.points.map(function (q) { return [q[0], q[1]]; });
    roiEd.drag = hit.corner;
    roiEd.edge = hit.edge;
    roiEd.whole = (hit.corner < 0 && hit.edge < 0);
    try { $("roiCanvas").setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  }

  function roiPointerMove(e) {
    if (!roiEd.img || !roiEd.points) return;
    if (roiEd.drag < 0 && roiEd.edge < 0 && !roiEd.whole) return;
    var cv = $("roiCanvas");
    var p = roiCanvasPoint(e);
    var nx = p[0] / cv.width, ny = p[1] / cv.height;
    if (roiEd.drag >= 0) {
      roiEd.points[roiEd.drag] = [clamp01(nx), clamp01(ny)];
    } else if (roiEd.edge >= 0) {
      var i1 = roiEd.edge, i2 = (roiEd.edge + 1) % 4;
      var a = roiEd.snapshot[i1], b = roiEd.snapshot[i2];
      var dx = nx - roiEd.start[0], dy = ny - roiEd.start[1];
      var minX = Math.min(a[0], b[0]), maxX = Math.max(a[0], b[0]);
      var minY = Math.min(a[1], b[1]), maxY = Math.max(a[1], b[1]);
      dx = Math.max(0.001 - minX, Math.min(0.999 - maxX, dx));
      dy = Math.max(0.001 - minY, Math.min(0.999 - maxY, dy));
      roiEd.points[i1] = [a[0] + dx, a[1] + dy];
      roiEd.points[i2] = [b[0] + dx, b[1] + dy];
    } else {
      var wx = nx - roiEd.start[0], wy = ny - roiEd.start[1];
      var mnX = 1, mxX = 0, mnY = 1, mxY = 0;
      roiEd.snapshot.forEach(function (q) {
        mnX = Math.min(mnX, q[0]); mxX = Math.max(mxX, q[0]);
        mnY = Math.min(mnY, q[1]); mxY = Math.max(mxY, q[1]);
      });
      wx = Math.max(0.001 - mnX, Math.min(0.999 - mxX, wx));
      wy = Math.max(0.001 - mnY, Math.min(0.999 - mxY, wy));
      roiEd.points = roiEd.snapshot.map(function (q) { return [q[0] + wx, q[1] + wy]; });
    }
    roiDraw();
    updateRoiUi();
    scheduleRoiSave();
    e.preventDefault();
  }

  function roiPointerUp(e) {
    if (roiEd.drag < 0 && roiEd.edge < 0 && !roiEd.whole) return;
    roiEd.drag = -1;
    roiEd.edge = -1;
    roiEd.whole = false;
    try { $("roiCanvas").releasePointerCapture(e.pointerId); } catch (err) {}
    if (roiEd.dirty) scheduleRoiSave();
  }

  async function roiCaptureFrame() {
    if (!cameraReady()) {
      setRoiStatus("摄像头无信号，正在自动重连…", "warn");
      return;
    }
    setRoiStatus("正在抓取画面…");
    try {
      var r = await fetch("/api/camera/frame?wait=1&t=" + Date.now(), { cache: "no-store" });
      if (!r.ok) {
        var msg = "抓取失败：HTTP " + r.status;
        try {
          var j = await r.json();
          if (j && j.error) msg = j.error;
        } catch (err) {}
        throw new Error(msg);
      }
      var blob = await r.blob();
      var url = URL.createObjectURL(blob);
      await new Promise(function (resolve, reject) {
        var im = new Image();
        im.onload = function () {
          if (roiEd.url) URL.revokeObjectURL(roiEd.url);
          roiEd.url = url;
          roiEd.img = im;
          roiEd.imageSize = [im.naturalWidth, im.naturalHeight];
          resolve();
        };
        im.onerror = function () {
          URL.revokeObjectURL(url);
          reject(new Error("画面解码失败"));
        };
        im.src = url;
      });
      roiDraw();
      updateRoiUi();
      setRoiStatus("画面已抓取 " + roiEd.imageSize[0] + "×" + roiEd.imageSize[1] +
        "，拖动角点、边线或整体后保存", "ok");
    } catch (e) {
      setRoiStatus("抓取失败：" + e.message, "err");
    }
  }

  function scheduleRoiSave() {
    if (!roiEd.img) return;
    roiEd.dirty = true;
    clearTimeout(roiEd.timer);
    roiEd.timer = setTimeout(roiSaveNow, 800);
  }

  async function roiSaveNow(force) {
    if (!roiEd.img || !roiEd.points) return;
    if (!force && !roiEd.dirty) return;
    if (roiEd.saving) { roiEd.pending = true; return; }
    roiEd.saving = true;
    var group = roiEd.group || cam.group;
    var roi = roiString(roiEd.points);
    setRoiStatus("正在保存…");
    try {
      await api("/api/roi", {
        group: group, roi: roi, image_size: roiEd.imageSize,
        calibrated_by: "engineering"
      });
      state.roiMap = state.roiMap || {};
      state.roiMap[group] = roi;
      await refreshStatus(false);
      drawOverlay();
      drawConsoleOverlay();
      updateReadiness();
      updateStepBadges();
      refreshEngRoiList();
      setPhase(state.phase);
      roiEd.dirty = false;
      setRoiStatus("已保存 · " +
        new Date().toLocaleTimeString("zh-CN", { hour12: false }), "ok");
    } catch (e) {
      setRoiStatus("保存失败：" + e.message, "err");
    } finally {
      roiEd.saving = false;
      if (roiEd.pending) {
        roiEd.pending = false;
        if (roiEd.dirty) scheduleRoiSave();
      }
    }
  }

  function bindRoiEditor() {
    var cv = $("roiCanvas");
    if (!cv) return;
    cv.addEventListener("pointerdown", roiPointerDown);
    cv.addEventListener("pointermove", roiPointerMove);
    cv.addEventListener("pointerup", roiPointerUp);
    cv.addEventListener("pointercancel", roiPointerUp);
    $("roiFreeze").addEventListener("click", function () { roiCaptureFrame(); });
    $("roiUndo").addEventListener("click", function () {
      if (!roiEd.history.length) return;
      roiEd.points = roiEd.history.pop();
      roiDraw();
      updateRoiUi();
      scheduleRoiSave();
    });
    $("roiFull").addEventListener("click", function () {
      if (!roiEd.img) return;
      pushRoiHistory();
      roiEd.points = [[0.02, 0.98], [0.98, 0.98], [0.98, 0.02], [0.02, 0.02]];
      roiDraw();
      updateRoiUi();
      scheduleRoiSave();
    });
    $("roiSave").addEventListener("click", function () { roiSaveNow(true); });
    $("roiGrid").addEventListener("change", roiDraw);
    var grid = $("engGrid");
    if (grid) grid.addEventListener("change", drawOverlay);
  }

  async function engCapture(role) {
    try {
      if (!state.session || !state.session.id) {
        var s = await api("/api/session/start", { group: cam.group });
        state.session = s.session;
      }
      if (cam.auto) await api("/api/camera/select", { auto: false });
      var r = await api("/api/session/capture", { role: role });
      state.session = r.session;
      updateConsoleChrome();
      if (role === "ref") log("已拍空轨参照 " + (r.session.ref || ""), "ok");
      else log("已拍待检帧，共 " + r.session.curs.length + " 帧", "ok");
      refreshEngFrame();
    } catch (e) { log(e.message, "err"); }
  }

  async function engDetect(auto) {
    try {
      var minHits = parseInt($("engHits").value, 10) || 2;
      var polarity = $("engPolarity").value;
      log(auto ? "开始一键模拟任务…" : "开始检测…");
      var r;
      if (auto) {
        r = await api("/api/session/auto-run", { group: cam.group, min_hits: minHits, polarity: polarity });
      } else {
        r = await api("/api/session/detect", { min_hits: minHits, polarity: polarity });
      }
      state.session = r.session || state.session;
      state.result = r;
      setPhase("result");
      renderConsoleResult(r);
      updateConsoleChrome();
      $("engResult").innerHTML = (r.alarm
        ? '<span style="color:var(--err);font-weight:700;">有残留：确认 ' + r.confirmed.length + ' 处</span>'
        : '<span style="color:var(--ok);font-weight:700;">无残留</span>') +
        ' · ' + r.frames.length + ' 帧 · ' + r.elapsed_ms + ' ms · ' +
        '<a class="link" href="#/history/' + encodeURIComponent(r.record.id) + '">查看详情</a>';
      log("检测完成：" + (r.alarm ? "有残留" : "无残留"), r.alarm ? "warn" : "ok");
    } catch (e) {
      log(e.message, "err");
      $("engResult").textContent = "检测失败：" + e.message;
    }
  }

  /* ================= 样本测试 ================= */
  var SAMPLE_GROUP = "1";
  var sampleFiles = { ref: null, curs: [] };
  var sampleBusy = false;

  function fileToItem(file) {
    return new Promise(function (resolve, reject) {
      var fr = new FileReader();
      fr.onload = function () {
        var s = String(fr.result || "");
        resolve({ name: file.name, data: s.indexOf(",") >= 0 ? s.split(",")[1] : s });
      };
      fr.onerror = function () { reject(new Error("读取文件失败：" + file.name)); };
      fr.readAsDataURL(file);
    });
  }

  function refreshSampleButtons() {
    $("sampleRun").disabled = sampleBusy || !(sampleFiles.ref && sampleFiles.curs.length);
  }

  function updateSampleRoiHint() {
    var el = $("sampleRoiHint");
    if (!el) return;
    var info = roiInfoFor(SAMPLE_GROUP);
    var text;
    if (info && info.ready) {
      text = "工程 ROI：" +
        (info.calibrated_by === "engineering" ? "现场已校准" : "已标定") +
        " · 样本页调整只作用于本次";
    } else {
      text = "工程尚未标定 ROI · 本次从算法默认 ROI 起步";
    }
    el.textContent = text;
    var el2 = $("sampleRoiHint2");
    if (el2) el2.textContent = text;
  }

  /* ---------- 样本 ROI 画布 ---------- */
  var sRoiEd = { img: null, url: null, size: null, group: null, points: null, drag: -1 };

  function sampleRoiDraw() {
    var cv = $("sampleRoiCanvas");
    if (!cv) return;
    var c = cv.getContext("2d");
    c.clearRect(0, 0, cv.width, cv.height);
    if (!sRoiEd.img) return;
    c.drawImage(sRoiEd.img, 0, 0, cv.width, cv.height);
    var pts = sRoiEd.points;
    if (!pts) return;
    var W = cv.width, H = cv.height;
    var lw = Math.max(2, Math.round(W / 400));
    c.save();
    c.beginPath();
    pts.forEach(function (p, i) {
      var x = p[0] * W, y = p[1] * H;
      if (i === 0) c.moveTo(x, y); else c.lineTo(x, y);
    });
    c.closePath();
    c.fillStyle = "rgba(255,176,32,0.10)";
    c.fill();
    c.strokeStyle = "#ffb020";
    c.lineWidth = lw;
    c.stroke();
    var r = Math.max(6, Math.round(W / 140));
    var fs = Math.max(12, Math.round(W / 55));
    c.font = fs + "px sans-serif";
    pts.forEach(function (p, i) {
      var x = p[0] * W, y = p[1] * H;
      c.beginPath();
      c.arc(x, y, r, 0, Math.PI * 2);
      c.fillStyle = "#ffb020";
      c.fill();
      c.strokeStyle = "#05070a";
      c.lineWidth = Math.max(1, lw - 1);
      c.stroke();
      c.fillStyle = "#fff";
      c.fillText("P" + (i + 1), x + r + 4, y - r - 4);
    });
    c.restore();
  }

  function updateSampleRoiUi() {
    var has = !!(sRoiEd.img && sRoiEd.points);
    var save = $("sampleRoiSave"), empty = $("sampleRoiEmpty"), st = $("sampleRoiStatus");
    if (save) save.disabled = !has;
    if (empty) {
      empty.hidden = !!sRoiEd.img;
      if (!sRoiEd.img) empty.textContent = "先在上方选择空轨参照图";
    }
    if (st && has) {
      st.textContent = "拖动 P1–P4 调整，只用于本次样本";
    } else if (st) {
      st.textContent = "先上传空轨参照图";
    }
  }

  function sampleRoiLoadImage(file) {
    if (sRoiEd.url) { URL.revokeObjectURL(sRoiEd.url); sRoiEd.url = null; }
    sRoiEd.img = null; sRoiEd.size = null; sRoiEd.points = null; sRoiEd.drag = -1;
    if (!file) { sampleRoiDraw(); updateSampleRoiUi(); return; }
    var url = URL.createObjectURL(file);
    var im = new Image();
    im.onload = function () {
      sRoiEd.url = url;
      sRoiEd.img = im;
      sRoiEd.size = [im.naturalWidth, im.naturalHeight];
      sRoiEd.group = SAMPLE_GROUP;
      sRoiEd.points = parseRoi(state.roiMap && state.roiMap[sRoiEd.group]) || defaultRoi();
      var cv = $("sampleRoiCanvas");
      cv.width = im.naturalWidth;
      cv.height = im.naturalHeight;
      sampleRoiDraw();
      updateSampleRoiUi();
    };
    im.onerror = function () { URL.revokeObjectURL(url); };
    im.src = url;
  }

  function sampleRoiGroupChange() {
    if (!sRoiEd.img) return;
    sRoiEd.group = SAMPLE_GROUP;
    sRoiEd.points = parseRoi(state.roiMap && state.roiMap[sRoiEd.group]) || defaultRoi();
    sampleRoiDraw();
    updateSampleRoiUi();
  }

  function sampleRoiPoint(e) {
    var cv = $("sampleRoiCanvas");
    var r = cv.getBoundingClientRect();
    return [
      (e.clientX - r.left) * cv.width / Math.max(1, r.width),
      (e.clientY - r.top) * cv.height / Math.max(1, r.height)
    ];
  }

  function sampleRoiHit(p) {
    var cv = $("sampleRoiCanvas");
    var r = cv.getBoundingClientRect();
    var th = 16 * cv.width / Math.max(1, r.width);
    var best = -1, bd = th * th;
    sRoiEd.points.forEach(function (q, i) {
      var dx = q[0] * cv.width - p[0];
      var dy = q[1] * cv.height - p[1];
      var d = dx * dx + dy * dy;
      if (d < bd) { bd = d; best = i; }
    });
    return best;
  }

  function sampleRoiDown(e) {
    if (!sRoiEd.img || !sRoiEd.points) return;
    var i = sampleRoiHit(sampleRoiPoint(e));
    if (i < 0) return;
    sRoiEd.drag = i;
    try { $("sampleRoiCanvas").setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  }

  function sampleRoiMove(e) {
    if (sRoiEd.drag < 0) return;
    var cv = $("sampleRoiCanvas");
    var p = sampleRoiPoint(e);
    sRoiEd.points[sRoiEd.drag] = [clamp01(p[0] / cv.width), clamp01(p[1] / cv.height)];
    sampleRoiDraw();
  }

  function sampleRoiUp(e) {
    if (sRoiEd.drag < 0) return;
    sRoiEd.drag = -1;
    try { $("sampleRoiCanvas").releasePointerCapture(e.pointerId); } catch (err) {}
    var st = $("sampleRoiStatus");
    if (st) st.textContent = "已调整，将用于本次样本检测";
  }

  function sampleRoiResetToSaved() {
    if (!sRoiEd.img) return;
    sRoiEd.group = SAMPLE_GROUP;
    sRoiEd.points = parseRoi(state.roiMap && state.roiMap[sRoiEd.group]) || defaultRoi();
    sampleRoiDraw();
    updateSampleRoiUi();
  }

  function sampleRoiFillDefault() {
    if (!sRoiEd.img) return;
    sRoiEd.points = defaultRoi();
    sampleRoiDraw();
    var st = $("sampleRoiStatus");
    if (st) st.textContent = "已填入算法默认 ROI，仅用于本次样本";
  }

  function sampleRoiSaveNow() {
    if (!sRoiEd.img || !sRoiEd.points) return;
    var st = $("sampleRoiStatus");
    if (st) st.textContent = "ROI 已应用到本次样本（不影响工程设置）";
  }

  function bindSamples() {
    $("sampleRef").addEventListener("change", function (e) {
      var f = e.target.files && e.target.files[0];
      sampleFiles.ref = f || null;
      $("sampleRefInfo").textContent = f ? (f.name + " · " + Math.round(f.size / 1024) + " KB") : "未选择";
      var img = $("sampleRefThumb");
      if (f) { img.src = URL.createObjectURL(f); img.hidden = false; }
      else { img.hidden = true; img.removeAttribute("src"); }
      sampleRoiLoadImage(f || null);
      refreshSampleButtons();
    });
    var sCv = $("sampleRoiCanvas");
    if (sCv) {
      sCv.addEventListener("pointerdown", sampleRoiDown);
      sCv.addEventListener("pointermove", sampleRoiMove);
      sCv.addEventListener("pointerup", sampleRoiUp);
      sCv.addEventListener("pointercancel", sampleRoiUp);
    }
    if ($("sampleRoiSave")) $("sampleRoiSave").addEventListener("click", sampleRoiSaveNow);
    if ($("sampleRoiReset")) $("sampleRoiReset").addEventListener("click", sampleRoiResetToSaved);
    if ($("sampleRoiDefault")) $("sampleRoiDefault").addEventListener("click", sampleRoiFillDefault);
    SAMPLE_ADV.forEach(function (pair) {
      var el = $(pair[0]);
      if (el) el.addEventListener("change", scheduleSaveSampleParams);
    });
    $("sampleCurs").addEventListener("change", function (e) {
      var files = Array.prototype.slice.call(e.target.files || []);
      if (files.length > 10) { files = files.slice(0, 10); }
      sampleFiles.curs = files;
      $("sampleCurInfo").textContent = files.length ? ("已选 " + files.length + " 张") : "未选择";
      var box = $("sampleCurThumbs");
      box.innerHTML = "";
      files.forEach(function (f) {
        var fig = document.createElement("figure");
        var im = document.createElement("img");
        im.src = URL.createObjectURL(f);
        var cap = document.createElement("figcaption");
        cap.textContent = f.name;
        fig.appendChild(im);
        fig.appendChild(cap);
        box.appendChild(fig);
      });
      refreshSampleButtons();
    });
    $("sampleRun").addEventListener("click", runSampleTest);
    $("sfltResult").addEventListener("change", function () {
      sampleState.offset = 0;
      loadSampleList();
    });
    $("sampleRefresh").addEventListener("click", function () { loadSampleList(); });
    $("samplePrev").addEventListener("click", function () {
      sampleState.offset = Math.max(0, sampleState.offset - sampleState.limit);
      loadSampleList();
    });
    $("sampleNext").addEventListener("click", function () {
      sampleState.offset += sampleState.limit;
      loadSampleList();
    });
  }

  async function runSampleTest() {
    if (sampleBusy || !sampleFiles.ref || !sampleFiles.curs.length) return;
    sampleBusy = true;
    refreshSampleButtons();
    $("sampleRun").innerHTML = "检测中…<small>上传并分析图像</small>";
    $("sampleStatus").textContent = "正在读取图像…";
    try {
      var jobs = [fileToItem(sampleFiles.ref)];
      sampleFiles.curs.forEach(function (f) { jobs.push(fileToItem(f)); });
      var all = await Promise.all(jobs);
      $("sampleStatus").textContent = "已上传，正在检测…";
      var body = {
        group: SAMPLE_GROUP,
        polarity: $("samplePolarity").value,
        min_hits: parseInt($("sampleHits").value, 10) || 1,
        params: collectSampleAdvanced(),
        ref: all[0],
        curs: all.slice(1)
      };
      if ($("sampleRoiUseDefault") && $("sampleRoiUseDefault").checked) {
        body.roi = "default";
      } else if (sRoiEd.img && sRoiEd.points) {
        body.roi = roiString(sRoiEd.points);
      }
      var r = await api("/api/sample/test", body);
      $("sampleResult").innerHTML = resultHtml(r) +
        '<div class="link-row"><a class="link" href="' + r.dir_url + '" target="_blank">打开本次样本目录</a></div>';
      $("sampleStatus").textContent = (r.roi_source === "default" ? "本次使用算法默认 ROI · " : "") +
        "完成：" + (r.alarm ? "有残留" : "无残留") + " · " + r.frames.length + " 帧 · " + r.elapsed_ms + " ms";
      log("样本测试完成：" + (r.alarm ? "有残留" : "无残留"), r.alarm ? "warn" : "ok");
      loadSampleList();
    } catch (e) {
      $("sampleStatus").textContent = "失败：" + e.message;
      $("sampleResult").innerHTML = '<div class="empty">检测失败：' + esc(e.message) + "</div>";
    } finally {
      sampleBusy = false;
      refreshSampleButtons();
      $("sampleRun").innerHTML = "开始检测<small>上传完成后点击</small>";
    }
  }

  /* ---------- 样本记录列表 ---------- */
  var sampleState = { offset: 0, limit: 20, total: 0 };
  var appendFiles = [];

  async function loadSampleList() {
    var rows = $("sampleRows");
    if (!rows) return;
    try {
      var q = "?limit=" + sampleState.limit + "&offset=" + sampleState.offset +
        "&result=" + encodeURIComponent($("sfltResult").value);
      var d = await api("/api/samples" + q);
      sampleState.total = d.total;
      $("sampleTotal").textContent = "（共 " + d.total + " 条）";
      rows.innerHTML = "";
      if (!d.items.length) {
        rows.innerHTML = '<tr><td colspan="9" class="empty">还没有样本记录。</td></tr>';
      }
      d.items.forEach(function (it) {
        var detailUrl = "#/sample/" + encodeURIComponent(it.id);
        var tr = document.createElement("tr");
        tr.innerHTML =
          "<td>" + (it.thumb ? '<a href="' + detailUrl + '"><img class="sth" loading="lazy" src="' + it.thumb + '"></a>' : "--") + "</td>" +
          "<td>" + esc(fmtTime(it.created_at)) + "</td>" +
          '<td><a class="link" href="' + detailUrl + '">' + esc(it.id) + "</a></td>" +
          "<td>" + it.frames_count + "</td>" +
          '<td><span class="tag ' + (it.alarm ? "bad" : "ok") + '">' + (it.alarm ? "有残留" : "正常") + "</span></td>" +
          "<td>" + it.confirmed_count + "</td>" +
          "<td>" + (it.uploads || 1) + "</td>" +
          "<td>" + (it.elapsed_ms != null ? it.elapsed_ms + " ms" : "--") + "</td>" +
          '<td><a class="link" href="' + detailUrl + '">详情/追加</a> <button class="mini" data-del="' + esc(it.id) + '">删除</button></td>';
        rows.appendChild(tr);
      });
      rows.querySelectorAll("button[data-del]").forEach(function (b) {
        b.addEventListener("click", function () { deleteSample(b.dataset.del, false); });
      });
      var page = Math.floor(sampleState.offset / sampleState.limit) + 1;
      var pages = Math.max(1, Math.ceil(sampleState.total / sampleState.limit));
      $("samplePageInfo").textContent = "第 " + page + " / " + pages + " 页";
      $("samplePrev").disabled = sampleState.offset <= 0;
      $("sampleNext").disabled = sampleState.offset + sampleState.limit >= sampleState.total;
    } catch (e) {
      rows.innerHTML = '<tr><td colspan="9" class="empty">加载失败：' + esc(e.message) + "</td></tr>";
    }
  }

  async function deleteSample(id, backToList) {
    if (!confirm("确定删除样本记录 " + id + " 及其全部图像？")) return;
    try {
      await api("/api/samples/" + encodeURIComponent(id), null, "DELETE");
      log("已删除样本 " + id, "ok");
      if (backToList) location.hash = "#/samples";
      loadSampleList();
    } catch (e) { alert("删除失败：" + e.message); }
  }

  async function runAppend() {
    if (!detailId) return;
    var btn = $("appendRun");
    btn.disabled = true;
    $("appendStatus").textContent = "正在读取图像…";
    try {
      var items = await Promise.all(appendFiles.map(fileToItem));
      $("appendStatus").textContent = "正在重新分析…";
      var r = await api("/api/samples/" + encodeURIComponent(detailId) + "/append", {
        curs: items,
        polarity: $("appendPolarity").value,
        min_hits: parseInt($("appendHits").value, 10) || 1
      });
      appendFiles = [];
      await loadDetail(detailId, "sample");
      loadSampleList();
      log("样本追加/重算完成：" + (r.alarm ? "有残留" : "无残留"), r.alarm ? "warn" : "ok");
    } catch (e) {
      $("appendStatus").textContent = "失败：" + e.message;
      btn.disabled = false;
    }
  }

  /* ================= 绑定 ================= */
  function bind() {
    bindSamples();
    bindRoiEditor();
    window.addEventListener("hashchange", route);

    $("btnPrimary").addEventListener("click", function () {
      if (state.busy) return;
      if (state.phase === "idle") startTask();
      else if (state.phase === "running") completeTask();
      else nextTask();
    });
    $("btnSecondary").addEventListener("click", function () {
      if (state.busy) return;
      state.session = null;
      state.result = null;
      $("consoleResult").innerHTML = '<div class="empty">尚未检测。完成出药后点击“出药完成”，这里会显示残留判定。</div>';
      setPhase("idle");
      updateConsoleChrome();
    });

    $("btnFilter").addEventListener("click", function () { loadHistory(0); });
    $("btnReset").addEventListener("click", function () {
      $("fFrom").value = ""; $("fTo").value = ""; $("fResult").value = "";
      loadHistory(0);
    });
    $("btnExport").addEventListener("click", function () {
      var q = [];
      if ($("fFrom").value) q.push("from=" + encodeURIComponent($("fFrom").value));
      if ($("fTo").value) q.push("to=" + encodeURIComponent($("fTo").value));
      if ($("fResult").value) q.push("result=" + encodeURIComponent($("fResult").value));
      location.href = "/api/history/export.csv" + (q.length ? ("?" + q.join("&")) : "");
    });
    $("btnPrev").addEventListener("click", function () { loadHistory(hist.offset - hist.limit); });
    $("btnNext").addEventListener("click", function () { loadHistory(hist.offset + hist.limit); });

    $("engModeVirtual").addEventListener("click", function () { selectMode("virtual"); });
    $("engModeWebcam").addEventListener("click", function () { selectMode("webcam"); });
    $("engReconnect").addEventListener("click", reconnectCam);
    $("engCamIndex").addEventListener("change", function () {
      selectCamIndex(parseInt($("engCamIndex").value, 10) || 0);
    });
    $("engPreview").addEventListener("load", function () {
      $("engHint").style.display = "none";
      drawOverlay();
    });
    $("engPreview").addEventListener("error", function () {
      $("engHint").style.display = "flex";
      $("engHint").textContent = "相机画面不可用，正在重连…";
      restartStream($("engPreview"));
    });
    $("consolePreview").addEventListener("load", function () {
      $("consoleHint").style.display = "none";
      drawConsoleOverlay();
    });
    $("consolePreview").addEventListener("error", function () {
      $("consoleHint").style.display = "flex";
      $("consoleHint").textContent = "相机画面不可用，正在重连…";
      restartStream($("consolePreview"));
    });
    $("engPrev").addEventListener("click", function () {
      var n = cam.frames.length;
      if (n) selectIndex((cam.index - 1 + n) % n);
    });
    $("engNext").addEventListener("click", function () {
      var n = cam.frames.length;
      if (n) selectIndex((cam.index + 1) % n);
    });
    var slider = $("engSlider");
    slider.addEventListener("pointerdown", function () { sliderDragging = true; });
    slider.addEventListener("pointerup", function () {
      sliderDragging = false;
      selectIndex(parseInt(slider.value, 10) || 0);
    });
    slider.addEventListener("change", function () {
      sliderDragging = false;
      selectIndex(parseInt(slider.value, 10) || 0);
    });
    $("engAuto").addEventListener("change", function () {
      api("/api/camera/select", { auto: $("engAuto").checked }).then(function (j) {
        applyCamera(j.camera);
      }).catch(function (e) { log(e.message, "err"); });
    });
    [
      "engPolarity", "engHits", "engBurst", "engInterval", "engScales",
      "engAutoK", "engAutoFloor", "engMinArea", "engMorph", "engMaxArea",
      "engMatchRadius", "engAbsK", "engAbsFloor"
    ].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener("change", scheduleSaveParams);
    });
    $("engNew").addEventListener("click", function () {
      api("/api/session/start", { group: cam.group }).then(function (j) {
        state.session = j.session;
        state.result = null;
        updateConsoleChrome();
        log("已新建任务 " + j.session.id, "ok");
      }).catch(function (e) { log(e.message, "err"); });
    });
    $("engRef").addEventListener("click", function () { engCapture("ref"); });
    $("engCur").addEventListener("click", function () { engCapture("cur"); });
    $("engDetect").addEventListener("click", function () { engDetect(false); });
    $("engAutoRun").addEventListener("click", function () { engDetect(true); });
    window.addEventListener("resize", function () {
      drawOverlay();
      drawConsoleOverlay();
    });
  }

  function tick() {
    if (!state.busy) {
      api("/api/tool/status").then(function (j) {
        setConn(true, "服务已连接");
        state.roiReady = !!j.roi_ready;
        state.roi = j.roi || null;
        if (state.view === "engineering" || state.phase === "idle") {
          applyCamera(j.camera);
          refreshEngRoiList();
        }
        updateSampleRoiHint();
      }).catch(function (e) { setConn(false, e.message); });
    }
  }

  async function init() {
    bind();
    await refreshStatus(true);
    await loadRoi();
    await route();
    setInterval(tick, 1200);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
