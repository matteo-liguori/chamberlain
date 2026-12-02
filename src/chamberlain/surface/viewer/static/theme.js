/* The theme switch: Match system (default), Light or Dark. Loaded in <head> without defer so the
   saved choice is applied before first paint. It sets data-theme on <html> (none = match system),
   follows the system while "system" is chosen, and keeps the choice in the owner's profile
   (`viewer.theme`, via page.js); localStorage only holds a copy for before start-up answers. */
(function () {
  "use strict";
  var KEY = "chamberlain.viewer.theme";
  var CHOICES = [["system", "Match system"], ["light", "Light"], ["dark", "Dark"]];
  var BAR = { light: "#ffffff", dark: "#222b27" };
  var root = document.documentElement;
  var query = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function saved() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : "system";
    } catch (ignored) { return "system"; }
  }

  function apply(choice) {
    if (choice === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", choice);
    var dark = choice === "dark" || (choice === "system" && !!query && query.matches);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? BAR.dark : BAR.light);
  }

  var choice = saved();
  var select = null;
  apply(choice);
  if (query && query.addEventListener) {
    query.addEventListener("change", function () { if (choice === "system") apply(choice); });
  }

  function remember(value) {
    try {
      if (value === "system") window.localStorage.removeItem(KEY);
      else window.localStorage.setItem(KEY, value);
    } catch (ignored) { /* the choice still applies for this window */ }
  }

  // The owner's profile is the truth (this page's origin changes at every viewer launch, so the
  // saved choice in localStorage is only what shows before start-up reads the profile).
  document.addEventListener("chamberlain:preferences", function () {
    var stored = window.ChamberlainViewer.preferences.theme;
    if (stored !== "system" && stored !== "light" && stored !== "dark") return;
    choice = stored;
    remember(choice);
    apply(choice);
    if (select) select.value = choice;
  });

  document.addEventListener("DOMContentLoaded", function () {
    select = document.getElementById("theme-select");
    if (!select) return;
    CHOICES.forEach(function (entry) {
      var option = document.createElement("option");
      option.value = entry[0];
      option.textContent = entry[1];
      select.appendChild(option);
    });
    select.value = choice;
    select.addEventListener("change", function () {
      choice = select.value;
      remember(choice);
      apply(choice);
      window.ChamberlainViewer.savePreference("theme", choice).catch(function () {
        /* the choice still applies for this window; it is saved again at the next change */
      });
    });
  });
})();
