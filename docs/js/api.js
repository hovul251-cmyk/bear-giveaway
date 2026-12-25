/* Обёртка над HTTP API и авторизацией Telegram Mini App. */
(function () {
  "use strict";

  var cfg = window.BEAR_CONFIG || {};
  var API_BASE = String(cfg.API_BASE_URL || "").trim().replace(/\/+$/, "");
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  var params = new URLSearchParams(window.location.search);

  var DEMO_USER_ID = 5000000042;
  var DEMO_ADMIN_ID = 5000000001;
  var demoMode = params.has("demo") || cfg.DEV_DEMO === true;

  /* Узнаваемые имена для демо-аккаунтов из примеров и сида. */
  var DEMO_NAMES = {
    5000000042: ["Аня", "Другова", "anya_demo"],
    5000000077: ["Иван", "Петров", "ivan_petrov"],
    5000000079: ["Ольга", "Смирнова", "olya_smirnova"],
    5000000081: ["Маша", "Иванова", "masha_iva"],
    5000000082: ["Пётр", "Соколов", "petya_s"],
  };
  var FALLBACK_NAMES = [
    ["Маша", "Иванова"],
    ["Пётр", "Соколов"],
    ["Кирилл", "Кузнецов"],
    ["Даша", "Дмитриева"],
    ["Лёша", "Орлов"],
    ["Соня", "Белова"],
    ["Никита", "Громов"],
    ["Лиза", "Котова"],
  ];

  function buildDevUser() {
    var isAdmin = params.get("admin") === "1" || params.get("admin") === "true";
    var uid = parseInt(params.get("uid") || "", 10);
    if (isAdmin) {
      uid = uid || DEMO_ADMIN_ID;
      return {
        id: uid,
        first_name: "Максим",
        last_name: "Админов",
        username: "admin_demo",
        is_bot: false,
      };
    }
    uid = uid || DEMO_USER_ID;
    var known = DEMO_NAMES[uid];
    if (known) {
      return {
        id: uid,
        first_name: known[0],
        last_name: known[1],
        username: known[2],
        is_bot: false,
      };
    }
    var pair = FALLBACK_NAMES[Math.abs(uid) % FALLBACK_NAMES.length];
    return {
      id: uid,
      first_name: pair[0],
      last_name: pair[1],
      username: "demo_user_" + String(uid).slice(-4),
      is_bot: false,
    };
  }

  var devUser = buildDevUser();

  function buildDevStartParam() {
    var raw = (params.get("ref") || "").trim();
    if (!raw) return "";
    var match = /^ref_(\d{1,20})$/.exec(raw);
    if (match) return raw;
    if (/^\d{1,20}$/.test(raw)) return "ref_" + raw;
    return "";
  }

  var devStartParam = buildDevStartParam();

  function ApiError(message, code, status) {
    this.name = "ApiError";
    this.message = message || "Неизвестная ошибка";
    this.code = code || "error";
    this.status = status || 0;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  function hasInitData() {
    return !!(tg && typeof tg.initData === "string" && tg.initData.length > 0);
  }

  function authHeaders() {
    var headers = {};
    if (hasInitData()) {
      headers["X-Telegram-Init-Data"] = tg.initData;
      return headers;
    }
    if (demoMode) {
      headers["X-Dev-User"] = encodeURIComponent(JSON.stringify(devUser));
      if (devStartParam) {
        headers["X-Dev-Start-Param"] = devStartParam;
      }
    }
    return headers;
  }

  async function request(path, options) {
    options = options || {};
    var method = options.method || "GET";
    var timeoutMs = options.timeout || 20000;
    var headers = Object.assign({ Accept: "application/json" }, authHeaders());
    var init = { method: method, headers: headers, cache: "no-store" };

    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }

    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = null;
    if (controller) {
      init.signal = controller.signal;
      timer = setTimeout(function () {
        controller.abort();
      }, timeoutMs);
    }

    var response;
    try {
      response = await fetch(API_BASE + path, init);
    } catch (err) {
      if (timer) clearTimeout(timer);
      var isTimeout = err && err.name === "AbortError";
      throw new ApiError(
        isTimeout ? "Сервер не ответил вовремя. Попробуй ещё раз." : "Не удалось связаться с сервером. Проверь интернет и попробуй ещё раз.",
        isTimeout ? "timeout" : "network",
        0
      );
    }
    if (timer) clearTimeout(timer);

    var data = null;
    var text = "";
    try {
      text = await response.text();
      data = text ? JSON.parse(text) : null;
    } catch (err) {
      data = null;
    }

    if (!response.ok || !data || data.ok === false) {
      var message = (data && (data.error || data.message)) || "Ошибка сервера (" + response.status + ")";
      if (!data && response.status === 404) {
        message = "API не найден по адресу " + (API_BASE || window.location.origin) + ". Проверь настройку API_BASE_URL в docs/js/config.js.";
      }
      if (response.status === 502 || response.status === 503 || response.status === 504) {
        message = "Сервер временно недоступен. Попробуй чуть позже.";
      }
      throw new ApiError(message, (data && data.code) || "http_" + response.status, response.status);
    }
    return data;
  }

  function post(path, body, options) {
    return request(path, Object.assign({ method: "POST", body: body === undefined ? {} : body }, options || {}));
  }

  window.API = {
    ApiError: ApiError,
    baseUrl: API_BASE,
    demoMode: demoMode,
    demoUser: devUser,
    inTelegram: hasInitData(),

    auth: function () {
      return post("/api/auth", {}, { timeout: 25000 });
    },
    getState: function () {
      return request("/api/state");
    },
    check: function () {
      return post("/api/check", {}, { timeout: 45000 });
    },

    payment: {
      createStars: function () {
        return post("/api/payment/stars", {}, { timeout: 30000 });
      },
      createCrypto: function () {
        return post("/api/payment/cryptobot", {}, { timeout: 30000 });
      },
      checkCrypto: function () {
        return post("/api/payment/cryptobot/check", {}, { timeout: 30000 });
      },
      devConfirm: function () {
        return post("/api/payment/dev-confirm", {});
      },
    },

    admin: {
      getBears: function () {
        return request("/api/admin/bears");
      },
      issueBear: function (userId) {
        return post("/api/admin/bears/issue", { user_id: userId });
      },
      revokeBear: function (userId) {
        return post("/api/admin/bears/revoke", { user_id: userId });
      },
      getChats: function () {
        return request("/api/admin/chats");
      },
      addChat: function (payload) {
        return post("/api/admin/chats", payload, { timeout: 30000 });
      },
      removeChat: function (chatPk) {
        return request("/api/admin/chats/" + encodeURIComponent(chatPk), { method: "DELETE" });
      },
      getStats: function () {
        return request("/api/admin/stats");
      },
      getSettings: function () {
        return request("/api/admin/settings");
      },
      updateSettings: function (payload) {
        return post("/api/admin/settings", payload);
      },
      getAdmins: function () {
        return request("/api/admin/admins");
      },
      addAdmin: function (user) {
        return post("/api/admin/admins", { user: user });
      },
      removeAdmin: function (userId) {
        return request("/api/admin/admins/" + encodeURIComponent(userId), { method: "DELETE" });
      },
      startBroadcast: function (text) {
        return post("/api/admin/broadcast", { text: text });
      },
      getCurrentBroadcast: function () {
        return request("/api/admin/broadcast/current");
      },
      getBroadcast: function (jobId) {
        return request("/api/admin/broadcast/" + encodeURIComponent(jobId));
      },
    },
  };
})();
