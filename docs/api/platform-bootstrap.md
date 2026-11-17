# SPIRE bootstrap в общем workflow

Optional `bootstraps` в [workflow v1](platform-workflow.md) подключает прежний SPIRE bootstrap к общему controller. Исторические export/import и четырёхфайловый reader перенесены из удалённого установщика Advance; SPIRE lifecycle, node-artifact и local/SSH execution остаются прежними. Это операторский control plane по ADR-0015. Межсервисный domain transport остаётся Kafka.

## Проверка перед исполнением

`bootstraps` отображает каждый `node.identity.configuration_ref` из inventory в абсолютный private JSON file. Raw SHA файла с префиксом `sha256:` обязан совпадать с `node.identity.configuration_sha256`. При наличии поля необходимо полное покрытие всех объявленных узлов, ровно один `bootstrap` step на узел и хотя бы одна регистрация в каждом файле. Старые workflow без поля сохраняют поведение для заранее предоставленных identities.

Файл содержит ровно `schema_version=1` и `registrations` — список от 1 до 128 объектов:

| Поле регистрации | Проверка |
|---|---|
| `server_instance` | Instance, указанный в `node.identity.server_endpoint`; роль `platform-infrastructure/spire-server` |
| `server_project` | Совпадает с project server template |
| `agent_project` | Отдельный project; без дублей на узле и конфликтов с другим runtime owner |
| `runtime_image` | Immutable reference, совпадающий с server instance image |
| `installer_image` | Явный immutable reference штатного SPIRE installer |
| `request` | Полный approved request штатного SPIRE `operator.validate` |
| `docker_socket_approval` | Явное `operator-root-equivalent-v1` для предоставленного операторского доступа |

`request.server_address/server_port` точно совпадают с hostname/port TLS endpoint из inventory. Переписывания endpoint на Compose DNS, loopback или другой маршрут нет. `operation_id` и `node_id` — канонические UUID, уникальные во всём scope. Семантику регистрации проверяет исходный валидатор из закреплённого infrastructure source, а не вторая схема DRP. Для этой чистой проверки controller Python должен иметь уже предусмотренные SPIRE зависимости, включая `cryptography`; `-I -B` изолирует user site/environment, но допускает managed site packages. SDK и транспорт запускаются отдельно с `-I -S -B`. Новые зависимости/версии этим изменением не устанавливаются.

Перед SDK effects проверяются все definitions, helper/provider source hashes и DAG. Definition bytes и bootstrap helper hashes входят в общий fingerprint; изменение между `plan` и `apply` блокирует исполнение. Оба точных source roots предварительно доставляются прежним node-artifact API на каждый участвующий узел. Эти source roots и private metadata не являются shared runtime storage.

Шаг содержит ровно `id`, `action="bootstrap"`, `node`, `needs`. Он транзитивно зависит от server `start`; все runtime starts его узла, кроме самого SPIRE Server, транзитивно зависят от bootstrap. Циклы и неполное покрытие отклоняются до effects. Server первоначально настраивается штатным владельческим API; этот adapter не генерирует production CA и не заменяет ещё незавершённые configuration adapters всего установщика.

## Перенос и повтор

Approved `request.json` передаётся на узел Server существующим SDK. `authorize` имеет постоянный operation UUID и authoritative target journal. Повтор не создаёт вторую регистрацию и не продлевает исходные 600 секунд. Связь agent/workload, parent и selectors соответствует [SPIRE registration](https://spiffe.io/docs/latest/deploying/registering/); конкретный четыре-файловый пакет является API AELEV, не форматом SPIFFE.

Source adapter вызывает штатный `export-bootstrap` со свежим observation UUID **до чтения и после чтения**. Каждый вызов проверяет текущую собственную регистрацию через SPIRE owner API. Прежняя квитанция успешного export не подменяет эту проверку при повторе. Два результата должны совпадать, включая request digest и исходный expiry; отзыв/истечение/подмена останавливают передачу.

Проверенный derivative volume читается прежним reader от UID/GID `10001:10001`: только `plan.json`, `bundle.crt`, `join-token`, `receipt.json`, максимум 64 KiB каждый, directory `0700`, regular single-link files `0600`, без symlinks. Прямого доступа controller к canonical registration/CA/node storage нет; собственный lifecycle остаётся у SPIRE. Helper container использует immutable runtime, `--pull never`, read-only mount, no network/capabilities и `--log-driver none`. Последний исключает сохранение join token Docker logging driver — см. [официальный Docker run](https://docs.docker.com/reference/cli/docker/container/run/#logging-drivers---log-driver).

Пакет проходит по private subprocess/SSH pipe непосредственно в закрытые SDK input files. Его bytes не попадают в generic SDK stdout diagnostics или публичный result. SSH command использует прежний `node_execution.ssh_command`: pinned known_hosts, `StrictHostKeyChecking=yes`, отдельный identity file, без agent forwarding, password и connection sharing. Изолированный Python заменяет только фиксированную remote command; [OpenSSH host-key policy](https://man.openbsd.org/ssh_config#StrictHostKeyChecking) сохраняется. Нового HTTPS listener, tar parser или model installer нет.

На целевой узел доставляются только четыре файла через прежний node-artifact API; вызывается `spire-install agent --exported-bootstrap --bootstrap-operation UUID` с точными images. Source и target выбираются независимо по своим bindings/Docker environments; общего volume, каталога или компьютера для них не требуется. Локальный Unix Docker socket относится к operator на выбранном узле; он не является межузловым endpoint.

До первой Agent mutation controller закрепляет точный запрос и plan hash. При повторе проверяет его scope и authoritative target journal. `INTENT`, `RESULT_UNKNOWN` и failure требуют reconciliation; повторного `execute`, авторизации или копирования при них нет. Это сохраняет прежнюю [практику ограниченных повторов](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/). Успешный повтор не читает первоначальный пакет и допустим после expiry токена, используя сохранённое node state. `status` не устанавливает отсутствующий Agent, не экспортирует пакет и не авторизует.

Свежая проверка назначенного Agent сверяет labels, immutable native image, running и Docker health. Это liveness установленного Agent; она не заменяет проверку текущего SVID/качества потребителя, admission, egress grants или readiness всей платформы. [Workload API](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/) остаётся локальным интерфейсом соответствующей workload. Все общие quality/E2E/physical flags и `queue_resume_issued` остаются `false`.

## Происхождение и оценка

До реализации объявлено 60–90 минут на код и проверки и 20–30 минут на настоящий Server → Agent прогон. Проверены обе актуальные ветки и прежние SPIRE/SDK commits: export/import существовали, общего workflow adapter не было. Исходная DRP revision до удаления: `f090391c63e4d1c006032b7922b59144615cb70b`; удаление — `322fd65bc7649bfcb06174dd6f72d1e89075fa7c`.

| Прежний модуль в `services/discovery-engine/advance-screening/src/advance_screening/` | Использование |
|---|---|
| `installation_identity_import.py` | `decode`, замена фиксированного resource owner на approved request; учтён уже существующий `policy_mountpoints` SPIRE API |
| `installation_bootstrap_export.py` | `read`, прежние четыре файла, bounds и permissions |
| `installation_bootstrap_source.py` | Текущая проверка export до и после копирования |
| `installation_docker.py` | Защита reader и отсутствие token в Docker logs |

Сопоставление полного scope: независимое размещение ADR-0015 сохраняется; Kafka/domain и storage ownership не меняются; `prepare` только валидирует definitions и готовит прежние workspaces; `await`/eager gates выполняют прежние readiness проверки; bootstrap не вызывает `RESUME`. Прежний временный draft отдельного transport архивирован и не используется. Результаты фактической qualification и её ограничения фиксируются отдельно в audit receipt; наличие adapter само по себе не завершает общий production-ready план.
