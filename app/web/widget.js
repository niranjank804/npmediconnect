/* NP MediConnect chat widget loader.
 *
 * Paste one <script> tag into the website and this builds a floating launcher
 * plus an iframe pointing back at the API host. Everything lives inside the
 * iframe, so the widget cannot inherit or fight the host page's CSS.
 *
 *   <script src="https://YOUR-API-HOST/widget.js" defer></script>
 *
 * Optional data- attributes on that tag:
 *   data-position="left"     move the launcher to the bottom-left
 *   data-color="#0d7f7a"     brand colour
 *   data-label="Chat"        launcher tooltip / aria-label
 *   data-open="true"         open automatically on load
 */
(function () {
  "use strict";
  if (window.__npmcWidgetLoaded) return;
  window.__npmcWidgetLoaded = true;

  var script = document.currentScript ||
    (function () {
      var all = document.getElementsByTagName("script");
      for (var i = all.length - 1; i >= 0; i--) {
        if (all[i].src && all[i].src.indexOf("widget.js") !== -1) return all[i];
      }
      return null;
    })();
  if (!script) return;

  var origin = new URL(script.src, window.location.href).origin;
  var side = (script.getAttribute("data-position") || "right").toLowerCase() === "left"
    ? "left" : "right";
  var color = script.getAttribute("data-color") || "#0d7f7a";
  var label = script.getAttribute("data-label") || "Chat with our care team";
  var autoOpen = (script.getAttribute("data-open") || "").toLowerCase() === "true";

  var Z = 2147483000; // above typical site-builder overlays, below browser UI

  var style = document.createElement("style");
  style.textContent = [
    ".npmc-btn{position:fixed;bottom:20px;" + side + ":20px;width:64px;height:64px;",
    "  border-radius:50%;border:2px solid " + color + ";cursor:pointer;background:#fff;",
    "  box-shadow:0 6px 22px rgba(0,0,0,.28);z-index:" + Z + ";display:flex;",
    "  align-items:center;justify-content:center;padding:0;overflow:hidden;",
    "  transition:transform .18s ease,box-shadow .18s ease}",
    ".npmc-btn:hover{transform:scale(1.07);box-shadow:0 8px 28px rgba(0,0,0,.34)}",
    ".npmc-btn img{width:100%;height:100%;object-fit:cover;display:block;pointer-events:none}",
    // Closing reverts to a plain brand-coloured button, so the state is unambiguous.
    ".npmc-btn.npmc-open{background:" + color + "}",
    ".npmc-btn svg{width:26px;height:26px;fill:#fff;pointer-events:none}",
    // A small pulse ring draws the eye once without being a nagging animation.
    ".npmc-ring{position:fixed;bottom:20px;" + side + ":20px;width:64px;height:64px;",
    "  border-radius:50%;border:2px solid " + color + ";z-index:" + (Z - 1) + ";",
    "  pointer-events:none;animation:npmc-pulse 2.6s ease-out 3}",
    "@keyframes npmc-pulse{0%{transform:scale(1);opacity:.7}70%{transform:scale(1.5);opacity:0}",
    "  100%{transform:scale(1.5);opacity:0}}",
    "@media (prefers-reduced-motion: reduce){.npmc-ring{display:none}",
    "  .npmc-btn{transition:none}}",
    ".npmc-frame{position:fixed;bottom:92px;" + side + ":20px;width:400px;height:620px;",
    "  max-height:calc(100vh - 120px);border:0;border-radius:16px;background:#fff;",
    "  box-shadow:0 12px 44px rgba(0,0,0,.3);z-index:" + Z + ";display:none;overflow:hidden}",
    ".npmc-frame.npmc-on{display:block}",
    "@media (max-width:520px){",
    "  .npmc-frame{bottom:0;left:0;right:0;top:0;width:100%;height:100%;",
    "    max-height:100%;border-radius:0}",
    "  .npmc-btn.npmc-hidden{display:none}}",
  ].join("\n");
  document.head.appendChild(style);

  // The launcher shows the assistant's own face, so it reads as someone to talk
  // to rather than a generic support widget. data-avatar overrides it per site.
  var avatar = script.getAttribute("data-avatar") || (origin + "/agent.png");
  var CHAT = '<img src="' + avatar + '" alt="" decoding="async">';
  var CLOSE = '<svg viewBox="0 0 24 24"><path d="M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>';

  var frame = document.createElement("iframe");
  frame.className = "npmc-frame";
  frame.title = "NP MediConnect patient care advisor";
  // Microphone must be delegated explicitly — a cross-origin iframe cannot ask
  // for it on its own, and voice input silently fails without this.
  frame.setAttribute("allow", "microphone " + origin + "; clipboard-write");
  frame.src = origin + "/widget";

  var btn = document.createElement("button");
  btn.className = "npmc-btn";
  btn.type = "button";
  btn.setAttribute("aria-label", label);
  btn.title = label;
  btn.innerHTML = CHAT;

  var open = false;
  var ring = document.createElement("div");
  ring.className = "npmc-ring";

  function setOpen(next) {
    open = next;
    frame.classList.toggle("npmc-on", open);
    btn.innerHTML = open ? CLOSE : CHAT;
    btn.classList.toggle("npmc-open", open);
    btn.classList.toggle("npmc-hidden", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    if (ring.parentNode) ring.parentNode.removeChild(ring);  // attention got, stop asking
  }
  btn.addEventListener("click", function () { setOpen(!open); });

  // The iframe asks to be closed from its own header button.
  window.addEventListener("message", function (e) {
    if (e.origin !== origin) return;               // ignore anything not ours
    if (e.data && e.data.npmc === "close") setOpen(false);
  });

  function mount() {
    document.body.appendChild(frame);
    document.body.appendChild(ring);
    document.body.appendChild(btn);
    if (autoOpen) setOpen(true);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
