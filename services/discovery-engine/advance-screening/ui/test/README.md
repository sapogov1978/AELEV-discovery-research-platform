# Браузерные проверки Advance Screening UI

Проверки поиска, управления очередью и представления модели с подменённым API, без рабочих заданий и OIDC.

Из каталога UI запустите `npm run dev -- --host 127.0.0.1 --port 5184`, затем `node test/search.browser.mjs`, `node test/queue-processing.browser.mjs` и `node test/model-summary.browser.mjs` с доступным Playwright. Для внешней установки задайте `AELEV_ASC_PLAYWRIGHT_MODULE` путём к `index.mjs`; другой адрес — через `AELEV_ASC_UI_TEST_URL`.

Остальные команды — в [README интерфейса](../README.md#сборка-и-проверки).
