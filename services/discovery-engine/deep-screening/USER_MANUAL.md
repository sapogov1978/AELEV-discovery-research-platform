# Deep Screening: запуск и управление

## Текущее состояние

По [ADR-0157](../../../docs/adr/20261026-0157-deep-screening-clean-start.md) Deep Screening не наследует код, данные, сообщения или конфигурацию прежнего эксперимента. [ADR-0158](../../../docs/adr/20261026-0158-deep-screening-sensor-surface.md) определяет результат, а [ADR-0168](../../../docs/adr/20261028-0168-deep-screening-durable-sensor-surface-pipeline.md) — точные Kafka-контракты, owner-local PostgreSQL, inbox/карантин, ограждённый worker, Process Control и outbox. API/UI, приём и доставка доступны независимо от вычислительного модуля; при незапущенной модели предметная обработка честно имеет состояние `UNAVAILABLE`.

При повторном подключении уже существующих владельческих томов задайте `AELEV_DSS_EXISTING_VOLUMES_EXTERNAL=true`: Compose использует прежние database/status/telemetry volumes по тем же физическим именам и не создаёт замену. Значение по умолчанию `false` предназначено только для новой установки.

## Подготовка

Скопируйте `.env.example` в локальный `.env` без изменения постоянного `AELEV_DSS_PRESENTATION_UI_MODULE_ID`. Создайте отдельный случайный пароль PostgreSQL в `secrets/database/password`, доставьте удостоверения издателя состояния в `secrets/status`, отправителя метрик в `secrets/telemetry/sender`, рабочего Kafka-клиента в `secrets/kafka`, административной Kafka-задачи в `secrets/kafka-admin` и egress-клиента worker в объявленный каталог gateway. Эти материалы принадлежат Deep Screening; использовать identity Advance, Base или инфраструктуры запрещено, секреты не добавляются в Git. Для локального PLAINTEXT-брокера каталоги Kafka остаются пустыми, но не заменяются фиктивными ключами.

Перед первым запуском публикации подготовьте исторические v2 и текущие v3 topics командами `docker compose --env-file .env --profile provisioning build deep-screening-topic-provisioner` и `docker compose --env-file .env --profile provisioning run --rm --no-deps deep-screening-topic-provisioner`. В защищённой среде задача использует отдельное административное mTLS-удостоверение; рабочие consumer и outbox не получают прав Create/Alter/Delete. PLAINTEXT допускается только при `AELEV_DSS_ENVIRONMENT=local`.

Однократно подготовьте owner-local состояние издателей:

```sh
docker compose --env-file .env --profile provision run --rm deep-screening-status-provision
docker compose --env-file .env --profile provision run --rm deep-screening-telemetry-data-init
```

Запустите сервис:

```sh
docker compose --env-file .env --profile ui up -d --build
```

PostgreSQL становится healthy, одноразовый migrator доводит owner-local БД до `20261029_0005`, после чего запускаются consumer, worker, outbox, API, UI и издатели. Непустая чужая БД и несовпавшая identity закрыто останавливают запуск. Worker начинает с желаемым состоянием `PAUSED`; consumer продолжает устойчиво принимать события Advance и Области исследования, а outbox доставляет уже сохранённые публикации.

Самостоятельный UI доступен на `http://127.0.0.1:18086`, API и исходные Prometheus-метрики — на `http://127.0.0.1:18186`. Собственный status publisher инъектирует функциональный раздел и составное состояние в Platform UI и публикует максимальный `navigation_order`, чтобы кнопка «Глубокий скрининг» располагалась последней. Собственный telemetry sender собирает только API Deep Screening, сохраняет журнал в `deep-screening-telemetry-data` и передаёт серии с `owner_id=deep-screening` центральному delivery.

## Вычислительный модуль

[model-selection.json](model-selection.json) по [ADR-0178](../../../docs/adr/20261029-0178-quality-first-heavyweight-model-cohort.md) закрепляет семейство `Qwen3.8-Max`, а [ADR-0179](../../../docs/adr/20261029-0179-deep-screening-explicit-compute-modes.md) — два явных режима. `LOCAL_RELEASE` требует отдельный точный выпуск с `INFERENCE`/`LORA_ADAPTER`. `REMOTE_PILOT` требует отдельный точный образ владельческого шлюза с `INFERENCE`/`REMOTE_PILOT`, закрепляет `qwen3.8-max-0902`, `xhigh`, один одновременный вызов и допускает только общедоступный материал. Семейство или model ID не заменяют immutable image и `release_digest`; пока образ выбранного режима не поставлен и не испытан, обработка остаётся недоступной.

Для обоих режимов основной сервис получает только `AELEV_DSS_COMPUTE_MODE`, точный HTTPS endpoint и тот же владельческий `release_digest`. Provider endpoint и API key существуют только внутри вычислительного модуля. Для `REMOTE_PILOT` сначала соберите и проверьте [владельческий шлюз](compute-module/remote-pilot/README.md), опубликуйте его как immutable image и закрепите manifest digest. Положите ключ в закрытый обычный файл `api-key` каталога `AELEV_DSS_REMOTE_PROVIDER_SECRET_ROOT`, задайте точный региональный `AELEV_DSS_REMOTE_PROVIDER_BASE_URL`, запишите в `AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID` один точный SPIFFE URI SAN клиентского сертификата основного runtime и не записывайте ключ в `.env`. Выполните `doctor`, `prepare` и `start` через [единый station entry](compute-runtime/README.md), затем следуйте [руководству защищённого подключения](deployment/README.md). Файлы серверной identity называются `server.crt`, `server.key`, `client-ca.crt`; основной runtime получает отдельные `client.crt`, `client.key`, `ca.crt`. Доверенная цепочка без совпадения exact SPIFFE identity не даёт права вызова.

Для смены режима сначала выполните `PAUSE` в карточке очереди и дождитесь нулевого числа активных заданий. Затем остановите прежний модуль командой `stop`, одной ревизией измените `AELEV_DSS_COMPUTE_MODE`, exact image, `release_digest` и endpoint в конфигурациях станции и основного сервиса, выполните `doctor`, `prepare`, `start`, убедитесь в `READY` и только после этого вручную выполните `RESUME`. Не очищайте PostgreSQL и очередь. Основной runtime использует короткий `AELEV_DSS_MODEL_TIMEOUT_SECONDS` для статуса и отдельный `AELEV_DSS_MODEL_INFERENCE_TIMEOUT_SECONDS` для долгого inference; рекомендуемые значения удалённого пилота — 5 и 150 секунд. Ошибка, timeout или исчерпание квоты не переключают режим автоматически; неоднозначный timeout становится операторским `REVIEW`, а не скрытым повтором.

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
