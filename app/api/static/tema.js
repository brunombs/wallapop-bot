// Apply saved theme before first paint (external file to comply with CSP).
try {
  var salvo = localStorage.getItem("tema");
  if (salvo === "light" || salvo === "dark") {
    document.documentElement.dataset.tema = salvo;
  }
} catch (_) {
  // Ignore storage restrictions.
}
