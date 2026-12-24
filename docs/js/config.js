/*
 * Настройки фронтенда.
 *
 * API_BASE_URL — адрес Python-бэкенда без слэша на конце.
 *   Пример для GitHub Pages: "https://my-bear-bot.onrender.com"
 *   Пустая строка "" — API на том же домене (когда бэкенд сам раздаёт папку docs/).
 *
 * Локальное демо (только если на бэкенде включён DEV_MODE=true):
 *   index.html?demo=1            — обычный пользователь (ID 5000000042)
 *   index.html?demo=1&admin=1    — администратор (ID 5000000001, добавьте его в ADMIN_IDS)
 *   index.html?demo=1&ref=5000000001 — приход по реферальной ссылке
 *   index.html?demo=1&uid=123456 — произвольный демо-пользователь
 */
window.BEAR_CONFIG = {
  API_BASE_URL: "https://web-production-5f98aced.up.railway.app",
};
