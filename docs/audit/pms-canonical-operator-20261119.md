# PMS: canonical API/UI/sender — 19 ноября 2026

Результат: **component PASS**. Штатные API/UI/sender запущены общим owner workflow с собственной PostgreSQL и попарно раздельными networks; взаимодействие идёт через published HTTPS/mTLS endpoints. [Предыдущий PMS report](pms-operator-network-20261119.md) сохраняет прежние constructor-only bindings. Этот результат дополняет его canonical runtime/SQL/sender доказательством; все шесть результатов [цели](production-ready-goal-20261119.md) остаются открытыми.

## План и совместимость

[План](pms-canonical-operator-plan-20261119.md) закреплён `4fd7946` до source edits на базе `c7eb27f`. CHANGELOG и DRP/AELEV history проверены: API/UI HTTPS, SQL/Kafka/bootstrap и существующий sender не переписывались. Прогноз до реализации — 45–60 минут code/checks и 45–60 минут native qualification. После обнаружения resource conflict до правки объявлены ещё 30–45 минут checks и 10–15 минут HTTP retry на той же SQL. Суточный review остаётся 11:42:27 UTC / 12:42:27 Europe/Belgrade.

Публичные API/UI/sender ports и TLS, SQL/Kafka/OIDC/Delivery endpoints сохраняются. Новый explicit `compose.instance-resources.yml` даёт пяти client networks и двум technical journals отдельные names через стабильный Compose project каждой инкарнации. `external` определяет [владение lifecycle сети](https://docs.docker.com/reference/compose-file/networks/#external); прежние [internal](https://docs.docker.com/reference/compose-file/networks/#internal), CIDR, security, commands, users, health и restart остаются прежними. Существующие source/quickstart, SQL volume и canonical deployments не переключаются. Sender/init выбирают один project и resource recipe. Existing journals/sequence/recovery budgets требуют отдельного admitted handoff перед рабочим upgrade.

Resource profile допущен для 14 прежних base runtime/operation roles. Три network-less SQL/Kafka identity preparers уже имеют project-scoped volumes; новые IDs/algorithms не добавлялись. Network transport меняет четыре прежних service definitions; resource overlay сохраняет service fields всех ролей PMS и меняет только заявленные global resource definitions. Kafka-only domain transport, stack/locks, Python 3.13.7 и SQLite 3.53.4 сохраняются. [SPEC](../../services/research-management/policy-management/SPEC.md), [manual](../../services/research-management/policy-management/USER_MANUAL.md) и план содержат официальные Uvicorn, Nginx rewrite/proxy/resolver, Prometheus, Docker/Compose и Python основания.

## Подтверждённые проверки

| Проверка | Результат |
|---|---|
| SQL fixture | 16 canonical задач, 12 private preparations, шесть heads; replay не меняет SQL roles, 12 fresh observations, env drift отклонён |
| Штатные runtime | API `policy_management.runtime api`, built UI и canonical sender; API использует отдельную SQL client key того же владельца и canonical identity-preparer |
| Размещение | API/UI/sender имеют попарно раздельные networks, published endpoints; non-root users отдельно сверены на предыдущей HTTP generation того же v3 source/images |
| Backend auth | Direct API и UI `/api`: 401 без bearer, 403 без роли, 401 при иной audience/испорченной подписи, 200 с правильным token; восемь JWT/role/audience checks |
| Swagger | `/docs` и `/openapi.json` HTTP доступны обоими маршрутами; PMS SSE route отсутствует, `/events` — 404 |
| Limited UI | Built UI стартует без API alias; отдельная actual Nginx regression с Docker DNS echo fixture: старый порядок `set`/`rewrite break` — 500, исправленный — 200 с точным rewritten path |
| TLS faults | Неверные upstream CA и DNS identity дают 502, восстановление — 200 без отключения verification |
| Owner probes | ONLINE → UNKNOWN при потере API → ONLINE после восстановления; UI observation остаётся ONLINE |
| Scrape | Настоящий supervised Prometheus 3.13.5: HTTPS up/down/up, `lastError` пуст после восстановления |
| Sender | Четыре mTLS signal kinds с durable receipts; четыре duplicate receipts до и после restart, запрос без client certificate отклонён |
| Journal | После restart сохранены 9 pending records / 15 511 bytes, worker alive, admission pressure 0; Gateway отсутствует, transport_failure остаётся видимым |
| Models/catalog | 32 уникальные combinations / 50 config invocations, GID 0/20 для четырёх owners, отдельная regression двух проектов; все 88 role IDs/owners/kinds/opaque flags прежние |
| Packaged checks | PMS 121 passed/13 skipped, без source mounts и сети; root test target выполняет deployment-root Kafka tests, API runtime остаётся UID 10001, UI — 101 |
| Остальные checks | Host 107 passed/27 skipped; 176 native installer tests на Python 3.13.7; whole-owner Ruff 38 files, Pyright 0 errors/warnings; Bandit 479 files с прежними исключениями, architecture/container/contracts |
| Image/source | 20 backend Python files и две UI configurations сверены побайтно; API/UI runtime image IDs совпали между snapshots v1/v2/v3 |

Skips не считаются успешными тестами. Пустая test SQL используется для transport/auth проверки; прикладной проход реальной политики и зоны этим результатом не подтверждается. Echo fixture проверяет только Nginx rewrite и не подменяет PMS API. Проверка HTTP Swagger не является browser/PKCE/SSO приёмкой.

## Сохранённые неуспешные попытки

1. Первый actual packaged target не содержал `deployment/prepare_kafka_identity.py` и остановился на collection. После history/input review добавлен только `COPY deployment` в test stage; v2 прошёл 121 tests и 175 installer tests. Runtime image IDs сохранились. Семь старых formatting files отдельно сверены по AST; SQL driver test получил cast к документированному Dialect без изменения вызова/assertions.
2. После полного SQL PASS API start отклонён до создания контейнера: отсутствовал legacy external operator bridge; identity bridge также external. Whole-scope review выбрал отдельный instance resource profile. SQL fixture, migrations и долговечные SQL receipts сохранены. Old failed route journal не повторялся; новая generation использовала provenance cleanup только partial route resources.
3. Следующий запуск поднял три healthy canonical роли и прошёл readiness/JWT/Swagger, но limited echo test получил 502: fixture использовал `/etc/hosts`, а variable upstream Nginx — DNS resolver. Проверено отдельной actual Nginx regression; исправлена только оснастка на Docker DNS alias. Product bytes, SQL и runtime images не менялись. Последний HTTP trial завершился PASS за 141.481 с.

## Evidence и очистка

[Сырой результат](pms-canonical-operator-20261119.json) побайтно совпадает с native report: SHA-256 `75f6a3dca67fb8f1fba59ccef0755d6ed479475409a4a16462736f35c7303747`. [Bindings](pms-canonical-operator-bindings-20261119.json) закрепляют 105 source files и 26 artifacts/qualifiers, actual packaged/image checks, Compose comparison, runtime UID witness и outside preservation. Private архив — `pms-canonical-operator-20261119` в acceptance evidence от 18 ноября, вне Git.

SQL qualification сохраняет snapshot `research-platform-v2` / catalog `1cf1a155…`; final route/build/tests используют `research-platform-v3` / catalog `2e830cd2…`. Эти hashes не переименованы друг в друга. PMS runtime Python и API/UI images совпадают; между v2/v3 изменён только root Compose regression среди Python sources (495 из 496 прежние). Новый test target содержит resource recipe; прежний packaging FAIL и оба HTTP FAIL сохранены отдельно.

После byte-exact экспорта 8755 private fixture files native directory удалён. Внутри Engine осталось 0 containers/0 volumes/3 стандартные networks; свой Engine/watchdog остановлены. Все 160 исходных внешних IDs сохранены; у 159 остальных совпали name/image/Running/Paused/StartedAt. Минимальное свободное место — 21.91 GiB при floor 15 GiB, abort отсутствовал. Рабочие данные/очереди не переключались.

## Открытые границы

Проверены три из восьми PMS runtime roles. Full status publication в Platform UI, настоящий Keycloak/browser login, Delivery Gateway receipts, постоянные identities/source-image admission, Recovery enrollment/budget handoff, полный runtime/E2E и все шесть конечных результатов остаются открытыми. OpenAI и canonical RESUME не выполнялись. Физическая multi-host приёмка остаётся TODO-MVP. Scope/Deep ASGI выбор ожидает отдельного ответа; их source/locks не менялись.
