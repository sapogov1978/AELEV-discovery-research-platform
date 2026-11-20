# Changelog

- 2026-11-20: history-first полный audit выявил undefined SQL-preparer в UI/status/sender resource models. Пустое объявление убрано; database recipe явно сохраняет resource file как catalog companion самого preparer. IDs/разрешённые recipes, legacy, endpoints, credentials и SQL поведение сохранены. Прогноз совместной проверки с MinIO — 25–35 минут; основания в SPEC и общем configuration plan.

- 2026-11-20: opt-in operator identity preparers устраняют разрыв operator/runtime UID при первоначальной TLS-доставке полного workflow. Role-private volumes, `0600`, closed purpose, guarded no-overwrite/renewed-leaf preservation; SDK, runtime UID/caps, legacy profiles и issuer/stack не меняются. Общие 108 host cases и 13 actual Compose merges PASS; native delivery и полный startup остаются отдельными gates. [План с историей, совместным scope, официальными основаниями и прогнозом](../../../docs/audit/operator-identity-delivery-plan-20261120.md).

- 2026-11-19: operator-network/instance recipes, stdlib TLS UI/sender render, explicit HTTPS probes и API loopback TLS health прошли [component PASS](../../../docs/audit/scope-operator-network-20261119.md): 121 host/native tests, Pyright/Ruff и 21 native check с actual SQL/UI/scrape, TLS faults, replay и pending durability. 88 catalogue IDs сохранены. Прогноз 60–90 минут; реализация/native около 90 минут плюс evidence/cleanup около 20. Полный startup/SSO/release открыт; SQL/Kafka/domain и canonical queues сохранены.
- 2026-11-19: HTTP parity зелёная фаза — 100 host tests, 0 skips; все 19 до-ASGI wire cases совпадают, body framing/deadline не вызывают mutation. Полные owner Pyright/Ruff PASS. Test-only Protocol уточняет неизменённый реальный SQLAlchemy driver call из `fe8b544`; прежние dependency versions в lock сохранены. Native TLS, UI/probes/scrape, actual SQL и image admission проверяются следующей фазой; Deep runtime ещё не менялся.
- 2026-11-19: начинается согласованная ASGI HTTP-фаза (60–90 минут): owner app factory сохраняет собственные routes/envelopes/actor/idempotency и 4 MiB command limit, добавляет bounded streaming/deadline и finite Uvicorn limits. TLS требует отдельный API key `0600` вне explicit local compatibility; новые framework pins совпадают с принятой линией остальных owners. До правки прошёл исходный owner suite и сняты 19 legacy wire cases; parity/native checks ещё не объявлены PASS. [План, официальные и внутренние основания](../../../docs/audit/scope-deep-asgi-plan-20261119.md).
- 2026-11-19: Runtime и topic-provisioner получают уже объявленную собственную secret group при сохранённых UID `10001`, mounts/networks и commands. Native preflight сначала воспроизвёл unreadable root-owned `0640`; группа разрешает только предусмотренное чтение. Прогноз общего handoff блока — 30–45 минут; SQL bootstrap и данные сохраняются.

- 2026-11-18: canonical SQL task больше не требует Kafka network; `networks: !override` ограничивает только migrator его SQL client network. История `fe8b544`/`8055dbd` проверена, прежнего network reset не было. Native failure и regression воспроизведены до правки; остальные service models сохраняются. Прогноз — 15–20 минут с общим repeat; официальное основание Compose merge приведено в SPEC.

- 2026-11-18: SQL client identity-preparer объявляет `compose.yml` companion в своём catalog metadata, чтобы общий SDK мог разрешить base+overlay. Payload задачи, image и volume не меняются. Прогноз общей metadata-поправки — 15–25 минут.

- 2026-11-18: после проверки текущей и исходной истории финальная стадия Dockerfile названа `runtime` для существующего pinned owner-build. Сборка без target, base digest, dependencies, UID, entrypoint и app files сохраняются. Прогноз до правки — 5–10 минут; фактическая source build проверяется отдельно.

- 2026-11-18: мигратор сохраняет SQL DSN с URL-кодированными credentials и TLS-путями при передаче через Alembic ConfigParser. Литеральный `%` экранируется только на границе конфигурации; регрессия проверяет фактический URL перед подключением. Пароли, endpoints, SQL-права и цепочка миграций не меняются. Прогноз блока до правок — 30–45 минут плюс повтор общего HA-прогона.

- 2026-11-18: введён клиентский HA/TLS-профиль с файловым multi-host DSN, `verify-full`, `target_session_attrs=read-write` и отдельной native credentials preparation UID `10001`. Прямой URL и host/port остаются совместимыми путями; вне local TLS закрыт, ошибочный файловый DSN не вызывает fallback. Одиночная quickstart-БД не входит в full runtime; TLS-сервер используется только тестовой фикстурой. Данные, события и образы сохраняются. Прогноз после сверки ADR — 60–90 минут с проверками.

- 2026-11-14: собственная зависимость Platform UI client обновлена до immutable SDK 1.1.2 (SHA-256 d7fc03eee7df98d906a5390505a15e67c008fbeccd856f73ac0d5c67f62efb86): operator prepare явно задаёт SKI/AKI. Runtime/protocol Python-модули побайтно совместимы с 1.1.1; существующие credentials, UUID/sequence, журналы и восстановительные бюджеты этим handoff не меняются.

- 2026-11-09: локальный quickstart включает владельческий transactional outbox в обычный runtime вместе с API/UI/status publisher. После общего запуска карточка больше не остаётся `OFFLINE` при живых API и UI; история, PostgreSQL и Kafka-состояние сохраняются.

- 2026-11-09: Discovery Scope приведён к общему owner-service контуру: отдельный публичный `discovery-scope-ui` использует Authorization Code + PKCE, API проверяет точную audience `discovery-scope` и роль `discovery.scope.operator`, actor берётся из подписанного `sub`, а quickstart готовит CA и выполняет одноразовую владельческую OIDC-задачу.

- 2026-10-29: операторский UI закрепляет SDK Platform UI 0.1.4, принимает фактический SHA-256 `/presentation/v6.css` из SDK и восстанавливает канонический порядок оформления; режимы, цели и API не изменены.

- 2026-10-29: операторский UI переведён на единый `PlatformPage` и presentation CSS из SDK Platform UI 0.1.3; режимы, метрики и API области исследования не изменены.

- 2026-10-29: операторский UI использует готовый `FilterOwnerPage`, интервалы и базовые элементы управления `@aelev/operator-ui-kit` 0.1.1; предметное поведение и API области исследования не изменены.

- 2026-10-29: пользовательский список мигрирован с корневых доменов на точные цели исследования. Schema 2 хранит target и origin отдельно, HTTP использует `targets` с совместимым alias `domains`, UI сохраняет путь, а V2 Kafka contracts разделяются по `target_id` и не переносят override на соседние пространства.

- 2026-10-29: outbox перестал завершаться и расходовать recovery-бюджет при кратком аварийном восстановлении PostgreSQL. Повреждённый пул соединений отбрасывается, подключение неограниченно повторяется раз в 5 секунд с повторной проверкой схемы; process-local heartbeat доказывает живость цикла независимо от readiness БД, а владельческий PostgreSQL heartbeat по-прежнему обновляется только после успешной операции.

- 2026-10-29: при переносе в «Управление исследованием» постоянные роли получили явный recovery opt-in. Outbox проверяет схему до запуска и обновляет свежесть собственного рабочего цикла в закрытом tmpfs-файле; Docker-проба без интерпретатора и сети больше не подменяет его готовность здоровьем API и не запускает каждые 10 секунд новый тяжёлый SQLAlchemy-процесс, который под нагрузкой давал ложный timeout.

- 2026-10-29: поставка перенесена из Discovery Engine в физическую группу `research-management` рядом с `policy-management`. Владелец, данные, режимы и Kafka-контракты не изменены; три старых `container_name`, связывавших роли с прежней группой, удалены в пользу имён общей Compose-композиции.

- 2026-10-29: периодическое обновление операторского UI и индикатора Platform UI изменено с одной минуты на один час; чтение при открытии и после команды остаётся немедленным.

- 2026-10-28: три выходных Kafka topics получили владельческую декларацию и отдельную deployment-задачу с собственным административным удостоверением; рабочий outbox больше не участвует в создании topics.

- 2026-10-28: создан самостоятельный владелец режима Discovery и пользовательского списка: три режима, строгая нормализация доменов, optimistic revision, идемпотентные команды, неизменяемая PostgreSQL-история, transactional Kafka outbox, собственные API/UI и инъекция в Platform UI. Постоянные тома имеют независимые от агрегирующего Compose физические имена и явный режим повторного подключения существующей установки.
