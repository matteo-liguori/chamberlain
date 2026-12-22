"use strict";
// Pairing by scanning the PC's QR code with this device's camera, inside the page: an iPhone
// home-screen app cannot open the link from the system camera. `scanPairing(panel, onCode, onFail)`
// opens the rear camera in `panel`, reads frames with jsQR (vendor/jsQR.js, loaded only now) and
// calls `onCode(code)` once for `https://<this host>/#pair=<code>`. Any other code is ignored. It
// returns `stop()`, which also runs on Cancel and by itself once the panel has left the page.
(function () {
  var viewer = window.ChamberlainViewer;
  var el = viewer.el;
  var LINK = "https://" + window.location.host + "/#pair=";
  var CODE = /^[A-Za-z0-9_-]{16,64}$/;
  var FRAME_MS = 150;
  var MAX_SIDE = 640;
  var NO_CAMERA = "The camera is refused or missing here. Paste the link instead.";

  function decoder() {
    if (window.jsQR) return Promise.resolve();
    return new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = "/static/vendor/jsQR.js";
      script.onload = resolve;
      script.onerror = reject;
      document.head.appendChild(script);
    });
  }

  viewer.scanPairing = function (panel, onCode, onFail) {
    var video = el("video", { class: "scan-video", playsinline: "", "aria-label": "Camera" });
    video.muted = true;
    var canvas = document.createElement("canvas");
    var stream = null;
    var timer = 0;
    var stopped = false;

    function stop() {
      stopped = true;
      clearTimeout(timer);
      if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
      stream = null;
      video.srcObject = null;
      panel.replaceChildren();
    }

    function look() {
      if (stopped) return;
      if (!video.isConnected) { stop(); return; }
      if (video.videoWidth) {
        var scale = Math.min(1, MAX_SIDE / Math.max(video.videoWidth, video.videoHeight));
        canvas.width = Math.round(video.videoWidth * scale);
        canvas.height = Math.round(video.videoHeight * scale);
        var context = canvas.getContext("2d", { willReadFrequently: true });
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        var image = context.getImageData(0, 0, canvas.width, canvas.height);
        var found = window.jsQR(image.data, image.width, image.height, { inversionAttempts: "dontInvert" });
        var code = found && found.data.indexOf(LINK) === 0 ? found.data.slice(LINK.length) : "";
        if (CODE.test(code)) { stop(); onCode(code); return; }
      }
      timer = setTimeout(look, FRAME_MS);
    }

    function fail() {
      stop();
      onFail(NO_CAMERA);
    }

    panel.replaceChildren(video, el("p", {}, el("button", { class: "act", text: "Cancel", onclick: stop })));
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { fail(); return stop; }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }).then(function (opened) {
      stream = opened;
      if (stopped) { stop(); return null; }
      video.srcObject = opened;
      return Promise.all([video.play(), decoder()]).then(look);
    }).catch(function () { if (!stopped) fail(); else stop(); });
    return stop;
  };
})();
