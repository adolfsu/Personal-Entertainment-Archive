(() => {
  if (window.top !== window || location.origin !== "http://127.0.0.1:8777") return;
  Object.defineProperty(window, "PEA_DESKTOP", {
    value: Object.freeze({action: (action) => window.__TAURI_INTERNALS__.invoke("desktop_action", {action})}),
  });
})();
