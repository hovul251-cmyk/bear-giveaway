/* Админ-панель: выдача мишек, каналы, статистика, администраторы, рассылка. */
(function () {
  "use strict";

  var UI = window.UI;
  var API = window.API;
  var icon = UI.icon;
  var esc = UI.escapeHtml;
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

  var els = {};
  var initialized = false;
  var ctx = { onChange: null, onClose: null };
  var activeTab = "bears";
  var data = { bears: null, chats: null, stats: null, admins: null, settings: null, broadcast: null };
  var bcDraft = "";
  var broadcastTimer = null;
  var bcJobId = null;
  var lastFocus = null;

  /* ── Вспомогательное ────────────────────────────────────────────────────── */

  function fullName(u) {
    var name = [u.first_name || "", u.last_name || ""].join(" ").trim();
    return name || "Пользователь";
  }

  function handleLabel(u) {
    var parts = [];
    if (u.username) parts.push("@" + u.username);
    parts.push("ID " + u.id);
    return parts.join(" · ");
  }

  function loadingHtml() {
    var row =
      '<div class="skeleton-row"><span class="skeleton skeleton--avatar"></span><span class="skeleton-lines"><span class="skeleton skeleton--line" style="width:54%"></span><span class="skeleton skeleton--line skeleton--short"></span></span></div>';
    return '<div class="admin-loading" role="status" aria-live="polite">' + row + row + row + '<span class="sr-only">Загружаем данные…</span></div>';
  }

  function emptyHtml(iconName, title, text) {
    return (
      '<div class="admin-empty"><span class="admin-empty__icon">' +
      icon(iconName) +
      "</span><strong>" +
      esc(title) +
      "</strong><p>" +
      esc(text) +
      "</p></div>"
    );
  }

  function errorHtml(message) {
    return (
      '<div class="admin-empty admin-empty--error"><span class="admin-empty__icon">' +
      icon("warning") +
      "</span><strong>Не удалось загрузить</strong><p>" +
      esc(message || "Попробуйте ещё раз") +
      '</p><button type="button" class="btn btn--soft" data-action="retry">' +
      icon("refresh") +
      ' <span class="btn__label">Повторить</span></button></div>'
    );
  }

  function notifyChange(action, id) {
    if (typeof ctx.onChange === "function") {
      try {
        ctx.onChange(action, id);
      } catch (e) {
        /* ignore */
      }
    }
  }

  function setBadge(count) {
    if (!els.badge) return;
    if (count > 0) {
      els.badge.textContent = String(count);
      els.badge.hidden = false;
    } else {
      els.badge.hidden = true;
    }
  }

  function stopBroadcastPolling() {
    if (broadcastTimer) {
      clearInterval(broadcastTimer);
      broadcastTimer = null;
    }
    bcJobId = null;
  }

  /* ── Мишки ──────────────────────────────────────────────────────────────── */

  function renderBears() {
    var panel = els.panels.bears;
    var d = data.bears;
    if (!d) return;
    var ready = d.ready || [];
    var issued = d.issued || [];
    var html = "";

    html += '<div class="admin-section">';
    html +=
      '<div class="admin-section__head"><h3>Пора выдать мишку</h3><span class="pill-count">' + ready.length + "</span></div>";
    if (!ready.length) {
      html += emptyHtml(
        "inbox",
        "Пока никому не пора выдавать мишку",
        "Как только участник подтвердит подписку и пригласит нужное число друзей, он появится здесь — и бот пришлёт уведомление."
      );
    } else {
      html += '<div class="user-list">';
      ready.forEach(function (u) {
        var meta = "Друзей: " + u.qualified_referrals + " из " + u.required_referrals;
        if (u.qualified_at) meta += " · " + UI.formatDate(u.qualified_at);
        html +=
          '<article class="admin-user">' +
          '<div class="avatar avatar--sm">' + esc(UI.initials(u.first_name, u.last_name)) + "</div>" +
          '<div class="admin-user__info">' +
          '<div class="admin-user__name">' + esc(fullName(u)) + "</div>" +
          '<div class="admin-user__meta">' + esc(handleLabel(u)) + "</div>" +
          '<div class="admin-user__meta admin-user__meta--ok">' + icon("users") + "<span>" + esc(meta) + "</span></div>" +
          "</div>" +
          '<button type="button" class="btn btn--primary btn--sm admin-user__btn" data-action="issue" data-id="' + u.id + '">' +
          icon("gift") + '<span class="btn__label">Выдать мишку</span></button>' +
          "</article>";
      });
      html += "</div>";
    }
    html += "</div>";

    html += '<div class="admin-section">';
    html +=
      '<div class="admin-section__head"><h3>Мишка уже выдан</h3><span class="pill-count pill-count--muted">' + issued.length + "</span></div>";
    if (!issued.length) {
      html += emptyHtml("gift", "Пока никому не выдан", "Выданные мишки будут отображаться здесь. Выдачу можно отменить.");
    } else {
      html += '<div class="user-list">';
      issued.forEach(function (u) {
        var meta = "Друзей: " + u.qualified_referrals + " из " + u.required_referrals;
        if (u.issued_at) meta += " · выдан " + UI.formatDate(u.issued_at);
        html +=
          '<article class="admin-user admin-user--issued">' +
          '<div class="avatar avatar--sm avatar--green">' + esc(UI.initials(u.first_name, u.last_name)) + "</div>" +
          '<div class="admin-user__info">' +
          '<div class="admin-user__name">' + esc(fullName(u)) + ' <span class="tag tag--green">' + icon("check") + "выдан</span></div>" +
          '<div class="admin-user__meta">' + esc(handleLabel(u)) + "</div>" +
          '<div class="admin-user__meta">' + esc(meta) + "</div>" +
          "</div>" +
          '<button type="button" class="btn btn--ghost btn--sm admin-user__btn" data-action="revoke" data-id="' + u.id + '">' +
          icon("refresh") + '<span class="btn__label">Отменить</span></button>' +
          "</article>";
      });
      html += "</div>";
    }
    html += "</div>";

    panel.innerHTML = html;
    setBadge(ready.length);
  }

  async function loadBears() {
    var panel = els.panels.bears;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getBears();
      data.bears = res;
      renderBears();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  async function refreshBadge() {
    try {
      var res = await API.admin.getBears();
      data.bears = res;
      setBadge((res.ready || []).length);
      if (activeTab === "bears" && els.panels.bears.querySelector(".admin-loading")) renderBears();
    } catch (err) {
      /* тихо: бейдж не критичен */
    }
  }

  function findBear(id) {
    var list = [];
    if (data.bears) list = (data.bears.ready || []).concat(data.bears.issued || []);
    for (var i = 0; i < list.length; i++) {
      if (String(list[i].id) === String(id)) return list[i];
    }
    return null;
  }

  async function onIssueClick(btn) {
    var id = btn.getAttribute("data-id");
    var user = findBear(id);
    var name = user ? fullName(user) : "пользователю";
    var ok = await UI.confirm({
      title: "Выдать мишку?",
      text: "Отметить, что мишка выдан " + name + "? Пользователь получит уведомление в боте, а заявка переместится в список выданных.",
      confirmText: "Выдать мишку",
      icon: "gift",
    });
    if (!ok) return;
    UI.setLoading(btn, true, "Выдаём…");
    try {
      var res = await API.admin.issueBear(id);
      data.bears = res;
      renderBears();
      UI.toast(res.message || "Мишка отмечен как выданный", "success");
      UI.haptic("success");
      notifyChange("bear-issued", id);
    } catch (err) {
      UI.setLoading(btn, false);
      UI.toast(err.message || "Не удалось выдать мишку", "error");
    }
  }

  async function onRevokeClick(btn) {
    var id = btn.getAttribute("data-id");
    var user = findBear(id);
    var name = user ? fullName(user) : "пользователя";
    var ok = await UI.confirm({
      title: "Отменить выдачу?",
      text: name + " снова попадёт в список «Пора выдать мишку».",
      confirmText: "Отменить выдачу",
      cancelText: "Оставить",
      danger: true,
      icon: "refresh",
    });
    if (!ok) return;
    UI.setLoading(btn, true, "Отменяем…");
    try {
      var res = await API.admin.revokeBear(id);
      data.bears = res;
      renderBears();
      UI.toast(res.message || "Выдача отменена", "success");
      notifyChange("bear-revoked", id);
    } catch (err) {
      UI.setLoading(btn, false);
      UI.toast(err.message || "Не удалось отменить выдачу", "error");
    }
  }

  /* ── Каналы и чаты ──────────────────────────────────────────────────────── */

  function renderChats() {
    var panel = els.panels.chats;
    var chats = data.chats || [];
    var html = "";

    html +=
      '<form class="admin-card form" id="addChatForm" novalidate>' +
      '<div class="admin-section__head"><h3>Добавить канал или чат</h3></div>' +
      '<div class="field"><label for="chatRef">Канал или чат</label>' +
      '<input id="chatRef" name="chat" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="@username, числовой ID или ссылка t.me/…" maxlength="256" required></div>' +
      '<div class="field"><label for="chatTitle">Название <span class="field__opt">необязательно</span></label>' +
      '<input id="chatTitle" name="title" type="text" autocomplete="off" placeholder="Как показывать участникам" maxlength="120"></div>' +
      '<div class="field"><label for="chatInvite">Ссылка-приглашение <span class="field__opt">для закрытого канала</span></label>' +
      '<input id="chatInvite" name="invite_link" type="url" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="https://t.me/+…" maxlength="512"></div>' +
      '<div id="addChatAlert" class="alert alert--error" role="alert" hidden></div>' +
      '<div class="form__foot"><p class="hint">Бот должен быть администратором канала или чата. Если канал принимает участников по заявке, боту нужно право «Приглашать пользователей» — тогда он увидит заявку и покажет участнику «Заявка на рассмотрении», пока её не одобрят. Для публичного канала достаточно @username; для закрытого — числовой ID и ссылка-приглашение. После добавления всем участникам нужно заново нажать «Проверить».</p>' +
      '<button type="submit" class="btn btn--primary" id="addChatSubmit">' + icon("plus") + '<span class="btn__label">Добавить</span></button></div>' +
      "</form>";

    html += '<div class="admin-section">';
    html +=
      '<div class="admin-section__head"><h3>Обязательные каналы и чаты</h3><span class="pill-count">' + chats.length + "</span></div>";
    if (!chats.length) {
      html += emptyHtml(
        "inbox",
        "Пока нет обязательных каналов",
        "Пока список пуст, подписка считается подтверждённой автоматически. Добавьте первый канал или чат."
      );
    } else {
      html += '<div class="chat-admin-list">';
      chats.forEach(function (c) {
        var isChannel = c.type === "channel";
        var meta = c.type_label + (c.username ? " · @" + c.username : "");
        html +=
          '<article class="admin-chat">' +
          '<span class="admin-chat__icon' + (isChannel ? " admin-chat__icon--channel" : "") + '">' + icon(isChannel ? "send" : "chat") + "</span>" +
          '<div class="admin-chat__info">' +
          '<div class="admin-chat__title">' + esc(c.title) + "</div>" +
          '<div class="admin-chat__meta">' + esc(meta) + "</div>" +
          (c.link
            ? '<button type="button" class="link-btn" data-action="open-link" data-link="' + esc(c.link) + '">' + icon("link") + "<span>" + esc(c.link) + "</span></button>"
            : "") +
          "</div>" +
          '<button type="button" class="icon-btn icon-btn--danger" data-action="delete-chat" data-pk="' + c.id + '" aria-label="Удалить ' + esc(c.title) + '">' + icon("trash") + "</button>" +
          "</article>";
      });
      html += "</div>";
    }
    html += "</div>";

    panel.innerHTML = html;
  }

  async function loadChats() {
    var panel = els.panels.chats;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getChats();
      data.chats = res.chats || [];
      renderChats();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  function showFormError(form, message) {
    var box = form.querySelector("#addChatAlert");
    if (!box) {
      UI.toast(message, "error");
      return;
    }
    box.textContent = message;
    box.hidden = false;
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function onAddChatSubmit(form) {
    var refInput = form.querySelector("#chatRef");
    var titleInput = form.querySelector("#chatTitle");
    var inviteInput = form.querySelector("#chatInvite");
    var alertBox = form.querySelector("#addChatAlert");
    var submit = form.querySelector("#addChatSubmit");

    if (alertBox) alertBox.hidden = true;
    var ref = refInput.value.trim();
    var title = titleInput.value.trim();
    var invite = inviteInput.value.trim();
    if (!ref) {
      showFormError(form, "Укажите @username, числовой ID или ссылку t.me/…");
      refInput.focus();
      return;
    }

    UI.setLoading(submit, true, "Проверяем в Telegram…");
    try {
      var payload = { chat: ref };
      if (title) payload.title = title;
      if (invite) payload.invite_link = invite;
      var res = await API.admin.addChat(payload);
      data.chats = res.chats || [];
      renderChats();
      UI.toast(res.note || "Канал добавлен", "success", { duration: 5500 });
      UI.haptic("success");
      notifyChange("chats-changed");
    } catch (err) {
      UI.setLoading(submit, false);
      showFormError(form, err.message || "Не удалось добавить канал");
      UI.haptic("error");
    }
  }

  async function onDeleteChatClick(btn) {
    var pk = btn.getAttribute("data-pk");
    var chat = null;
    (data.chats || []).forEach(function (c) {
      if (String(c.id) === String(pk)) chat = c;
    });
    if (!chat) return;
    var ok = await UI.confirm({
      title: "Удалить канал из обязательных?",
      text: "«" + chat.title + "» больше не нужно будет проверять. Участникам не придётся заново подтверждать подписку.",
      confirmText: "Удалить",
      cancelText: "Оставить",
      danger: true,
      icon: "trash",
    });
    if (!ok) return;
    UI.setLoading(btn, true, "");
    try {
      var res = await API.admin.removeChat(pk);
      data.chats = res.chats || [];
      renderChats();
      UI.toast(res.message || "Канал удалён", "success");
      notifyChange("chats-changed");
    } catch (err) {
      UI.setLoading(btn, false);
      UI.toast(err.message || "Не удалось удалить канал", "error");
    }
  }

  /* ── Статистика ─────────────────────────────────────────────────────────── */

  function statTile(iconName, label, value, tone, accent) {
    return (
      '<div class="stat-tile stat-tile--' + tone + (accent ? " stat-tile--accent" : "") + '">' +
      '<span class="stat-tile__icon">' + icon(iconName) + "</span>" +
      '<div class="stat-tile__value">' + esc(UI.formatNumber(value)) + "</div>" +
      '<div class="stat-tile__label">' + esc(label) + "</div>" +
      "</div>"
    );
  }

  function renderStats() {
    var panel = els.panels.stats;
    var s = data.stats;
    if (!s) return;
    var html = "";

    html += '<div class="stat-grid">';
    html += statTile("users", "Всего участников", s.total_users, "blue");
    html += statTile("sparkles", "Новых сегодня", s.new_today, "violet");
    html += statTile("checkCircle", "Подтвердили подписку", s.subscribed_users, "green");
    html += statTile("gift", "Пора выдать мишку", s.ready_for_bear, "amber", s.ready_for_bear > 0);
    html += statTile("crown", "Мишек выдано", s.issued_bears, "green");
    html += statTile("star", "Оплатили участие", s.paid_users || 0, "violet");
    html += statTile("link", "Засчитано друзей", s.qualified_referrals, "blue");
    html += statTile("clock", "Ждут проверки", s.pending_referrals, "amber");
    html += statTile("warning", "Снято друзей", s.invalid_referrals, "red");
    html += statTile("bell", "Заблокировали бота", s.bot_blocked_users, "red");
    html += "</div>";

    html += '<div class="admin-section">';
    html += '<div class="admin-section__head"><h3>Топ приглашающих</h3></div>';
    var top = s.top_referrers || [];
    if (!top.length) {
      html += emptyHtml("users", "Пока нет засчитанных друзей", "Здесь появятся участники, которые пригласили больше всего друзей.");
    } else {
      html += '<ol class="top-list">';
      top.forEach(function (u, index) {
        var count = u.qualified_referrals;
        html +=
          '<li class="top-item">' +
          '<span class="top-item__rank' + (index === 0 ? " top-item__rank--gold" : "") + '">' + (index + 1) + "</span>" +
          '<div class="avatar avatar--sm">' + esc(UI.initials(u.first_name, u.last_name)) + "</div>" +
          '<div class="top-item__info"><div class="top-item__name">' + esc(fullName(u)) + '</div><div class="top-item__meta">' + esc(handleLabel(u)) + "</div></div>" +
          '<span class="top-item__count">' + esc(UI.formatNumber(count)) + " " + UI.plural(count, "друг", "друга", "друзей") + "</span>" +
          "</li>";
      });
      html += "</ol>";
    }
    html += "</div>";

    html += '<div class="admin-section">';
    html += '<div class="admin-section__head"><h3>Параметры раздачи</h3></div>';
    html += '<dl class="param-list">';
    html +=
      "<div><dt>Обязательных каналов и чатов</dt><dd>" + esc(UI.formatNumber(s.required_chats)) + "</dd></div>";
    html += "<div><dt>Нужно пригласить друзей</dt><dd>" + esc(UI.formatNumber(s.required_referrals)) + "</dd></div>";
    html +=
      "<div><dt>Оплата участия</dt><dd>" +
      (s.payments_enabled
        ? "включена · " + esc(String(s.price_stars)) + " ⭐ или " + esc(String(s.price_gram)) + " GRAM"
        : "выключена") +
      "</dd></div>";
    html +=
      "<div><dt>Антифрод «не новорег»</dt><dd>" +
      (s.max_user_id > 0 ? "ID меньше " + esc(UI.formatNumber(s.max_user_id)) : "выключен") +
      "</dd></div>";
    html += "</dl></div>";

    panel.innerHTML = html;
  }

  async function loadStats() {
    var panel = els.panels.stats;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getStats();
      data.stats = res.stats || {};
      renderStats();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  /* ── Настройки раздачи ──────────────────────────────────────────────────── */

  function renderSettings() {
    var panel = els.panels.settings;
    var s = data.settings;
    if (!s) return;
    var asset = s.price_gram_asset === "TON" ? "GRAM (TON)" : s.price_gram_asset || "GRAM";
    var cryptoOk = !!s.cryptobot_available;
    var html = "";

    html +=
      '<form class="admin-card form" id="settingsForm" novalidate>' +
      '<div class="admin-section__head"><h3>Условия раздачи</h3></div>' +
      '<div class="field"><label for="setRequired">Сколько друзей нужно пригласить</label>' +
      '<input id="setRequired" name="required_referrals" type="number" inputmode="numeric" min="1" max="1000" step="1" value="' +
      esc(String(s.required_referrals)) +
      '" required>' +
      '<div class="field__foot"><span class="hint">Друг засчитается только после подписки на все каналы и нажатия «Проверить».</span></div></div>' +
      '<label class="switch-row" for="setPayments">' +
      '<input id="setPayments" name="payments_enabled" type="checkbox" class="switch-input"' +
      (s.payments_enabled ? " checked" : "") +
      ">" +
      '<span class="switch" aria-hidden="true"><span class="switch__thumb"></span></span>' +
      '<span class="switch-row__text"><strong>Оплата участия</strong><span>Если включено, реферальная ссылка и участие доступны только после оплаты счёта в Telegram Stars или через CryptoBot.</span></span>' +
      "</label>" +
      '<div class="field"><label for="setStars">Цена в Telegram Stars</label>' +
      '<input id="setStars" name="price_stars" type="number" inputmode="numeric" min="1" max="1000000" step="1" value="' +
      esc(String(s.price_stars)) +
      '" required>' +
      '<div class="field__foot"><span class="hint">Целое число звёзд (валюта XTR).</span></div></div>' +
      '<div class="field"><label for="setGram">Цена в ' +
      esc(asset) +
      "</label>" +
      '<input id="setGram" name="price_gram" type="text" inputmode="decimal" autocomplete="off" placeholder="Например, 1 или 1.5" maxlength="20" value="' +
      esc(String(s.price_gram)) +
      '" required>' +
      '<div class="field__foot"><span class="hint">Сумма в GRAM (в Crypto Pay API актив TON), до 9 знаков после запятой.</span></div></div>' +
      '<div class="settings-note ' +
      (cryptoOk ? "settings-note--ok" : "settings-note--warn") +
      '">' +
      icon(cryptoOk ? "checkCircle" : "warning") +
      "<span>" +
      (cryptoOk
        ? "CryptoBot подключён — оплата в GRAM доступна участникам."
        : "CryptoBot не подключён: добавьте CRYPTOBOT_TOKEN в переменные окружения сервера, иначе оплата в GRAM работать не будет.") +
      "</span></div>" +
      '<div id="settingsAlert" class="alert alert--error" role="alert" hidden></div>' +
      '<div class="form__foot"><p class="hint">Изменения применяются сразу для всех участников. Если включить оплату, реферальные ссылки скроются у тех, кто ещё не оплатил.</p>' +
      '<button type="submit" class="btn btn--primary" id="settingsSubmit">' +
      icon("check") +
      '<span class="btn__label">Сохранить настройки</span></button></div>' +
      "</form>";

    panel.innerHTML = html;
  }

  async function loadSettings() {
    var panel = els.panels.settings;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getSettings();
      data.settings = res.settings || {};
      renderSettings();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  function showSettingsError(form, message) {
    var box = form.querySelector("#settingsAlert");
    if (!box) {
      UI.toast(message, "error");
      return;
    }
    box.textContent = message;
    box.hidden = false;
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function onSettingsSubmit(form) {
    var alertBox = form.querySelector("#settingsAlert");
    if (alertBox) alertBox.hidden = true;

    var reqInput = form.querySelector("#setRequired");
    var starsInput = form.querySelector("#setStars");
    var gramInput = form.querySelector("#setGram");
    var payInput = form.querySelector("#setPayments");
    var submit = form.querySelector("#settingsSubmit");

    var reqRaw = reqInput.value.trim();
    var starsRaw = starsInput.value.trim();
    var gramRaw = gramInput.value.trim().replace(",", ".").replace(/\s+/g, "");
    var payments = !!(payInput && payInput.checked);

    if (!/^\d+$/.test(reqRaw) || Number(reqRaw) < 1 || Number(reqRaw) > 1000) {
      showSettingsError(form, "Количество друзей должно быть целым числом от 1 до 1000");
      reqInput.focus();
      return;
    }
    if (!/^\d+$/.test(starsRaw) || Number(starsRaw) < 1 || Number(starsRaw) > 1000000) {
      showSettingsError(form, "Цена в Stars должна быть целым числом от 1 до 1 000 000");
      starsInput.focus();
      return;
    }
    if (!/^\d+(\.\d{1,9})?$/.test(gramRaw) || Number(gramRaw) <= 0) {
      showSettingsError(form, "Цена в GRAM должна быть числом больше нуля (до 9 знаков после запятой)");
      gramInput.focus();
      return;
    }

    UI.setLoading(submit, true, "Сохраняем…");
    try {
      var res = await API.admin.updateSettings({
        required_referrals: Number(reqRaw),
        payments_enabled: payments,
        price_stars: Number(starsRaw),
        price_gram: gramRaw,
      });
      data.settings = res.settings || {};
      renderSettings();
      UI.toast(res.message || "Настройки сохранены", "success");
      UI.haptic("success");
      notifyChange("settings-changed");
    } catch (err) {
      UI.setLoading(submit, false);
      showSettingsError(form, err.message || "Не удалось сохранить настройки");
      UI.haptic("error");
    }
  }

  /* ── Администраторы ─────────────────────────────────────────────────────── */

  function adminDisplayName(a) {
    var name = [a.first_name || "", a.last_name || ""].join(" ").trim();
    return name || "Без имени";
  }

  function renderAdmins() {
    var panel = els.panels.admins;
    var d = data.admins;
    if (!d) return;
    var admins = d.admins || [];
    var html = "";

    html +=
      '<form class="admin-card form" id="addAdminForm" novalidate>' +
      '<div class="admin-section__head"><h3>Добавить администратора</h3></div>' +
      '<div class="field"><label for="adminRef">Telegram ID или @username</label>' +
      '<input id="adminRef" name="user" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Например, 123456789 или @username" maxlength="128" required></div>' +
      '<div id="addAdminAlert" class="alert alert--error" role="alert" hidden></div>' +
      '<div class="form__foot"><p class="hint">Новый администратор сразу получит доступ к панели: выдача мишек, каналы, статистика, рассылка и управление администраторами. По @username можно добавить только того, кто уже открывал приложение; по числовому Telegram ID — любого.</p>' +
      '<button type="submit" class="btn btn--primary" id="addAdminSubmit">' + icon("plus") + '<span class="btn__label">Добавить</span></button></div>' +
      "</form>";

    html += '<div class="admin-section">';
    html +=
      '<div class="admin-section__head"><h3>Администраторы</h3><span class="pill-count">' + admins.length + "</span></div>";
    if (!admins.length) {
      html += emptyHtml("shield", "Пока нет администраторов", "Добавьте первого администратора по Telegram ID или @username.");
    } else {
      html += '<div class="user-list">';
      admins.forEach(function (a) {
        var isEnv = a.source === "env";
        var meta = handleLabel(a);
        if (a.added_at) meta += " · добавлен " + UI.formatDate(a.added_at);
        var tags = isEnv
          ? ' <span class="tag tag--blue">из настроек</span>'
          : ' <span class="tag tag--green">через панель</span>';
        if (a.is_self) tags += ' <span class="tag tag--amber">это ты</span>';
        var action = "";
        if (a.removable && !a.is_self) {
          action =
            '<button type="button" class="icon-btn icon-btn--danger admin-user__btn" data-action="delete-admin" data-id="' +
            esc(String(a.id)) +
            '" aria-label="Снять администратора ' +
            esc(adminDisplayName(a)) +
            '">' +
            icon("trash") +
            "</button>";
        }
        html +=
          '<article class="admin-user">' +
          '<div class="avatar avatar--sm">' + esc(UI.initials(a.first_name, a.last_name)) + "</div>" +
          '<div class="admin-user__info">' +
          '<div class="admin-user__name">' + esc(adminDisplayName(a)) + tags + "</div>" +
          '<div class="admin-user__meta">' + esc(meta) + "</div>" +
          "</div>" +
          action +
          "</article>";
      });
      html += "</div>";
    }
    html += "</div>";

    panel.innerHTML = html;
  }

  async function loadAdmins() {
    var panel = els.panels.admins;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getAdmins();
      data.admins = res;
      renderAdmins();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  async function onAddAdminSubmit(form) {
    var input = form.querySelector("#adminRef");
    var alertBox = form.querySelector("#addAdminAlert");
    var submit = form.querySelector("#addAdminSubmit");
    if (alertBox) alertBox.hidden = true;
    var ref = input.value.trim();
    if (!ref) {
      if (alertBox) {
        alertBox.textContent = "Укажите Telegram ID или @username нового администратора";
        alertBox.hidden = false;
      }
      input.focus();
      return;
    }
    UI.setLoading(submit, true, "Добавляем…");
    try {
      var res = await API.admin.addAdmin(ref);
      data.admins = res;
      renderAdmins();
      UI.toast(res.message || "Администратор добавлен", "success");
      UI.haptic("success");
    } catch (err) {
      UI.setLoading(submit, false);
      if (alertBox) {
        alertBox.textContent = err.message || "Не удалось добавить администратора";
        alertBox.hidden = false;
      }
      UI.toast(err.message || "Не удалось добавить администратора", "error");
      UI.haptic("error");
    }
  }

  async function onDeleteAdminClick(btn) {
    var id = btn.getAttribute("data-id");
    var admin = null;
    ((data.admins && data.admins.admins) || []).forEach(function (a) {
      if (String(a.id) === String(id)) admin = a;
    });
    if (!admin) return;
    var ok = await UI.confirm({
      title: "Снять администратора?",
      text: adminDisplayName(admin) + " потеряет доступ к админ-панели. Его профиль и выданные мишки останутся на месте.",
      confirmText: "Снять",
      cancelText: "Оставить",
      danger: true,
      icon: "shield",
    });
    if (!ok) return;
    UI.setLoading(btn, true, "");
    try {
      var res = await API.admin.removeAdmin(id);
      data.admins = res;
      renderAdmins();
      UI.toast(res.message || "Администратор снят", "success");
    } catch (err) {
      UI.setLoading(btn, false);
      UI.toast(err.message || "Не удалось снять администратора", "error");
    }
  }

  /* ── Рассылка ───────────────────────────────────────────────────────────── */

  function jobProgress(job) {
    if (!job || !job.total) return job && job.status === "done" ? 100 : 0;
    return Math.max(0, Math.min(100, Math.round((job.processed / job.total) * 100)));
  }

  function renderJobHtml(job) {
    if (!job) return "";
    var percent = jobProgress(job);
    var running = job.status === "running";
    var html = '<div class="job ' + (running ? "job--running" : "job--done") + '">';
    html +=
      '<div class="job__head">' +
      (running
        ? '<span class="spinner spinner--blue" aria-hidden="true"></span><strong>Рассылка идёт…</strong>'
        : '<span class="job__check">' + icon("check") + "</span><strong>Рассылка завершена</strong>") +
      '<span class="job__percent">' + percent + "%</span>" +
      "</div>";
    html +=
      '<div class="progress progress--sm"><span class="progress__fill' + (running ? " progress__fill--animated" : "") + '" style="width:' + percent + '%"></span></div>';
    html +=
      '<div class="job__stats">' +
      '<span><b>' + esc(UI.formatNumber(job.processed)) + "</b> из " + esc(UI.formatNumber(job.total)) + " обработано</span>" +
      '<span class="job__stat job__stat--ok"><b>' + esc(UI.formatNumber(job.sent)) + "</b> доставлено</span>" +
      '<span class="job__stat job__stat--warn"><b>' + esc(UI.formatNumber(job.blocked)) + "</b> заблокировали бота</span>" +
      '<span class="job__stat job__stat--err"><b>' + esc(UI.formatNumber(job.failed)) + "</b> с ошибкой</span>" +
      "</div>";
    if (!running && job.total === 0) {
      html += '<p class="hint">Нет получателей: пока никто из участников не открывал приложение.</p>';
    }
    if (!running && job.finished_at) {
      html += '<p class="hint">Завершено ' + esc(UI.formatDate(job.finished_at)) + " в " + esc(new Date(job.finished_at * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })) + ".</p>";
    }
    html += "</div>";
    return html;
  }

  function updateBroadcastPreview() {
    var text = document.getElementById("bcText");
    if (!text) return;
    bcDraft = text.value;
    var countEl = document.getElementById("bcCount");
    if (countEl) countEl.textContent = bcDraft.length + " / 4096";
    var preview = document.getElementById("bcPreviewText");
    if (preview) {
      var clean = bcDraft.trim();
      preview.textContent = clean || "Здесь появится текст твоего сообщения…";
      preview.classList.toggle("is-empty", !clean);
    }
    var submit = document.getElementById("bcSubmit");
    var running = !!(data.broadcast && data.broadcast.status === "running");
    if (submit) submit.disabled = running || !bcDraft.trim();
  }

  function renderBroadcast() {
    var panel = els.panels.broadcast;
    var job = data.broadcast || null;
    var running = !!(job && job.status === "running");
    var html = "";

    html +=
      '<div class="admin-card form">' +
      '<div class="admin-section__head"><h3>Сообщение всем участникам</h3></div>' +
      '<div class="field"><label for="bcText">Текст сообщения</label>' +
      '<textarea id="bcText" class="textarea" rows="5" maxlength="4096" placeholder="Например: 🧸 Друзья, розыгрыш уже идёт! Успей пригласить друзей и забери мишку."' + (running ? " disabled" : "") + ">" + esc(bcDraft) + "</textarea>" +
      '<div class="field__foot"><span class="hint">К сообщению автоматически добавится кнопка «Открыть раздачу».</span><span class="char-count" id="bcCount">' + bcDraft.length + " / 4096</span></div></div>" +
      '<div class="bc-preview"><div class="bc-preview__label">Предпросмотр</div>' +
      '<div class="bc-bubble"><div class="bc-bubble__text" id="bcPreviewText"></div><div class="bc-bubble__btn">🧸 Открыть раздачу</div></div></div>' +
      '<div class="form__foot"><p class="hint">Получат все участники, которые не блокировали бота (администраторы — исключение). Сообщения уходят с небольшой задержкой, чтобы Telegram не ограничил отправку.</p>' +
      '<button type="button" class="btn btn--primary" id="bcSubmit" data-action="bc-start">' + icon("send") + '<span class="btn__label">Отправить всем</span></button></div>' +
      "</div>";

    html += '<div id="bcJob">' + renderJobHtml(job) + "</div>";
    panel.innerHTML = html;
    updateBroadcastPreview();
    if (running && job) startBroadcastPolling(job.id);
  }

  async function loadBroadcast() {
    var panel = els.panels.broadcast;
    panel.innerHTML = loadingHtml();
    try {
      var res = await API.admin.getCurrentBroadcast();
      data.broadcast = res.job || null;
      renderBroadcast();
    } catch (err) {
      handleLoadError(err, panel);
    }
  }

  function startBroadcastPolling(jobId) {
    if (broadcastTimer && bcJobId === jobId) return;
    stopBroadcastPolling();
    bcJobId = jobId;
    broadcastTimer = setInterval(async function () {
      if (!isOpen() || activeTab !== "broadcast") {
        stopBroadcastPolling();
        return;
      }
      try {
        var res = await API.admin.getBroadcast(jobId);
        var job = res.job;
        data.broadcast = job;
        if (job.status === "running") {
          var jobEl = document.getElementById("bcJob");
          if (jobEl) jobEl.innerHTML = renderJobHtml(job);
          return;
        }
        stopBroadcastPolling();
        if (activeTab === "broadcast") renderBroadcast();
        UI.toast("Рассылка завершена: доставлено " + job.sent + " из " + job.total, job.failed > 0 ? "warn" : "success");
        if (job.sent > 0) UI.haptic("success");
      } catch (err) {
        if (err && (err.status === 404 || err.status === 401 || err.status === 403)) {
          stopBroadcastPolling();
          data.broadcast = null;
          if (activeTab === "broadcast") {
            renderBroadcast();
            UI.toast(err.status === 404 ? "Статус рассылки потерян: сервер перезапускался" : err.message, "warn");
          }
        }
        /* сетевые ошибки — просто пробуем на следующем тике */
      }
    }, 650);
  }

  async function onStartBroadcastClick(btn) {
    var text = bcDraft.trim();
    if (!text) {
      UI.toast("Введите текст сообщения", "warn");
      var area = document.getElementById("bcText");
      if (area) area.focus();
      return;
    }
    if (data.broadcast && data.broadcast.status === "running") {
      UI.toast("Рассылка уже идёт — дождитесь завершения", "info");
      return;
    }
    var ok = await UI.confirm({
      title: "Отправить рассылку?",
      text: "Сообщение получат все участники, которые не блокировали бота. Отправка идёт с задержкой и может занять несколько минут.",
      confirmText: "Отправить",
      icon: "send",
    });
    if (!ok) return;
    UI.setLoading(btn, true, "Запускаем…");
    try {
      var res = await API.admin.startBroadcast(text);
      data.broadcast = res.job;
      if (res.started) {
        bcDraft = "";
        UI.toast("Рассылка запущена", "success");
        UI.haptic("success");
        renderBroadcast();
      } else {
        UI.setLoading(btn, false);
        UI.toast(res.message || "Рассылка уже идёт", "info");
        renderBroadcast();
      }
    } catch (err) {
      UI.setLoading(btn, false);
      UI.toast(err.message || "Не удалось запустить рассылку", "error");
    }
  }

  /* ── Загрузка вкладок и ошибки ──────────────────────────────────────────── */

  function handleLoadError(err, panel) {
    if (err && (err.status === 401 || err.status === 403)) {
      UI.toast(err.message || "Доступ только для администраторов", "error");
      close();
      return;
    }
    panel.innerHTML = errorHtml(err && err.message);
  }

  function loadTab(tab) {
    stopBroadcastPolling();
    if (tab === "bears") return loadBears();
    if (tab === "chats") return loadChats();
    if (tab === "stats") return loadStats();
    if (tab === "settings") return loadSettings();
    if (tab === "admins") return loadAdmins();
    if (tab === "broadcast") return loadBroadcast();
    return Promise.resolve();
  }

  function setActiveTabUi(tab) {
    els.tabs.forEach(function (btn) {
      var isActive = btn.getAttribute("data-tab") === tab;
      btn.classList.toggle("is-active", isActive);
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
    });
    Object.keys(els.panels).forEach(function (name) {
      els.panels[name].hidden = name !== tab;
    });
  }

  function switchTab(tab) {
    if (tab === activeTab) return;
    stopBroadcastPolling();
    activeTab = tab;
    setActiveTabUi(tab);
    els.body.scrollTop = 0;
    loadTab(tab);
    UI.haptic("select");
  }

  async function refreshCurrent() {
    if (!isOpen()) return;
    if (els.refreshBtn) {
      els.refreshBtn.classList.remove("is-spinning");
      void els.refreshBtn.offsetWidth;
      els.refreshBtn.classList.add("is-spinning");
    }
    if (activeTab === "bears") await loadBears();
    else if (activeTab === "chats") await loadChats();
    else if (activeTab === "stats") await loadStats();
    else if (activeTab === "settings") await loadSettings();
    else if (activeTab === "admins") await loadAdmins();
    else if (activeTab === "broadcast") await loadBroadcast();
    if (activeTab !== "bears") refreshBadge();
  }

  /* ── События ────────────────────────────────────────────────────────────── */

  async function onAdminBodyClick(event) {
    var actionEl = event.target.closest("[data-action]");
    if (!actionEl) return;
    var action = actionEl.getAttribute("data-action");
    if (action === "issue") {
      await onIssueClick(actionEl);
    } else if (action === "revoke") {
      await onRevokeClick(actionEl);
    } else if (action === "delete-chat") {
      await onDeleteChatClick(actionEl);
    } else if (action === "delete-admin") {
      await onDeleteAdminClick(actionEl);
    } else if (action === "open-link") {
      UI.openLink(actionEl.getAttribute("data-link"));
    } else if (action === "bc-start") {
      await onStartBroadcastClick(actionEl);
    } else if (action === "retry") {
      loadTab(activeTab);
    }
  }

  function onAdminBodySubmit(event) {
    var chatForm = event.target.closest("#addChatForm");
    if (chatForm) {
      event.preventDefault();
      onAddChatSubmit(chatForm);
      return;
    }
    var settingsForm = event.target.closest("#settingsForm");
    if (settingsForm) {
      event.preventDefault();
      onSettingsSubmit(settingsForm);
      return;
    }
    var adminForm = event.target.closest("#addAdminForm");
    if (adminForm) {
      event.preventDefault();
      onAddAdminSubmit(adminForm);
    }
  }

  function onAdminBodyInput(event) {
    if (event.target && event.target.id === "bcText") {
      updateBroadcastPreview();
    }
  }

  /* ── Открытие / закрытие ────────────────────────────────────────────────── */

  function init() {
    if (initialized) return;
    initialized = true;
    els = {
      overlay: document.getElementById("adminOverlay"),
      sheet: document.querySelector(".admin__sheet"),
      body: document.getElementById("adminBody"),
      refreshBtn: document.getElementById("adminRefresh"),
      badge: document.getElementById("adminBearsBadge"),
      tabs: Array.prototype.slice.call(document.querySelectorAll(".admin-tab")),
      panels: {
        bears: document.getElementById("panelBears"),
        chats: document.getElementById("panelChats"),
        stats: document.getElementById("panelStats"),
        settings: document.getElementById("panelSettings"),
        admins: document.getElementById("panelAdmins"),
        broadcast: document.getElementById("panelBroadcast"),
      },
    };
    if (!els.overlay) return;

    els.overlay.querySelectorAll("[data-admin-close]").forEach(function (node) {
      node.addEventListener("click", function () {
        close();
      });
    });
    els.tabs.forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchTab(btn.getAttribute("data-tab"));
      });
    });
    if (els.refreshBtn) {
      els.refreshBtn.addEventListener("click", function () {
        refreshCurrent();
      });
    }
    els.body.addEventListener("click", onAdminBodyClick);
    els.body.addEventListener("submit", onAdminBodySubmit);
    els.body.addEventListener("input", onAdminBodyInput);

    if (tg && tg.BackButton && typeof tg.onEvent === "function") {
      try {
        tg.onEvent("backButtonClicked", function () {
          if (isOpen()) close();
        });
      } catch (e) {
        /* ignore */
      }
    }
  }

  function isOpen() {
    return !!(els.overlay && !els.overlay.hidden);
  }

  function open(options) {
    init();
    options = options || {};
    ctx.onChange = options.onChange || null;
    ctx.onClose = options.onClose || null;
    if (!els.overlay) return;
    lastFocus = document.activeElement;
    activeTab = activeTab || "bears";
    setActiveTabUi(activeTab);
    els.overlay.hidden = false;
    document.body.classList.add("is-locked");
    requestAnimationFrame(function () {
      els.overlay.classList.add("is-open");
    });
    try {
      if (tg && tg.BackButton && typeof tg.BackButton.show === "function") tg.BackButton.show();
    } catch (e) {
      /* ignore */
    }
    loadTab(activeTab);
    if (activeTab !== "bears") refreshBadge();
    setTimeout(function () {
      var focusTarget = els.overlay.querySelector("[data-admin-close]");
      if (focusTarget && isOpen()) {
        try {
          focusTarget.focus({ preventScroll: true });
        } catch (e) {
          /* ignore */
        }
      }
    }, 60);
  }

  function close() {
    if (!isOpen()) return;
    stopBroadcastPolling();
    els.overlay.classList.remove("is-open");
    document.body.classList.remove("is-locked");
    try {
      if (tg && tg.BackButton && typeof tg.BackButton.hide === "function") tg.BackButton.hide();
    } catch (e) {
      /* ignore */
    }
    setTimeout(function () {
      if (!els.overlay.classList.contains("is-open")) els.overlay.hidden = true;
    }, 230);
    if (lastFocus && typeof lastFocus.focus === "function") {
      try {
        lastFocus.focus({ preventScroll: true });
      } catch (e) {
        /* ignore */
      }
    }
    lastFocus = null;
    var onClose = ctx.onClose;
    ctx.onClose = null;
    if (typeof onClose === "function") onClose();
  }

  window.AdminPanel = {
    init: init,
    open: open,
    close: close,
    isOpen: isOpen,
  };
})();
