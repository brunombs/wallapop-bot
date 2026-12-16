// Apply saved theme and listings view before first paint (external file to comply with CSP).
(function () {
  "use strict";
  try {
    var tema = localStorage.getItem("tema");
    if (tema === "light" || tema === "dark") {
      document.documentElement.dataset.tema = tema;
    }
    var visao = localStorage.getItem("visao_anuncios");
    if (visao === "lista" || visao === "grade") {
      document.documentElement.dataset.visao = visao;
    }
  } catch (_) {
    // Ignore storage restrictions.
  }
})();
