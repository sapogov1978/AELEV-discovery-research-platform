# Контракты асинхронного каскада Discovery

## Операторский поиск

Собственные операторские `GET /frontier/items` Base Screening и `GET /jobs` Advance Screening принимают необязательный `search` длиной до 500 символов. Это операторское чтение, не межсервисный транспорт. Пробелы по краям и регистр игнорируются. Обычный текст ищется как буквальная подстрока домена или URL; неэкранированные `*` и `?` включают маску целого поля: `*` соответствует любой последовательности, включая пустую, `?` — одному символу. Например, `*.gov` выбирает домены этой зоны, но не `agency.gov.invalid`, а `*bank*` ищет вхождение. Проверяется отдельно домен и полный URL; домен Advance получается из собственного URL, без схемы, порта и пути.

Последовательности `\*`, `\?` и `\\` означают буквальные символы; остальные обратные косые черты, включая последнюю, сохраняются. Для буквального вопросительного знака в URL применяется `\?`. `%`, `_` и `!` всегда буквальны. Пустой ввод не ограничивает выборку. Условие применяется внутри выбранной категории до `limit`/`offset`; `total` Base и `filtered_total` Advance относятся ко всей отфильтрованной категории, не к размеру страницы. Общие показатели `/overview` от поиска не меняются. Параметр связывается с SQL, не интерполируется как выражение.

Нормативная граница задана [ADR-0078](../adr/20261005-0078-asynchronous-discovery-cascade.md), [ADR-0080](../adr/20261006-0080-filter-only-discovery-cascade.md), [ADR-0129](../adr/20261014-0129-base-screening-literal-policy-gate.md), [ADR-0136](../adr/20261015-0136-base-screening-authoritative-frontier-only.md), [ADR-0137](../adr/20261016-0137-advance-screening-service-name.md), [ADR-0156](../adr/20261026-0156-deep-screening-service-name.md), [ADR-0158](../adr/20261026-0158-deep-screening-sensor-surface.md), [ADR-0168](../adr/20261028-0168-deep-screening-durable-sensor-surface-pipeline.md) и [архитектурой каскада](../architecture/23-discovery-cascade.md). Единственные определения сообщений находятся в каталоге контрактов; этот документ определяет их текущее применение, а не создаёт вторую схему.

## Потоки Kafka

Исторические выпуски Advance могли сохранять `relevance_score`, `score_kind`, `confidence` и прежние admission states в непрозрачном `site_evidence`; эта история не переинтерпретируется. Новый runtime принимает от opaque provider только владельческий outcome `ACCEPT`, `REJECT` или `REVIEW`, reason codes и bounded evidence по [ADR-0012](../adr/20261109-0012-opaque-compute-providers.md). Имя модели, движок, веса, prompts и provider identity не входят в доменный контракт. Production требует независимого admission точного release digest.

| Контракт | Издатель → потребители | Topic | Ключ |
|---|---|---|---|
| `DomainDelegationLifecycleChanged` | `zone-ingestion` → стадии Discovery | `discovery.domain-delegation-lifecycle.v1` | `domain_name` |
| `TemporaryZoneFileSubmitted` | `deep-screening` → `zone-ingestion` | `discovery.temporary-zone-files.v1` | `zone_name` |
| `DiscoveryStageCommand` | `base-screening` → `advance-screening` | `discovery.stage-commands.v1` | `frontier_id` |
| `AdvanceScreeningSiteAccepted` | `advance-screening` → `deep-screening` | `discovery.advance-screening.site-accepted.v1` | `site_id` |
| `AdvanceScreeningSiteAcceptanceRevoked` | `advance-screening` → `deep-screening` | `discovery.advance-screening.site-acceptance-revoked.v1` | `site_id` |
| `DiscoveryScopeModeChanged` | `discovery-scope` → `deep-screening` | `discovery.scope-mode.v1` | `scope_id` |
| `UserDomainListEntryAdmitted` | `discovery-scope` → `deep-screening` | `discovery.user-domain-list-admissions.v1` | `site_id` |
| `UserDomainListEntryRevoked` | `discovery-scope` → `deep-screening` | `discovery.user-domain-list-revocations.v1` | `site_id` |
| `DiscoveryScopeModeChangedV2` | `discovery-scope` → `deep-screening` | `discovery.scope-mode.v2` | `scope_id` |
| `UserResearchTargetAdmittedV2` | `discovery-scope` → `deep-screening` | `discovery.user-research-target-admissions.v2` | `target_id` |
| `UserResearchTargetRevokedV2` | `discovery-scope` → `deep-screening` | `discovery.user-research-target-revocations.v2` | `target_id` |
| `SensorSurfacePackagePublished` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-packages.v1` | `site_id` |
| `SensorSurfacePackageRevoked` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-package-revocations.v1` | `site_id` |
| `SensorSurfacePackagePublishedV2` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-packages.v2` | `site_id` |
| `SensorSurfacePackageRevokedV2` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-package-revocations.v2` | `site_id` |
| `SensorSurfacePackagePublishedV3` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-packages.v3` | `site_id` |
| `SensorSurfacePackageRevokedV3` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-package-revocations.v3` | `site_id` |
| `SensorSurfacePackagePublishedV4` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-packages.v4` | `target_id` |
| `SensorSurfacePackageRevokedV4` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-package-revocations.v4` | `target_id` |
| `SensorSurfacePackagePublishedV5` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-packages.v5` | `target_id` |
| `SensorSurfacePackageRevokedV5` | `deep-screening` → `connector-builder` | `discovery.sensor-surface-package-revocations.v5` | `target_id` |
| `ConnectorBuildRequestedV4` | Только исторический выход Advance Screening; новые запросы не создаются | `discovery.connector-build-requests.v4` | Сохранённый исходный ключ |
| `ConnectorBuildRequestRevoked` | Совместимый отзыв исторического запроса, не новый маршрут | `discovery.connector-build-request-revocations.v1` | Сохранённый исходный ключ |

`base-screening` не потребляет результаты следующей стадии и не координирует её исполнение. В его активной границе нет сообщений модели, обучающих заданий, выпусков классификатора, человеческих решений или прямых команд Connector Builder.

Все потребители используют `read_committed`, проверяют версию схемы до доменной обработки и фиксируют inbox до подтверждения offset. Издатели записывают доменное изменение и outbox в одной транзакции; повтор публикации сохраняет тот же идентификатор и digest payload.

## `DiscoveryStageCommand`

Для доказанного отрицательного буквального совпадения команда не создаётся. Любой иной результат точной страницы создаёт `REQUEST` со следующими данными:

- стабильные `job_id`, `frontier_id`, поколение и целевая стадия;
- точные исходный и разрешённый URL;
- ограниченный сохранённый текст и его digest;
- определённые языки и `policy_ref` применённой локализации;
- буквальные положительные и отрицательные сигналы;
- происхождение записи Zone Ingestion и `delegation_guard` её поколения.

Команда не содержит `model_ref`, не выбирает алгоритм получателя и не утверждает тематическую релевантность, наличие API, техническую пригодность или право регулярного доступа. Повторная доставка той же команды идемпотентна. Изменившийся материал или новое поколение записи зоны создают новое намерение, а не переписывают прежнее.

Advance Screening закрепляет owner-local descriptor и вызывает отдельно поставляемый black-box release для task `SITE_RELEVANCE`. DRP не выбирает его модель или provider. Outcome и продуктовый статус не дают права обойти admission. По ADR-0142 новое принятие публикует собственный факт сайта, не команду Builder; по ADR-0140 неопределённость остаётся оператору без нового `RESEARCH`. Ручное принятие содержит `admission_basis=OPERATOR_ACCEPT` и точный `operator_relevance_decision_id`; машинное не содержит человеческого ID. Новый допущенный release может приоритетно перепроверять ещё не разрешённые задания, не меняя решения человека. Отсутствие или неготовность provider не создаёт фиктивное решение. Исторические отмены сохраняются, Base не получает вычислительный ответ обратно.

## Нейтральный выход Advance Screening

Операторский UI применяет «Передать далее» и «Отсеять» прямо из карточки неразрешённого ожидания через `POST /jobs/{job_id}/decision`: собственная авторизация, свежие доказательства, точная ожидаемая попытка и защита от повторного применения сохраняются. Технический ключ создаёт backend; обязательного `Idempotency-Key` в Swagger/UI нет, старый заголовок остаётся скрытой необязательной совместимостью. Типовые причины — `SUBJECT_MATCH` и `SUBJECT_MISMATCH`, комментарий пустой. Необязательная форма «Подробнее» позволяет выбрать причину и добавить комментарий; успешное сохранение закрывает её. [Опись API](../../services/discovery-engine/advance-screening/ENDPOINTS.md) и [SPEC UI](../../services/discovery-engine/advance-screening/ui/SPEC.md) задают точный операторский порядок; схемы Kafka не меняются.

`AdvanceScreeningSiteAccepted` имеет единственного издателя `urn:aelev:advance-screening`, `owner_context=ADVANCE_SCREENING`, `subject_scope=SITE`, стабильный SHA-256 `site_id`, корневой `site_url`, непрозрачный `policy_ref`, неизменяемый `acceptance_id`, `source_job_id`, `frontier_id` и необязательный guard. `site_id` — SHA-256 UTF-8 нормализованного origin с корневым `/`: схема HTTP/HTTPS, IDNA-хост в нижнем регистре, нестандартный порт; стандартные 80/443 исключаются. Разные origin не объединяются неявно. Ключ Kafka и CloudEvents `subject` равны `site_id`. Контракт не содержит адресата, номера стадии, ID кандидата или команды построения коннектора.

`site_evidence` — проверяемый `StructuredValue` существующего `GZIP_BASE64`: digest внешней обёртки, digest распакованного JSON, точные исходные текст, URL, SHA-256, язык, политика и запрос/ответ модели либо собственное решение оператора. Декодирование использует существующий предел 8 МиБ, итоговый CloudEvent ограничен 950000 байт. Сохранённая положительная страница помечена `acceptance_witness=PAGE` и служит доказательством принятия сайта, не утверждением полного обхода. Полноценное обследование сайта и отрицательный вердикт по всему сайту этим контрактом не реализуются; отсутствие материала не является отказом.

`AdvanceScreeningSiteAcceptanceRevoked` ссылается на точные `acceptance_id`, `site_id`, `policy_ref`, `frontier_id`, исходный guard и причину `UPSTREAM_INTENT_CANCELLED`. Ключ сохраняется. Получатель обязан устойчиво хранить отзыв даже до соответствующего принятия: разные topics не гарантируют общий порядок, поздний replay не оживляет отозванное решение. Издатель блокирует неопубликованное принятие отменённого задания, но разрешает его отзыв после снятия guard.

Завершение публикации — Kafka ACK, не чужой приём. Новые события атомарно сохраняются в собственном бессрочном `stage_outbox`, повтор передаёт те же байты и не создаёт адресный `delivery_archive`. Topics имеют бессрочные `retention.ms=-1` и `retention.bytes=-1`; декларация и отдельный `topic-provisioner` принадлежат Advance Screening. Подписчик самостоятельно владеет своей группой, inbox и offset. Прежние адресные потоки и их отзывы остаются неизменяемой совместимой историей и не конвертируются в новые факты.

## Вход и выход Deep Screening

По ADR-0158, ADR-0168, ADR-0172 и [ADR-0177](../adr/20261029-0177-exact-research-target-and-logical-source-candidate.md) входящая очередь Deep Screening формируется из устойчиво сохранённых `AdvanceScreeningSiteAccepted` и `UserResearchTargetAdmittedV2`; V1 списка читается только для совместимой истории. `DiscoveryScopeModeChangedV2` выбирает активные источники: `INTERNET`, `USER_LIST` или их объединение. В объединённом режиме действующий admission списка с `override_previous_stages=true` выбирается раньше Advance только для идентичного `target_id`; соседние пути общего origin не наследуют решение. Прежние решения не переписываются. Consumer читает все topics с `read_committed`, сохраняет исходный конверт в owner-local inbox либо карантин до синхронной фиксации offset и активирует редакцию только после получения объявленного числа admissions того же digest.

Если текущий режим не выбирает допуск цели, все её admissions сохраняются неактивными с `active=false`. В частности, сохранение пользовательского списка в `INTERNET` не включает его обработку и не создаёт задание без принятия Advance. Неактивность не является SQL NULL; обе последовательности доставки режима и списка сохраняют атомарное применение полной редакции.

Deep Screening исследует принятую точную цель в границе её origin и пути. Путь target не расширяется до всего origin: допускаются сам путь и потомки по границе сегмента, а соседние пространства исключаются. Положительный операторский вердикт остаётся директивой модели и не создаёт пакет сам.

По ADR-0175 положительное решение оператора фиксирует полезность admission и версионированную директиву для модели. По ADR-0177 модельно обогащённый V4 группирует доказанные `access_points` в `candidates` — гипотезы логических источников. Они не являются `source_id` и не определяют шаблон; эти решения принимает Connector Builder.

V4 не передаёт `SECTION`/`PAGE` как решение о способе извлечения. Connector Builder получает гипотезу логического источника и её доказанные точки доступа, самостоятельно проверяет границу, создаёт `source_id` и выбирает параметризованный шаблон, сочетание шаблонов либо генерацию. Deep Screening не задаёт частоту, единицу документа или способ извлечения. Активного потребителя `SensorSurfacePackagePublishedV4` в Connector Builder пока нет.

Текущая публикация по [DRP-ADR-0017](../adr/20261124-0017-screening-capability-evidence-and-quality-feedback.md) использует `SensorSurfacePackagePublishedV5`: `selection` хранит происхождение отбора, `enrichment` — точный выпуск и инструкцию. Каждая точка `candidates[].access_points[]` содержит проверенные URL, digests, роль `SENSOR|ACTOR|BOTH` и доказательства `UPDATE_CONTINUITY` и/или `AVAILABLE_INTERACTION` текущих документов. Новая wire-schema принадлежит [Deep Screening](../../services/discovery-engine/deep-screening/contracts/sensor-surface-package-v5.schema.json); V1–V4 сохраняют прежние байты и собственные отзывы. Человеческая директива и прошлый feedback не являются текущими доказательствами и сами не создают пакет.

`AVAILABLE_INTERACTION` подтверждает возможность существенного тематического действия по прямым наблюдениям либо конкретному текущему официальному описанию операции. Документальное основание, условия последующего подключения и отсутствие проверки исполнения явно описываются в существующих `explanation`/`unknown_scope`; регистрация или API-ключ не отменяют ACTOR. Собранная справочная страница может описывать возможность, но не полученный endpoint не выдаётся за собранный access point. V5 не гарантирует выполнение операции или доступ конкретного аккаунта; эти проверки остаются следующему владельцу. Состав полей и границы исследования сохраняются.

Deep читает PMS publications v3/v4 в собственную тематическую проекцию. Отсутствующий или конфликтующий точный `policy_ref` сохраняет задание без claim/web/infer; текущая активная политика не подставляется. Временный приёмочный `single_step --review-before-publish` сохраняет готовый пакет до решения по точному digest; по умолчанию удержание выключено. Approval публикует прежние байты обычным outbox, reject сохраняет вердикт и запрещает публикацию. Механизм не включает Process Control и не повторяет UNKNOWN.

Для точного USER-задания отдельный `single_step --user-target` требует job ID, сохранённый URL, опубликованный PMS ref и обязательный publication hold. Собственная неизменяемая job → PMS привязка разделяет тему исследования и исходный Scope list digest: admission и V5 `scope_ref` не меняются. Штатная AS-команда и обычная очередь не получают новой USER eligibility. Отсутствие точного контекста блокирует работу; автоматической привязки к текущей политике нет. Положительный USER-результат имеет отдельное происхождение и счётчик, не является доказательством Base → Advance → Deep. Полный порядок и schema13 описаны в [SPEC владельца](../../services/discovery-engine/deep-screening/SPEC.md#ограниченный-user-single-step-и-schema13).

`SensorSurfacePackageRevokedV2` и `SensorSurfacePackageRevokedV3` ссылаются на точные `site_id`, `admission_id`, `scope_ref`, `package_id` и `package_version`. Причина различает отзыв входного admission, отзыв пользовательского override и замещение более приоритетным admission. События имеют стабильный детерминированный CloudEvent `id`; outbox может повторить доставку после неоднозначного подтверждения, поэтому Connector Builder дедуплицирует их по `id` и никогда не читает БД Deep Screening.

Пакет предназначен для независимого Connector Builder, но не является командой сборки, `ConnectorBuildCandidate`, сертификацией или выпуском. Builder самостоятельно определяет технический способ регулярного извлечения.

## Жизненный цикл записи зоны

`REMOVED` отменяет несовместимую незавершённую работу с тем же или более старым поколением домена. `REINTRODUCED` создаёт новое поколение и не возобновляет прежнюю попытку. `base-screening` проверяет `delegation_guard` при приёме, выдаче аренды и непосредственно перед фиксацией результата или outbox.

Локального link-only frontier в Base Screening нет. Экспертная стадия может извлечь домен только из фактически наблюдённой ссылки после допуска материала; если обработанная зона ещё не покрывает его, эксперт формирует временный zone file и передаёт его Zone Ingestion по Kafka. Только результат Zone Ingestion получает guard и поступает в Base Screening. Удаление записи зоны не восстанавливает прежнее локальное ссылочное основание.

`TemporaryZoneFileSubmitted` передаёт полный снимок одной временной зоны в `GZIP_BASE64`, SHA-256 сжатых байтов, точные сжатый и распакованный размеры, ожидаемое число прямых делегаций, идентификаторы исходной страницы и её неизменяемого снимка и необязательный идентификатор предыдущего временного файла той же зоны. Событие допускается только от `urn:aelev:deep-screening`; `subject` равен `zone_name`. Размер сжатого содержимого ограничен 5 000 000 байт, распакованного — 16 000 000 байт, число делегаций — 100 000. Первый снимок не указывает предшественника, каждый следующий указывает точный последний принятый `temporary_zone_file_id` и снова содержит полный накопленный снимок.

Zone Ingestion принимает такой файл только для делегированной зоны действующего каталога IANA, которая ещё не имеет незавершённой или обработанной ревизии `ICANN_CZDS`. Получатель устойчиво фиксирует inbox до обработки, проверяет схему, источник, порядок, base64, gzip, размеры, digest, число делегаций и отсутствие отвергнутых NS-записей, затем проводит файл через обычные нормализацию, хранение ревизии, diff и outbox. Повтор тех же `source + id + bytes` идемпотентен; конфликт, пропуск предшественника и нарушение содержимого сохраняются в карантине. Временная ревизия имеет `source_kind=EXPERT_TEMPORARY`, не считается авторитетной делегацией ICANN CZDS и не изменяет соответствующий показатель UI. Производитель и topic provisioning остаются незавершённой работой `deep-screening`, поэтому отсутствие topic до его выпуска не разрешает альтернативный транспорт.

## Локализация политики

Запрос отсутствующего языка и публикация готовой локализации принадлежат [контракту Policy Management Service](policy-management.md). `base-screening` адресует запрос PMS по Kafka, ожидает его read-only проекцию и не передаёт сведения о переводчике или способе исполнения. Ошибка или ожидание локализации оставляют страницу для повторной проверки и не становятся отрицательным тематическим решением.

## Устойчивая доставка

Outbox, подтверждение публикации, восстановление и бессрочный журнал определены [контрактом доставки](discovery-delivery.md). Недоступность следующей стадии или истечение retention Kafka не разрешают удалить локальное намерение. Другие сервисы не читают БД `base-screening` и не подтверждают доставку прямой записью в неё.
