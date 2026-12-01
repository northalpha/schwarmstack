// Burger-Menü des Themes dzvf: Tastatur (Enter/Leertaste auf dem Knopf, Escape schließt, Tab bleibt im Menü).
(function () {
  var toggle = document.querySelector(".menu-toggle");
  var menu = document.getElementById("menu");
  if (!toggle || !menu) return;
  var close = menu.querySelector(".menu-close");

  function focusable() {
    return menu.querySelectorAll("a[href], button:not([disabled])");
  }
  function open() {
    menu.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    document.addEventListener("keydown", onKey);
    close.focus();
  }
  function shut() {
    menu.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    document.removeEventListener("keydown", onKey);
    toggle.focus();
  }
  function onKey(event) {
    if (event.key === "Escape") {
      shut();
    } else if (event.key === "Tab") {
      var items = focusable();
      var first = items[0];
      var last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }
  toggle.addEventListener("click", open);
  close.addEventListener("click", shut);
  menu.addEventListener("click", function (event) {
    if (event.target.closest("a")) shut();
  });
})();
