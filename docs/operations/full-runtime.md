# Полный локальный запуск

`./drp up` сохраняет профиль управления без opaque providers и модельных worker’ов. Явный `./drp up --full-runtime` координирует публичный `bootstrap.py --full-runtime` закреплённой инфраструктуры, существующие прикладные Compose-роли, владельческие миграции, provision-задачи и отдельные compute stations. Он не использует временные QA carriers, Node-журналы, заимствованные credentials или второй набор описаний runtime. Основание — [ADR-0016](../adr/20261124-0016-owner-managed-mtls-without-spire.md); независимость поставщиков сохраняет [ADR-0012](../adr/20261109-0012-opaque-compute-providers.md).

## Входы владельца

Перед запуском владелец предоставляет действительный закреплённый infrastructure bundle, подготовленные `.env` своих компонентов, квалифицированные release/admission artifacts, доступные provider credential files, два station env и явные одобрения PKI. Наличие пустого каталога `secrets` не является готовностью. Канонические credentials провайдеров остаются в их исключённых из Git `.env.local`; в командной строке передаются только пути, публичные SAN/EKU и идентификаторы. Не копируйте private issuer или CA key в runtime.

План читающий и не требует Docker, ключей либо обращения к моделям:

При локальной сборке публичные исходники должны сохранять обычные Git-права: каталоги `0755`, файлы `0644`, исполняемые файлы `0755`. [Docker COPY](https://docs.docker.com/reference/dockerfile/#copy) переносит права из build context: `0700/0600`, унаследованные от закрытого umask временного checkout, могут сделать пакет нечитаемым для штатного непривилегированного пользователя образа. Приватный родитель checkout может оставаться `0700`; нельзя рекурсивно менять права `.env`, credentials, secrets или runtime ради сборки. Перед запуском отдельно проверяют доступ к модулям внутри собранного image под его рабочим UID, без secret mounts и сети; наличие файла в Source или зелёный `compose config` не заменяет эту проверку.

```sh
./drp plan --full-runtime
```

`--advance-station-env` и `--deep-station-env` задают абсолютные пути к уже заполненным владельческим station env. Там остаются точные image, ресурсы, credential-file, собственная egress-сеть и явный путь lifecycle settings внутри TLS mount. `--allow-local-image-ids` отдельно допускает только имеющийся локальный `sha256:...`: station проверяет настоящий image ID, Linux/native architecture и owner/opaque labels, не выполняет pull и не выдаёт local image ID за registry manifest digest. Производственный путь `name@sha256:...` остаётся обычным вариантом.

Полный запуск требует владельческого Kafka-профиля `AELEV_INFRASTRUCTURE_KAFKA_PROFILE=network`, mTLS и точных ACL. Локальный PLAINTEXT-профиль не заменяет этот контракт. Bootstrap topics и их совместимые версии определяют сами владельцы, а не инфраструктура; неподготовленный TLS/ACL закрыто останавливает зависимый запуск.

Порядок публичных инфраструктурных фаз строгий: после init/build и доставки PKI запускается только `bootstrap.py up --capability kafka --no-build` в том же infrastructure root/project, затем применяются все owner ACL, включая Translator, и лишь затем выполняется `bootstrap.py up --full-runtime --no-build`. Operator recipe не поднимает другой broker. Это исключает запуск Translator topic provisioner/consumers на default-deny broker до выдачи их точных полномочий.

Повторяемый `--kafka-acls FILE` принимает публичный результат обычного владельческого `python -m OWNER.kafka_permissions`: список native `kafka-acls.sh` argv, без network/auth действий в генераторе. Владелец передаёт действительные exact DN своих runtime/topic-admin identities и фактические group IDs. Существующий PI `kafka/compose.operator.yml` запускает `kafka-acl-provisioner` с отдельными operator credentials, `--kafka-bootstrap-server HOST:PORT` и своим `--kafka-operator-properties FILENAME`; broker identity не заимствуется. Все списки проверяются до startup, допускаются только add/literal/exact principal/resource, без wildcard, alter/delete или cluster admin. Собственные декларации шести владельцев объединяются передачей шести файлов; инфраструктура не получает каталог предметных topics.

Zone Ingestion хранит полные ревизии зон в своём bucket `zone-ingestion-revisions`. Штатная операция MinIO `bucket-provisioner` получает четыре владельческих входа окружения: `AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET`, `AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY`, `AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY`, `AELEV_INFRASTRUCTURE_MINIO_PROVISION_POLICY`. Имя политики — `zone-ingestion-revisions`; её действия ограничиваются этим bucket и его объектами. Credentials передаются через окружение, без значений в argv или Git. Это существующий контракт provisioning, соответствующий [официальному MinIO PBAC](https://github.com/minio/docs/blob/main/source/administration/identity-access-management/policy-based-access-control.rst).

## Первичная PKI и непрерывная доставка

Повторяемый `--certificate-maintenance STATE APPROVAL` использует существующий формат одобрения инфраструктурного `observability/delivery/renewal.py`; `--certificate-delivery STATE BINDING` привязывает его существующее назначение Docker delivery. Пути `STATE`, `APPROVAL`, `BINDING` абсолютные, без symlink. Полный путь и ID отчёта выбирает владелец: общего имени файла или ID сертификата нет. Одно состояние принимает ровно одно одобрение и одну привязку. Оператор выполняет `enroll`, при объявленной доставке `bind-delivery`, затем нефорсированные `once`, `check` и `install`. Отрицательный результат не заменяется изготовленной квитанцией. Существующий `install` использует macOS LaunchAgent с минутным интервалом; этот локальный entrypoint не создаёт альтернативный Linux/production scheduler.

Первый локальный выпуск использует уже закреплённый `aelev_observability_tools` через `--initial-certificate OUTPUT_STEM ISSUER_STEM EKU SANS`. Stem означает пути пары `.crt`/`.key`; EKU — явный `serverAuth`, `clientAuth` либо оба, SAN — разделённые запятыми `URI:`, `DNS:`, `IP:` из своей immutable identity-policy и фактического endpoint. Все четыре пути должны точно совпасть с существующим local/test renewal approval. Опциональный `--local-certificate-authority ISSUER_STEM` вызывает существующий create-only `authority`; без этого флага требуется уже существующий issuer. Частичная пара отклоняется до выпуска, готовая пара не перезаписывается. Новая локальная CA живёт 365 дней, начальный leaf 30 дней; обычный `once` доводит его до прежнего 90-дневного профиля перед проверкой 30-дневного runway. Это не допускает локальную CA в production.

Например, сначала владелец задаёт настоящие метаданные, затем передаёт их обычному init; переменные в примере обозначают пути и публичный профиль, а не готовые секреты:

```sh
./drp init --full-runtime \
  --advance-station-env "$ADVANCE_STATION_ENV" \
  --deep-station-env "$DEEP_STATION_ENV" \
  --certificate-maintenance "$OWNER_STATE" "$OWNER_APPROVAL" \
  --certificate-delivery "$OWNER_STATE" "$OWNER_BINDING" \
  --initial-certificate "$OWNER_LEAF_STEM" "$OWNER_ISSUER_STEM" "$OWNER_EKU" "$OWNER_SANS"
```

Публичная create-only копия CA для обычного Host назначения объявляется `--certificate-trust ISSUER_CERTIFICATE OUTPUT`. Источник обязан быть issuer из одобрения, содержать только PEM certificate и совпадать с уже существующим выходом. Отличающийся CA требует явного владельческого перехода; init его не заменяет.

Для отдельного runtime UID применяется собственный TLS volume. В Advance station задаётся `AELEV_ASC_COMPUTE_TLS_VOLUME`, в Deep — `AELEV_DSS_MODEL_MODULE_TLS_VOLUME`; station выбирает дополнительный `compose.compute.volume.yml` и монтирует volume только read-only. Для клиентов владелец задаёт `AELEV_ASC_COMPUTE_CLIENT_TLS_VOLUME` вместе с `AELEV_ASC_COMPUTE_CLIENT_COMPOSE_FILE=./deployment/compose.compute-client.volume.yml`, либо соответствующие `AELEV_DSS_MODEL_CLIENT_TLS_VOLUME` и `AELEV_DSS_MODEL_CLIENT_COMPOSE_FILE`. Групповой entry сохраняет относительные пути соответствующего владельца; отдельный Deep entry для этого выбора — `compose.selected.yml`.

Повторяемый `--identity-volume OWNER VOLUME UID GID KEY IDENTITY_POLICY LIFECYCLE_SETTINGS` вызывает публичный infrastructure `prepare_identity_volume.py` с соответствующим существующим binding. Имена и точные labels volume определяет тот binding. Для опубликованных Advance/Deep recipes UID/GID равны `10001:10001`. В пустой собственный volume один раз помещаются private key, неизменяемый `identity.json` и явно выбранный lifecycle settings; private файлы имеют `0600`, каталог — `0700`. Источник ключа и issuer key остаются у оператора вне runtime mount. Существующее размещение допускается только при точном совпадении bytes/owner/mode; частичная подготовка, чужой volume и смена key/config не являются безопасным повтором.

`--identity-volume-trust VOLUME PUBLIC_CA` явно объявляет peer trust для того же назначения. Server использует `server.key` и `client-ca.crt`, клиент — `client.key` и `ca.crt`; только владельческий публичный CA/bundle, не private issuer, копируется create-only. Нельзя угадывать peer CA из issuer собственного leaf: направления доверия могут отличаться. В локальной паре владелец может явно объявить одну CA для обоих направлений; код этого не предполагает. Provider и клиент не разделяют private identity volume. Для trust с иным исходным basename сначала используют объявленную публичную копию `--certificate-trust`.

Последующие leaf, CA и report доставляет прежний `bind-delivery` read-only consumer’у. Private key не перевыпускается и не переносится каждым таймером. Пять полей `identity.json`, точные URI principals, CA, EKU, hostname/SNI, сроки и проверка пары key/leaf сохраняются. Settings имеют только `{consumer_owner, report, certificates}` с абсолютными runtime paths; отчёт проверяется на полный ID set, фактические leaf SHA/expiry, `ready`, `renewal_healthy` и свежий `checked_at`. Новый формат удостоверения не вводится.

## Порядок запуска и остановки

```sh
./drp build --full-runtime
./drp up --full-runtime \
  --advance-station-env "$ADVANCE_STATION_ENV" \
  --deep-station-env "$DEEP_STATION_ENV" \
  --certificate-maintenance "$OWNER_STATE" "$OWNER_APPROVAL" \
  --certificate-delivery "$OWNER_STATE" "$OWNER_BINDING" \
  --kafka-acls "$OWNER_ACL_ARGUMENTS" \
  --kafka-bootstrap-server "$KAFKA_ROUTED_BOOTSTRAP" \
  --kafka-operator-properties "$KAFKA_OPERATOR_PROPERTIES_FILENAME"
```

В реальной команде повторяют maintenance/delivery/identity-volume для каждого объявленного потребителя; готовые настройки и credentials не подменяются примером одного scope. PKI и доставка проверяются до старта инфраструктурных compute receivers, затем запускаются инфраструктура, собственные базы, migrations, topics/OIDC/status/telemetry provisioning и management UI. Перед модельными worker’ами quickstart вызывает только владельческие `base_screening.batch --check-only`, `advance_screening.single_step --check-only`, `deep_screening.single_step --check-only`. Это read-only проверка schema, `PAUSED`, нулевых аренды и активных ограниченных шагов; она не создаёт job, model client или control command. Существующее небезопасное `RUNNING` закрыто отклоняется без `PAUSE`, RESET или переписывания истории.

Свежие Base triage и Advance/Deep worker остаются `PAUSED`; никакой `RESUME` не отправляется. Ingress, consumer, outbox и устойчивая доставка могут работать на пустых данных. Обычная ZIS metadata-синхронизация сохраняет собственный startup: новые зоны выключены; перед включением конкретной зоны оператор проверяет фактическое отсутствие ранее включённого backlog. Полный запуск не превращается в массовое acquisition, модельный batch или допуск готовности результата.

PMS в полном профиле явно выбирает `AELEV_PMS_KAFKA_COMPOSE_FILE=./deployment/compose.kafka-network.yml`, свои `AELEV_PMS_KAFKA_SECRET_ROOT`/`AELEV_PMS_KAFKA_ADMIN_SECRET_ROOT` с уже выпущенными `ca.crt`, `client.crt`, `client.key` и два `AELEV_PMS_KAFKA_RUNTIME_IDENTITY_VOLUME`/`AELEV_PMS_KAFKA_ADMIN_IDENTITY_VOLUME`. Повторно используется собственный трёхфайловый preparer: точный исходный CA/key, отдельные admin/runtime, UID/GID10001, каталог0700 и файлы0600; broker/issuer credentials не заимствуются. Init связывает назначения с существующими approval/binding, создаёт только точные labels volume и выполняет обе prepare-роли до topics. Публичные leaf/report и объявленный lock затем обновляет прежний renewal receiver в целом volume, а не файловый bind. Неизвестные файлы, иной CA/key, изменённые permissions и частичные credentials отклоняются; нормальный повтор не перевыпускает ключ. SQL/password API и telemetry mounts остаются прежними, несовместимый исторический `DATABASE_URL_FILE` overlay не переносится.

`./drp status --full-runtime` с теми же station env отдельно проверяет UI, присутствие объявленных runtime roles и station status. Это liveness, не доказательство обработки, Kafka ACK, Base intake или успешного Deep результата. Ограниченный Base batch, единичные Advance/Deep steps и подтверждение пользователем реальных положительных результатов выполняются через обычные API/CLI владельцев после startup. `./drp down --full-runtime` требует безопасного model control, останавливает только выбранные DRP roles и stations, сохраняет infrastructure, volumes, credentials и журналы; инфраструктура останавливается отдельно её владельцем.

При ошибке сохраняйте исходный результат и проверяйте первую неготовую владельческую зависимость. CLI не объявляет частичный запуск общим PASS, не меняет process control ради успешного повтора и не переписывает старые Node либо QA receipts. Отдельно проверяются текущий release admission и реальная сквозная приёмка; offline unit tests не заменяют запуск.
