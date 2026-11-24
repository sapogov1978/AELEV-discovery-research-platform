# Deep Screening

Каталог собственного egress-удостоверения задаётся `AELEV_DSS_EGRESS_CLIENT_SECRET_ROOT`: Compose монтирует его read-only в `/run/secrets/egress`, где worker читает `ca.crt`, `client.crt` и `client.key`. `ca.crt` доверяет серверу gateway; собственный issuer клиентского leaf не заменяет серверный trust. Endpoint задаётся отдельно через `AELEV_DSS_EGRESS_ENDPOINT`.

Чистая декларация `python -m deep_screening.kafka_permissions --principal 'User:EXACT_SUBJECT_DN' --topic-admin-principal 'User:EXACT_ADMIN_SUBJECT_DN' [--consumer-group EXACT_GROUP]` печатает только native `kafka-acls.sh` arguments. Группа использует `AELEV_DSS_KAFKA_CONSUMER_GROUP` с обычным fallback. Исполняет декларацию отдельно оператор Kafka.

Автоматическая владельческая доставка поддерживает явный `AELEV_DSS_MODEL_MODULE_TLS_VOLUME` в station env. Для клиента задаются `AELEV_DSS_MODEL_CLIENT_TLS_VOLUME` и `AELEV_DSS_MODEL_CLIENT_COMPOSE_FILE=./deployment/compose.compute-client.volume.yml`, а owner entry `compose.selected.yml` сохраняет относительные пути. Volume монтируется read-only; private key, identity-policy и lifecycle settings подготавливаются один раз, существующий renewal delivery обновляет public leaf/CA/report без issuer key в runtime. Имена/IDs остаются явными bindings. [Полный startup](../../../docs/operations/full-runtime.md) использует эти обычные owner entries и не выполняет RESUME.

Один точный автоматический job можно обработать при сохранённом `worker=PAUSED`, без действующих аренд, через владельческий CLI:

Перед обработкой доступна читающая проверка `docker compose run --rm --no-deps --entrypoint python deep-screening-worker -m deep_screening.single_step --check-only`. Она не конструирует provider или gateway client и не меняет очередь; при `RUNNING`, активной аренде или незавершённом шаге возвращает ненулевой код.

```sh
docker compose run --rm --no-deps --entrypoint python deep-screening-worker \
  -m deep_screening.single_step --request-id UUID --job-id EXACT_JOB_ID \
  --actor OPERATOR --rationale 'One automatic cascade job'
```

Команда сохраняет аудит до status/research/infer и берёт только указанный допустимый job, пришедший от Advance Screening без override или operator guidance. Она использует штатные admission, сбор документов, модельный контракт, проверку evidence, compute journal и завершение задания. `REVIEW`, `UNSUITABLE`, сбой или неизвестная отправка не превращаются в положительный результат. Повтор request ID только читает прежний аудит; общая очередь не включается. Положительный кандидат помечается отдельно и требует индивидуального пользовательского подтверждения по уникальному job ID и фактическим evidence; количество candidates/access points не является числом подтверждённых заданий. Операторскую команду принудительного `SUITABLE` для этого использовать нельзя.

Экспертный этап Discovery: из принятия Advance Screening либо приоритетной точной цели пользовательского списка он формирует доказанные гипотезы логических источников перед подготовкой коннектора. Origin задаёт безопасную сетевую границу, target — точную область с возможным путём, а окончательная идентичность источника принадлежит Connector Builder.

## Возможности

- Проверка пригодности домена как сенсора.
- Модельное обогащение точной цели в гипотезы логических источников с доказанными точками доступа, происхождением и границами покрытия.
- Неизменяемый `SensorSurfacePackagePublishedV4` с модельными `candidates` и доказанными `access_points` для следующего владельца через Kafka.
- Операторская форма положительного решения с необязательными same-origin адресами и обычными пояснениями как директивой модели, а не окончательным пакетом.
- Собственный соединитель с непрозрачным вычислительным провайдером: сервис знает только контракт задачи, точный digest выпуска, готовность и возможность `INFERENCE`.
- Самостоятельные API, UI, Process Control и наблюдаемость по эксплуатационным механизмам Advance Screening.
- Собственный журнал POST; неопределённая отправка удерживается до явного разбора оператором через API/UI с неизменяемым аудитом и без автоматического повтора или `RESUME`.

Единая операторская форма использует компактный горизонтальный выбор положительного или отрицательного исхода; до успешного сохранения заполнение формы не меняет очередь и статистику. По [ADR-0175](../../../docs/adr/20261029-0175-operator-guidance-and-builder-template-ownership.md) положительный вердикт, известные URL и пояснения становятся директивой модели, а не готовым пакетом. Оператор не классифицирует адрес как `SECTION` или `PAGE`; модель обогащает и подтверждает материал, после чего Connector Builder сам выбирает и проверяет шаблон или генератор.

Локальная поставка поддерживает временную проверку формы для точных `job_id`: backend валидирует весь запрос без записи решения или изменения статистики; режим закрыто выключен по умолчанию и явно обозначается в UI.

## Исполнение

HTTPS к непрозрачному провайдеру использует существующий `pem-files-v1` по [ADR-0016](../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md): неизменяемую пятичленную identity-policy, отдельные клиентскую и серверную identities, проверку CA, hostname, назначения, пары ключ/leaf и точного URI SAN до HTTP. Перед каждым соединением проверяются действующие PEM и явно объявленная квитанция автоматического сопровождения; обновление leaf/CA перечитывается без рестарта. Отсутствующая, отрицательная, чужая или устаревшая квитанция закрыто блокирует вызов, включая production. Client root не содержит API-ключа провайдера.

Технический `READY` вычислителя дополняется отдельным владельческим `owner-admission.json`: SHA-256 записи, точные image/descriptor, срок действия, проверенные отчёты и область текущей исследовательской инструкции. Без такого допуска соединитель возвращает `BLOCKED`, worker не выдаёт аренду, а API/UI показывают причину. Порядок описан в [контракте admission](../../../docs/api/model-compute.md#владельческий-допуск).

Реализованы собственная БД в PostgreSQL инфраструктуры и Alembic-миграции, устойчивый Kafka inbox и карантин, ограждённый worker, Process Control, transactional outbox, API, UI, status publisher и telemetry sender. `AdvanceScreeningSiteAccepted` создаёт корневую цель, а `UserResearchTargetAdmittedV2` — точную цель с отдельными `target_id` и `origin_id`; приоритет действует только для того же target. Положительное операторское решение сохраняет директиву и переводит задание в `ENRICHMENT_PENDING`, но не создаёт пакет. Только проверенное модельное обогащение атомарно создаёт V4. Исследование читает через Public Egress Gateway только target и его потомков по границе сегмента, учитывает `robots.txt` и сверяет digest доказательства.

Исторические V2/V3 и текущие V4 topics объявлены владельцем в `kafka/topics.json` и готовятся отдельной deployment-задачей с административным Kafka-удостоверением. Consumer и outbox используют только собственное рабочее удостоверение без Create/Alter/Delete.

Сборщик сохраняет исходные bytes, SHA-256, MIME и ограниченные проекции в собственных неизменяемых PostgreSQL-снимках до вызова provider. Поддерживаются текстовые документы, PDF, CSV/TSV, XLS/XLSX и PNG/JPEG/WebP; бинарные материалы передаются существующим opaque task contract. Общие бюджеты учитывают robots, redirects, attachments и реальный размер UTF-8 input. Результат допускает только точку доступа, наблюдённую в указанном evidence document; ограничения остаются явными в coverage. Пределы, миграция схемы 6 → 7 и область проверки описаны в [DRP-ADR-0014](../../../docs/adr/20261111-0014-deep-research-source-evidence.md).

API и UI используют точные канонические `/healthz` и `/readyz` ADR-0134; предметное состояние и модель не добавляются в тела технических проб и публикуются отдельными owner-local маршрутами. Постоянные `consumer`, `worker` и `outbox` публикуют только локальный сигнал продвижения в собственный `tmpfs`; автономная Docker-проба не импортирует SQL или сетевые клиенты. Все постоянные роли явно подключаются к общему recovery-контроллеру с `restart=no`, а одноразовый мигратор в восстановление не входит.

Deep Screening создаёт собственный публичный OIDC/PKCE-клиент `deep-screening-ui`. Браузер получает токен непосредственно у настроенного identity provider, а owner-local API проверяет точные issuer, audience `deep-screening` и роль `discovery.web.operator`; actor операторской команды берётся только из проверенного `sub`. Platform UI передаёт интерфейсу язык и оформление, но не токен, сессию или полномочия.

Статистический обзор содержит шесть показателей текущей очереди и исходов и три показателя фактической обработки. Вместо накопительного числа исторических принятий показано текущее подмножество доменов из пользовательского списка; обработкой считается только предметное решение со статусом `COMPLETED`, но не отмена допуска, техническая ошибка или ожидание оператора. Разделы, страницы и пакеты отсутствуют в UI и остаются только собственными Prometheus-метриками. Пользовательский заголовок — «Глубокий скрининг». В режиме очереди модельная сводка расположена перед единственным блоком «Работа сервиса» с четырьмя категориями, поиском, списком и постраничной навигацией; переключатель «Процессы и доставка» заменяет обзор отдельным эксплуатационным режимом, как в Advance Screening. Управление обработкой расположено в карточке входящей очереди.

По [ADR-0012](../../../docs/adr/20261109-0012-opaque-compute-providers.md) реализация модели, веса, prompts, provider SDK, model lock, загрузчики и обучение не входят в этот репозиторий. Каноническая реализация выпускается отдельно в [`sapogov1978/AELEV-deep-screening-provider`](https://github.com/sapogov1978/AELEV-deep-screening-provider). Owner-local соединитель проверяет отдельно запускаемый black-box image только по точным owner `deep-screening`, task `SENSOR_SURFACE`, release digest, свежести и возможности `INFERENCE`. Station принимает единственный immutable `name@sha256:...`, generic read-only secret и отдельную egress-сеть, но запрещает подменять `environment`, `command` или `entrypoint`; конкретный провайдер обязан поставлять готовую реализацию контракта. При незапущенном либо заблокированном placeholder-модуле обработка `UNAVAILABLE`, команда включения недоступна, но вход продолжает устойчиво приниматься. После допуска и готовности выпуска оператор отдельно переводит worker из первоначального `PAUSED` в `RUNNING`. Владелец сам инъектирует раздел и состояние в Platform UI, объявляет свою кнопку последней в левом меню и доставляет Prometheus-метрики своим устойчивым sender; оболочка, Discovery Engine и инфраструктура не содержат каталог Deep Screening.

```sh
docker compose --profile ui up -d --build
```

Новая standalone-установка по умолчанию использует `AELEV_DSS_COMPOSE_PROJECT=drp-deep-screening`. PostgreSQL-сервер в ней отсутствует: оператор выдаёт отдельные БД/роль `deep_screening` без повышенных полномочий в инфраструктурном кластере и собственное клиентское mTLS-удостоверение. Runtime требует `verify-full`, выбор пишущего узла и владельческие TLS-файлы; парольный fallback не применяется. Одноразовый `deep-screening-database-identity-preparer` переносит клиентские материалы в собственный volume с UID/GID 10001 и сохраняет уже доставленное продление. API/UI получают имена от Compose, сохраняя aliases `deep-screening-api` / `deep-screening-ui` и операторские порты. Перенос существующей БД выполняется после backup/restore и сверки; исходная БД и её том сохраняются, а замена API/UI сохраняет recovery history.

`docker build --target test -t drp/deep-screening:test .` создаёт отдельную цель для полного Pytest-прогона с dev dependencies. Ей нужен только явно заданный `AELEV_DSS_TEST_DATABASE_URL` к временной БД `test_dss`; рабочая БД не используется. Обычная финальная цель содержит только main dependencies и запускает owner runtime под UID/GID 10001. CI отдельно проверяет PostgreSQL-сценарии без допустимых пропусков.

По умолчанию UI доступен на `http://127.0.0.1:18086`, API и исходные метрики — на `http://127.0.0.1:18186`; Platform UI получает раздел и состояние от собственного status publisher, а центральная наблюдаемость получает метрики через owner-local telemetry sender. По ADR-0157 сервис не наследует данные, сообщения, схему или runtime прежнего эксперимента. Подготовка identities, PostgreSQL и порядок запуска описаны в [руководстве](USER_MANUAL.md).

API проверяет пользовательские токены через внутренний JWKS URL identity-провайдера (`keycloak:8443` в локальном профиле) в сети `AELEV_DSS_IDENTITY_NETWORK`. Браузерный issuer задаётся отдельно и должен точно совпадать с `iss` токена.

## Навигация

- [architecture.mmd](architecture.mmd) — диаграмма границы, компонентов и основных потоков владельца.
- [model-selection.json](model-selection.json) — допуск заменяемого вычислительного выпуска.
- [compute-runtime/](compute-runtime/README.md), [deployment/](deployment/README.md) — одинаковый для macOS/Linux/Windows запуск точного непрозрачного вычислительного выпуска и защищённое подключение.
- [src/](src/) — consumer, worker, outbox, API, предметные контракты и безопасный модельный соединитель.
- [alembic/](alembic/) — неизменяемая owner-local схема PostgreSQL.
- [tests/](tests/) — проверки контрактов, устойчивости, Process Control и безопасного отказа.
- [SPEC.md](SPEC.md), [USER_MANUAL.md](USER_MANUAL.md) — границы и эксплуатация.
- [index.md](index.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — карта, незавершённые работы и история.

Настройки сопровождения передаются явно: `AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG` содержит абсолютный путь внутри read-only client root. JSON имеет ровно `{consumer_owner, report, certificates}`, где `report` — объявленный абсолютный путь к публичной квитанции, а `certificates` — полный набор владельческих идентификаторов и абсолютных leaf-путей. Общего имени файла или certificate id нет. Требуются `ready`, `renewal_healthy`, совпадение consumer_owner, checked_at не старше 180 секунд, не будущий конечный last_success_at, фактические SHA-256/expiry и запас leaf/CA более 30 дней. Прежний формат отчёта сохраняется; настройки и identity-policy неизменяемы, а отчёт и leaf обновляются оператором владельца. Подробности — [ADR-0016](../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md).
