"use strict";
// One email, read in full, in a dialog over the page: `V.openMessage(handle, opener)`. The text
// comes from /api/message/<handle> and goes into the page as text nodes only; no mail markup is
// ever rendered and nothing is loaded from outside. An attachment is fetched through the page's
// own API call (the key travels in a header, never in an address) and shown from a blob: an image
// in the page, a PDF in the browser's own viewer (a link to open it, as a home-screen app may not
// show a frame), a Word or text file as the text the server read from it. A blob takes only a type
// from VIEW_TYPES, or application/octet-stream for a download, so a file that is really a web page
// can never open as one here. The server tells which kind a file is, from its bytes.
(function () {
  var V = window.ChamberlainViewer;
  if (!V) return;
  var el = V.el;
  var VIEW_TYPES = ["application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp"];

  function bytesOf(base64) {
    var raw = window.atob(base64);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function size(bytes) {
    return bytes < 1024 ? bytes + " bytes" : bytes < 1048576 ? Math.round(bytes / 1024) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
  }

  // In the owner's time zone, with the year: old mail is read here too.
  function sent(stamp) {
    try {
      return new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric",
        hour: "2-digit", minute: "2-digit", timeZone: V.zone || "UTC" }).format(new Date(stamp));
    } catch (_) {
      return V.when(stamp);
    }
  }

  function line(label, text) {
    return el("p", { class: "msg-line" }, el("strong", { text: label + " " }), text);
  }

  // `show` fills the region under the file list for one attachment.
  function attachmentView(handle, file, region, urls) {
    var status = el("p", { role: "status", class: "muted", text: "Opening " + file.name + "…" });
    region.replaceChildren(status);
    region.dataset.file = file.id;
    // A reply is dropped when another file was chosen since, or the email was closed.
    function stale() { return !region.isConnected || region.dataset.file !== file.id; }
    V.api("GET", "/api/message/" + encodeURIComponent(handle) + "/attachment?id=" + encodeURIComponent(file.id)).then(function (data) {
      if (stale()) return;
      var bytes = bytesOf(data.data);
      function url(type) {
        var made = URL.createObjectURL(new Blob([bytes], { type: type }));
        urls.push(made);
        return made;
      }
      var download = el("a", { class: "act", href: url("application/octet-stream"), download: data.name, text: "Download" });
      var box = el("div", { class: "msg-file" }, el("h3", { text: data.name + " (" + size(data.size) + ")" }));
      var type = VIEW_TYPES.indexOf(data.type) >= 0 ? data.type : "";
      if (data.view === "image" && type) {
        box.appendChild(el("img", { class: "msg-image", src: url(type), alt: data.name }));
      } else if (data.view === "pdf" && type) {
        box.appendChild(el("a", { class: "act primary", href: url(type), target: "_blank", rel: "noopener noreferrer", text: "Open" }));
      } else if (data.view === "text") {
        box.appendChild(el("div", { class: "msg-text", tabindex: "0", text: data.text || "(It has no text.)" }));
        if (data.cut_short) box.appendChild(el("p", { class: "muted", text: "Only the start is shown. Download it to read the rest." }));
      } else {
        box.appendChild(el("p", { class: "muted", text: "This kind of file cannot be shown here." }));
      }
      box.appendChild(download);
      region.replaceChildren(box);
    }, function (error) { if (!stale()) region.replaceChildren(V.problem(error)); });
  }

  function drawMessage(handle, mail, body, urls) {
    var region = el("div", { class: "msg-region", "aria-live": "polite" });
    body.replaceChildren();
    [
      el("h2", { class: "msg-subject", text: mail.subject || "(no subject)" }),
      line("From", mail.from),
      line("To", mail.to.join(", ")),
      mail.cc.length ? line("Cc", mail.cc.join(", ")) : null,
      line("Date", sent(mail.date)),
      el("div", { class: "msg-body" }, V.linkedText(mail.body || "(The message has no text.)")),
      mail.cut_short ? el("p", { class: "muted", text: "Only the start of this long message is shown." }) : null,
    ].forEach(function (part) { if (part) body.appendChild(part); });
    if (mail.attachments.length) {
      body.appendChild(el("h3", { text: "Files" }));
      var list = el("div", { class: "msg-files" });
      mail.attachments.forEach(function (file) {
        list.appendChild(el("button", { type: "button", class: "act", text: file.name + " (" + size(file.size) + ")",
          onclick: function () { attachmentView(handle, file, region, urls); } }));
      });
      body.appendChild(list);
      body.appendChild(region);
    }
  }

  V.openMessage = function (handle, opener) {
    var urls = [];
    var body = el("div", { text: "Loading…" });
    var dialog = el("dialog", { class: "owner-dialog msg-dialog", "aria-label": "Email" },
      el("div", { class: "msg-bar" }, el("button", { type: "button", class: "act", text: "Close", onclick: function () { dialog.close(); } })),
      body);
    dialog.addEventListener("close", function () {
      urls.forEach(function (made) { URL.revokeObjectURL(made); });
      dialog.remove();
      if (opener && opener.isConnected) opener.focus();
    });
    document.body.appendChild(dialog);
    dialog.showModal();
    V.api("GET", "/api/message/" + encodeURIComponent(handle)).then(
      function (mail) { drawMessage(handle, mail, body, urls); },
      function (error) { body.replaceChildren(el("p", { role: "status", class: "warn", text: V.failureText(error, "Couldn’t open the email.") })); }
    );
  };
})();
