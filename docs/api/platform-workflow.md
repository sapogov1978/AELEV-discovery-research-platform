# Выполнение подготовленного owner workflow, версия 1

`python3.13 tools/platform_workflow.py plan|prepare|apply|status --sources SOURCES --inventory INVENTORY --cosign COSIGN --workflow PRIVATE_WORKFLOW [--lock LOCK] [--state PRIVATE_STATE]` связывает общий inventory с публичным инфраструктурным owner-compose executor. Контроллер использует Python 3.13 и тот же обязательный [preflight](platform-preflight.md): два точных source releases, manifests/admission, обе catalog schemas, placement и четыре OCI signatures. Обхода этих проверок в CLI нет.

Sources и images готовятся отдельными этапами. Дополнительный этап `prepare` доставляет предоставленные оператором private env inputs и закреплённые публичные файлы владельца в отдельные рабочие каталоги узлов. Он не генерирует PKI/grants, не переносит canonical service data и не заменяет полный установщик. Действующий lock инфраструктуры 1.1.7 не содержит новых owner APIs и закрыто получает `PLATFORM_WORKFLOW_OWNER_EXECUTOR_RELEASE_REQUIRED`. Локальный кандидат 1.1.8 ещё не опубликован; его qualification не меняет tracked release lock.

Отдельная [подготовка source images](platform-build.md) использует тот же node binding contract и новый infrastructure owner-build. Для qualification её private plan/result/state передаются совместно через `--build-plan`, `--build-result`, `--build-state`: actual target journals сверяются до производной замены build descriptors на native IDs. Bindings/Docker environment обязаны совпадать со startup; source и opaque image preflight сохраняются. Без этих inputs build descriptor по-прежнему закрыто отклоняется. Для deployment нужны отдельные image admission и конфигурация; локальный build receipt их не заменяет.

## Закрытый план

Workflow и binding/template files принадлежат controller UID, имеют mode `0600`, абсолютные пути без symlinks. JSON не допускает повторных keys. Корневой объект содержит обязательные поля ниже и допускает только дополнительное поле `preparations`:

| Поле | Контракт |
|---|---|
| `schema_version` | Целое `1` |
| `mode` | `qualification` или `deployment`; последнее требует `RELEASE_ADMITTED` у обоих source pins |
| `deployment_id` | Канонический UUID, постоянный для одного неизменённого deployment |
| `bindings` | Объект `inventory executor reference → absolute private JSON file`; содержимое использует прежнюю infrastructure local/SSH binding schema |
| `nodes` | Ровно inventory node IDs; каждый объект содержит `source_roots`, `artifact_root`, `journal_root`, `environment` |
| `configurations` | Объект `configuration_ref → absolute private template JSON file` |
| `steps` | Непустой список не более 10 000 явных шагов |

`source_roots` связывает source IDs `infrastructure` и при необходимости `research-platform` с отдельными absolute paths **на целевом узле**. Infrastructure executor обязателен на каждом узле; owner source обязателен там, где используется его роль. Sources предварительно доставляются штатным node-artifact API. Полные manifests обоих roots проверяет узловой executor, helpers в DRP не копируются. `artifact_root` и `journal_root` — отдельные закрытые target roots для metadata generations и технических operation journals. Это не хранилище предметных данных. `environment` допускает только строковые `DOCKER_HOST`/`DOCKER_CONFIG`, если они нужны оператору; domain configuration передаётся через владельческий env/input contract.

Технические roots не могут находиться внутри source generations. Рабочие каталоги разных владельцев или узлов не разделяются автоматически; несколько ролей одного владельца могут явно использовать одну конфигурацию на одном узле.

Template содержит ровно `recipes`, `project_directory`, `project`, `env_file`, `inputs`, `configuration_sha256`. Это поля публичного owner-compose definition, без возможности переопределить source, role, image, entrypoint или command. `recipes` — непустой поднабор recipes выбранной catalog role, каждый файл входит в authenticated owner manifest. `project_directory` и `env_file` — подготовленные target paths вне source generations. `project` — явное Compose project name. `inputs` отображает абсолютные private input paths в raw SHA-256 и обязательно включает `env_file`. Узловой исполнитель проверяет каждый input до команды.

Inventory `configuration_sha256` — `sha256:` плюс hash **точных bytes template file**; owner operation задаёт такую же привязку прямо в step. Template `configuration_sha256` имеет другую область: raw SHA-256 **resolved Compose service model**, либо `null` для получения этого hash из свежего owner `plan`. При заданном значении расхождение отклоняется до start/task. Полученный service hash закрепляется в effect request и проверяется заново владельцем. Template bytes, bindings, workflow, lock и inventory включены в неизменяемый общий `plan_sha256`.

## Подготовка рабочих каталогов

Необязательный `preparations` отображает **каждый** configuration reference в объект ровно из `node`, `role`, `environment_file`. Роль берётся из authenticated owner catalog; все её recipes и публичные файлы остаются внутри этого owner prefix. Все использующие конфигурацию шаги обязаны совпадать по узлу и владельцу. Неиспользованные и непокрытые конфигурации отклоняются до доставки.

`environment_file` — исходный controller-owned файл `0600`, UTF-8, без NUL, размером от 1 byte до 1 MiB. Его точный raw SHA-256 должен совпадать с template input для целевого `.env`. В этом варианте template допускает только этот input; дополнительные сертификаты и secret files подготавливаются отдельными процедурами владельца. `project_directory` должен быть непосредственным дочерним каталогом `artifact_root`, `env_file` — его `.env`. Пересекающиеся workspaces отклоняются. Содержимое env и опубликованные endpoints сохраняются побайтно, разрешение адресов и credentials этот этап не изменяет.

`prepare --state PRIVATE_STATE` заново проверяет весь план и все исходные env перед первой доставкой. Через закреплённые node-artifact/node-execution APIs он передаёт env и owner definition, затем вызывает инфраструктурный `owner-prepare`. SDK создаёт приватный каталог, копирует только manifest-bound публичные файлы и input `.env`, проверяет hashes и modes, фиксирует receipt. Публикация workspace использует [rename](https://docs.python.org/3.13/library/os.html#os.rename), [fsync](https://docs.python.org/3.13/library/os.html#os.fsync) и [flock](https://docs.python.org/3.13/library/fcntl.html#fcntl.flock). Повтор проверяет прежние bytes; перезаписи существующего каталога нет. Прогноз, объявленный перед реализацией SDK/controller блока, — 90–120 минут, включая 30–45 минут controller bridge.

Завершение возвращает `OWNER_WORKSPACES_PREPARED`, не вызывает runtime start, migrator или task. Operation UUID подготовки стабилен для deployment/configuration; `RESULT_UNKNOWN` требует reconciliation. Перед каждым последующим owner step в `apply` или `status` выполняется свежий `owner-prepare status` с новым observation UUID: изменение скопированных public files или `.env` блокирует owner command. Журнал прежнего успешного prepare не подменяет эту проверку. Старый workflow без `preparations` сохраняет прежнюю семантику заранее предоставленных target files.

Bind paths относятся к машине Docker daemon, что прямо определено в [Docker bind mounts](https://docs.docker.com/engine/storage/bind-mounts/). Удалённый daemon не получает локальные controller files автоматически. Workspace создаётся executor на выбранном узле; локальная qualification operator/daemon использует явную одинаковую точку монтирования. Это не требует совместного размещения функциональных компонентов. Интерполяцию env выполняет Compose по его [официальным правилам](https://docs.docker.com/compose/how-tos/environment-variables/); этот bridge не объявляет env семантически проверенным или PKI выданной.

## Шаги и зависимости

Runtime step содержит ровно `id`, `action="start"`, `instance`, `needs`. Остальные поля берутся из inventory и authenticated catalog. Каждый runtime/node instance должен быть покрыт ровно один раз. Пока поддержан только готовый immutable image: build descriptor получает `PLATFORM_WORKFLOW_BUILD_RECEIPT_REQUIRED`, а не молчаливый пропуск сборки. Native image ID разрешён для подготовленной технической qualification; его наличие не означает software/security admission. Provider/fencer digest по-прежнему обязан совпадать с lock.

Две runtime instances не могут занимать одну пару Compose project/service на одном объявленном узле: конфликт отклоняется до вызова SDK. Это не позволяет засчитать один контейнер как две replica. Реплики одной роли требуют отдельных явных projects либо самостоятельных узлов; проверка фактических remote failure domains остаётся в отложенном physical proof.

Owner operation содержит ровно `id`, `action="task"`, `node`, `role`, `image`, `configuration_ref`, `configuration_sha256`, `needs`. Catalog kind обязан быть `operation`; runtime нельзя вызвать как task. Compatibility variants и все catalog tasks автоматически не перечисляются. Произвольные shell commands, `RESUME`, restart/down/replacement этим API не представлены.

`id` уникален; `needs` содержит только уникальные IDs существующих шагов. Controller отвергает отсутствующие зависимости до [Python TopologicalSorter](https://docs.python.org/3.13/library/graphlib.html), потому что библиотека сама добавляет неизвестного predecessor. Цикл тоже отклоняется. Затем шаги выполняются последовательно в топологическом порядке. Ошибка или неопределённый результат прерывает последующие шаги.

Завершение команды и состояние `running` не доказывают readiness зависимости: это прямо различает [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order/). Текущий `needs` означает только порядок успешных commands. Перед использованием этого API полным установщиком нужны отдельные owner readiness/health gates и конфигурационные/quality adapters. `owner_readiness_verified` и `full_platform_e2e_verified` остаются `false`.

## Журнал и повтор

`apply` требует absolute controller `--state` вне обоих source roots. Directory имеет mode `0700`, files — `0600`; symlinks отклоняются до записи. Exclusive flock сериализует один controller scope. Atomic replace и fsync закрепляют plan identity до owner effects. Другая конфигурация в том же scope отклоняется: новый deployment/rollout требует отдельного явного handoff, а не замены работающих контейнеров.

Для `start`/`task` operation UUID детерминирован из `deployment_id`, step ID и action через [UUIDv5](https://docs.python.org/3.13/library/uuid.html#uuid.uuid5). Повтор обращается к прежнему durable **target node journal** и не выполняет task второй раз. Controller journal содержит только производные receipts; каноническая история domain job остаётся у функционального сервиса. Известный failure сохраняется как failure; `RESULT_UNKNOWN`/`INTENT` требует reconciliation без слепого повтора. Таймаут side effect сам по себе не доказывает отсутствие результата — см. [Python TimeoutExpired](https://docs.python.org/3.13/library/subprocess.html#subprocess.TimeoutExpired) и [практику ограниченных повторов AWS](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/). AWS используется как описание практики, не как dependency.

Read-only owner `plan`/`status` получают свежие UUID. Поэтому historical successful start дополняется **текущим** status; остановленный/заменённый workload не получает ложный current success. `status` не выполняет tasks/start и не возобновляет очередь, но создаёт закрытые технические observations/snapshots. Планирование, metadata delivery и чтение Docker state через operator interface являются control-plane операциями, не межсервисным domain transport.

SDK запускается из точной infrastructure generation с Python `-I -S -B`; три helper hashes сверяются перед каждым вызовом. Private owner definition с manifests передаётся отдельным node-artifact package; секретные input bytes остаются в ранее подготовленных target files. Публичный результат использует только типизированную node `owner_result` projection; raw stdout/stderr и SDK requests сохраняются в private controller evidence. Это следует [OWASP data exclusion](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html#data-to-exclude); конкретную allowlist определяет инфраструктурный API.

Успех `plan` — `PREPARED_WORKFLOW_VALIDATED`. Успех `apply` — `PREPARED_WORKFLOW_COMMANDS_COMPLETED`; `status` — `PREPARED_WORKFLOW_OBSERVED`. Эти ответы сохраняют `ready_to_start=false`, readiness/quality/E2E/physical flags `false`. Physical proof исключён владельцем из обязательного текущего допуска и остаётся в [TODO-MVP](../../TODO-MVP.md#физически-распределённая-приёмка). Это не снимает прочие software gates. Ошибка возвращает exit 2 и фиксированный `PLATFORM_*`/SDK code без private diagnostics. Runtime production ready и готовность всей платформы этим этапом не объявляются.

## Воспроизведение технической проверки

`python3.13 tools/qualify_platform_workflow.py --infrastructure-source EXACT_INFRA_SOURCE --image ALREADY_PRESENT_IMMUTABLE_PYTHON_IMAGE --output PRIVATE_EVIDENCE_OUTSIDE_SOURCES` использует Docker CLI/Compose доступного оператору Engine. Скрипт создаёт только собственные synthetic catalog/source generations, metadata files, runtime project и volume. Он не проходит общий release preflight и не фабрикует admission: это компонентный тест подготовленного workflow, что явно отражено в receipt. Root CLI `platform_workflow.py` сохраняет обязательный preflight.

Проверяются реальный task→runtime, неизменный container/start effect при повторе, отсутствие task через observation, definition больше 64 KiB, failure exit 7 и отсутствие зависимого runtime/повторного эффекта failed task. Cleanup удаляет только ресурсы со своими проверенными labels, затем сравнивает постоянные контейнеры исходного baseline. Входная и выходная directories не являются production data. Полный E2E с реальными policy/queue, runtime credentials и admission не заявляется. Fixture можно запускать внутри прежнего Linux operator image; отдельная физическая машина для этого компонента не нужна.
