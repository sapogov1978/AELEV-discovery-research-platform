# Проверка общей поставки и inventory, версия 1

`python3.13 tools/platform_preflight.py --sources SOURCES_JSON --inventory INVENTORY_JSON --cosign TRUSTED_COSIGN_PATH` проверяет [lock пяти репозиториев](../../dependencies/platform.lock.json), подготовленные source artifacts и объявленное размещение. Cosign 3.1.4 из доверенной поставки является инструментом контроллера. Новый интерфейс работает на Python 3.13; ограниченный `./drp` quickstart сохраняет свой прежний контракт.

Команда читает подготовленные источники, проверяет их и выполняет только read-only signature verification. Она не скачивает архивы, не пишет в source generations, не вызывает Docker/SSH или владельческие lifecycle procedures. Результат `PLATFORM_PREFLIGHT_PASSED` сохраняет `ready_to_start=false`: выполнены source/image/inventory checks, а готовность owner configuration, quality admission, полный startup и E2E ещё не подтверждены. Операция не выполняет `RESUME` или inference.

## Источники

`--sources` содержит объект ровно с ключами `infrastructure` и `research-platform`. Каждое значение содержит ровно четыре абсолютных controller paths:

| Поле | Значение |
|---|---|
| `manifest` | Неизменённый опубликованный `.lock.json` соответствующего source ZIP |
| `archive` | Точный опубликованный ZIP |
| `admission` | Его неизменённый `release-admission.json` |
| `root` | Payload отдельной source generation, материализованной публичным infrastructure node-artifact API |

Архивы предварительно получают из `archive_url` lock; manifest/admission — из assets того же release. Их hashes закреплены отдельно. Подготовка generations использует [node artifact API инфраструктуры 1.1.7](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/v1.1.7/docs/api/node-artifact.md). Credentials, env и runtime data не становятся содержимым source generation. Все три входных файла и payload проверяются до запуска публичного placement validator. Изменённые bytes/modes, лишний код, traversal, symlinks, отсутствующие files или другой admission закрыто отклоняются. Архивы и source roots не переключают действующую установку.

Для ещё не опубликованной локальной сборки source pin может содержать **явный `archive_url: null` только при `admission_status=SOURCE_RELEASE_CANDIDATE`**. Четыре path inputs, exact commit, ZIP/manifest/admission hashes, опись/modes и signature/inventory проверки остаются обязательными. Отсутствующий URL либо произвольный non-null URL отклоняется; admitted release по-прежнему требует точный GitHub asset URL. Локальный candidate не подтверждает release admission и допускается workflow только в `mode=qualification`; deployment отказывает до node bindings/effects. Tracked stable lock автоматически не меняется. [План и официальный контекст](../audit/local-source-candidates-plan-20261119.md) отделяют этот продуктовый контракт от требований SLSA.

## Общее размещение

`--inventory` использует существующий [placement API инфраструктуры 1.1.7](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/v1.1.7/docs/api/placement.md) с обоими точными catalogs. Каталоги читаются из проверенных releases. Все экземпляры трёх opaque providers и SSH-fencer должны иметь registry digest соответствующей записи lock; другой digest у одной replica или source build provider отклоняются. Совпадение catalog roles и lock проверяется до делегирования.

Один контракт проверяет local/distributed layouts, runtime-role coverage, nodes/replicas, private credential/state refs, ports, advertised addresses, directed trust/identity connections, Kafka-only domain transport и локальный SPIRE agent как узловую зависимость. Валидация metadata не проверяет реальные hosts, конфигурации workloads или недекларированные связи. Catalog recipes/variants не выполняются этим интерфейсом.

Перед вызовом validator создаётся закрытый временный JSON snapshot уже прочитанного inventory с mode `0600`. Image binding check и validator используют одни значения, даже если оператор меняет исходный файл. `lock_sha256` и `inventory_sha256` в результате относятся к canonical UTF-8 JSON: sorted keys, separators `,`/`:`, без NaN. Это hashes проверенных snapshots, а не повторное чтение mutable files. Validator запускается из pinned source с Python `-I -B`; bytecode в source generation не создаётся.

## Подписи и ошибки

Cosign проверяет точные signer identity, OIDC issuer, workflow source SHA и OCI digest; успешный exit без соответствующего signature payload не принимается. Provider identities закреплены к release tags, fencer — к manual workflow `main`. Значения не заменяются regex или текущим branch head. Private raw diagnostics/credentials в stdout не выдаются. Неизвестная версия инструмента, timeout или signature mismatch закрывают preflight.

SSH-fencer дополнительно сверяется с `ssh_fencer_image_admission` проверенного infrastructure admission: обязательны `COMPONENT_IMAGE_ADMITTED`, тот же image digest и его собственный source SHA. Образ и общий source release могут происходить из разных commits, если admission выпуска закрепляет именно эту пару image/source. Равенство обоих commits не требуется: изменение общих tools/docs само по себе не пересобирает принятый компонент. Это продуктовая политика связывания, согласованная с [SLSA artifact provenance](https://slsa.dev/spec/v1.2/provenance); проверка подписи exact component source сохраняется отдельно.

Успех возвращает exit 0 и JSON с проверенными source/image counts, placement result и незавершёнными readiness fields. Отказ возвращает exit 2 и только `status=BLOCKED`, фиксированный `code`. Причины включают `PLATFORM_SOURCE_ARTIFACT_CHANGED`, `PLATFORM_SOURCE_TREE_CHANGED`, `PLATFORM_IMAGE_BINDING_MISMATCH`, `PLATFORM_IMAGE_SIGNATURE_INVALID` или исходный `PLACEMENT_*` code. Ошибка не меняет состояние deployment и не считается отрицательным screening outcome.

`source_artifacts_verified` считает все проверенные source artifacts; legacy `source_releases_verified` считает pins с non-null release address, сохраняя прежнее значение для опубликованных inputs. `unpublished_candidate_sources` перечисляет IDs локальных candidate pins. Это проверка предоставленных bytes и привязок; счётчик адресов сам по себе не утверждает сетевое скачивание или существование remote asset. Остальные readiness/admission flags сохраняют прежние ограничения.

По решению владельца от 2026-11-16 физическая приёмка перенесена в [TODO-MVP](../../TODO-MVP.md#физически-распределённая-приёмка) и не является обязательным gate текущего production-ready допуска. Поле `physical_distribution_verified` продолжает описывать только фактически выполненную проверку. Этот preflight всё ещё не подтверждает owner execution, текущую готовность или полный E2E; остальные незавершённые gates сохраняются.

Официальные основания: [Docker digest pinning](https://docs.docker.com/reference/cli/docker/image/pull/#pull-an-image-by-digest-immutable-identifier), [Sigstore verification](https://docs.sigstore.dev/cosign/verifying/verify/), [Python subprocess](https://docs.python.org/3.13/library/subprocess.html#subprocess.run), [Python tempfile](https://docs.python.org/3.13/library/tempfile.html), [JSON serialization](https://docs.python.org/3.13/library/json.html). Конкретный перечень пяти repositories, schema и разделение этапов задаёт продукт по DRP-ADR-0015, а не эти внешние документы.
