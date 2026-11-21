# Deep Screening

Для явного маршрута к независимо размещённому compute provider доступен opt-in [compute-client hosts profile](deployment/compose.compute-client.hosts.yml). Он связывает hostname HTTPS URL с выделенным IP узла только в API и worker; TLS/SVID/admission сохраняются. Выбирайте файл последним после operator-network; [входы и порядок](deployment/README.md#явный-ip-маршрут-провайдера).

Для полного prepared workflow доступен opt-in `deployment/compose.operator-identities.yml`: отдельные offline задачи доставляют API/UI TLS-пары из operator-owned inputs в volumes своей инкарнации с runtime UID и `0600`. [Контракт и предварительная проверка совместимости](../../../docs/audit/operator-identity-delivery-plan-20261120.md). Старые профили не переключаются; полный runtime/admission проверяется отдельно.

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

Операторский API использует отдельный ASGI app factory и закреплённые FastAPI 0.141.1 / Starlette 1.3.1 / Uvicorn 0.35.0. Вне explicit `AELEV_DSS_ENVIRONMENT=local` обязательны отдельные `AELEV_DSS_API_TLS_CERT_FILE` / `AELEV_DSS_API_TLS_KEY_FILE`, regular private key `0600` для UID 10001. [HTTP parity](../../../docs/audit/deep-http-parity-20261119.md): 32 legacy wire cases, 224 host tests и 49 opt-in SQL skips; это ещё не network/native или общий допуск. Автоматический Swagger не добавляется.

Отдельный [operator network profile](USER_MANUAL.md#независимый-операторский-транспорт) задаёт explicit HTTPS origins/SNI, probes/scrape/delivery, role keys и ресурсы инкарнации. [Native component report](../../../docs/audit/deep-operator-network-20261119.md): все 294 tests с disposable SQL без skips и 22 runtime checks; full startup/SSO/E2E/security/release остаются отдельными gates.

HTTPS к отдельному провайдеру использует тот же каркас, что и Advance: собственную immutable identity-policy, свежий SPIRE SVID перед каждым запросом и точную identity сервера до HTTP. Ротация leaf/CA не требует рестарта; отсутствующие credentials возвращают диагностическое состояние. Настройка и ограниченный local/test PEM описаны в [общем контракте](../../../docs/api/model-compute.md#состояние).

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
