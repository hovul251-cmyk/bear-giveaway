/* Основной сценарий Mini App: вход → подписка на каналы → розыгрыш. */
(function () {
  "use strict";

  var UI = window.UI;
  var API = window.API;
  var icon = UI.icon;
  var esc = UI.escapeHtml;
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

  var SPLASH_MIN_MS = 1400;
  var POLL_INTERVAL_MS = 15000;

  var app = {
    state: null,
    view: "splash",
    checking: false,
    refreshing: false,
    refreshTimer: null,
    visited: {},
    missingIds: {},
    pendingIds: {},
    copyTimer: null,
    authWarned: false,
    lastQualified: null,
  };

  var els = {};

  function $(id) {
    return document.getElementById(id);
  }

  function wait(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  /* ── Telegram WebApp ────────────────────────────────────────────────────── */

  function setupTelegram() {
    if (!tg) return;
    try {
      tg.ready();
      tg.expand();
      if (typeof tg.setHeaderColor === "function") tg.setHeaderColor("#eef5fc");
      if (typeof tg.setBackgroundColor === "function") tg.setBackgroundColor("#eef5fc");
    } catch (e) {
      /* ignore */
    }
    try {
      var contentTop = (tg.contentSafeAreaInset && tg.contentSafeAreaInset.top) || 0;
      var contentBottom = (tg.contentSafeAreaInset && tg.contentSafeAreaInset.bottom) || 0;
      var safeTop = (tg.safeAreaInset && tg.safeAreaInset.top) || 0;
      var safeBottom = (tg.safeAreaInset && tg.safeAreaInset.bottom) || 0;
      paramsCss("--tg-top", contentTop + safeTop);
      paramsCss("--tg-bottom", contentBottom + safeBottom);
    } catch (e) {
      /* ignore */
    }
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible" && app.state && app.view !== "splash") {
        refreshState();
      }
    });
  }

  function paramsCss(name, px) {
    if (px && px > 0) document.documentElement.style.setProperty(name, px + "px");
  }

  /* ── Экраны ─────────────────────────────────────────────────────────────── */

  function cacheEls() {
    [
      "screenSplash",
      "screenSubscribe",
      "screenMain",
      "splashSubtitle",
      "splashLoader",
      "splashRetry",
      "chatsList",
      "chatsEmpty",
      "accountAlert",
      "checkAlert",
      "checkBtn",
      "subNotice",
      "recheckBtn",
      "accountNotice",
      "adminBtn",
      "adminBtnSub",
      "userAvatar",
      "statusPill",
      "statusPillIcon",
      "statusPillText",
      "hero",
      "heroTitle",
      "heroText",
      "friendsCount",
      "friendsNeed",
      "progressPercent",
      "progressFill",
      "progressBar",
      "progressHint",
      "miniStats",
      "refCard",
      "refLink",
      "copyBtn",
      "shareBtn",
    ].forEach(function (id) {
      els[id] = $(id);
    });
  }

  function showScreen(name) {
    if (app.view === name) return;
    app.view = name;
    var map = {
      splash: els.screenSplash,
      subscribe: els.screenSubscribe,
      main: els.screenMain,
    };
    Object.keys(map).forEach(function (key) {
      var node = map[key];
      if (!node) return;
      if (key === name) {
        node.hidden = false;
        node.classList.remove("is-active");
        void node.offsetWidth;
        node.classList.add("is-active");
      } else {
        node.hidden = true;
        node.classList.remove("is-active");
      }
    });
    try {
      window.scrollTo(0, 0);
    } catch (e) {
      /* ignore */
    }
  }

  /* ── Память о посещённых каналах ────────────────────────────────────────── */

  function visitedKey() {
    var uid = app.state && app.state.user ? app.state.user.id : "anon";
    return "bear:visited:" + uid;
  }

  function loadVisited() {
    app.visited = {};
    try {
      var raw = localStorage.getItem(visitedKey());
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") app.visited = parsed;
      }
    } catch (e) {
      app.visited = {};
    }
  }

  function markVisited(chatId) {
    app.visited[String(chatId)] = 1;
    try {
      localStorage.setItem(visitedKey(), JSON.stringify(app.visited));
    } catch (e) {
      /* ignore */
    }
  }

  /* ── Вход ───────────────────────────────────────────────────────────────── */

  function setSplash(text, loading) {
    if (els.splashSubtitle) els.splashSubtitle.textContent = text;
    if (els.splashLoader) els.splashLoader.hidden = !loading;
  }

  async function startAuth() {
    app.authWarned = false;
    if (els.splashRetry) els.splashRetry.hidden = true;
    setSplash("Проверяем данные Telegram…", true);
    var startedAt = performance.now();
    try {
      if (!API.inTelegram && !API.demoMode) {
        throw new API.ApiError(
          "Открой приложение кнопкой в Telegram-боте. Если ты разработчик — добавь ?demo=1 (на сервере должен быть DEV_MODE=true).",
          "no_telegram",
          0
        );
      }
      var res = await API.auth();
      var elapsed = performance.now() - startedAt;
      if (elapsed < SPLASH_MIN_MS) await wait(SPLASH_MIN_MS - elapsed);
      onAuthSuccess(res.state);
    } catch (err) {
      var elapsed2 = performance.now() - startedAt;
      if (elapsed2 < 500) await wait(500 - elapsed2);
      setSplash((err && err.message) || "Не удалось войти. Попробуй ещё раз.", false);
      if (els.splashRetry) els.splashRetry.hidden = false;
    }
  }

  function syncPendingIds(state) {
    app.pendingIds = {};
    ((state && state.pending_chat_ids) || []).forEach(function (id) {
      app.pendingIds[String(id)] = 1;
    });
  }

  function onAuthSuccess(state) {
    app.state = state;
    loadVisited();
    app.missingIds = {};
    syncPendingIds(state);
    app.lastQualified = null;
    updateAdminButton();

    if (state.issued_bear || state.subscriptions_ok) {
      renderMain(true);
      showScreen("main");
      if (state.status === "ready" || state.status === "issued") celebrate(state);
    } else {
      hideCheckAlert();
      resetCheckButton();
      renderSubscribe();
      showScreen("subscribe");
    }
    startPolling();
  }

  function startPolling() {
    stopPolling();
    app.refreshTimer = setInterval(function () {
      if (document.visibilityState === "visible" && app.view === "main" && !isAdminOpen()) {
        refreshState();
      }
    }, POLL_INTERVAL_MS);
  }

  function stopPolling() {
    if (app.refreshTimer) {
      clearInterval(app.refreshTimer);
      app.refreshTimer = null;
    }
  }

  function isAdminOpen() {
    return !!(window.AdminPanel && typeof window.AdminPanel.isOpen === "function" && window.AdminPanel.isOpen());
  }

  function applyState(state) {
    var prevStatus = app.state ? app.state.status : null;
    app.state = state;
    syncPendingIds(state);
    updateAdminButton();
    renderSubscribe();
    renderMain();

    if (app.view === "main" && prevStatus !== state.status) {
      var becameFinal = state.status === "ready" || state.status === "issued";
      if (becameFinal) celebrate(state);
    }
  }

  function celebrate(state) {
    var key = "bear:celebrated:" + state.user.id + ":" + state.status;
    try {
      if (sessionStorage.getItem(key)) return;
      sessionStorage.setItem(key, "1");
    } catch (e) {
      /* ignore */
    }
    setTimeout(function () {
      UI.confetti();
    }, 300);
  }

  async function refreshState() {
    if (app.refreshing || !app.state) return;
    app.refreshing = true;
    try {
      var res = await API.getState();
      applyState(res.state);
    } catch (err) {
      if (err && err.status === 401 && !app.authWarned) {
        app.authWarned = true;
        UI.toast("Сессия Telegram устарела. Закрой и заново открой приложение из бота.", "warn", { duration: 6000 });
      }
    } finally {
      app.refreshing = false;
    }
  }

  /* ── Экран подписки ─────────────────────────────────────────────────────── */

  function renderSubscribe() {
    var s = app.state;
    if (!s) return;

    if (!s.account_ok) {
      els.accountAlert.innerHTML =
        icon("warning") +
        "<div><strong>Аккаунт слишком новый для участия.</strong> Условия раздачи действуют для аккаунтов, зарегистрированных ранее.</div>";
      els.accountAlert.hidden = false;
    } else {
      els.accountAlert.hidden = true;
    }

    var chats = s.required_chats || [];
    els.chatsList.innerHTML = chats
      .map(function (c) {
        var id = String(c.id);
        var visited = !!app.visited[id];
        var missing = !!app.missingIds[id];
        var pending = !missing && !!app.pendingIds[id];
        var isChannel = c.type === "channel";
        var baseMeta = c.type_label || (isChannel ? "Канал" : "Чат");
        var meta = missing
          ? "Не подписан"
          : pending
            ? "Заявка на рассмотрении"
            : visited
              ? "Ссылка открыта"
              : baseMeta;
        var cls =
          "chat-item" +
          (missing ? " is-missing" : pending ? " is-pending" : visited ? " is-visited" : "");
        var cta = missing
          ? '<span class="chat-item__cta-text">Подписаться</span>' + icon("external")
          : pending
            ? icon("clock") + '<span class="chat-item__cta-text">Ждём</span>'
            : visited
              ? icon("check") + '<span class="chat-item__cta-text">Открыто</span>'
              : '<span class="chat-item__cta-text">Открыть</span>' + icon("external");
        return (
          '<li><button type="button" class="' +
          cls +
          '" data-chat-id="' +
          esc(id) +
          '" data-link="' +
          esc(c.link || "") +
          '">' +
          '<span class="chat-item__avatar' +
          (isChannel ? " chat-item__avatar--channel" : "") +
          '">' +
          icon(isChannel ? "send" : "chat") +
          "</span>" +
          '<span class="chat-item__body"><span class="chat-item__title">' +
          esc(c.title) +
          '</span><span class="chat-item__meta">' +
          esc(meta) +
          "</span></span>" +
          '<span class="chat-item__cta">' +
          cta +
          "</span>" +
          "</button></li>"
        );
      })
      .join("");
    els.chatsEmpty.hidden = chats.length > 0;
    els.chatsList.hidden = chats.length === 0;
  }

  function showCheckAlert(type, html, scroll) {
    if (!els.checkAlert) return;
    els.checkAlert.className = "alert alert--" + (type === "error" ? "error" : type === "warn" ? "warn" : "info");
    els.checkAlert.innerHTML = html;
    els.checkAlert.hidden = false;
    if (scroll) {
      try {
        els.checkAlert.scrollIntoView({ block: "nearest", behavior: "smooth" });
      } catch (e) {
        /* ignore */
      }
    }
  }

  function hideCheckAlert() {
    if (!els.checkAlert) return;
    els.checkAlert.hidden = true;
    els.checkAlert.innerHTML = "";
  }

  function resetCheckButton() {
    var btn = els.checkBtn;
    if (!btn) return;
    btn.disabled = false;
    btn.classList.remove("is-loading", "is-success");
    var label = btn.querySelector(".btn__label");
    if (label) label.textContent = "Проверить";
  }

  async function onCheckClick() {
    if (app.checking || !app.state) return;
    app.checking = true;
    app.missingIds = {};
    app.pendingIds = {};
    hideCheckAlert();
    UI.haptic("light");

    var btn = els.checkBtn;
    var label = btn.querySelector(".btn__label");
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.classList.remove("is-success");
    label.textContent = "Проверяем…";

    try {
      var res = await API.check();
      applyState(res.state);
      // Точный список заявок на рассмотрении из результата проверки.
      (res.pending || []).forEach(function (p) {
        app.pendingIds[String(p.id)] = 1;
      });

      if (res.passed) {
        app.checking = false;
        UI.haptic("success");
        btn.classList.remove("is-loading");
        btn.classList.add("is-success");
        label.textContent = "Подписка подтверждена";
        await wait(560);
        resetCheckButton();
        goMainAfterCheck();
        return;
      }

      app.checking = false;
      resetCheckButton();
      UI.haptic("error");

      if (res.reason === "new_account") {
        showCheckAlert(
          "warn",
          icon("warning") + "<div><strong>Аккаунт слишком новый.</strong> Участвовать могут только аккаунты, зарегистрированные ранее.</div>",
          true
        );
      } else if (res.reason === "pending_approval") {
        var waiting = res.pending || [];
        var waitingTitles = waiting.map(function (p) {
          app.pendingIds[String(p.id)] = 1;
          return "«" + esc(p.title) + "»";
        });
        renderSubscribe();
        showCheckAlert(
          "info",
          icon("clock") +
            "<div><strong>Заявка на рассмотрении.</strong> Ты отправил заявку на вступление в " +
            waitingTitles.join(", ") +
            ". Как только администратор канала её одобрит, нажми «Проверить» ещё раз.</div>",
          true
        );
      } else if (res.reason === "not_subscribed") {
        var missing = res.missing || [];
        var titles = missing.map(function (m) {
          app.missingIds[String(m.id)] = 1;
          return "«" + esc(m.title) + "»";
        });
        var pendingTitles = (res.pending || []).map(function (p) {
          app.pendingIds[String(p.id)] = 1;
          return "«" + esc(p.title) + "»";
        });
        renderSubscribe();
        var pendingNote = pendingTitles.length
          ? " В " + pendingTitles.join(", ") + " заявка ещё на рассмотрении — дождись одобрения администратора канала."
          : "";
        showCheckAlert(
          "error",
          icon("warning") +
            "<div><strong>Подписка не подтверждена.</strong> Подпишись на " +
            titles.join(", ") +
            " и нажми «Проверить» ещё раз." +
            pendingNote +
            "</div>",
          true
        );
      } else {
        var errTitles = (res.errors || []).map(function (e) {
          return "«" + esc(e.title) + "»";
        });
        var text = errTitles.length
          ? "Не удалось проверить подписку в " + errTitles.join(", ") + ". Попробуй ещё раз чуть позже."
          : "Не удалось проверить подписку. Попробуй ещё раз чуть позже.";
        showCheckAlert("warn", icon("warning") + "<div>" + text + "</div>", true);
      }
    } catch (err) {
      app.checking = false;
      resetCheckButton();
      UI.haptic("error");
      var message = (err && err.message) || "Не удалось проверить подписку. Попробуй ещё раз.";
      if (err && err.status === 401) {
        message = (err.message || "Сессия устарела") + ". Закрой и заново открой приложение из бота.";
      }
      showCheckAlert("error", icon("warning") + "<div>" + esc(message) + "</div>", true);
    }
  }

  function goMainAfterCheck() {
    var s = app.state;
    if (!s) return;
    if (s.issued_bear || s.subscriptions_ok) {
      renderMain();
      showScreen("main");
      if (s.status === "ready" || s.status === "issued") celebrate(s);
    }
  }

  function onChatsListClick(event) {
    var btn = event.target.closest(".chat-item");
    if (!btn) return;
    var link = btn.getAttribute("data-link") || "";
    var chatId = btn.getAttribute("data-chat-id");
    if (!/^https:\/\/(t|telegram)\.me\//i.test(link)) {
      UI.toast("Ссылка на канал пока не настроена. Нажми «Проверить» или напиши администратору.", "warn");
      return;
    }
    UI.haptic("light");
    UI.openLink(link);
    if (chatId) {
      markVisited(chatId);
      renderSubscribe();
      var again = els.chatsList.querySelector('.chat-item[data-chat-id="' + String(chatId).replace(/"/g, '\\"') + '"]');
      if (again) {
        try {
          again.focus({ preventScroll: true });
        } catch (e) {
          /* ignore */
        }
      }
    }
  }

  /* ── Основной экран ─────────────────────────────────────────────────────── */

  function updateAdminButton() {
    var show = !!(app.state && app.state.is_admin);
    if (els.adminBtn) els.adminBtn.hidden = !show;
    if (els.adminBtnSub) els.adminBtnSub.hidden = !show;
  }

  function renderMain(initial) {
    var s = app.state;
    if (!s) return;

    var displayName = [s.user.first_name || "", s.user.last_name || ""].join(" ").trim() || "Участник";
    els.userAvatar.textContent = UI.initials(s.user.first_name, s.user.last_name);
    els.userAvatar.setAttribute("title", displayName);
    els.userAvatar.setAttribute("aria-label", "Профиль: " + displayName);

    var required = Math.max(1, s.required_referrals || 1);
    var qualified = s.qualified_referrals || 0;
    var remaining = Math.max(0, required - qualified);
    var percent = Math.min(100, Math.round((qualified / required) * 100));
    var status = s.status;

    var pill = { text: "Ты в раздаче", icon: "sparkles", cls: "status-pill--blue" };
    var title = "Позови друзей";
    var text = "";
    var hint = "";

    if (s.issued_bear) {
      pill = { text: "Мишка выдан", icon: "crown", cls: "status-pill--green" };
      title = "Мишка твой! 🎉";
      text = "Спасибо за участие в раздаче. Администратор уже отметил выдачу.";
      hint = "Условия выполнены — мишка выдан.";
    } else if (status === "ready") {
      pill = { text: "Пора выдать мишку", icon: "gift", cls: "status-pill--amber" };
      title = "Ты в финале!";
      text = "Все условия выполнены. Заявка уже у администратора — мишка будет выдан в ближайшее время.";
      hint = "Все друзья засчитаны. Ждём вручения мишки.";
    } else if (!s.account_ok) {
      pill = { text: "Участие недоступно", icon: "warning", cls: "status-pill--red" };
      title = "Аккаунт не подходит";
      text = "Этот аккаунт слишком новый для участия в раздаче.";
      hint = "Условия действуют для аккаунтов, зарегистрированных ранее.";
    } else if (!s.subscriptions_ok) {
      pill = { text: "Нужно подтвердить подписку", icon: "warning", cls: "status-pill--amber" };
      title = "Проверь подписку";
      text = "Ты вышел из канала или администратор добавил новый. Подпишись снова и нажми «Проверить».";
      hint = "Подтверди подписку на все каналы, чтобы участвовать дальше.";
    } else if (remaining > 0) {
      title = qualified === 0 ? "Позови друзей" : "Ты в шаге от мишки";
      text = "Пригласи ещё " + remaining + " " + UI.plural(remaining, "друга", "друга", "друзей") + " по своей ссылке — и мишка твой.";
      hint = "Осталось пригласить: " + remaining + " " + UI.plural(remaining, "друга", "друга", "друзей") + ".";
    } else {
      title = "Все друзья засчитаны";
      text = "Осталось совсем немного — подтверди подписку на каналы, и мишка твой.";
      hint = "Все друзья засчитаны.";
    }

    els.statusPill.className = "status-pill " + pill.cls;
    els.statusPillIcon.innerHTML = icon(pill.icon);
    els.statusPillText.textContent = pill.text;
    els.heroTitle.textContent = title;
    els.heroText.textContent = text;
    els.hero.classList.toggle("hero--ready", status === "ready" && !s.issued_bear);
    els.hero.classList.toggle("hero--issued", !!s.issued_bear);

    els.friendsCount.textContent = String(qualified);
    els.friendsNeed.textContent = String(required);
    if (!initial && app.lastQualified !== null && app.lastQualified !== qualified) {
      els.friendsCount.classList.remove("is-bumped");
      void els.friendsCount.offsetWidth;
      els.friendsCount.classList.add("is-bumped");
    }
    app.lastQualified = qualified;

    els.progressPercent.textContent = percent + "%";
    els.progressFill.style.width = percent + "%";
    els.progressBar.setAttribute("aria-valuenow", String(percent));
    els.progressHint.textContent = hint;

    var chips = "";
    if (s.pending_referrals > 0) {
      chips += '<span class="mini-stat mini-stat--pending">' + icon("clock") + "<span>Ждут проверки: " + esc(s.pending_referrals) + "</span></span>";
    }
    if (s.invalid_referrals > 0) {
      chips += '<span class="mini-stat mini-stat--invalid">' + icon("warning") + "<span>Снято: " + esc(s.invalid_referrals) + "</span></span>";
    }
    els.miniStats.innerHTML = chips;
    els.miniStats.hidden = !chips;

    var link = s.referral_link || "";
    if (els.refLink.value !== link) els.refLink.value = link;
    els.refLink.placeholder = link ? "" : "Ссылка пока недоступна";
    els.refCard.hidden = !s.account_ok;
    els.copyBtn.disabled = !link;
    els.shareBtn.disabled = !link;

    els.subNotice.hidden = !(!s.issued_bear && s.account_ok && !s.subscriptions_ok);
    els.accountNotice.hidden = !(!s.account_ok && !s.issued_bear);
  }

  async function onCopyClick() {
    var s = app.state;
    var link = s && s.referral_link;
    if (!link) return;
    var ok = await UI.copyText(link);
    if (ok) {
      UI.haptic("light");
      els.copyBtn.classList.add("is-success");
      var label = els.copyBtn.querySelector(".btn__label");
      var iconWrap = els.copyBtn.querySelector(".btn__icon");
      if (label) label.textContent = "Скопировано";
      if (iconWrap) iconWrap.innerHTML = icon("check");
      if (app.copyTimer) clearTimeout(app.copyTimer);
      app.copyTimer = setTimeout(function () {
        els.copyBtn.classList.remove("is-success");
        if (label) label.textContent = "Копировать";
        if (iconWrap) iconWrap.innerHTML = icon("copy");
      }, 1900);
    } else {
      UI.toast("Не удалось скопировать автоматически. Выдели ссылку и скопируй вручную.", "error");
    }
  }

  function onShareClick() {
    var s = app.state;
    if (!s || !s.referral_link) return;
    var shareUrl =
      "https://t.me/share/url?url=" + encodeURIComponent(s.referral_link) + "&text=" + encodeURIComponent(s.share_text || "");
    UI.haptic("light");
    UI.openLink(shareUrl);
  }

  function onRecheckClick() {
    hideCheckAlert();
    resetCheckButton();
    app.missingIds = {};
    renderSubscribe();
    showScreen("subscribe");
    UI.haptic("light");
  }

  function onRefLinkFocus() {
    try {
      els.refLink.select();
    } catch (e) {
      /* ignore */
    }
  }

  /* ── Админка ────────────────────────────────────────────────────────────── */

  function openAdmin() {
    if (!app.state || !app.state.is_admin) return;
    UI.haptic("light");
    window.AdminPanel.open({
      onChange: function (action, id) {
        if (!app.state) return;
        if (action === "chats-changed") {
          refreshState();
        } else if ((action === "bear-issued" || action === "bear-revoked") && String(id) === String(app.state.user.id)) {
          refreshState();
        }
      },
      onClose: function () {
        refreshState();
      },
    });
  }

  /* ── События и запуск ───────────────────────────────────────────────────── */

  function bindEvents() {
    els.checkBtn.addEventListener("click", onCheckClick);
    els.chatsList.addEventListener("click", onChatsListClick);
    els.copyBtn.addEventListener("click", onCopyClick);
    els.shareBtn.addEventListener("click", onShareClick);
    els.recheckBtn.addEventListener("click", onRecheckClick);
    els.adminBtn.addEventListener("click", openAdmin);
    if (els.adminBtnSub) els.adminBtnSub.addEventListener("click", openAdmin);
    els.refLink.addEventListener("focus", onRefLinkFocus);
    els.refLink.addEventListener("click", onRefLinkFocus);
    els.splashRetry.addEventListener("click", function () {
      startAuth();
    });
  }

  function boot() {
    UI.init();
    cacheEls();
    bindEvents();
    if (window.AdminPanel) window.AdminPanel.init();
    setupTelegram();
    startAuth();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
