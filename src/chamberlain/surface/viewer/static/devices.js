"use strict";
// Devices on the owner's tailnet, from the PC viewer only: the list with Revoke, and Add a device,
// a one-time pairing link as a QR code with its text under it. While the dialog is open it asks for
// a new code every 10 seconds, each valid for about 20, so a code scanned as it changes still works.
// The server answers `GET /api/devices` only when `viewer.tailnet_name` is set and the request is
// from the PC, so the button shows only then. The code is drawn from one SVG path: nothing is loaded
// and no markup is parsed.
(function () {
  var viewer = window.ChamberlainViewer;
  var el = viewer.el;
  var SVG = "http://www.w3.org/2000/svg";
  var added = false;
  var NEW_CODE_MS = 10000;

  function svg(tag, attributes) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attributes).forEach(function (name) { node.setAttribute(name, attributes[name]); });
    return node;
  }

  function qrCode(qr) {
    var span = qr.size + 4;
    var picture = svg("svg", { viewBox: "0 0 " + span + " " + span, class: "qr", role: "img", "aria-label": "Pairing QR code", "shape-rendering": "crispEdges" });
    picture.appendChild(svg("rect", { width: span, height: span, fill: "#ffffff" }));
    picture.appendChild(svg("path", { d: qr.path, fill: "#000000", transform: "translate(2 2)" }));
    return picture;
  }

  function open() {
    var box = el("dialog", { class: "devices-dialog", "aria-label": "Devices" });
    box.addEventListener("close", function () { clearInterval(timer); box.remove(); });
    var list = el("div", {});
    var pairing = el("div", {});
    var status = el("p", { class: "warn" });
    var timer = 0;

    function draw() {
      viewer.api("GET", "/api/devices").then(function (data) {
        list.replaceChildren(el("p", { class: "muted", text: "Reached at https://" + data.tailnet }));
        if (!data.devices.length) list.appendChild(el("p", { class: "muted", text: "No device is paired." }));
        data.devices.forEach(function (device) {
          list.appendChild(el("p", { class: "device" },
            el("strong", { text: device.name }), " paired " + viewer.when(device.paired_at) + " ",
            el("button", { class: "act", text: "Revoke", "aria-label": "Revoke " + device.name, onclick: function () {
              viewer.api("POST", "/api/devices/" + device.id + "/revoke", {}).then(draw, function (error) { status.textContent = error.message; });
            } })));
        });
      }, function (error) { status.textContent = error.message; });
    }

    function pair() {
      clearInterval(timer);
      status.textContent = "";
      var next = function () {
        viewer.api("POST", "/api/devices/pair", {}).then(function (data) {
          if (!box.open) { clearInterval(timer); return; }
          pairing.replaceChildren(
            el("p", { class: "muted", text: "On the device choose Scan the code and point its camera here. The code changes every 10 s. The link below changes too, so copy it fresh; each works once." }),
            qrCode(data.qr),
            el("p", { class: "pair-link", text: data.link }));
        }, function (error) { clearInterval(timer); status.textContent = error.message; });
      };
      next();
      timer = setInterval(next, NEW_CODE_MS);
    }

    box.appendChild(el("h2", { text: "Devices" }));
    box.appendChild(list);
    box.appendChild(el("button", { class: "act primary", text: "Add a device", onclick: pair }));
    box.appendChild(pairing);
    box.appendChild(status);
    box.appendChild(el("p", {}, el("button", { class: "act", text: "Close", onclick: function () { box.close(); } })));
    document.body.appendChild(box);
    box.showModal();
    draw();
  }

  document.addEventListener("chamberlain:preferences", function () {
    if (added) return;
    viewer.api("GET", "/api/devices").then(function () {
      added = true;
      document.querySelector(".masthead").appendChild(el("button", { class: "act devices-button", text: "Devices", onclick: open }));
    }, function () { /* off, or not the PC viewer: no button */ });
  });
})();
