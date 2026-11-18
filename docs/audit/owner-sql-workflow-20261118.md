# Общий установщик: сборка и SQL-фаза шести владельцев

Компонентная проверка завершилась `PASS` за **268.991 секунды**: [точный результат](owner-sql-workflow-20261118.json), [source/image bindings и независимые сверки](owner-sql-workflow-bindings-20261118.json). SHA-256 исходного результата — `35824f1ef19d1c29de976c91b8a4fc09d22dbb12c2f293338b74b51624ce2a8f`.

Подтверждены шесть native builds и их replay, 12 private workspaces, 16 canonical SQL tasks и их replay, неизменность версий SQL roles и 16 target receipts после apply. Все шесть heads независимо совпали с ранее проверенными source heads. Свежие owner workspace observations выполнены для всех 12 конфигураций; намеренный target env drift отклонён с `PLATFORM_WORKFLOW_PREPARATION_FAILED` при read-only planning, до задачи.

`status` SQL-only плана содержит **0 runtime steps**: он по контракту пропускает завершённые одноразовые задачи и не выдаётся за свежую проверку процессов. Сценарий отдельно вызывает существующий workspace status API; это уточнение проверочного инструмента не меняет общий SDK.

Native Linux/Python 3.13.7: infrastructure tools — **262**, PostgreSQL configuration — **11**, DRP tools — **170**, PMS runtime/observability — **15 passed**. PMS regression воспроизведена старым образом; новый образ прошёл без source overlay. Bandit 1.8.6 проверил 185/473 файлов без расширения baseline; style/types, ссылки, JSON, secrets и архитектурная traceability прошли.

Cleanup восстановил 0 containers, 0 volumes и 3 стандартные networks выделенного Engine. Девять private fixture directories удалены только после вывоза доказательств. Собственный Engine и watchdog остановлены; source/image cache сохранён для следующего этапа. Внешняя сверка подтвердила прежние image/name/running/paused/StartedAt всех **159 остальных контейнеров**; новых временных контейнеров не осталось.

Проверка ограничена native backend builds, подготовкой приватных конфигураций и canonical SQL tasks через действующие platform/owner SDK. Прежний [HA-прогон](research-ha-migrations-20261118.md) уже проверил миграции, изоляцию и переключение ведущего прямыми вызовами; новый сценарий проверяет именно общий workflow и его target receipts. Полный runtime, Kafka, UI, метрики, provider admission и production-ready из этого результата не следуют.

## История и совместный scope

- Истории PostgreSQL provisioning в Infra и исходном AELEV проверены до изменения: прежние quickstart-команды передавали resource selectors через ручной `run -e`, а общий SDK намеренно не разрешает такие аргументы. MinIO уже передаёт свои selectors; его код сохранён.
- История owner catalog не содержит companion-file declaration. PMS/Scope preparers определены в частичных overlays; overlay отдельно не рендерится, base плюс overlay рендерится. Для Docker-fencer требуется та же явная пара. Каталог не получает все owner files автоматически; в частности, динамический wrapper Advance не разрешается вместо статического `compose.source.yml`.
- В двух поколениях owner-compose (`ecbb701`, `7586370`) read-only render/config hash не включали profiles. Настоящий task воспроизвёл сначала отсутствие service, затем disabled service при вычислении hash. Wildcard добавлен только к этим двум read-only операциям. Task/start сохраняют выбранный service, `--no-deps`, immutable image и запрет произвольных command/env/entrypoint.
- Финальная стадия Dockerfile Scope была без имени; `AS runtime` добавляет необходимый target без изменения base digest и инструкций.
- Истории PMS runtime в DRP (`6ea3136`) и полном AELEV (`98e6d00`) не содержат отделения `migrate` от telemetry initialization. Нативный canonical task остановился на `PMS_TELEMETRY_CREDENTIAL_MISSING`; прежний прямой Alembic smoke этого пути не проверял. Только `migrate` перемещён перед telemetry setup, по действующему образцу Advance. SQL TLS, release check и проверки telemetry рабочих ролей сохраняются.
- После успешной canonical миграции PMS задача Scope остановилась на ненужной external Kafka network. Проверка всех шести моделей обнаружила ту же зависимость у Deep и лишние data/telemetry сети у PMS. Истории SQL overlays (`fe8b544`, `8055dbd`) проверены; прежних network resets нет. Только сети трёх migrators ограничены SQL; реальная Compose regression сначала воспроизвела все три случая. Сравнение полных моделей подтвердило неизменность остальных полей и 38 соседних сервисов.

Resource/database/role names остаются в DRP. Инфраструктура знает только общие selectors, owner metadata и SDK contracts. Schema каталогов и definitions сохраняется; состав — 94 инфраструктурные и 86 исследовательских ролей. Canonical storage, доменный Kafka transport, маршрутизируемые endpoints, stack, Process Control и существующие установки этим блоком не меняются. В квалификации клиенты обращаются к трём опубликованным SQL ports с `verify-full`/`target_session_attrs=read-write`; общая с сервером Docker DNS-сеть не является условием подключения клиента.

## Официальные основания и объявленный прогноз

| Изменение или процедура | Документация компонента | Прогноз до выполнения |
|---|---|---|
| Передача двух resource selectors в provisioner; password остаётся private file | [Compose environment](https://docs.docker.com/reference/compose-file/services/#environment), [interpolation](https://docs.docker.com/reference/compose-file/interpolation/) | 15–20 минут |
| Явные companion recipes с manifest hashes | [Compose merge](https://docs.docker.com/reference/compose-file/merge/), [labels](https://docs.docker.com/reference/compose-file/services/#labels) | 15–25 минут |
| Profiles при read-only render и service hash | [Profiles и явный target](https://docs.docker.com/compose/how-tos/profiles/), [`compose config`](https://docs.docker.com/reference/cli/docker/compose/config/) | 15–20 минут |
| Именованная финальная стадия Scope | [Docker named stages/target](https://docs.docker.com/build/building/multi-stage/#name-your-build-stages) | 5–10 минут |
| SQL-only lifecycle PMS `migrate` | [Alembic command API](https://alembic.sqlalchemy.org/en/latest/api/commands.html#alembic.command.upgrade) | 10–15 минут, затем 10–15 на native build/SQL repeat |
| Удаление Kafka/data/telemetry network dependency только у SQL migrators | [Compose merge/replace](https://docs.docker.com/reference/compose-file/merge/), [service networks](https://docs.docker.com/reference/compose-file/services/#networks) | 15–20 минут с полным повтором |
| Три опубликованных SQL endpoints и отдельные клиентские identities | [libpq multiple hosts](https://www.postgresql.org/docs/17/libpq-connect.html#LIBPQ-MULTIPLE-HOSTS), [TLS/permissions](https://www.postgresql.org/docs/17/libpq-ssl.html) | 45–60 минут на SQL-фазу |
| Повтор прежних UUID и обнаружение workspace drift | [UUIDv5](https://docs.python.org/3.13/library/uuid.html#uuid.uuid5), [side-effect retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) | 20–30 минут |
| Воспроизводимая procedure и cleanup с anonymous volume provenance | [Docker volume lifecycle](https://docs.docker.com/engine/storage/volumes/#named-and-anonymous-volumes) | 15–20 минут; уточнение fixture paths и SAST — около 10 минут |

Документы задают возможности компонентов. Owner recipe allowlist, SQL-only lifecycle, replay policy и запрет удаления непроверенных ресурсов — локальные политики AELEV. Они не выдаются за обязательные алгоритмы Docker/Alembic. Перенос PMS `migrate` не отключает telemetry API/consumers или гарантии ADR-0099/0100.

## Воспроизведение

[Процедура](../../tools/qualify_research_sql_workflow.py) запускается root-оператором Python 3.13.7 в отдельном native Linux Engine. Root нужен оператору/Docker socket и закрытой конфигурации; прикладные images используют UID 10001. Base/Advance читают root-owned SQL key mode 0640 через объявленную supplementary group — разрешённый libpq вариант; остальные четыре владельца применяют собственные identity-preparer tasks в native volumes.

```sh
python tools/qualify_research_sql_workflow.py \
  --root /explicit/immutable/research-source \
  --infrastructure-source /explicit/immutable/infrastructure-source \
  --client-images /private/six-owner-image-ids.json \
  --postgresql-image sha256:EXACT_NATIVE_IMAGE_ID \
  --expected-engine-id EXACT_DISPOSABLE_ENGINE_ID \
  --docker-config /private/docker-config \
  --evidence /run/private-owner-sql-evidence
```

Source/evidence paths должны быть доступны выбранному daemon. Evidence размещается на нативной Linux FS вне source roots. Указанные image IDs проверяются как native до task execution; output/raw commands/ключи остаются приватными. Пустой daemon обязателен; создаются только собственные тестовые PKI, БД и сети. Перед стартом проверяются bind sources всех 16 tasks.

В workflow входят шесть database provisioners, четыре существующих SQL identity preparers и шесть canonical migrators; у каждого владельца собственные workspace/project/configuration reference. Операции используют существующие `compile_plan`, `run_plan`, `owner_prepare`, `owner_compose` и durable node journal. Разрешение всех recipes, private input hashes и image pins проверяет SDK, а не permissive test replacement.

Для SQL-фазы bounded Context содержит `mode=qualification`, `instances=[]`, `lock.sources=[]`: source release admission и runtime coverage явно отсутствуют. Обычный root installer CLI продолжает требовать выпущенный подписанный SDK; опубликованный Infra 1.1.7 этих новых helpers ещё не содержит. Ни admission records, ни CANDIDATE releases не подделываются. Физические разные компьютеры остаются TODO-MVP по решению владельца; независимое размещение сохраняется обязательным.

Сценарий проверяет apply/replay, версии SQL roles, fresh status и отказ на намеренном workspace drift. Cleanup сначала проверяет всю опись; anonymous volume требует provenance из mount собственного нового контейнера. Только затем удаляются новые containers/volumes/networks. Чужой ресурс запрещает любые удаления. Ошибки и предыдущие попытки сохраняются отдельно; failed UUID не заменяется ради слепого повторения эффекта. Новый прогон означает новую пустую fixture.

Следующая интеграционная область — оставшиеся полномочия и конфигурации runtime-ролей, Kafka и малая реальная зона с действующей политикой, затем UI/метрики/OpenAPI и применимые recovery/soak gates. OpenAI, canonical queues, `RESUME`, push, publication и remote CI в SQL-квалификации не используются. Суточный review deadline сохраняется: 19 ноября, 11:42:27 UTC.
