"use strict";
// Larger card limits: the owner sees what the assistant asked for and answers with one click.
// Waiting requests are drawn in Needs you (report.js calls `drawLargerCards`); each card that is,
// or is waiting to be, a complex card says so in Cards. Everything is drawn with textContent only.
(function () {
  var V = window.ChamberlainViewer;
  if (!V || !V.sections) return;
  var el = V.el;

  function answer(card, what) {
    V.post("/api/complex/" + encodeURIComponent(card) + "/" + what, {}, V.refresh);
  }

  function waiting(request) {
    var box = el("section", { class: "card" });
    box.appendChild(el("h3", { text: "Larger card requested: " + request.title }));
    box.appendChild(el("p", { text: "The assistant says: " + request.reason }));
    box.appendChild(
      el("p", { class: "muted", text: "If you agree, this card may hold a position of " + request.position_max + " characters and " + request.card_max + " in all. Asked " + V.when(request.requested_at) + "." })
    );
    box.appendChild(el("button", { class: "act primary", text: "Approve", onclick: function () { answer(request.card, "approve"); } }));
    box.appendChild(el("button", { class: "act", text: "Decline", onclick: function () { answer(request.card, "decline"); } }));
    return box;
  }

  V.drawLargerCards = function (parent, items) {
    parent.replaceChildren.apply(parent, items.map(waiting));
  };

  // In Cards: which cards are complex and why, with a way to take it back.
  V.sections.card.push(function (node, card) {
    if (!card.complex) return;
    var note = el("div", { class: "action-preview" });
    if (card.complex.state === "approved") {
      note.appendChild(el("div", { class: "action-line", text: "Complex card: " + card.complex.reason }));
      note.appendChild(el("button", { class: "act danger", text: "Take the larger limit back", onclick: function () { answer(card.handle, "revoke"); } }));
    } else {
      note.appendChild(el("div", { class: "action-line", text: "Waiting for your answer on a larger limit: " + card.complex.reason }));
    }
    node.appendChild(note);
  });
})();
