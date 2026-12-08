// The console's few behaviors (ADR-024 phase 6.4). Pages work without them; these add hover details, the
// command palette, and the theme. Values from the page go in with textContent only.
(function () {
  "use strict";

  // --- Theme: the toggle wins over the system setting, and is remembered. ---------------------------------
  const root = document.documentElement;
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const effectiveTheme = () => root.dataset.theme || (media.matches ? "dark" : "light");
  function showTheme() {
    const button = document.getElementById("theme-toggle");
    if (button) button.setAttribute("aria-pressed", String(effectiveTheme() === "dark"));
  }
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#theme-toggle")) return;
    const next = effectiveTheme() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("novalake-theme", next); } catch (error) { /* private mode: this page only */ }
    showTheme();
  });
  media.addEventListener("change", showTheme);
  document.addEventListener("DOMContentLoaded", showTheme);

  // --- Chart tooltips: one tip, filled from the target's data-value and data-label. --------------------------
  let tip = null;
  function tipFor(target) {
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "chart-tip";
      tip.setAttribute("role", "presentation");
      tip.hidden = true;
      document.body.appendChild(tip);
    }
    tip.replaceChildren();
    const value = document.createElement("strong");
    value.textContent = target.dataset.value || "";
    const label = document.createElement("span");
    label.textContent = target.dataset.label || "";
    tip.append(value, label);
    tip.hidden = false;
    return tip;
  }
  function place(x, y) {
    const box = tip.getBoundingClientRect();
    const left = Math.min(window.innerWidth - box.width - 8, Math.max(8, x + 14));
    const top = y - box.height - 12 < 8 ? y + 18 : y - box.height - 12;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }
  const hide = () => { if (tip) tip.hidden = true; };
  document.addEventListener("pointerover", (event) => {
    const target = event.target.closest("[data-value]");
    if (target) { tipFor(target); place(event.clientX, event.clientY); }
  });
  document.addEventListener("pointermove", (event) => {
    if (tip && !tip.hidden && event.target.closest("[data-value]")) place(event.clientX, event.clientY);
  });
  document.addEventListener("pointerout", (event) => {
    if (event.target.closest("[data-value]") && !(event.relatedTarget && event.relatedTarget.closest && event.relatedTarget.closest("[data-value]"))) hide();
  });
  document.addEventListener("focusin", (event) => {
    const target = event.target.closest("[data-value]");
    if (!target) return;
    tipFor(target);
    const box = target.getBoundingClientRect();
    place(box.left + box.width / 2, box.top);
  });
  document.addEventListener("focusout", hide);
  window.addEventListener("scroll", hide, { passive: true });

  // --- Command palette (Ctrl+K or Cmd+K): pages, tables, and measures by name. -------------------------------
  function palette() { return document.getElementById("palette"); }
  function options() { return Array.from(palette().querySelectorAll("[role=option]")); }
  function select(index) {
    const all = options();
    all.forEach((option, position) => option.setAttribute("aria-selected", String(position === index)));
    if (all[index]) all[index].scrollIntoView({ block: "nearest" });
  }
  function selected() { return options().findIndex((option) => option.getAttribute("aria-selected") === "true"); }
  function openPalette() {
    const dialog = palette();
    if (!dialog || dialog.open) return;
    dialog.showModal();
    const input = dialog.querySelector(".palette-input");
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  }
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      openPalette();
      return;
    }
    const dialog = palette();
    if (!dialog || !dialog.open) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const count = options().length;
      if (!count) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      select((selected() + step + count) % count);
    } else if (event.key === "Enter" && event.target.classList.contains("palette-input")) {
      const option = options()[Math.max(0, selected())];
      if (option) { event.preventDefault(); window.location.href = option.href; }
    }
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest("#palette-open")) openPalette();
    const dialog = palette();
    if (dialog && event.target === dialog) dialog.close();  // a click on the backdrop
  });
  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.target.classList && event.target.classList.contains("palette-results")) select(0);
  });
})();
