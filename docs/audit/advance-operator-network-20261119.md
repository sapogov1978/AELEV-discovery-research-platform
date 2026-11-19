# Advance: canonical operator transport — 19 ноября 2026

Результат: **component PASS** для существующих API/UI/sender и трёх владельческих observations. Canonical API использует собственную PostgreSQL; API, UI и sender не имеют общей Docker network и общаются через опубликованные HTTPS/mTLS endpoints. Все шесть результатов [общей цели](production-ready-goal-20261119.md) остаются открытыми.

## План, история и совместимость

[План](advance-operator-network-plan-20261119.md) закреплён `b21ab88` до source edits, с прогнозом 2–3 часа. Проверены CHANGELOG и прежние DRP/AELEV TLS, independent-components и R20 sender-route proofs: последние не доказывали operator HTTPS. Limited local R20 fix, stack/locks, source/wrapper defaults, compute-client SPIRE overlay, migration heads, domain contracts и canonical queues сохранены. Официальные основания и совместный scope находятся в плане и [owner instruction](../../services/discovery-engine/advance-screening/deployment/operator-network.md).

Сетевая область изменяет четыре из 14 core roles, сохраняя десять соседних. Для принятого owner-compose API явно выбирается отдельный managed-lifecycle overlay: только `restart: no` у восьми runtime roles, шесть operation roles неизменны. Это сохраняет единственного lifecycle writer согласно [Docker process-manager guidance](https://docs.docker.com/engine/containers/start-containers-automatically/#use-a-process-manager); точное требование `no` задаёт accepted infrastructure API. Recovery enrollment и handoff прежних budgets этим overlay не доказываются и остаются открытыми.

API использует HTTPS настройки существующего [Uvicorn](https://uvicorn.dev/settings/#https); UI проверяет upstream CA и DNS identity через [Nginx proxy TLS](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_verify). Ключи API/UI раздельны; API SQL client key уникален, но принадлежит тому же SQL owner. Read-only reports и public source mounts сохраняются. Никаких новых dependencies, OS/base-image pins или provider credentials не добавлено.

## Подтверждено

| Проверка | Фактический результат |
|---|---|
| Общая SQL fixture | 16 задач и 12 private preparations, шесть owner heads; replay сохраняет SQL roles, 12 fresh observations и отказ env drift |
| Canonical API | Штатный `advance_screening.runtime api`, собственная SQL, готовность HTTPS; API/UI/sender размещены на попарно раздельных networks |
| JWT и Swagger | Direct API и UI `/api`: readiness, missing bearer, проверка подписи/роли/audience; шесть backend JWT checks; HTTP Swagger/OpenAPI доступны на обоих маршрутах |
| Model projection | Отсутствие настроенного provider остаётся OFFLINE; API/UI готовы. `/internal/modelz` — owner projection, provider не вызывается |
| Потеря API | Настоящие owner probes: OFFLINE → UNKNOWN → OFFLINE; UI observation остаётся ONLINE, API/model observations при потере связи UNKNOWN |
| UI TLS faults | Неверные upstream CA и DNS identity дают 502; восстановление возвращает 200, verification не отключается |
| Limited UI | Реальный built UI отдаёт health при `network=none`, без API alias |
| Scrape | Настоящий supervised Prometheus 3.13.5 в canonical sender: HTTPS `up` → `down` при потере API → `up`, `lastError` пуст после восстановления |
| Sender ingest | Четыре signal kinds приняты по published mTLS, durable receipts сверены; отсутствие client certificate отклонено |
| Sender restart | Четыре duplicate receipts совпадают до и после restart; 9 pending records и 15 557 bytes сохранены; worker alive, admission pressure 0 |
| Runtime images | 47 backend Python files и три UI configs побайтно сверены; Python 3.13.7, SQLite 3.53.4, native ARM64/non-root |
| Compose/catalog | 20 combinations; source/wrapper bytes и compute-client overlay прежние, 88 role IDs/owners/kinds/opaque flags сохранены |
| Owner checks | Host Advance 364 passed/85 skipped; actual packaged Advance 357 passed/92 skipped, Base 438 passed/103 skipped, без source mounts и сети |
| Общие checks | 175 native installer tests; pinned Ruff 0.12.11 для 113 files, Pyright 0 errors/warnings, Bandit 479 files с прежними исключениями; architecture/container/contract checks |

Advance не имеет SSE route: `/events` возвращает 404 и отсутствует в OpenAPI. Base SSE proof на него не переносится. Skipped tests учитываются отдельно и не объявляются успешными.

Два Base test-stage inputs были неполны: добавлены существующие UI configs и `poetry.lock`; Advance test target получил два UI snippets. Runtime instructions до `test` stage и все три runtime image IDs побайтно сохранены. Пять старых Advance test files отформатированы закреплённым Ruff без изменения AST. Прежние [Base bindings](base-operator-network-bindings-20261119.json) остаются frozen evidence `cd5eb26`, а не объявляются bindings нового Dockerfile.

## Неуспешные попытки и восстановление проверки

1. Первый native SQL compile отклонён `PLATFORM_WORKFLOW_PROJECT_INVALID`: слишком длинный fixture prefix. Изменена только оснастка; validator не ослаблен, runtime не стартовал, cleanup подтверждён.
2. Следующая SQL qualification прошла; API plan отклонён `OWNER_COMPOSE_NATIVE_RESTART_REFUSED` до старта. После history/ADR/API review выбран отдельный owner managed-lifecycle overlay. Executor guard и legacy restart defaults сохранены; квалифицированная SQL fixture использована повторно.
3. Первый HTTP trial отправил duplicate receipt до готовности перезапущенного sender listener и получил connection refused. Добавлено ограниченное ожидание технического status; product code не менялся, SQL не пересоздавалась.
4. Последний route trial прошёл за 131.675 с; исходные FAIL и итоговый PASS сохранены отдельно. Ошибки test packaging также сохранены, а не выданы за прежний PASS.

## Evidence и очистка

[Сырой результат](advance-operator-network-20261119.json) побайтно совпадает с последним native report. SHA-256: `80eab6aef2122cf1bdebb60ccabbfc854a87443b2c7cbad04fb104fe16b8187b`. [Bindings](advance-operator-network-bindings-20261119.json) содержат 144 source hashes, artifact/qualifier hashes, actual image/config checks, Compose comparison, packaged checks и outside preservation. Private архив хранится вне Git: `advance-operator-network-20261119` в acceptance evidence от 18 ноября.

SQL qualification использовала snapshot `research-platform-v4` и catalog `9d8b6116…`; final route/build/packaged tests — `research-platform-v5`, catalog `48169ebd…`. SQL catalog не переименован в новый. Все 496 Python files и три runtime image IDs совпали между snapshots; новая lifecycle recipe меняет только restart восьми runtime roles. Полные manifests обоих snapshots имеют отдельные hashes в bindings.

Перед удалением двух native fixture roots сверены 164 и 11 136 private files с архивами. Внутри Engine осталось 0 containers/0 volumes/3 стандартные networks; свой Engine и watchdog остановлены. Все 160 исходных внешних container IDs сохранены; у 159 остальных совпали name/image/Running/Paused/StartedAt. Минимум свободного места — 24.18 GiB, watchdog abort отсутствовал. Shared Docker, canonical data и queues не переключались.

## Открытые границы

Sender Gateway намеренно отсутствовал: pending records и `transport_failure` правдивы; full telemetry delivery не подтверждена. Нет canonical Platform UI publication, настоящего Keycloak/browser login, source/image release admission, запуска всех восьми runtime roles с Recovery enrollment или functional E2E. JWT fixture доказывает backend validation, а не полноценный OIDC login. Provider/SPIRE/egress admission, OpenAI inference, queue RESUME и физический multi-host proof не выполнялись. Последний остаётся TODO-MVP; остальные применимые gates остаются частью шести результатов цели. Scope/Deep ASGI решение ожидает отдельного ответа.
