/* UI-кит: иконки, тосты, модалка подтверждения, конфетти, вспомогательные функции. */
(function () {
  "use strict";

  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

  /* ── Иконки ─────────────────────────────────────────────────────────────── */

  var STROKE_ICONS = {
    arrowRight: '<path d="M5 12h14m-6-6 6 6-6 6"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7"/>',
    checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.2 2.4 2.4 4.7-4.9"/>',
    copy: '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2.6"/><path d="M15.5 8.5V6.3A2.3 2.3 0 0 0 13.2 4H6.3A2.3 2.3 0 0 0 4 6.3v6.9a2.3 2.3 0 0 0 2.3 2.3h2.2"/>',
    share: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
    send: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
    users: '<path d="M15.5 19.5V18a3.5 3.5 0 0 0-3.5-3.5H7A3.5 3.5 0 0 0 3.5 18v1.5"/><circle cx="9.5" cy="8" r="3.5"/><path d="M20.5 19.5V18a3.5 3.5 0 0 0-2.6-3.4M15 4.8a3.5 3.5 0 0 1 0 6.6"/>',
    gift: '<rect x="3" y="8" width="18" height="4" rx="1.2"/><path d="M5 12v7.2A1.8 1.8 0 0 0 6.8 21h10.4a1.8 1.8 0 0 0 1.8-1.8V12M12 8v13"/><path d="M12 8C10.6 4.4 6 4 6 6.6 6 8 9 8 12 8Zm0 0c1.4-3.6 6-4 6-1.4C18 8 15 8 12 8Z"/>',
    bell: '<path d="M18 8.5a6 6 0 0 0-12 0c0 6.5-2.6 6.8-2.6 8.5h17.2c0-1.7-2.6-2-2.6-8.5Z"/><path d="M10 20.5h4"/>',
    chart: '<path d="M4 20h16"/><path d="M7 20v-6M12 20V5M17 20v-9"/>',
    shield: '<path d="M12 3 5 6v6c0 4.5 3 7.6 7 9 4-1.4 7-4.5 7-9V6l-7-3Z"/><path d="m9 12 2.1 2.1L15.3 10"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>',
    refresh: '<path d="M20 12a8 8 0 1 1-2.5-5.8"/><path d="M20 4v5h-5"/>',
    trash: '<path d="M4 7h16M9.5 7V5.2A1.2 1.2 0 0 1 10.7 4h2.6a1.2 1.2 0 0 1 1.2 1.2V7M6.2 7l.9 11.9A1.6 1.6 0 0 0 8.7 20.4h6.6a1.6 1.6 0 0 0 1.6-1.5L17.8 7M10 11v5.5M14 11v5.5"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    back: '<path d="M14.5 5 7.5 12l7 7"/>',
    chat: '<path d="M20.5 11.6a8.1 8.1 0 0 1-11.8 7.2L4 20.2l1.3-4.4A8.1 8.1 0 1 1 20.5 11.6Z"/>',
    warning: '<path d="M12 4 3.2 19.6a.7.7 0 0 0 .6 1h16.4a.7.7 0 0 0 .6-1L12 4Z"/><path d="M12 10v4.2M12 17.2h.01"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.2M12 7.8h.01"/>',
    link: '<path d="M10.2 13.8a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M13.8 10.2a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    crown: '<path d="m3 8 4.6 4.2L12 5l4.4 7.2L21 8l-2 11H5L3 8Z"/>',
    star: '<path d="m12 3 2.7 5.7 6.3.8-4.6 4.3 1.2 6.2L12 17l-5.6 3 1.2-6.2L3 9.5l6.3-.8L12 3Z"/>',
    sliders: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7.2V12l3.2 2"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4"/>',
    sparkles: '<path d="M12 3.5c.8 4.4 2.1 5.7 6.5 6.5-4.4.8-5.7 2.1-6.5 6.5-.8-4.4-2.1-5.7-6.5-6.5 4.4-.8 5.7-2.1 6.5-6.5Z"/><path d="M18.5 14.5c.4 2.1 1 2.7 3 3-2 .4-2.6 1-3 3-.4-2-1-2.6-3-3 2-.3 2.6-.9 3-3ZM5.5 15.5c.3 1.6.8 2.1 2.4 2.4-1.6.3-2.1.8-2.4 2.4-.3-1.6-.8-2.1-2.4-2.4 1.6-.3 2.1-.8 2.4-2.4Z"/>',
    inbox: '<path d="M4 13.5 6.3 5.8A1.8 1.8 0 0 1 8 4.5h8a1.8 1.8 0 0 1 1.7 1.3L20 13.5v4.2a1.8 1.8 0 0 1-1.8 1.8H5.8A1.8 1.8 0 0 1 4 17.7v-4.2Z"/><path d="M4 13.5h4.2l1.2 2.2h5.2l1.2-2.2H20"/>',
  };

  var BEAR_ICON =
    '<svg class="icon icon--bear" viewBox="0 0 32 32" width="24" height="24" fill="none" aria-hidden="true" focusable="false">' +
    '<circle cx="7.5" cy="9.5" r="4.8" fill="#f3bd78"/><circle cx="24.5" cy="9.5" r="4.8" fill="#f3bd78"/>' +
    '<circle cx="7.5" cy="9.5" r="2.3" fill="#e39a52"/><circle cx="24.5" cy="9.5" r="2.3" fill="#e39a52"/>' +
    '<circle cx="16" cy="17.6" r="10.2" fill="#f9cf96"/>' +
    '<circle cx="12.1" cy="16" r="1.45" fill="#3a2a1a"/><circle cx="19.9" cy="16" r="1.45" fill="#3a2a1a"/>' +
    '<ellipse cx="16" cy="20.6" rx="4.4" ry="3.4" fill="#fff4e2"/><ellipse cx="16" cy="19.2" rx="1.55" ry="1.15" fill="#3a2a1a"/>' +
    '<path d="M16 20.3v1.5m0 0c-.7 1-1.9 1-2.5.2m2.5-.2c.7 1 1.9 1 2.5.2" stroke="#3a2a1a" stroke-width=".95" stroke-linecap="round"/>' +
    "</svg>";

  function icon(name, cls) {
    if (name === "bear") return BEAR_ICON;
    var body = STROKE_ICONS[name];
    if (!body) return "";
    return (
      '<svg class="icon' + (cls ? " " + cls : "") + '" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
      body +
      "</svg>"
    );
  }

  function hydrateIcons(root) {
    (root || document).querySelectorAll("[data-icon]").forEach(function (el) {
      var name = el.getAttribute("data-icon");
      var svg = icon(name);
      if (!svg) return;
      var hasText = el.textContent.trim().length > 0;
      if (hasText) {
        el.insertAdjacentHTML("afterbegin", svg);
        el.classList.add("has-icon");
      } else {
        el.innerHTML = svg;
      }
      el.removeAttribute("data-icon");
    });
  }

  /* ── Вспомогательные функции ────────────────────────────────────────────── */

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function plural(n, one, few, many) {
    n = Math.abs(Number(n) || 0);
    var mod10 = n % 10;
    var mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }

  function formatNumber(n) {
    try {
      return new Intl.NumberFormat("ru-RU").format(Number(n) || 0);
    } catch (e) {
      return String(Number(n) || 0);
    }
  }

  function formatDate(ts) {
    if (!ts) return "";
    try {
      var d = new Date(ts * 1000);
      return d.toLocaleDateString("ru-RU", { day: "numeric", month: "short", year: "numeric" }).replace(/\s*г\.$/, "");
    } catch (e) {
      return "";
    }
  }

  function initials(firstName, lastName) {
    var a = String(firstName || "").trim().charAt(0);
    var b = String(lastName || "").trim().charAt(0);
    var result = (a + b).toUpperCase();
    return result || "?";
  }

  function haptic(kind) {
    if (!tg || !tg.HapticFeedback) return;
    try {
      if (kind === "success" || kind === "error" || kind === "warning") {
        tg.HapticFeedback.notificationOccurred(kind);
      } else if (kind === "select") {
        tg.HapticFeedback.selectionChanged();
      } else {
        tg.HapticFeedback.impactOccurred(kind || "light");
      }
    } catch (e) {
      /* haptic не критичен */
    }
  }

  function openLink(url) {
    if (!url || typeof url !== "string" || !/^https:\/\//i.test(url)) return;
    if (tg && /^https:\/\/(t|telegram)\.me\//i.test(url)) {
      try {
        if (typeof tg.openTelegramLink === "function") {
          tg.openTelegramLink(url);
          return;
        }
      } catch (e) {
        /* fallback ниже */
      }
    }
    if (tg && typeof tg.openLink === "function") {
      try {
        tg.openLink(url);
        return;
      } catch (e) {
        /* fallback ниже */
      }
    }
    window.open(url, "_blank", "noopener,noreferrer");
  }

  async function copyText(text) {
    if (!text) return false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) {
      /* fallback ниже */
    }
    try {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.top = "-1000px";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      area.setSelectionRange(0, text.length);
      var ok = document.execCommand("copy");
      document.body.removeChild(area);
      return ok;
    } catch (e) {
      return false;
    }
  }

  /* ── Кнопки: состояние загрузки ─────────────────────────────────────────── */

  function setLoading(btn, loading, loadingText) {
    if (!btn) return;
    if (loading) {
      if (!btn.dataset.originalHtml) btn.dataset.originalHtml = btn.innerHTML;
      btn.disabled = true;
      btn.classList.add("is-loading");
      btn.setAttribute("aria-busy", "true");
      btn.innerHTML =
        '<span class="btn__spinner" aria-hidden="true"></span><span class="btn__label">' +
        escapeHtml(loadingText || "Подождите…") +
        "</span>";
    } else {
      btn.disabled = false;
      btn.classList.remove("is-loading");
      btn.removeAttribute("aria-busy");
      if (btn.dataset.originalHtml) {
        btn.innerHTML = btn.dataset.originalHtml;
        delete btn.dataset.originalHtml;
      }
    }
  }

  /* ── Тосты ──────────────────────────────────────────────────────────────── */

  function toast(message, type, options) {
    type = type || "info";
    options = options || {};
    var container = document.getElementById("toasts");
    if (!container) return;

    var iconName = type === "success" ? "checkCircle" : type === "error" || type === "warn" ? "warning" : "info";
    var node = document.createElement("div");
    node.className = "toast toast--" + type;
    node.setAttribute("role", type === "error" ? "alert" : "status");
    node.innerHTML =
      '<span class="toast__icon">' + icon(iconName) + "</span>" +
      '<div class="toast__content">' +
      (options.title ? '<strong class="toast__title"></strong>' : "") +
      '<span class="toast__text"></span>' +
      "</div>" +
      '<button type="button" class="toast__close" aria-label="Закрыть уведомление">' + icon("close") + "</button>";
    if (options.title) node.querySelector(".toast__title").textContent = options.title;
    node.querySelector(".toast__text").textContent = message;

    var timeoutId = null;
    function dismiss() {
      if (!node.parentNode || node.classList.contains("is-leaving")) return;
      if (timeoutId) clearTimeout(timeoutId);
      node.classList.add("is-leaving");
      setTimeout(function () {
        if (node.parentNode) node.parentNode.removeChild(node);
      }, 220);
    }

    node.querySelector(".toast__close").addEventListener("click", dismiss);

    while (container.children.length >= 3) {
      container.removeChild(container.firstElementChild);
    }
    container.appendChild(node);
    requestAnimationFrame(function () {
      node.classList.add("is-visible");
    });
    timeoutId = setTimeout(dismiss, options.duration || (type === "error" ? 6000 : 4000));
  }

  /* ── Модалка подтверждения ──────────────────────────────────────────────── */

  var modalEls = null;
  var modalResolve = null;
  var modalLastFocus = null;

  function cacheModal() {
    if (modalEls) return modalEls;
    modalEls = {
      root: document.getElementById("modal"),
      icon: document.getElementById("modalIcon"),
      title: document.getElementById("modalTitle"),
      text: document.getElementById("modalText"),
      cancel: document.getElementById("modalCancel"),
      confirm: document.getElementById("modalConfirm"),
    };
    if (!modalEls.root) return modalEls;

    modalEls.cancel.addEventListener("click", function () {
      closeModal(false);
    });
    modalEls.confirm.addEventListener("click", function () {
      closeModal(true);
    });
    modalEls.root.querySelector("[data-modal-cancel]").addEventListener("click", function () {
      closeModal(false);
    });
    modalEls.root.addEventListener("keydown", function (event) {
      if (event.key !== "Tab") return;
      var focusable = [modalEls.cancel, modalEls.confirm];
      var index = focusable.indexOf(document.activeElement);
      if (event.shiftKey) {
        if (index <= 0) {
          event.preventDefault();
          focusable[focusable.length - 1].focus();
        }
      } else if (index === focusable.length - 1 || index === -1) {
        event.preventDefault();
        focusable[0].focus();
      }
    });
    return modalEls;
  }

  function confirmDialog(options) {
    options = options || {};
    var els = cacheModal();
    if (!els || !els.root) return Promise.resolve(window.confirm(options.text || options.title || "Подтвердить?"));

    return new Promise(function (resolve) {
      modalResolve = resolve;
      modalLastFocus = document.activeElement;
      els.icon.innerHTML = icon(options.icon || "warning");
      els.icon.className = "modal__icon" + (options.danger ? " modal__icon--danger" : "");
      els.title.textContent = options.title || "Подтвердить действие?";
      els.text.textContent = options.text || "";
      els.text.hidden = !options.text;
      els.confirm.textContent = options.confirmText || "Подтвердить";
      els.cancel.textContent = options.cancelText || "Отмена";
      els.confirm.className = "btn " + (options.danger ? "btn--danger" : "btn--primary");
      els.cancel.hidden = options.singleButton === true;

      els.root.hidden = false;
      void els.root.offsetWidth;
      els.root.classList.add("is-open");
      setTimeout(function () {
        (options.singleButton ? els.confirm : els.confirm).focus();
      }, 30);
    });
  }

  function closeModal(result) {
    if (!modalEls || !modalEls.root || modalEls.root.hidden) return;
    modalEls.root.classList.remove("is-open");
    var resolve = modalResolve;
    modalResolve = null;
    var lastFocus = modalLastFocus;
    modalLastFocus = null;
    setTimeout(function () {
      modalEls.root.hidden = true;
      if (lastFocus && typeof lastFocus.focus === "function") {
        try {
          lastFocus.focus();
        } catch (e) {
          /* ignore */
        }
      }
    }, 190);
    if (resolve) resolve(Boolean(result));
  }

  function alertDialog(options) {
    return confirmDialog(Object.assign({}, options, { singleButton: true, cancelText: "Закрыть", confirmText: options.confirmText || "Понятно" }));
  }

  /* ── Конфетти ───────────────────────────────────────────────────────────── */

  var confettiRaf = null;

  function confetti() {
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    var canvas = document.getElementById("confetti");
    if (!canvas || !canvas.getContext) return;
    var ctx = canvas.getContext("2d");
    if (confettiRaf) cancelAnimationFrame(confettiRaf);

    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var w = window.innerWidth;
    var h = window.innerHeight;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    var colors = ["#3390ec", "#56b0ff", "#ffb347", "#ff8a5c", "#57c99a", "#a78bfa", "#ffd76a", "#ffffff"];
    var pieces = [];
    var reduced = w < 420;
    var count = reduced ? 80 : 130;
    var startX = w / 2;
    var startY = Math.min(h * 0.4, 360);

    for (var i = 0; i < count; i++) {
      var angle = Math.random() * Math.PI * 2;
      var speed = 5 + Math.random() * 11;
      pieces.push({
        x: startX + (Math.random() - 0.5) * 80,
        y: startY + (Math.random() - 0.5) * 40,
        vx: Math.cos(angle) * speed * 0.9,
        vy: Math.sin(angle) * speed - 6,
        g: 0.3 + Math.random() * 0.14,
        drag: 0.985,
        w: 6 + Math.random() * 7,
        h: 8 + Math.random() * 9,
        color: colors[Math.floor(Math.random() * colors.length)],
        rot: Math.random() * Math.PI * 2,
        vr: (Math.random() - 0.5) * 0.32,
        shape: Math.random() > 0.55 ? "rect" : Math.random() > 0.5 ? "circle" : "ribbon",
        life: 0,
        ttl: 95 + Math.random() * 55,
      });
    }

    var last = performance.now();
    function frame(now) {
      var dt = Math.min(2.5, (now - last) / 16.667);
      last = now;
      ctx.clearRect(0, 0, w, h);
      var alive = 0;
      for (var i = 0; i < pieces.length; i++) {
        var p = pieces[i];
        p.life += dt;
        if (p.life > p.ttl) continue;
        alive++;
        p.vy += p.g * dt;
        p.vx *= Math.pow(p.drag, dt);
        p.vy *= Math.pow(p.drag, dt);
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.rot += p.vr * dt;
        var progress = p.life / p.ttl;
        var alpha = progress < 0.7 ? 1 : Math.max(0, 1 - (progress - 0.7) / 0.3);
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.fillStyle = p.color;
        if (p.shape === "rect") {
          ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
        } else if (p.shape === "circle") {
          ctx.beginPath();
          ctx.arc(0, 0, p.w / 2, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillRect(-p.w / 2, -p.h / 6, p.w * 1.5, p.h / 3);
        }
        ctx.restore();
      }
      if (alive > 0) {
        confettiRaf = requestAnimationFrame(frame);
      } else {
        ctx.clearRect(0, 0, w, h);
        confettiRaf = null;
      }
    }
    confettiRaf = requestAnimationFrame(frame);
  }

  /* ── Инициализация ──────────────────────────────────────────────────────── */

  var initialized = false;

  function init() {
    if (initialized) return;
    initialized = true;
    hydrateIcons(document);
    cacheModal();

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (modalEls && modalEls.root && !modalEls.root.hidden) {
        event.preventDefault();
        closeModal(false);
        return;
      }
      if (window.AdminPanel && typeof window.AdminPanel.isOpen === "function" && window.AdminPanel.isOpen()) {
        event.preventDefault();
        window.AdminPanel.close();
      }
    });
  }

  window.UI = {
    icon: icon,
    hydrateIcons: hydrateIcons,
    escapeHtml: escapeHtml,
    plural: plural,
    formatNumber: formatNumber,
    formatDate: formatDate,
    initials: initials,
    haptic: haptic,
    openLink: openLink,
    copyText: copyText,
    setLoading: setLoading,
    toast: toast,
    confirm: confirmDialog,
    alert: alertDialog,
    closeModal: closeModal,
    confetti: confetti,
    init: init,
  };
})();
