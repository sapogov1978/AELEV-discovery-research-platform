# Контракт непрозрачного вычислительного поставщика

Этот контракт определяет owner-local технический канал между сервисом и отдельно выпускаемым compute provider по [ADR-0167](../adr/20261028-0167-service-owned-replaceable-model-modules.md), [ADR-0170](../adr/20261028-0170-uniform-owner-compute-station-entry.md) и [ADR-0012](../adr/20261109-0012-opaque-compute-providers.md). Он не является межсервисным предметным API и не отменяет Kafka-only границу: provider не публикует доменные события и не доступен другим сервисам. DRP знает только task contract, точный выпуск и готовность; модель, движок, веса, prompts, provider SDK и обучение остаются внутри непрозрачного поставщика. Одинаковые `doctor`, `prepare`, `start`, `status`, `stop` унифицируют только внешний lifecycle и не унифицируют реализацию или допуск.

В DRP владельцы task contracts — Advance Screening и Deep Screening. Translator целиком принадлежит Platform Infrastructure и потребляется через его публичный Kafka-контракт. Для каждого контейнерного входа во всех средах обязателен точный `name@sha256:<digest>`; mutable tag, автоматический выбор реализации по совместимости API и незакреплённый локальный образ запрещены. Новый task owner до допуска обязан предоставить тот же закрытый инвариант и собственную проверку.

## Конфигурация и транспорт

Основной runtime получает ровно один точный endpoint и один ожидаемый `release_digest` формата `sha256:<64 lowercase hex>`. Он не получает режим, family, model ID или provider credentials. Автообнаружение, перебор адресов, общий реестр и чтение Docker API запрещены. Production использует HTTPS с взаимной проверкой сертификатов; незашифрованный HTTP допустим только для loopback локального профиля. Redirect, proxy из окружения, credentials в URL, query и fragment запрещены. Ответ ограничен одним MiB; короткий timeout состояния отделён от более длинного timeout inference, но оба остаются меньше ограждённой аренды worker вместе с предшествующим egress-бюджетом.

## Состояние

Для HTTPS каждый владелец хранит отдельную read-only `identity.json` в собственном client secret root (`AELEV_ASC_COMPUTE_CLIENT_SECRET_ROOT` либо `AELEV_DSS_MODEL_CLIENT_SECRET_ROOT`). Закрытая schema version 1 содержит ровно `schema_version`, `environment`, `delivery`, `server_spiffe_id`, `client_spiffe_id`. Обе URI принадлежат тому же владельцу задачи и trust domain, но различаются; политика закрепляется первыми проверенными bytes и не меняется внутри соединителя. CA-trusted сервер с чужим либо неоднозначным URI SAN отклоняется до отправки HTTP, включая POST.

Используется `delivery=pem-files-v1` с существующим владельческим сопровождением по [DRP-ADR-0016](../adr/20261124-0016-owner-managed-mtls-without-spire.md) и [контракту удостоверений](workload-identity.md). Перед обращением проверяются точные environment/client URI, ключ, цепочка, назначение clientAuth, действующие сроки и полный явно объявленный набор leaf в свежем отчёте владельца. `checked_at` имеет возраст не более 180 секунд; обычный compute-профиль требует запас leaf и CA более 30 дней. Ключ не имеет group/other permissions. Повреждённый, отрицательный или устаревший отчёт запрещает новое обращение, включая использование кешированного TLS-контекста. Изменение leaf или CA создаёт новый контекст; HTTPS сохраняет проверку hostname. Минимальные каталоги PEM и отчёта подключаются read-only, неизменяемый `identity.json` и отдельная конфигурация lifecycle задаются владельцем. SPIRE-процедуры, SVID volumes и `current.json` не требуются.

Только local/test могут явно объявить `delivery=pem-files-v1` с `client.crt`, `client.key`, `ca.crt` и той же обязательной политикой. Отсутствие native-доставки не включает PEM автоматически. Отсутствующая или неверная identity возвращает bounded `*_CREDENTIALS_UNAVAILABLE`, чужой сервер — `*_PEER_IDENTITY_REJECTED`; создание соединителя не читает credentials и не вызывает HTTP 500 из-за отсутствующей secret root. Эти проверки доказывают транспортную identity, а не качество или владельческий допуск вычислителя.

`GET /healthz` и `GET /readyz` соблюдают [единый контракт проб](health-readiness.md). Готовность возвращает HTTP 200 с точным телом `{"status":"ready"}` или HTTP 503 с безопасной причиной в `detail`. Провайдеры Advance и Deep передают непрозрачные сведения о выпуске JSON-объектом в заголовке `X-AELEV-Compute-Readiness` ответа `/readyz` с `Cache-Control: no-store`. Формат заголовка:

```json
{
  "schema_version": 1,
  "owner": "deep-screening",
  "task": "SENSOR_SURFACE",
  "release_digest": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "state": "READY",
  "blocker": null,
  "capabilities": ["INFERENCE"],
  "observed_at": "2026-10-28T12:00:00Z"
}
```

Допустимые состояния модуля: `READY`, `STARTING`, `STOPPED`, `BLOCKED`. Соединитель дополнительно создаёт локальные `NOT_CONFIGURED` и `UNREACHABLE`, когда endpoint отсутствует либо аттестацию невозможно получить. Основной runtime принимает `READY` только при каноническом теле HTTP 200, точном совпадении owner, task, release digest, обязательных capabilities и свежем `observed_at` в заголовке. HTTP 503 соответствует состоянию провайдера, отличному от `READY`. Любое другое значение закрыто запрещает обработку.

## Анализ материалов

По [DRP-ADR-0017](../adr/20261124-0017-screening-capability-evidence-and-quality-feedback.md) квалифицируемые Advance/Deep releases объявляют `semantic_contract_version=2` в нейтральном descriptor, сохраняя schema1 технического конверта. Advance использует `site-relevance-evidence-v2` с доказательствами активности, Deep — `sensor-surface-evidence-v2` с точной тематической проекцией PMS и SENSOR/ACTOR proofs. Feedback той же политики ограничен четырьмя примерами и32768 UTF-8 bytes, отделён от текущих документов и не задаёт заранее исход. Это изменение семантики требует новых точных image/evidence; прежний допуск изменённому артефакту не присваивается.

Для ограниченного USER single step Deep получает ту же тематическую структуру по явно сохранённой собственной job → PMS привязке. Scope list digest остаётся идентичностью admission/пакета и не выдаётся за PMS ref. Этот путь не меняет opaque input schema, provider instruction, model release либо ответственность Connector Builder за целевые действия; provenance USER сохраняется отдельно от автоматического каскада.

`POST /v1/analyze` принимает материалы для анализа в конверте версии 1. При переходе на этот маршрут клиент и закреплённый образ провайдера обновляются согласованно.

Тело запроса:

```json
{
  "schema_version": 1,
  "owner": "deep-screening",
  "task": "SENSOR_SURFACE",
  "request_id": "job-id:attempt-1",
  "release_digest": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "input": {}
}
```

Ответ повторяет `schema_version`, owner, task, `request_id`, `release_digest` и содержит объект `output`. Дедупликация, аренда, журналирование и публикация результата принадлежат сервису и не определяются этим транспортным контрактом. Соединитель запрещает вызов, пока свежий статус не равен `READY`.

Каждый owner worker сохраняет dispatch intent в собственной PostgreSQL до POST. Журнал содержит точные request bytes, identity попытки и release digest; успешный декодированный ответ сохраняется каноническими JSON bytes, явно отличными от исходной HTTP-сериализации. Только независимая проверка и общая SQL-транзакция результата/outbox завершают submission. Неопределённый transport outcome и потеря worker после отправки удерживают задание с `*_COMPUTE_RECONCILIATION_REQUIRED`; новый worker, release или предметное operator decision не являются разрешением blind retry. Лишь доказанный identity rejection до отправки HTTP получает `NOT_SENT`. Сбор материала и status GET сами по себе не создают dispatch intent.

Для task `SENSOR_SURFACE` объект `input` содержит `target_url`, точную instruction и её SHA-256, массив фактически прочитанных документов и пределы отдельной inference-порции. По [DRP-ADR-0018](../adr/20261126-0018-incremental-deep-research.md) общий предел страниц, HTTP-запросов и глубины цели отсутствует; восемь документов ограничивают один запрос к provider. `limits.maximum_pages/maximum_requests/maximum_depth` равны `null`, а отдельные batch-поля описывают предел документов и текущую позицию обхода. При положительном решении оператора вход дополнительно содержит неизменяемый человеческий вердикт и версионированную директиву. `output` содержит `candidates`: каждая гипотеза логического источника имеет `seed_url`, описание и доказанные `access_points`; также обязателен `unknown_scope` либо проверяемая причина возврата оператору. Основной runtime независимо запрещает другой origin, соседний путь вне точной цели и доказательство, не соответствующее прочитанному документу этой порции. Группировка модели не создаёт `source_id` и не выбирает шаблон Connector Builder по [ADR-0177](../adr/20261029-0177-exact-research-target-and-logical-source-candidate.md).

Документ передаёт точные `url`, `status`, `content_digest`, ограниченные `text` и `links`, `content_type`, `truncated` и `projection_limited`. Для PDF, CSV/TSV, XLS/XLSX, PNG/JPEG/WebP добавляется `content_base64` исходных bytes; per-file и aggregate decoded attachment budgets — 524288 байт. Усечённый native attachment исключается из модельного input. `collection` содержит фактический `request_count` и `omissions`; worker сохраняет исключённые источники локально и добавляет их причины к coverage. Модельная часть `unknown_scope` ограничена 1400 символами. Вход задачи ограничен 1040000 UTF-8 bytes, весь request envelope — одним MiB; ASCII-экранирование Unicode не подменяет этот расчёт. Точные owner collection budgets и миграция определены [DRP-ADR-0014](../adr/20261111-0014-deep-research-source-evidence.md).

Независимая проверка требует, чтобы точка доступа совпадала с URL текущего usable evidence document; документы прежних порций не подмешиваются в проверку текущего ответа. Одного верного document digest недостаточно для ненаблюдённого адреса; operator guidance не создаёт evidence. Исходные снимки, task input/response и admission identity остаются в owner-local evidence, не становятся новыми полями Kafka-пакета.

Внутреннее преобразование запроса, внешний provider transport и защита provider credentials принадлежат непрозрачному выпуску. DRP не поставляет соответствующий шлюз и не настраивает его через Compose. Независимо от внутренней реализации основной runtime повторно проверяет target/evidence и принимает только результат владельческого контракта.

## Возможности и заменяемость

Строки capabilities являются закрытым владельческим набором. Для Deep Screening обязательна ровно `INFERENCE`; provider-specific возможности и способы адаптации не входят в контракт. Наличие capability подтверждает только техническую возможность точного выпуска, не доказывает качество и не переносит допуск другой стадии. Семейство модели, движок, внешний провайдер и аппаратная платформа не являются полями стабильного транспортного контракта и не раскрываются Platform UI.

## Владельческий допуск

Неизменяемый descriptor поставщика и владельческое решение о допуске являются разными артефактами. `release_digest` протокола идентифицирует точный descriptor; immutable image digest идентифицирует конкретную реализацию. Они не взаимозаменяемы: один нейтральный descriptor может сохраняться в нескольких выпусках image. Deployment-проверка должна подтвердить, что точный проверенный image обслуживает выбранный mTLS endpoint под своей identity. Runtime не получает Docker API и не выводит image identity из слов самого поставщика.

Каждый владелец самостоятельно хранит, проверяет и монтирует read-only `owner-admission.json`; общего backend или хранилища admission нет. `AELEV_ASC_COMPUTE_ADMISSION_DIGEST` / `AELEV_DSS_COMPUTE_ADMISSION_DIGEST` закрепляют SHA-256 точных JSON bytes, а соответствующий `COMPUTE_IMAGE_DIGEST` закрепляет проверенную реализацию. Изменение любой из этих величин является новым владельческим развёртыванием. Запись не изменяет provider descriptor, его digest или подпись. Исторический `admission` descriptor Advance сохраняется для чтения, но не выдаёт действующее разрешение.

Закрытая schema version 1 содержит ровно `schema_version`, `owner`, `task`, `status`, `admission_id`, `image_digest`, `release_digest`, `scope`, `evidence`, `approved_by`, `approved_at`, `expires_at`. Допускается только решение `status=QUALITY_ADMITTED`; actor и id решения обязательны. Timestamps имеют timezone; решение из будущего и истёкшее решение отклоняются. Объект `evidence` содержит ровно SHA-256 трёх проверенных отчётов: `release` (подписи, provenance, SBOM и применимый security profile), `quality` (замороженный corpus, сырые результаты и независимая предметная оценка), `deployment` (точный image, транспортная identity, grants и применённый профиль ресурсов). Эти отчёты проверяет владельческий admission-процесс до формирования решения; runtime проверяет закреплённое решение без скачивания внешних отчётов на каждый запрос. Контрактный тест или успешный HTTP 200 сам по себе не создаёт это решение.

Advance принимает `scope` только с непустым списком `policy_refs`, Deep — только с непустым списком `instruction_digests`. Списки ограничены 64 точными значениями без повторов или wildcard. Advance применяет policy scope до выдачи аренды и повторно перед сбором материала; неподходящее задание сохраняется в очереди без расходования попыток. Deep проверяет текущую инструкцию до аренды и digest переданного input до inference. Отсутствие, изменение bytes, чужая identity, неизвестная область или истечение срока дают bounded `*_COMPUTE_ADMISSION_*` blocker. Техническая доступность provider может сохраняться как `provider_state=READY`, но функциональная обработка недоступна.

Предыдущие решения и отчёты сохраняются как история выпуска. Замена записи требует нового digest и конфигурации владельца; удаление либо повреждение текущей записи закрыто запрещает последующие выдачи работы. Установка записи или запуск provider не выполняют `RESUME`.

## Операторский разбор неопределённой отправки

Advance и Deep реализуют одинаковую operator-only HTTP-поверхность в собственных API. Она требует bearer identity владельца с ролью `discovery.web.operator`; actor берётся только из проверенного OIDC subject. Предметный транспорт между сервисами остаётся Kafka.

| Метод | Путь | Результат |
|---|---|---|
| GET | `/compute-submissions?state=PENDING&offset=0&limit=25` | Согласованный список и total; limit 1–50, offset 0–1000000, state `PENDING` или `ALL` |
| GET | `/jobs/{job_id}/compute-submissions?before_attempt=...` | До 50 метаданных отправок задания с cursor по attempt |
| GET | `/jobs/{job_id}/compute-submissions/{submission_id}` | Метаданные, версии, конверты, аудит и выдаваемые backend ключи команд |
| POST | `/jobs/{job_id}/compute-submissions/{submission_id}/reconciliation` | Проверенная идемпотентная квитанция решения |

`submission_id` — неизменяемый UUID. `PENDING` содержит `SENDING`, `RECEIVED`, `UNKNOWN` без действующей аренды worker; `ALL` включает завершённые, отменённые и исторические записи. Чтение не меняет состояние и не вызывает provider. Детали возвращают `job_version`, `version`, `can_reconcile`, `can_retry`, `command_ids.RETRY` и `command_ids.ABANDON`. Request помечен `EXACT_UTF8_BYTES`; ответ — `CANONICAL_JSON`, а не исходная HTTP-сериализация.

Тело команды содержит ровно `action` (`RETRY` или `ABANDON`), `expected_job_version`, `expected_submission_version` и непустую `rationale` до 1000 символов. UI передаёт выданный backend ключ действия в `Idempotency-Key`, фиксирует тело до отправки и при неподтверждённом результате предлагает только явный повтор тех же bytes с тем же ключом. Автоматического POST-повтора нет. Отсутствующий ключ на API заменяется backend UUID; клиенты, которым нужна надёжная повторная квитанция, должны сохранять выданный ключ. Повтор того же ключа, тела и actor возвращает исходную квитанцию; изменение намерения даёт HTTP 409.

Действующая аренда, сменившаяся версия, поздний ответ либо конкурирующее решение дают HTTP 409 без изменения данных. После обновления оператор заново проверяет данные и вводит причину. `RETRY` атомарно закрывает удержание и разрешает новую техническую попытку; это может привести к новому платному вызову при разрешённом Process Control. `ABANDON` завершает техническую работу без нового предметного вердикта или публикации. Исторические terminal jobs сохраняют своё terminal state. Оба действия сохраняют прежние request/response, номера попыток, failure budget и Process Control. Идентификатор команды, actor, причина и квитанция фиксируются в отдельном неизменяемом SQL-аудите. Автоматического `RESUME` или воспроизведения сохранённого ответа этим API не выполняется.

## Наблюдаемость

Владелец преобразует состояние соединителя в свой owner-private endpoint для status publisher. Platform UI получает только `ONLINE`, `OFFLINE` или `UNKNOWN` и не получает адрес, credentials, Docker-метаданные или право запуска. Основной UI показывает «Непрозрачный поставщик», точный диагностический код и digest в технических деталях, но не provider endpoint, model ID или credential; пользовательское название компонента остаётся «Вычислительная модель».
