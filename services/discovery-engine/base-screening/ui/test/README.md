# Браузерные проверки Base Screening UI

Проверки поиска и вкладок с подменённым API, без OIDC и рабочих очередей.

Из каталога UI запустите `npm run dev -- --host 127.0.0.1 --port 5183`, затем `node test/search.browser.mjs` с доступным Playwright. Для внешней установки задайте `AELEV_BSS_PLAYWRIGHT_MODULE` абсолютным путём к `index.mjs`; другой адрес Vite — через `AELEV_BSS_UI_TEST_URL`.

Остальные команды — в [README интерфейса](../README.md#сборка-и-проверки).
