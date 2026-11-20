# Спецификация сервиса «Область исследования»

`deployment/compose.instance-resources.yml` не объявляет отсутствующий в base SQL-preparer. Поэтому UI/status/sender могут выбрать свои resource/network recipes без SQL/admin dependency. Сам preparer объявляет этот resource file точным catalog companion в database-network recipe; его разрешённый набор recipes и все IDs сохраняются. Это исправление Compose membership, без изменения network endpoints, credentials, tasks или storage. Прогноз до правки — 25–35 минут вместе с MinIO image handoff/105 моделями. [Официальный merge](https://docs.docker.com/reference/compose-file/merge/) и [совместный scope](../../../docs/audit/full-runtime-configuration-plan-20261120.md).

## Первоначальная доставка операторских TLS identities

Опциональный `deployment/compose.operator-identities.yml` выбирается явно вместе с owner base/network recipes. Отдельные `discovery-scope-api-identity-preparer` и `discovery-scope-ui-identity-preparer` подготавливают только `server.crt/server.key` в собственных node-local volumes. Для API фиксирован UID/GID `10001:10001`, для UI — `101:101`. Каталог/файлы результата имеют `0700/0600`; исходные regular single-link files допускают только `0600/0640`. Проверяются размер до 64 KiB/file, совпадение ключа, serverAuth/non-CA, срок новой leaf и точная identity. Issuer keys и соседние credentials во вход не входят.

`AELEV_DSC_{API,UI}_TLS_IDENTITY_VOLUME` задаёт уникальный volume своей роли/реплики. Preparer использует `*_TLS_IDENTITY_EXTERNAL=false`, runtime — `true` после завершённой подготовки на своём узле. Своя задача и runtime могут иметь разные workspaces/projects; разные узлы не разделяют filesystem или volumes. Источник выбирает прежний `*_TLS_DIRECTORY_SOURCE`, содержащий только пару своей роли. Runtime получает read-only volume вместо соответствующего bind mount; другие mounts не меняются. Полный DAG обязан дождаться точной задачи до start роли.

Подготовка выполняется offline, без Docker socket, с read-only source/rootfs, `user=0:0`, `cap_drop=ALL`, только `CHOWN/DAC_READ_SEARCH`, no-new-privileges и restart no. Новый target обязан быть пустым и принадлежать preparer UID/GID. Fsync/completion marker фиксируют завершение; partial/foreign/unsafe target не исправляется. Повтор сохраняет исходный key/purpose/identity и проверяет существующие права/актуальную пару, не перезаписывая обновлённую leaf с тем же key/identity. Новый key/scope требует отдельного handoff. Это bootstrap, не issuer, renewal writer, runtime restart либо разрешение RESUME. [Scope, официальный контекст и оценки](../../../docs/audit/operator-identity-delivery-plan-20261120.md).

Операторский HTTP-слой использует собственный ASGI app factory на закреплённых FastAPI 0.141.1, Starlette 1.3.1 и Uvicorn 0.35.0. Существующие GET/PUT, JSON/error envelopes, actor и command idempotency сохраняются; автоматические Swagger/OpenAPI routes не добавляются. Команда требует единственный корректный Content-Length не более 4 MiB; фактический stream ограничен этой длиной и 10 секундами, timeout возвращает 408 `DSC_COMMAND_TIMEOUT` без mutation. Blocking SQL/JWKS вызываются в framework thread pool. HTTPS обязателен вне explicit `AELEV_DSC_ENVIRONMENT=local`; отдельный regular server key имеет режим `0600` и доставляется API runtime UID. [Scope, прогноз и основания](../../../docs/audit/scope-deep-asgi-plan-20261119.md) отделяют HTTP parity от native transport допуска.

Опциональные operator-network/instance recipes принимают явные HTTPS origins, DNS SNI, публичную CA и раздельные server key directories; UI readyz следует фактической API readiness, publisher probes и sender scrape используют тот же объявленный endpoint. Рендер владеет только публичными конфигурациями этого сервиса и запрещает несовпадающий replay. [Native component evidence](../../../docs/audit/scope-operator-network-20261119.md) и [руководство](USER_MANUAL.md) отделяют этот профиль от полного SSO/startup/release допуска.
Прикладные роли и topic-provisioner сохраняют UID `10001` и получают явно настроенную `AELEV_DSC_SECRET_GID` через [Compose group_add](https://docs.docker.com/reference/compose-file/services/#group_add). Это позволяет читать операторские owner-local `0640` files из read-only secret mounts без запуска приложения root. SQL/сети/commands и ключи других владельцев не меняются. Native preflight воспроизвёл отказ без supplementary group и чтение с ней; прогноз общего handoff исправления — 30–45 минут с проверкой моделей и полного owner workflow.

В полном SQL-профиле мигратор подключается только к `discovery-scope-database-network`; явный `networks: !override` исключает унаследованную Kafka network dependency согласно [правилам Compose merge](https://docs.docker.com/reference/compose-file/merge/). Сети остальных ролей сохраняются. Прогноз поправки после native failure и проверки прежних profiles — 15–20 минут с общим повтором.

Именованная финальная build stage `runtime` совместима с явным target manifest-only owner-build. Сборка без target сохраняет ту же последовательность Dockerfile и runtime configuration; новое имя не меняет принятую base image/dependency line или разрешения процесса.

При передаче SQL DSN в Alembic мигратор экранирует литеральный `%` только для `Config.set_main_option`, согласно [контракту Alembic](https://alembic.sqlalchemy.org/en/latest/api/config.html#alembic.config.Config.set_main_option). После интерполяции драйвер получает исходное URL-кодирование credentials и TLS-путей; сам DSN, пароль, endpoints и SQL-права не изменяются. Это не новая миграция схемы или разрешение запуска рабочих процессов.

## Граница владельца

`discovery-scope` является самостоятельным владельцем текущего режима, неизменяемых редакций пользовательского списка, аудита команд и transactional outbox. По [ADR-0176](../../../docs/adr/20261029-0176-research-management-composition.md) его поставка физически включается рядом с `policy-management` в группу «Управление исследованием» без общей БД, редакции или backend. Discovery Engine не включает этот сервис; Deep Screening не читает его PostgreSQL и применяет только события Kafka.

Физические имена трёх постоянных томов закреплены и не зависят от имени агрегирующего Compose-проекта. Новая установка использует `AELEV_DSC_EXISTING_VOLUMES_EXTERNAL=false`; повторное подключение уже существующей установки требует явного `true` и не создаёт заменяющие пустые тома.

## Режимы

- `INTERNET` допускает только действующие `AdvanceScreeningSiteAccepted`;
- `USER_LIST` допускает только действующие записи пользовательского списка;
- `INTERNET_AND_USER_LIST` объединяет оба входа, причём запись списка имеет приоритет над Advance Screening только для идентичного `target_id`.

Приоритет не изменяет и не отзывает решения прежних стадий. Сервис публикует отдельный `UserResearchTargetAdmittedV2` с `override_previous_stages=true`; Deep Screening выбирает его как активный admission и при необходимости публикует отзыв собственного ранее созданного пакета той же точной цели.

## Нормализация списка

Вводом является доменное имя, корневой URL или точный HTTP/HTTPS URL с путём. Адрес без схемы нормализуется к HTTPS; IDNA-хост приводится к ASCII и нижнему регистру, стандартный порт удаляется. Query, fragment, credentials, IP literal, одночастный hostname и некорректная DNS-метка отклоняются. `origin_url` всегда является корнем, `origin_id` — его SHA-256; `target_url` сохраняет точный путь, `target_id` — SHA-256 полной цели. Дубликаты определяются только по `target_id`, поэтому два разных пути одного origin остаются независимыми.

## Команда и устойчивость

`PUT /scope` требует `mode`, полный `targets`, `expected_revision`, непустой `rationale` и `X-AELEV-Command-Id`. Старое `domains` принимается только как HTTP-совместимый alias периода миграции. Пара `(actor_id, idempotency_key)` фиксирует точный digest запроса и ответ. Изменение списка создаёт новую версию, отзывает admissions прежней версии и публикует admissions всех записей новой версии; переход с V1 на V2 также создаёт публикацию без переписывания прежней истории.

Доменное изменение и события outbox фиксируются одной транзакцией. ACK Kafka только отмечает outbox опубликованным. История списка, команд и payload физически не удаляется. Начальный режим `INTERNET`, пустой список имеет версию 1.

Outbox проверяет схему при каждом установлении соединения и обновляет owner-local PostgreSQL heartbeat только после успешного обращения рабочего цикла к БД. Закрытый heartbeat-файл в собственном tmpfs доказывает отдельно живость самого цикла, включая ограниченное ожидание временно недоступной PostgreSQL; Docker healthcheck без Python, SQLAlchemy и сетевой зависимости подтверждает возраст файла не более 30 секунд. При `OperationalError` outbox отбрасывает повреждённый пул соединений, неограниченно повторяет подключение с интервалом 5 секунд и после восстановления заново проверяет схему, не завершая процесс и не расходуя recovery-бюджет. Ошибка схемы и неоднозначный результат Kafka остаются fail-closed. Тяжёлая повторная инициализация интерпретатора и библиотек в периодической пробе запрещена, поскольку задержка импорта или Docker exec не является отказом владельческого процесса.

Операторская проекция показывает число действующих целей и число их admission-событий, подтверждённо переданных в Kafka. Общий backlog outbox остаётся технической Prometheus-метрикой.

Три выходных Kafka topics объявлены владельцем в `kafka/topics.json`. Их создание и проверка выполняются только отдельной deployment-задачей с собственным административным удостоверением; рабочий outbox имеет только права записи и не получает Create/Alter/Delete. PLAINTEXT разрешён этой задаче только в явно выбранном локальном окружении.

## События

Сервис является единственным издателем `DiscoveryScopeModeChangedV2`, `UserResearchTargetAdmittedV2` и `UserResearchTargetRevokedV2`. Admission содержит `target_id`, `target_url`, `target_kind`, `origin_id`, `origin_url` и точные ссылки на редакцию. Deep Screening атомарно активирует редакцию только после получения объявленного числа admissions того же digest. V1 остаётся неизменяемой историей. Контрактная граница описана в [локальном API-каталоге](../../../docs/api/internal-events.md).

## Безопасность

Сетевой SQL client `deployment/compose.database-network.yml` одинаков для полного локального и распределённого размещения и использует существующий HA-кластер инфраструктуры. Свои database/user, migrations, scope state и outbox остаются у Discovery Scope. Файловый `AELEV_DSC_DATABASE_URL_FILE` содержит полный multi-host DSN с `verify-full`, `target_session_attrs=read-write`, своей database/user и клиентской TLS-парой; ошибка либо открытые права файла закрыто блокируют подключение без fallback. Подготовка credentials выполняется отдельно на узле каждой инкарнации в собственный read-only том UID `10001`; общего межузлового диска нет. Одиночная quickstart-БД не является full runtime, а серверная TLS-фикстура живёт только в `test/`. SQL-проверка не выдаёт release/issuer admission или `RESUME`.

`GET /scope` и `PUT /scope` требуют Bearer JWT точной audience `discovery-scope`, подписанного настроенным issuer, и realm-role `discovery.scope.operator`. UI использует отдельный публичный клиент `discovery-scope-ui`, Authorization Code с PKCE S256 и общую SSO-сессию `platform-operator`; token Platform UI не передаётся и не заменяет владельческий token. Actor команды берётся только из проверенного `sub`, а заголовок `X-AELEV-Actor` не является доверенной идентичностью. `/healthz`, `/readyz`, `/metrics` и технический `/internal/statusz` не являются предметными интерфейсами и остаются доступны локальным пробам. Секреты БД, Kafka, OIDC CA и Platform UI передаются только через отдельные владельческие mounts; административные реквизиты Keycloak доступны только одноразовой provision-задаче.
