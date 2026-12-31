(function () {
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  var fineHover = window.matchMedia("(hover: hover) and (pointer: fine)");

  function canLift() {
    return fineHover.matches && !reduceMotion.matches;
  }

  function bindLight(card) {
    card.addEventListener("pointermove", function (event) {
      if (!canLift()) return;
      var rect = card.getBoundingClientRect();
      var x = ((event.clientX - rect.left) / rect.width) * 100;
      var y = ((event.clientY - rect.top) / rect.height) * 100;
      card.style.setProperty("--light-x", x.toFixed(2) + "%");
      card.style.setProperty("--light-y", y.toFixed(2) + "%");
    });
    card.addEventListener("pointerleave", function () {
      card.style.setProperty("--light-x", "50%");
      card.style.setProperty("--light-y", "0%");
    });
  }

  document.querySelectorAll(".lift-card").forEach(bindLight);

  document.querySelectorAll("[data-swipe-toggle]").forEach(function (button) {
    var targetId = button.getAttribute("aria-controls");
    var target = targetId ? document.getElementById(targetId) : null;
    if (!target) return;
    button.addEventListener("click", function () {
      var swipe = target.classList.toggle("is-swipe");
      button.setAttribute("aria-pressed", swipe ? "true" : "false");
      button.textContent = swipe ? "Show stacked list" : "Swipe cards sideways";
    });
  });
})();
