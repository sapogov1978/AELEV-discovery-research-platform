# Нормативная спецификация Advance Screening

## Явный маршрут к compute provider

Опциональный `deployment/compose.compute-client.hosts.yml` выбирается последним после остальных overlays. Он добавляет только `extra_hosts` для worker: `AELEV_ASC_COMPUTE_DNS_NAME` — hostname существующего `AELEV_ASC_COMPUTE_ENDPOINT`, `AELEV_ASC_COMPUTE_NODE_ADDRESS` — выделенный IP узла provider, а порт остаётся опубликованным портом URL. Оба значения обязательны только при выборе файла; отсутствие или пустое значение закрыто отклоняется при Compose interpolation. IPv4/IPv6 задаются буквально; `host-gateway` и скрытые defaults не используются. Без файла прежняя composition сохраняется.

До materialization владелец установки сверяет hostname URL с mapping и `dns_names` планируемого provider SVID, а IP и порт — с явным placement. Сам Compose mapping не доказывает эту согласованность, выпуск SVID или доступность. Роль, реплика и provider могут находиться на разных узлах. HTTPS URL, проверка hostname/CA/SPIFFE, identity-policy, SVID mounts, admission, limits, networks и Process Control сохраняются. Профиль не выполняет запуск или `RESUME`.

До изменения сверены история owner profiles, [ADR-0015](../../../docs/adr/20261113-0015-independent-component-placement.md) и [compute identity contract](../../../docs/api/model-compute.md#состояние). Основания: [Compose extra_hosts](https://docs.docker.com/reference/compose-file/container-spec/#extra_hosts), [required interpolation](https://docs.docker.com/reference/compose-file/interpolation/) и [merge/reset](https://docs.docker.com/reference/compose-file/merge/). Предварительная оценка совместного DRP scope — 35–50 минут, включая full-model config-only проверки прежней composition и точного mapping-only изменения; runtime и admission проверяются отдельно.

Явный `deployment/compose.instance-resources.yml` подготавливает node-local client bridges с именами своего `COMPOSE_PROJECT` и `external=false`. Он выбирается вместе с canonical base и необходимыми network/identity overlays; network isolation/IPAM наследуются. Service definitions, внешние peer endpoints, опубликованные порты, TLS, credentials, data volumes, restart и legacy не меняются. Разные runtime/replicas получают разные projects и мосты; общая provider network на одном компьютере не требуется. До изменения проверены истории component fixtures и прежний Scope/Deep/PMS pattern; прогноз 20–30 минут на три owner overlays и сравнение полного состава. Основания: [Compose external](https://docs.docker.com/reference/compose-file/networks/#external), [name](https://docs.docker.com/reference/compose-file/networks/#name), [ADR-0015](../../../docs/adr/20261113-0015-independent-component-placement.md), [совместный scope](../../../docs/audit/full-runtime-configuration-plan-20261120.md).

## Первоначальная доставка операторских TLS identities

Опциональный `deployment/compose.operator-identities.yml` выбирается явно вместе с owner base/network recipes. Отдельные `advance-screening-api-identity-preparer` и `advance-screening-ui-identity-preparer` подготавливают только `server.crt/server.key` в собственных node-local volumes. Для API фиксирован UID/GID `10001:10001`, для UI — `101:101`. Каталог/файлы результата имеют `0700/0600`; исходные regular single-link files допускают только `0600/0640`. Проверяются размер до 64 KiB/file, совпадение ключа, serverAuth/non-CA, срок новой leaf и точная identity. Issuer keys и соседние credentials во вход не входят.

`AELEV_ASC_{API,UI}_TLS_IDENTITY_VOLUME` задаёт уникальный volume своей роли/реплики. Preparer использует `*_TLS_IDENTITY_EXTERNAL=false`, runtime — `true` после завершённой подготовки на своём узле. Своя задача и runtime могут иметь разные workspaces/projects; разные узлы не разделяют filesystem или volumes. Источник выбирает прежний `*_TLS_DIRECTORY_SOURCE`, содержащий только пару своей роли. Runtime получает read-only volume вместо соответствующего bind mount; другие mounts не меняются. Полный DAG обязан дождаться точной задачи до start роли.

Подготовка выполняется offline, без Docker socket, с read-only source/rootfs, `user=0:0`, `cap_drop=ALL`, только `CHOWN/DAC_READ_SEARCH`, no-new-privileges и restart no. Новый target обязан быть пустым и принадлежать preparer UID/GID. Fsync/completion marker фиксируют завершение; partial/foreign/unsafe target не исправляется. Повтор сохраняет исходный key/purpose/identity и проверяет существующие права/актуальную пару, не перезаписывая обновлённую leaf с тем же key/identity. Новый key/scope требует отдельного handoff. Это bootstrap, не issuer, renewal writer, runtime restart либо разрешение RESUME. [Scope, официальный контекст и оценки](../../../docs/audit/operator-identity-delivery-plan-20261120.md).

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

`GET /v1/status` обязан вернуть точные owner, task, release digest, состояние `READY|STARTING|STOPPED|BLOCKED`, capability `INFERENCE` и свежее `observed_at`. `POST /v1/infer` получает envelope с request id, release digest и input из policy, site URL, coverage и фактически собранных документов. Ответ повторяет identity envelope и возвращает output с outcome `ACCEPT|REJECT|REVIEW`, непустыми reason codes и структурированным model response.

HTTPS-соединитель следует [общему контракту identity](../../../docs/api/model-compute.md#состояние): отдельная immutable политика control/compute identities, свежая `spire-file-v1` доставка до каждого запроса и точный URI SAN сервера до HTTP. Смена leaf/CA обновляет SSL-контекст без рестарта; отсутствие, отзыв либо повреждение credentials закрыто блокируют запрос. Явный PEM допустим только local/test. Вычислительные credentials провайдера в client root не входят.

Core независимо валидирует envelope и доменный результат. Provider implementation и credentials остаются внутри отдельно поставленного black-box image. Compose не передаёт image `environment`, `command` или `entrypoint`. Mutable tag, auto-discovery и fallback запрещены.

Provider status `READY` не равен production admission. Автоматическая обработка требует `QUALITY_ADMITTED`, ограниченного live-test и отдельной операторской команды `RESUME`. Station actions `doctor`, `prepare`, `start`, `status`, `stop` не изменяют Process Control.

Действующий допуск принадлежит Advance: отдельный read-only `owner-admission.json` закреплён `AELEV_ASC_COMPUTE_ADMISSION_DIGEST`, точными image digest и descriptor/release digest. Обязательны actor, время решения, срок действия, SHA-256 проверенных отчётов release/quality/deployment и непустой список точных `scope.policy_refs`. Шаблон или wildcard не разрешён. Перед выдачей аренды worker проверяет запись и свежую техническую готовность, а SQL выбирает только задания из разрешённых policy refs. Другие задания сохраняют состояние, attempt и failure count; первые неподходящие задания не заслоняют подходящие в очереди. Одиночный запуск использует тот же фильтр. Перед сбором материала и inference область проверяется повторно. Свидетельство результата сохраняет identity/digest допуска и image digest; descriptor поставщика остаётся неизменным.

## Операторские решения

Оператор может явно принять или отклонить сайт независимо от compute provider. Решение имеет expected attempt, idempotency key, actor и причину. Оно не становится model training input внутри DRP. Провайдер сам отвечает за внутреннее обучение и не получает owner labels иначе чем через отдельно принятый внешний процесс и новый release admission.

## API и наблюдаемость

`/healthz` проверяет процесс, `/readyz` — owner schema. Предметное состояние публикуется через `/overview`, `/jobs`, `/model/status` и `/internal/modelz`. Model status раскрывает только opaque contract, task, release digest, admission, capability и blocker; model family, engine, weights, prompts, endpoint и credentials не раскрываются.

Status publisher передаёт Platform UI только owner-local `ONLINE|OFFLINE|UNKNOWN`. Telemetry имеет ограниченную кардинальность и не содержит URL, текста документов, operator comments или provider credentials.

Полный [operator-network profile](deployment/operator-network.md) задаёт API server TLS, самостоятельный UI HTTPS listener и три явные защищённые пробы API/model connector/UI. Model observation остаётся владельческой projection, не прямым provider RPC; неизвестный вычислитель не становится ONLINE из-за готовности API/UI. Sender имеет опубликованный mTLS ingest и четыре явных Delivery Gateway направления; HTTPS scrape проверяет API CA/name. Limited local recipe, wrapper/source, browser runtime-config, API reports, identities/groups, journals и compute/SPIRE overlays сохраняются. История, совместимость, официальные основания и прогноз закреплены в [предварительном плане](../../../docs/audit/advance-operator-network-plan-20261119.md).

Готовность egress требует двух независимо свежих публичных отчётов: клиентского и серверного. Серверный отчёт допускает отдельный явно настроенный read-only каталог оператора шлюза; собственные credentials, approval и canonical state шлюза не монтируются. Прежнее соседнее расположение отчётов сохраняется по умолчанию. Отсутствующий, устаревший или истёкший отчёт блокирует положительный агрегированный показатель.

## Поставка

Для общего owner-compose executor явно выбирается отдельный [managed-lifecycle overlay](deployment/compose.managed-lifecycle.yml): native restart восьми runtime-ролей равен `no`, чтобы не создавать второго lifecycle writer. Базовые standalone recipes и их конечные policies сохраняются. Overlay не выдаёт полномочия recovery, не регистрирует target, не переносит/сбрасывает history/budget/holds и не выполняет RESUME; handoff и полный recovery admission проверяются отдельно. [План и официальные основания](../../../docs/audit/advance-operator-network-plan-20261119.md#граница-результата) фиксируют этот scope до правки.

Station принимает явный `--native-svid-volume` для существующего публичного SVID volume и отдельной read-only identity-policy. Отдельный provider overlay не меняет образ, команду или окружение; core overlay меняет только control-identity mounts worker. API продолжает читать проекцию worker. Подготовка не запускает runtime, `stop`/`status` доступны без сохранившегося policy-файла, а все действия сохраняют Process Control и внешние тома.

Core image содержит только функциональный сервис. Provider поставляется отдельным immutable image через [deployment/compose.compute.yml](deployment/compose.compute.yml) и [compute-runtime/station.py](compute-runtime/station.py). Старые host, Metal, CUDA и training runtimes удалены. Очереди, PostgreSQL, Kafka offsets, secrets и runtime data при миграции не удаляются и автоматически не возобновляются.
