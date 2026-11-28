# Нормативная спецификация Advance Screening

## Семантический профиль и ручные коррекции

По [DRP-ADR-0017](../../../docs/adr/20261124-0017-screening-capability-evidence-and-quality-feedback.md) новый `classify` требует descriptor `semantic_contract_version=2`, сохраняя чтение legacy descriptor. Input `site-relevance-evidence-v2` содержит точный `policy_ref`, время начала сбора и прежние документы. Ответ дополнен `site_state=ACTIVE|CLOSED|UNKNOWN` и не более чем четырьмя `activity_evidence={evidence_url,excerpt}`. `CLOSED` совместим только с `REJECT`, `UNKNOWN` — с `REVIEW`, `ACCEPT` — с `ACTIVE` и `matches_policy=true`. ACTIVE/CLOSED требуют цитат из текущих документов. Пробелы сворачиваются, регистр сохраняется; неизвестный URL, выдуманная цитата или противоречие дают техническую ошибку без подмены вердикта. Старая дата не является достаточным основанием закрытия.

Migration `20261124_0016` поднимает owner schema до14 и добавляет append-only коррекции. Команда record/revoke содержит actor, UUID и expected revision; источник связан с собственным job, policy и точным COMPLETED compute input. Источник случая неизменяем, отзыв действует на будущий выбор. Экспортируется не более четырёх действующих примеров той же политики и32768 UTF-8 bytes. Примеры отделены от текущих документов и не задают исход. Веса, модель, Kafka envelope, паузы и UNKNOWN не меняются.

Владельческая `advance_screening.kafka_permissions` ограничена literal Read/Describe входных stage-commands/lifecycle, Write/Describe двух site-acceptance публикаций, Read/Write/Describe трёх технических delivery topics и Read двух закреплённых intake/delivery групп. Отдельный topic-admin получает Create/Describe/DescribeConfigs только на две собственные публикации. Единственная cluster-операция приложения — IdempotentWrite существующего producer; wildcard, Alter/Delete и cluster-admin отсутствуют. Старые Builder topics не создаются; native arguments не являются выполненной выдачей ACL.

Опциональное владельческое TLS-volume назначение сохраняет контейнерные пути и пятичленную policy `pem-files-v1`. Station принимает только явный external volume read-only; клиентский overlay меняет только свой TLS mount, сохраняя database, telemetry, egress, release/admission и runtime identity. Private key/config подготавливаются один раз, публичные leaf/CA/report обновляются существующим renewal delivery; частичная identity и несовпадающий binding закрыто отклоняются. [Полный startup](../../../docs/operations/full-runtime.md) не выполняет RESUME и проверяет прежний PAUSED/leases через собственный read-only CLI.

## Граница владельца

Advance Screening самостоятельно владеет Kafka contracts, PostgreSQL, inbox, карантином, очередью, операторскими решениями, Process Control, outbox, API, UI, telemetry и авторизацией. Он не читает каноническое хранилище другого сервиса. Межсервисные предметные данные передаются только через Kafka.

Входом служат владельческие команды Discovery cascade. Положительный результат публикуется как `AdvanceScreeningSiteAccepted`; отзыв формирует соответствующее событие отзыва. Deep Screening является отдельным получателем и не разделяет backend, storage или compute.

## Устойчивый поток

Intake сохраняет точные входные bytes и дедуплицирует их по event identity. Queue выдаёт ограниченную ограждённую аренду только при разрешённом Process Control и готовом compute provider. Pause не удаляет очередь и не прерывает уже начатую единицу произвольным образом. Completion, assessment и outbox создаются одной владельческой транзакцией; публикация считается завершённой только после Kafka ACK.

Отзыв или устаревшая delegation generation запрещают новое положительное завершение. Повтор outbox после неоднозначного ACK сохраняет те же bytes; получатель дедуплицирует событие по идентификатору.

Перед POST вычислителю worker фиксирует собственный `stage_compute_submission` под действующей арендой: job/generation/attempt, worker, request id, release digest и точные request bytes с SHA-256. Только после commit разрешена отправка. Декодированный HTTP 200 сохраняется отдельным каноническим JSON-конвертом с SHA-256; это не исходная сериализация HTTP-ответа. Независимая проверка результата предшествует общей транзакции завершения submission, assessment, job и outbox.

Timeout, обрыв после возможной отправки, неподходящий ответ либо истечение аренды оставляют submission для reconciliation. Задание переходит в `OPERATOR_REVIEW` с `ASC_COMPUTE_RECONCILIATION_REQUIRED`, без `review_pending`, предметного исхода и нового расхода failure budget. Выбор нового worker или выпуска не снимает удержание. Только доказанный отказ identity до HTTP получает `NOT_SENT` и допускает обычный технический повтор. Сохранённые конверты и завершённые submission неизменяемы в PostgreSQL; downgrade журнала запрещён. Обычный предметный review не является разрешением повторить неопределённый POST.

Неопределённые отправки разбираются только через собственный [операторский контракт](../../../docs/api/model-compute.md#операторский-разбор-неопределённой-отправки). Список `PENDING` исключает задания с действующей worker lease, а `ALL` сохраняет всю историю, включая отменённые задания. GET не меняет очередь. `RETRY` закрывает удержание и переводит текущее задание в технический повтор; `ABANDON` завершает техническую работу без предметного решения и outbox. Обе команды проверяют версии задания/submission и сохраняют OIDC subject, причину и повторяемую квитанцию одной SQL-транзакцией. Process Control, generation, attempt и failure budget не сбрасываются. Миграция `20261111_0015` переводит schema 12 в 13, добавляет неизменяемый UUID и append-only аудит без переписывания конвертов; downgrade запрещён.

## Публичный материал

Owner runtime формирует исходный `model_request`, читает дополнительные страницы только через Public Egress Gateway, соблюдает точный origin и лимиты, сохраняет снимки под текущей арендой и повторно проверяет evidence. Compute provider не получает сетевого полномочия DRP и не выполняет owner routing.

## Непрозрачный compute provider

[ADR-0012](../../../docs/adr/20261109-0012-opaque-compute-providers.md) заменяет прежние model-family, native runtime и training решения. DRP не содержит модель, веса, движок, prompts, provider SDK, downloader, model lock, optimizer или training executor.

Стабильный технический контракт имеет owner `advance-screening`, task `SITE_RELEVANCE`, schema version 1 и capability `INFERENCE`. Release descriptor содержит только owner, task, capabilities и совместимые исторические admission-поля. Provider-specific поля запрещены. Исторические admission-поля читаются для совместимости, но не выдают действующий допуск.

`GET /readyz` возвращает стандартное тело готовности. Заголовок `X-AELEV-Compute-Readiness` содержит поля `owner`, `task`, `release_digest`, состояние `READY|STARTING|STOPPED|BLOCKED`, возможность `INFERENCE` и время проверки `observed_at`. `POST /v1/analyze` принимает материалы для анализа с идентификатором запроса и хешем выпуска. Входные данные включают политику, URL сайта, сведения о полноте сбора и собранные документы. Ответ повторяет реквизиты запроса и возвращает в `output` решение `ACCEPT|REJECT|REVIEW`, непустой список кодов причин и структурированный ответ модели.

HTTPS к непрозрачному провайдеру использует существующий `pem-files-v1` по [ADR-0016](../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md): неизменяемую пятичленную identity-policy, отдельные клиентскую и серверную identities, проверку CA, hostname, назначения, пары ключ/leaf и точного URI SAN до HTTP. Перед каждым соединением проверяются действующие PEM и явно объявленная квитанция автоматического сопровождения; обновление leaf/CA перечитывается без рестарта. Отсутствующая, отрицательная, чужая или устаревшая квитанция закрыто блокирует вызов, включая production. Client root не содержит API-ключа провайдера.

Core независимо валидирует envelope и доменный результат. Provider implementation и credentials остаются внутри отдельно поставленного black-box image. Compose не передаёт image `environment`, `command` или `entrypoint`. Mutable tag, auto-discovery и fallback запрещены.

Provider status `READY` не равен production admission. Автоматическая обработка требует `QUALITY_ADMITTED`, ограниченного live-test и отдельной операторской команды `RESUME`. Station actions `doctor`, `prepare`, `start`, `status`, `stop` не изменяют Process Control.

Действующий допуск принадлежит Advance: отдельный read-only `owner-admission.json` закреплён `AELEV_ASC_COMPUTE_ADMISSION_DIGEST`, точными image digest и descriptor/release digest. Обязательны actor, время решения, срок действия, SHA-256 проверенных отчётов release/quality/deployment и непустой список точных `scope.policy_refs`. Шаблон или wildcard не разрешён. Перед выдачей аренды worker проверяет запись и свежую техническую готовность, а SQL выбирает только задания из разрешённых policy refs. Другие задания сохраняют состояние, attempt и failure count; первые неподходящие задания не заслоняют подходящие в очереди. Одиночный запуск использует тот же фильтр. Перед сбором материала и inference область проверяется повторно. Свидетельство результата сохраняет identity/digest допуска и image digest; descriptor поставщика остаётся неизменным.

## Операторские решения

Оператор может явно принять или отклонить сайт независимо от compute provider. Решение имеет expected attempt, idempotency key, actor и причину. Оно не становится model training input внутри DRP. Провайдер сам отвечает за внутреннее обучение и не получает owner labels иначе чем через отдельно принятый внешний процесс и новый release admission.

## API и наблюдаемость

`/healthz` проверяет процесс, `/readyz` — owner schema. Предметное состояние публикуется через `/overview`, `/jobs`, `/model/status` и `/internal/modelz`. Model status раскрывает только opaque contract, task, release digest, admission, capability и blocker; model family, engine, weights, prompts, endpoint и credentials не раскрываются.

Status publisher передаёт Platform UI только owner-local `ONLINE|OFFLINE|UNKNOWN`. Telemetry имеет ограниченную кардинальность и не содержит URL, текста документов, operator comments или provider credentials.

Готовность egress требует двух независимо свежих публичных отчётов: клиентского и серверного. Серверный отчёт допускает отдельный явно настроенный read-only каталог оператора шлюза; собственные credentials, approval и canonical state шлюза не монтируются. Прежнее соседнее расположение отчётов сохраняется по умолчанию. Отсутствующий, устаревший или истёкший отчёт блокирует положительный агрегированный показатель.

## Поставка

Station использует существующий минимальный read-only каталог PEM своего владельца; параметры, image, ресурсы и самостоятельный egress остаются явными. Разрешена только переменная `AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG` с абсолютным путём внутри этого каталога; другие environment overrides, command и entrypoint запрещены. Подготовка не запускает runtime, а stop/status не требуют сохранившихся конечных файлов и не меняют Process Control.

Core image содержит только функциональный сервис. Provider поставляется отдельным immutable image через [deployment/compose.compute.yml](deployment/compose.compute.yml) и [compute-runtime/station.py](compute-runtime/station.py). Старые host, Metal, CUDA и training runtimes удалены. Очереди, PostgreSQL, Kafka offsets, secrets и runtime data при миграции не удаляются и автоматически не возобновляются.
