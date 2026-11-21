# Deep Screening: запуск и управление

## Текущее состояние

По [ADR-0157](../../../docs/adr/20261026-0157-deep-screening-clean-start.md) Deep Screening не наследует код, данные, сообщения или конфигурацию прежнего эксперимента. [ADR-0158](../../../docs/adr/20261026-0158-deep-screening-sensor-surface.md) определяет результат, а [ADR-0168](../../../docs/adr/20261028-0168-deep-screening-durable-sensor-surface-pipeline.md) — точные Kafka-контракты, owner-local PostgreSQL, inbox/карантин, ограждённый worker, Process Control и outbox. API/UI, приём и доставка доступны независимо от вычислительного модуля; при незапущенной модели предметная обработка честно имеет состояние `UNAVAILABLE`.

При повторном подключении уже существующих владельческих status/telemetry volumes задайте `AELEV_DSS_EXISTING_VOLUMES_EXTERNAL=true`. Если их имена отличаются от текущего project prefix, укажите точные существующие `AELEV_DSS_STATUS_DATA_VOLUME` и `AELEV_DSS_TELEMETRY_DATA_VOLUME`; пустые значения сохраняют прежнее правило имён. Перед подключением непустого журнала sender сохраните и проверьте его полную остановленную копию. SQL client volume имеет отдельные `AELEV_DSS_DATABASE_IDENTITY_VOLUME` и `AELEV_DSS_DATABASE_IDENTITY_EXTERNAL`; его нельзя подменять прежним томом данных PostgreSQL. Исходный PostgreSQL data volume не входит в новую композицию и автоматически не удаляется.

## Подготовка

Скопируйте `.env.example` в локальный `.env` без изменения постоянного `AELEV_DSS_PRESENTATION_UI_MODULE_ID`. В инфраструктурном PostgreSQL штатным provisioner подготовьте точные БД и роль `deep_screening`, без повышенных полномочий и PUBLIC-доступа. В собственный `AELEV_DSS_DATABASE_SECRET_ROOT` доставьте `url`, `ca.crt`, `client.crt`, `client.key`; URL содержит собственный пароль, адреса/порты кластера, `target_session_attrs=read-write`, `sslmode=verify-full` и три TLS-пути `/run/secrets/database/{ca.crt,client.crt,client.key}`. CN сертификата совпадает с SQL-ролью. `AELEV_DSS_DATABASE_NETWORK` указывает существующую сеть этой capability. Ключ CA и административный пароль остаются у оператора. До мигратора отдельная задача без сети подготовит volume с правами UID/GID 10001; повтор сохраняет его привязки и уже доставленный leaf. Продление доставляется штатным механизмом инфраструктуры, подготовка volume его не заменяет.

Доставьте CA настроенного OIDC issuer/JWKS в `secrets/identity/ca.crt`, удостоверения издателя состояния в `secrets/status`, отправителя метрик в `secrets/telemetry/sender`, рабочего Kafka-клиента в `secrets/kafka`, административной Kafka-задачи в `secrets/kafka-admin` и egress-клиента worker в объявленный каталог gateway. Эти материалы принадлежат Deep Screening; использовать client credentials, identity или хранилище Advance, Base или Platform UI запрещено, секреты не добавляются в Git. Для локального PLAINTEXT-брокера каталоги Kafka остаются пустыми, но не заменяются фиктивными ключами.

Для существующей установки с `secrets/database/password` сначала выполните согласованный backup, проверенное восстановление и перенос собственной БД с сохранением owner identity, inbox/outbox, решений, sequences и Process Control. Одной смены URL недостаточно. Перед переключением приостановите обработку, убедитесь в отсутствии активных аренд и исключите второго писателя. Общий quickstart закрыто останавливается при обнаружении неперенесённой парольной установки. Исходный сервер/volume, архивы и recovery history сохраняются; `RESUME` не входит в перенос. После переноса проверьте mTLS, неповышенные права, точный head и отсутствие доступа к чужим БД.

Перед первым запуском публикации подготовьте исторические v2/v3 и текущие v4 topics командами `docker compose --env-file .env --profile provisioning build deep-screening-topic-provisioner` и `docker compose --env-file .env --profile provisioning run --rm --no-deps deep-screening-topic-provisioner`. В защищённой среде задача использует отдельное административное mTLS-удостоверение; рабочие consumer и outbox не получают прав Create/Alter/Delete. PLAINTEXT допускается только при `AELEV_DSS_ENVIRONMENT=local`.

Однократно подготовьте owner-local состояние издателей:

```sh
docker compose --env-file .env --profile provision run --rm deep-screening-oidc-provision
docker compose --env-file .env --profile provision run --rm deep-screening-status-provision
docker compose --env-file .env --profile provision run --rm deep-screening-telemetry-data-init
```

Первая команда создаёт или сверяет только публичный клиент `deep-screening-ui`, PKCE S256, точные loopback/HTTPS redirect URI, audience `deep-screening` и роль `discovery.web.operator` для единственного `platform-operator`. Административные материалы используются только одноразовой provision-задачей; API получает лишь CA проверки issuer/JWKS. Platform UI не выдаёт и не проксирует token Deep Screening.

Запустите сервис:

```sh
docker compose --env-file .env --profile ui up -d --build
```

После готовности внешней PostgreSQL capability одноразовый migrator доводит owner-local БД до `20261111_0009`, после чего запускаются consumer, worker, outbox, API, UI и издатели. Непустая чужая БД и несовпавшая identity закрыто останавливают запуск. Worker получает read group `AELEV_DSS_SECRET_GID` только для собственных egress-материалов и начинает с желаемым состоянием `PAUSED`; consumer продолжает устойчиво принимать события Advance и Области исследования, а outbox доставляет уже сохранённые публикации.

Самостоятельный UI доступен на `http://127.0.0.1:18086`, API и исходные Prometheus-метрики — на `http://127.0.0.1:18186`. UI входит через собственный `deep-screening-ui` с PKCE; API требует Bearer token с точной аудиторией и операторской ролью и берёт actor из проверенного subject. Собственный status publisher инъектирует функциональный раздел и составное состояние в Platform UI и публикует максимальный `navigation_order`, чтобы кнопка «Глубокий скрининг» располагалась последней. Собственный telemetry sender собирает только API Deep Screening, сохраняет журнал в `deep-screening-telemetry-data` и передаёт серии с `owner_id=deep-screening` центральному delivery.

## Независимый операторский транспорт

Для нового сетевого размещения выберите дополнительно `deployment/compose.operator-network.yml` и `deployment/compose.instance-resources.yml`; прежний ограниченный local profile остаётся явным. Скопируйте публичные inputs из `deployment/operator-network.env.example` в отдельный ignored env-файл инкарнации. Задайте уникальные project/CIDR/bind/ports, свои URL issuer/JWKS/Platform UI/SQL/Kafka/egress и абсолютные каталоги inputs. Каждый API/UI/sender/publisher и каждая реплика получает отдельный workspace и project; client bridge не заменяет опубликованный адрес внешней capability. Base SQL-only workflow не выбирает эти рецепты автоматически.

Доставьте API только `server.crt`/`server.key` в `AELEV_DSS_API_TLS_DIRECTORY_SOURCE`, UI — другую пару в `AELEV_DSS_UI_TLS_DIRECTORY_SOURCE`. Private key — regular `0600` для UID 10001 (API) либо 101 (UI); группы не разрешают чтение чужого ключа. Публичный каталог `AELEV_DSS_OPERATOR_TRUST_DIRECTORY_SOURCE` содержит `api-ca.crt`/`ui-ca.crt` и читается этими ролями. Leaf каждой роли содержит фактические DNS/IP identities и IP SAN 127.0.0.1 для собственной TLS-пробы. OIDC CA остаётся в собственном identity-каталоге; API получает уже объявленную supplementary secret group узла. SQL/Kafka/compute/provider keys не переиспользуются.

До запуска отрендерите только публичные конфигурации Deep:

```sh
python3 -S src/deep_screening/operator_network.py \
  --api-url https://deep-api.node.example:18186 \
  --api-server-name deep-api.node.example \
  --ui-url https://deep-ui.node.example:18086 \
  --identity-url https://identity.node.example:18443 \
  --platform-ui-url https://shell.node.example:18082 \
  --delivery-url https://delivery.node.example:14318 \
  --observability observability --ui-template ui/nginx.conf \
  --output runtime/operator-network
docker compose --env-file .env --env-file .env.operator \
  -f compose.yml -f deployment/compose.operator-network.yml \
  -f deployment/compose.instance-resources.yml --profile '*' config --quiet
```

`api-server-name` — точная DNS identity сертификата; для IP route она обязательна отдельно и используется Nginx/Prometheus. Операторские probes используют exact HTTPS URLs/CA из env; model projection идёт через тот же API origin. Replay публичного render допускается только при одинаковых files/bytes; drift/partial/symlink отклоняются. API/UI/sender получают только собственные whole-directory mounts. UI использует 1 MiB cap и реальную API readiness, не требует соседнего API на том же узле. Sender сохраняет собственный journal; его локальный TLS remote-write внутри bundle использует DNS `localhost`, который должен присутствовать в sender server SAN. Полная доставка в центральный Gateway и публикация Platform UI проверяются отдельно.

Instance profile создаёт новые project-scoped journals/SQL identity/client networks. Не применяйте его как команду переключения существующих непустых томов; approved recovery/backup/handoff сохраняют точные старые привязки. Подготовка и `config` не запускают роли, не выдают admission и не выполняют `RESUME`. [Pre-edit scope и основания](../../../docs/audit/deep-operator-network-plan-20261119.md) описывают границы native-проверки.

## Вычислительный модуль

Для явной привязки HTTPS hostname к назначенному IP provider добавьте `deployment/compose.compute-client.hosts.yml` последним после всех остальных overlays и заполните `AELEV_DSS_MODEL_DNS_NAME` / `AELEV_DSS_MODEL_NODE_ADDRESS` в ignored env своей инкарнации. URL, опубликованный порт, mapping и `dns_names` запроса provider SVID должны соответствовать одному placement; [порядок и проверки](deployment/README.md#явный-ip-маршрут-провайдера). TLS, policy, admission и пауза очереди сохраняются. Без выбора файла новые inputs не нужны.

[model-selection.json](model-selection.json) по [ADR-0012](../../../docs/adr/20261109-0012-opaque-compute-providers.md) закрепляет только task `SENSOR_SURFACE`, обязательную возможность `INFERENCE` и отсутствие допущенного выпуска. Семейство, model ID, движок, веса, prompts и provider credentials принадлежат непрозрачному поставщику и не входят в DRP. Пока точный immutable image не поставлен, не испытан и не допущен, обработка остаётся недоступной.

Основной сервис получает только точный HTTPS endpoint и ожидаемый владельческий `release_digest`. Provider endpoint и model configuration существуют только внутри готового black-box image; DRP Compose монтирует один generic read-only secret-файл, не знает и не передаёт значение ключа через environment. Укажите точный `name@sha256:...`, отдельный secret-файл этого provider, выполните `doctor`, `prepare` и `start` через [единый station entry](compute-runtime/README.md), затем следуйте [руководству защищённого подключения](deployment/README.md). Файлы серверной identity называются `server.crt`, `server.key`, `client-ca.crt`; основной runtime получает отдельные `client.crt`, `client.key`, `ca.crt`. Station не выполняет `RESUME` и не подменяет admission.

Для смены непрозрачного выпуска сначала выполните `PAUSE` в карточке очереди и дождитесь нулевого числа активных заданий. Затем остановите прежний модуль командой `stop`, одной ревизией измените exact image, `release_digest` и endpoint в конфигурациях станции и основного сервиса, выполните `doctor`, `prepare`, `start`, убедитесь в `READY` и только после этого отдельно вручную выполните `RESUME`. Не очищайте PostgreSQL и очередь. Основной runtime использует отдельные ограниченные таймауты статуса и inference; их значения являются транспортной политикой сервиса, а не выбором модели или провайдера. Ошибка, timeout или исчерпание квоты не выбирают другой поставщик автоматически; неоднозначный timeout становится операторским `REVIEW`, а не скрытым повтором.

До готовности модуля `/model/status` показывает `NOT_CONFIGURED`, `UNREACHABLE`, `STOPPED` или иной подтверждённый blocker, общий статус вычислительной модели — «Недоступен», управление worker недоступно. Это не отказ API, Kafka consumer или PostgreSQL и не причина терять входящие домены.

## Process Control

После того как `/model/status` подтверждает `READY`, включите обработку кнопкой в карточке входящей очереди. UI передаёт `RESUME` с текущей редакцией; backend атомарно увеличивает редакцию и сохраняет actor/rationale в `deep_process_command`. Конфликт редакции требует обновить снимок, а не повторять старую команду. Кнопка управляет только worker и не запускает вычислительный модуль.

Остановка обработки выполняется `PAUSE` тем же способом. Consumer и outbox не ставятся на паузу этой командой: вход продолжает сохраняться, а уже зафиксированные публикации доставляются. Перезапуск контейнера не меняет желаемое состояние worker, потому что оно хранится в PostgreSQL.

## Данные и доставка

Consumer фиксирует Kafka offset только после записи точного входного конверта в inbox либо карантин. Повтор тех же байтов не создаёт второе задание. Worker исследует только один origin через Public Egress Gateway, соблюдает `robots.txt`, предел восьми документов, глубину 1 и 131072 байта на документ. Положительный пакет и outbox создаются одной SQL-транзакцией; outbox отмечает доставку после Kafka ACK. Получатель обязан дедуплицировать возможный точный повтор по CloudEvent `id`.

Во входящей очереди одна кнопка «Решение оператора» открывает модальную форму точного admission; выбор положительного или отрицательного исхода выполняется внутри формы. При положительном решении оператор подтверждает полезность и может указать известные same-origin URL и свободные уточнения. Поток сохраняет их как версионированную директиву, переводит задание в ожидание модельного обогащения и не создаёт пакет до подтверждённого модельного результата. При отрицательном решении пакет не создаётся. Если задание изменилось, UI сообщает конфликт редакции и требует обновить снимок.

Для временной проверки формы оператор установки может перечислить точные текущие `job_id` в `AELEV_DSS_OPERATOR_DRY_RUN_JOB_IDS`. UI обозначает такую форму как тестовую, а backend выполняет полную валидацию без записи решения, пакета, аудита или статистики. После завершения проверки очистите переменную и пересоздайте только API; поскольку состояние задания не менялось, восстановление данных не требуется.

Положительное решение оператора подтверждает полезность admission и сохраняет директиву модели: известные точные адреса и обычные текстовые уточнения. Эти адреса не становятся окончательной истиной и не публикуются как готовый пакет. После включения модели задание ожидает обогащения: модель проверяет доступные URL, добавляет найденные места и доказательства либо возвращает понятную причину невозможности завершить исследование. Только после этого возникает итоговый пакет.

В описании обычной короткой фразой укажите, что известно оператору и на что модели следует обратить внимание. Тип места оператор не выбирает: форма передаёт модели только адрес и пояснение. URL с другой схемой, hostname, поддоменом или портом отклоняется; UI показывает понятную причину.

Удалять PostgreSQL volume для повторного чтения Kafka запрещено. Резервное копирование должно охватывать полный owner-local PostgreSQL и собственные журналы status/telemetry; topic не заменяет Process Control, карантин, решения и состояние outbox.

## Проверки исходников

Из каталога сервиса выполните:

```sh
poetry run ruff format --check src tests alembic
poetry run ruff check src tests alembic
poetry run pyright
poetry run pytest
docker compose --env-file .env --profile ui config --quiet
cd ui && npm test && npm run build
```

Из корня репозитория дополнительно выполните `python3 shared/contracts/build_catalog.py` и `python3 shared/contracts/tests/validate_contracts.py`. Эти проверки подтверждают схему и код, но не заменяют реальный допуск качества вычислительного выпуска и длительное восстановительное испытание.
