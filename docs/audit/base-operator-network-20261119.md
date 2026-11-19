# Base: canonical operator transport — 19 ноября 2026

Результат: component PASS для существующих API/UI/sender и настоящих owner probes. Три canonical runtime-роли запущены общим owner workflow с собственной PostgreSQL и раздельными Docker networks; соединения проходят опубликованные HTTPS/mTLS endpoints. Все шесть результатов [общей цели](production-ready-goal-20261119.md) остаются открытыми.

## План и совместимость

[План](base-operator-network-plan-20261119.md) закреплён `9442f0c` до реализации. История AELEV/DRP и прежние SQL/Kafka/egress/UI proofs проверены; operator transport ими не подтверждался. Прогноз до source edits — 3–5 часов с проверками; перед реализацией уточнён первый блок 90–150 минут плюс отдельный native запуск. Суточный review остаётся 11:42:27 UTC / 12:42:27 Europe/Belgrade.

Совместный scope учёл более поздний ADR-0015 относительно прежней sender co-location, порядок Nginx `set` перед `rewrite break`, сохранение API secret group, role-specific operation recipes, native Linux secret permissions и read-only source. [Инструкция](../../services/discovery-engine/base-screening/deployment/operator-network.md) и план содержат официальные Uvicorn/Python TLS, Nginx upstream/rewrite, Prometheus TLS, Compose merge/ports и OTLP основания. Stack, pins, dependencies, domain schemas, queue logic, module UUID и journals не менялись. Отдельная прежняя E501 исправлена только переносом выражения теста.

## Подтверждено

| Проверка | Фактический результат |
|---|---|
| Общий canonical SQL fixture | 16 задач, 12 private preparations; собственные схемы шести владельцев, неизменные SQL roles при replay, fresh observations, отказ env drift |
| Base API | Штатный `base_screening.runtime api`, уникальный SQL client key того же владельца, настоящий schema/readiness и HTTPS |
| Изоляция размещения | API, UI и sender не имеют общей Docker network; connections используют явно опубликованные endpoints |
| Auth и Swagger | Два маршрута — direct API и UI `/api`; `/overview`: 401 без bearer, 403 без роли, 401 при иной audience, 200 с правильной подписью/audience/ролью; HTTP Swagger/OpenAPI доступны |
| SSE | Оба маршрута требуют JWT и возвращают `: connected`; `/events` отсутствует в OpenAPI |
| TLS failures UI | Неверные upstream CA и DNS identity дают 502; адресуемый restart после восстановления возвращает 200 без verification bypass |
| Limited UI | Реальный built UI запускается и отдаёт health без существующего API alias |
| Scrape | Встроенный Prometheus 3.13.5 настоящего canonical sender читает HTTPS API с CA/name verification; потеря API даёт `down`, восстановление — `up` без `lastError` |
| Owner probes | ONLINE → API UNKNOWN/UI ONLINE при остановке API → ONLINE после возврата; полноценная публикация в Platform UI этим не проверялась |
| Sender | Published mTLS принимает четыре технических signal kinds, возвращает immutable durable receipts и те же receipts при повторе; отсутствие client certificate отклоняется |
| Restart sender | До и после restart: 14 pending records, 22 851 bytes; worker жив. Gateway намеренно отсутствует, `transport_failure` наблюдаем, полная доставка не заявлена |
| Compose scope | Четыре combinations; базовый Compose побайтно сохранён, 12 соседних ролей неизменны, mounts/commands/users/restart/health/networks сохранены; 88 role IDs прежние |
| Image/source | 53 Python-файла actual API package и три UI configs совпадают с frozen inputs; Linux ARM64, Python 3.13.7, SQLite 3.53.4; public builder receipts сверены |

API identities, UI identities, SQL и telemetry keys раздельны. В fixture private files готовились в native `/run`, с проверенным доступом фактического non-root UID через объявленную group 0; это не допуск произвольных site identities/groups. Frozen DRP/Infrastructure inputs монтировались read-only.

Host tests: 453 passed, 88 skipped, 10 subtests passed. В actual native API image: 438 passed, 103 skipped; дополнительные пропуски связаны с отсутствующим Docker fixture внутри runtime image. Native installer suite: 175 passed. Skips не засчитываются как PASS. Whole-owner Ruff: 126 files; Pyright: 0 errors/warnings. Architecture: 167 ADRs / 36 targets / 14 contracts / 15 behavior chains. Container check: 45 Dockerfiles / 35 non-root / 10 прежних exceptions. Contract digests: 27. Bandit 1.8.6: 478 files, B104=17/B108=11/B310=12/B314=3/B608=18; новых исключений нет. UI test/build выполнялись в настоящей сборке.

Первый native route остановился на ошибке оснастки: expected receipt содержал SHA тела вместо существующего SDK digest `SHA256(canonical metadata + NUL + body)`. Исправлена только оснастка согласно [SDK contract source](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/9ae915f22f8da12d0146fa05747d0efd439ea14f/observability/delivery/delivery.py#L98) и [Python hashlib](https://docs.python.org/3.13/library/hashlib.html). SQL fixture сохранена и повторно использована, source продукта не менялся. Успешный повтор маршрута — 216.757 секунды. Прежние failures и private evidence сохранены отдельно; неподходящий host Python 3.15 также сохранён как отклонённый guard, затем installer suite прошёл в закреплённом 3.13.

## Evidence и очистка

[Raw qualification result](base-operator-network-20261119.json): SHA-256 `9866824907c78c134f0e19308c457eebd9910ed43b4ab51cc9c8873c5739431f`. [Bindings](base-operator-network-bindings-20261119.json) закрепляют 100 current source files, 18 evidence/qualifier artifacts, image/config checks, actual counters и outside preservation. Полные frozen manifests/private receipts остаются в локальном evidence, ключи, bearer tokens, credentials и private command logs в Git не переносятся.

Один native fixture экспортирован и проверен по bytes всех 8505 файлов, затем удалён. Во внутреннем Engine осталось 0 containers / 0 volumes / 3 default networks; свой Engine и watchdog/caffeinate остановлены. Исходный набор 160 IDs сохранён; у 159 остальных контейнеров не изменились name/image/running/paused/startedAt. Минимум свободного места — 27.74 GiB, disk abort отсутствовал. Engine/cache/socket volumes сохранены для следующей ограниченной квалификации.

## Открытые границы

Последующая проверка [Advance scope](advance-operator-network-plan-20261119.md#граница-результата) выявила пропущенные публичные UI inputs и `poetry.lock` в Base `test` target. Исправлен только test-stage COPY; инструкции до test-stage сохранены, новый public builder вернул тот же runtime image `sha256:b4ceb17baee3b2af48f278f48a2f6fc7dcd15054cc8eb44b192ca7132172d594`. Actual packaged Base suite без source mounts прошла 438 tests / 103 skipped. Это дополнительное доказательство упаковки, не перезапись прежнего trial: исходные 100 bindings и raw result относятся к frozen source component qualification, закреплённому `cd5eb26`, и не присваиваются позднему Dockerfile.

Этот PASS не подтверждает весь Base runtime, canonical status publication, browser PKCE/Keycloak login, успешную доставку в Delivery Gateway, full logs/traces pipeline, подписанный source/image release admission, публичный root release preflight, настоящую политику/малую зону или full platform E2E. Canonical queues не возобновлялись, OpenAI не вызывался. Physical distribution остаётся TODO-MVP согласно принятой области; программная независимость размещения обязательна. Следующий owner scope начинается с history/CHANGELOG и совместного плана, а уже закрытые SQL/SPIRE/Kafka algorithms не переписываются.
