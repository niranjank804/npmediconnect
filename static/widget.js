/**
 * NP MediConnect — patient care advisor widget.
 *
 * Drop one line on any page (Hostinger, WordPress, plain HTML):
 *   <script src="https://YOUR-HOST/widget.js" data-api="https://YOUR-HOST" defer></script>
 *
 * Renders inside a shadow root, so the host site's CSS can never break it and
 * the widget's CSS can never leak into the host site.
 */
(function () {
  "use strict";

  var script = document.currentScript || (function () {
    var all = document.getElementsByTagName("script");
    return all[all.length - 1];
  })();

  // Trailing slashes are stripped: "https://host/" + "/api/chat" would otherwise
  // request "https://host//api/chat", which many proxies redirect or reject.
  var API = ((script && script.getAttribute("data-api")) ||
    (script && script.src ? new URL(script.src).origin : window.location.origin)
  ).replace(/\/+$/, "");
  var WHATSAPP = (script && script.getAttribute("data-whatsapp")) || "+919666111097";
  var GREETING = (script && script.getAttribute("data-greeting")) ||
    "Hello! I'm the NP MediConnect care advisor. Tell me the treatment you're looking for and the patient's country, and I'll walk you through options, costs and the visa process.";
  var TITLE = (script && script.getAttribute("data-title")) || "NP MediConnect";
  var SUBTITLE = (script && script.getAttribute("data-subtitle")) || "Patient care advisor · replies in seconds";

  var STORE = "npmc.session.v1";
  var session = load();

  function load() {
    try {
      return JSON.parse(localStorage.getItem(STORE)) || {};
    } catch (e) {
      return {};
    }
  }
  function save() {
    try {
      localStorage.setItem(STORE, JSON.stringify(session));
    } catch (e) {
      /* private browsing — session stays in memory only */
    }
  }

  // ---------------------------------------------------------------- markup --

  var host = document.createElement("div");
  host.id = "npmc-widget-host";
  host.style.cssText = "position:fixed;z-index:2147483000;inset:auto 0 0 auto;";
  var root = host.attachShadow({ mode: "open" });

  root.innerHTML = [
    "<style>",
    ":host,*{box-sizing:border-box}",
    ".wrap{--brand:#0f8a5f;--brand-2:#0c6d63;--ink:#12261f;--muted:#5b7268;--line:#e2ece7;",
    "  font-family:'Segoe UI',system-ui,-apple-system,Roboto,Helvetica,Arial,sans-serif;",
    "  position:fixed;right:20px;bottom:20px;display:flex;flex-direction:column;align-items:flex-end;gap:12px}",
    ".launcher{width:60px;height:60px;border-radius:50%;border:0;cursor:pointer;",
    "  background:linear-gradient(135deg,var(--brand),var(--brand-2));color:#fff;",
    "  box-shadow:0 10px 30px rgba(12,109,99,.35);display:grid;place-items:center;",
    "  transition:transform .18s ease}",
    ".launcher:hover{transform:scale(1.06)}",
    ".launcher svg{width:28px;height:28px;fill:#fff}",
    ".badge{position:absolute;top:-2px;right:-2px;background:#e8543f;color:#fff;font-size:11px;",
    "  min-width:18px;height:18px;border-radius:9px;display:none;place-items:center;padding:0 5px}",
    ".panel{width:380px;max-width:calc(100vw - 32px);height:600px;max-height:calc(100vh - 110px);",
    "  background:#fff;border-radius:18px;overflow:hidden;display:none;flex-direction:column;",
    "  box-shadow:0 24px 60px rgba(8,52,42,.28);border:1px solid var(--line)}",
    ".panel.open{display:flex}",
    ".head{background:linear-gradient(135deg,var(--brand),var(--brand-2));color:#fff;padding:16px 18px;",
    "  display:flex;align-items:center;gap:12px}",
    ".avatar{width:38px;height:38px;border-radius:50%;background:rgba(255,255,255,.2);display:grid;place-items:center;font-weight:700}",
    ".head h3{margin:0;font-size:15px;font-weight:650}",
    ".head p{margin:2px 0 0;font-size:12px;opacity:.85}",
    ".close{margin-left:auto;background:transparent;border:0;color:#fff;font-size:22px;cursor:pointer;line-height:1;opacity:.85}",
    ".close:hover{opacity:1}",
    ".log{flex:1;overflow-y:auto;padding:16px;background:#f6faf8;display:flex;flex-direction:column;gap:12px}",
    ".msg{max-width:86%;padding:11px 14px;border-radius:14px;font-size:14px;line-height:1.55;white-space:pre-wrap;word-wrap:break-word}",
    ".msg.bot{background:#fff;color:var(--ink);border:1px solid var(--line);border-bottom-left-radius:4px;align-self:flex-start}",
    ".msg.user{background:linear-gradient(135deg,var(--brand),var(--brand-2));color:#fff;border-bottom-right-radius:4px;align-self:flex-end}",
    ".msg.note{background:#fff6e8;border:1px solid #f0dcbc;color:#7a5a20;font-size:13px;align-self:stretch;max-width:100%}",
    ".msg em{color:var(--muted);font-style:normal;font-size:12px;display:block;margin-top:8px}",
    ".msg strong{font-weight:650}",
    ".msg a{color:var(--brand)}",
    ".cites{align-self:flex-start;max-width:86%;font-size:11px;color:var(--muted)}",
    ".cites summary{cursor:pointer;padding:2px 0}",
    ".cites li{margin:4px 0}",
    ".chips{display:flex;flex-wrap:wrap;gap:7px;padding:0 16px 10px;background:#f6faf8}",
    ".chip{border:1px solid var(--line);background:#fff;color:var(--brand-2);border-radius:20px;",
    "  padding:7px 12px;font-size:12.5px;cursor:pointer}",
    ".chip:hover{background:#eaf6f1}",
    ".dots{display:flex;gap:4px;padding:12px 14px;background:#fff;border:1px solid var(--line);",
    "  border-radius:14px;border-bottom-left-radius:4px;align-self:flex-start}",
    ".dots i{width:7px;height:7px;border-radius:50%;background:#b9cdc4;animation:b 1.2s infinite}",
    ".dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}",
    "@keyframes b{0%,60%,100%{opacity:.35;transform:translateY(0)}30%{opacity:1;transform:translateY(-3px)}}",
    ".foot{border-top:1px solid var(--line);background:#fff;padding:10px 12px}",
    ".row{display:flex;align-items:flex-end;gap:8px}",
    "textarea{flex:1;border:1px solid var(--line);border-radius:12px;padding:10px 12px;font:inherit;",
    "  font-size:14px;resize:none;max-height:120px;outline:none;color:var(--ink)}",
    "textarea:focus{border-color:var(--brand)}",
    ".icon{width:38px;height:38px;border-radius:10px;border:1px solid var(--line);background:#fff;",
    "  cursor:pointer;display:grid;place-items:center;color:var(--muted)}",
    ".icon:hover{border-color:var(--brand);color:var(--brand)}",
    ".send{width:38px;height:38px;border-radius:10px;border:0;cursor:pointer;color:#fff;",
    "  background:linear-gradient(135deg,var(--brand),var(--brand-2));display:grid;place-items:center}",
    ".send:disabled{opacity:.45;cursor:not-allowed}",
    ".send svg,.icon svg{width:18px;height:18px;fill:currentColor}",
    ".legal{margin:8px 2px 0;font-size:10.5px;color:var(--muted);line-height:1.4}",
    ".legal a{color:var(--brand);text-decoration:none}",
    ".rtl .log,.rtl textarea{direction:rtl;text-align:right}",
    "@media(max-width:430px){.panel{width:100vw;height:100vh;max-height:100vh;border-radius:0}",
    "  .wrap{right:12px;bottom:12px}}",
    "</style>",
    '<div class="wrap" part="wrap">',
    '  <div class="panel" role="dialog" aria-label="NP MediConnect care advisor">',
    '    <div class="head">',
    '      <div class="avatar">NP</div>',
    "      <div><h3>" + esc(TITLE) + "</h3><p>" + esc(SUBTITLE) + "</p></div>",
    '      <button class="close" aria-label="Close chat">&times;</button>',
    "    </div>",
    '    <div class="log" id="log"></div>',
    '    <div class="chips" id="chips"></div>',
    '    <div class="foot">',
    '      <div class="row">',
    '        <button class="icon" id="attach" title="Attach medical reports" aria-label="Attach medical reports">',
    '          <svg viewBox="0 0 24 24"><path d="M16.5 6v11.5a4.5 4.5 0 1 1-9 0V5a3 3 0 1 1 6 0v10.5a1.5 1.5 0 1 1-3 0V6H9v9.5a3 3 0 1 0 6 0V5a4.5 4.5 0 1 0-9 0v12.5a6 6 0 0 0 12 0V6z"/></svg>',
    "        </button>",
    '        <textarea id="input" rows="1" placeholder="Ask about treatment, cost or visa..." aria-label="Message"></textarea>',
    '        <button class="send" id="send" aria-label="Send">',
    '          <svg viewBox="0 0 24 24"><path d="M2 21l21-9L2 3v7l15 2-15 2z"/></svg>',
    "        </button>",
    "      </div>",
    '      <input type="file" id="file" hidden accept=".pdf,.jpg,.jpeg,.png,.webp,.doc,.docx,.txt">',
    '      <p class="legal">NP MediConnect facilitates medical care coordination and does not provide medical advice, diagnosis, or treatment. ',
    '        <a href="https://wa.me/' + WHATSAPP.replace(/[^0-9]/g, "") + '" target="_blank" rel="noopener">Talk to a care manager</a></p>',
    "    </div>",
    "  </div>",
    '  <button class="launcher" aria-label="Chat with NP MediConnect">',
    '    <svg viewBox="0 0 24 24"><path d="M12 3C6.9 3 2.8 6.5 2.8 10.9c0 2.5 1.3 4.7 3.4 6.2-.1 1-.6 2.4-1.6 3.6 1.9-.3 3.6-1.1 4.8-2 .8.2 1.7.3 2.6.3 5.1 0 9.2-3.5 9.2-7.9S17.1 3 12 3zm.9 11.4h-1.8v-1.8h1.8v1.8zm0-3.1h-1.8c0-2.6 2.4-2.4 2.4-3.9 0-.8-.7-1.3-1.5-1.3s-1.5.6-1.5 1.5H8.7c0-1.8 1.5-3.1 3.3-3.1s3.3 1.1 3.3 2.9c0 2.1-2.4 2.3-2.4 3.9z"/></svg>',
    '    <span class="badge" id="badge">1</span>',
    "  </button>",
    "</div>",
  ].join("");

  document.addEventListener("DOMContentLoaded", mount);
  if (document.readyState !== "loading") mount();

  var mounted = false;
  function mount() {
    if (mounted) return;
    mounted = true;
    document.body.appendChild(host);
  }

  var $ = function (sel) { return root.querySelector(sel); };
  var panel = $(".panel"),
    launcher = $(".launcher"),
    log = $("#log"),
    chips = $("#chips"),
    input = $("#input"),
    send = $("#send"),
    fileInput = $("#file"),
    badge = $("#badge");

  var busy = false;
  var opened = false;

  // ------------------------------------------------------------- rendering --

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /** Minimal markdown: **bold**, _italic note_, links, and [S1] citation markers. */
  function render(text) {
    return esc(text)
      .replace(/\[S(\d+)\]/g, "")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|\n)_([^_]+)_(?=\n|$)/g, "$1<em>$2</em>")
      .replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>')
      .replace(/\b(\+91[\d\s-]{8,})/g, function (m) {
        return '<a href="https://wa.me/' + m.replace(/[^0-9]/g, "") + '" target="_blank" rel="noopener">' + m + "</a>";
      })
      .trim();
  }

  function bubble(kind, text) {
    var el = document.createElement("div");
    el.className = "msg " + kind;
    el.innerHTML = render(text);
    log.appendChild(el);
    scroll();
    return el;
  }

  function scroll() {
    log.scrollTop = log.scrollHeight;
  }

  function typing(on) {
    var existing = root.getElementById("dots");
    if (!on) {
      if (existing) existing.remove();
      return;
    }
    if (existing) return;
    var el = document.createElement("div");
    el.className = "dots";
    el.id = "dots";
    el.innerHTML = "<i></i><i></i><i></i>";
    log.appendChild(el);
    scroll();
  }

  function showCitations(list) {
    if (!list || !list.length) return;
    var details = document.createElement("details");
    details.className = "cites";
    var items = list
      .map(function (c) {
        var label = esc(c.title) + (c.heading ? " — " + esc(c.heading) : "");
        return c.source_type === "web" && c.source_ref
          ? '<li><a href="' + esc(c.source_ref) + '" target="_blank" rel="noopener">' + label + "</a></li>"
          : "<li>" + label + "</li>";
      })
      .join("");
    details.innerHTML = "<summary>Based on " + list.length + " NP MediConnect source" +
      (list.length > 1 ? "s" : "") + "</summary><ul>" + items + "</ul>";
    log.appendChild(details);
    scroll();
  }

  var STARTERS = [
    "How much does bypass surgery cost?",
    "How do I get a medical visa?",
    "What documents do you need?",
    "Can my family stay nearby?",
  ];

  function setChips(list) {
    chips.innerHTML = "";
    (list || []).forEach(function (text) {
      var b = document.createElement("button");
      b.className = "chip";
      b.textContent = text;
      b.onclick = function () {
        chips.innerHTML = "";
        ask(text);
      };
      chips.appendChild(b);
    });
  }

  // ------------------------------------------------------------ networking --

  function ask(text) {
    if (busy || !text.trim()) return;
    busy = true;
    send.disabled = true;
    bubble("user", text);
    input.value = "";
    input.style.height = "auto";
    chips.innerHTML = "";
    typing(true);

    var body = JSON.stringify({
      message: text,
      patient_id: session.patient_id || null,
      conversation_id: session.conversation_id || null,
      channel: "web",
    });

    fetch(API + "/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body,
    })
      .then(function (res) {
        if (!res.ok || !res.body) throw new Error("HTTP " + res.status);
        return consume(res.body.getReader());
      })
      .catch(function () {
        typing(false);
        bubble(
          "bot",
          "I couldn't reach our system just now. Please message a care manager on WhatsApp at " +
            WHATSAPP + " — they're available 24/7."
        );
      })
      .finally(function () {
        busy = false;
        send.disabled = false;
        typing(false);
      });
  }

  /** Parse the SSE stream, appending deltas into a single growing bubble. */
  function consume(reader) {
    var decoder = new TextDecoder();
    var buffer = "";
    var el = null;
    var text = "";

    function step() {
      return reader.read().then(function (chunk) {
        if (chunk.done) return;
        buffer += decoder.decode(chunk.value, { stream: true });
        var frames = buffer.split("\n\n");
        buffer = frames.pop();

        frames.forEach(function (frame) {
          var event = "message";
          var data = "";
          frame.split("\n").forEach(function (line) {
            if (line.indexOf("event:") === 0) event = line.slice(6).trim();
            else if (line.indexOf("data:") === 0) data += line.slice(5).trim();
          });
          if (!data) return;
          var payload;
          try {
            payload = JSON.parse(data);
          } catch (e) {
            return;
          }

          if (event === "delta") {
            typing(false);
            if (!el) el = bubble("bot", "");
            text += payload.text || "";
            el.innerHTML = render(text);
            scroll();
          } else if (event === "done") {
            typing(false);
            session.patient_id = payload.patient_id;
            session.conversation_id = payload.conversation_id;
            save();
            if (payload.replaced || !el) {
              if (el) el.remove();
              el = bubble("bot", payload.answer);
            }
            if (payload.language === "ar") panel.classList.add("rtl");
            showCitations(payload.citations);
            if (payload.escalated) {
              bubble(
                "note",
                "A care manager has been notified and will follow up. For anything urgent, message " +
                  WHATSAPP + " on WhatsApp."
              );
            }
            var missing = (payload.lead && payload.lead.missing) || [];
            if (missing.length) {
              setChips(
                missing.slice(0, 3).map(function (field) {
                  return {
                    patient_name: "Patient's name",
                    country: "I'm from...",
                    treatment_required: "Treatment needed",
                    contact: "Share my contact",
                  }[field] || field;
                })
              );
            }
          } else if (event === "error") {
            typing(false);
            bubble("bot", "Something went wrong on our side. Please try again, or message " + WHATSAPP + " on WhatsApp.");
          }
        });
        return step();
      });
    }
    return step();
  }

  function upload(file) {
    if (!session.patient_id) {
      bubble("note", "Please send a message first so we can link the report to your case.");
      return;
    }
    var form = new FormData();
    form.append("file", file);
    form.append("patient_id", session.patient_id);
    form.append("conversation_id", session.conversation_id || "");
    bubble("user", "Uploaded: " + file.name);
    typing(true);
    fetch(API + "/api/upload", { method: "POST", body: form })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        typing(false);
        bubble("bot", data.message || "Report received. Our care team will review it with the specialist.");
      })
      .catch(function () {
        typing(false);
        bubble("bot", "That upload didn't go through. You can also send reports on WhatsApp to " + WHATSAPP + ".");
      });
  }

  // ---------------------------------------------------------------- events --

  function toggle(open) {
    panel.classList.toggle("open", open);
    badge.style.display = "none";
    if (open && !opened) {
      opened = true;
      bubble("bot", GREETING);
      setChips(STARTERS);
    }
    if (open) setTimeout(function () { input.focus(); }, 80);
  }

  launcher.onclick = function () { toggle(!panel.classList.contains("open")); };
  $(".close").onclick = function () { toggle(false); };
  send.onclick = function () { ask(input.value); };
  $("#attach").onclick = function () { fileInput.click(); };
  fileInput.onchange = function () {
    if (fileInput.files && fileInput.files[0]) upload(fileInput.files[0]);
    fileInput.value = "";
  };
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      ask(input.value);
    }
  });
  input.addEventListener("input", function () {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 120) + "px";
  });

  // Gentle nudge on first visit only.
  if (!session.seen) {
    setTimeout(function () {
      if (!panel.classList.contains("open")) badge.style.display = "grid";
      session.seen = 1;
      save();
    }, 6000);
  }

  window.NPMediConnect = {
    open: function () { toggle(true); },
    close: function () { toggle(false); },
    ask: function (text) { toggle(true); ask(text); },
    reset: function () { session = {}; save(); location.reload(); },
  };
})();
