# Общий установщик: Kafka-фаза шести владельцев

Компонентный native ARM64 прогон завершился `PASS` за **171.096 с**: [исходный результат](owner-kafka-workflow-20261119.json), [точные source/image bindings и независимые сверки](owner-kafka-workflow-bindings-20261119.json). SHA-256 исходного JSON — `6d692a26d77b9e9f6cf226795421a23dbe55f7dd7977d05321a41a05109e7ba9`. Это ограниченный результат пункта 1 [текущей цели](production-ready-goal-20261119.md), без source release admission, полного inventory/runtime, прикладного E2E или подтверждения production-площадки.

## Проверенный результат

- Broker подготовлен и запущен через действующий public owner workflow с `kafka/compose.yml` + `compose.network.yml`; образ и профиль взяты из Infra `9ae915f`. Шесть клиентов обращались к published/advertised адресу из шести отдельных bridge networks, без общей с брокером Docker DNS-сети.
- Шесть canonical topic-provisioners и две offline identity-задачи PMS выполнились через прежние `compile_plan`, `run_plan`, owner-prepare/owner-compose и target journal. Подготовлено шесть отдельных application workspaces. Python package bytes всех шести существующих native images независимо совпали с соответствующими source packages; исходники приложения поверх образа не монтировались. PMS bootstrap поставляется через объявленный manifest-bound Compose config.
- Создан и проверен **21 topic** из исполняемых owner declarations, включая три уже предусмотренных Base технических delivery topics. Бизнес-код подготовки topics не переписывался; инфраструктура не получила прикладной каталог ресурсов.
- Повтор сохранил topic IDs/configuration, bytes/mtime **восьми task receipts** и всех **35 прежних receipts**. **16 новых read-only observations** допустимы по контракту, новые task/runtime effect receipts запрещены. Свежий status проверен для шести workspaces; намеренный env drift отклонён до новой задачи.
- Для каждого владельца выданы отдельные временные admin/runtime certificates. Admin имеет Create/Describe/DescribeConfigs только объявленных topics; runtime не имеет Create. Все **12** попыток создать посторонний topic вернули именно Kafka `TOPIC_AUTHORIZATION_FAILED` (`29`), а не timeout/TLS error. После отрицательных cases полный набор topics и его параметры совпали.
- Cleanup проверил всю новую опись до первого удаления и вернул исходные containers/volumes/networks/images. Canonical queues, Process Control и OpenAI не использовались. Private certificates, command output, requests и receipts остаются вне Git.

После экспорта evidence удалены три закрытых native fixture roots. Выделенный Engine остановлен, watchdog завершён; внутри осталось 0 containers, 0 volumes и только bridge/host/none networks. Свежая внешняя сверка сохранила Image, Name, Running, Paused и StartedAt всех **159 остальных контейнеров**, исходный набор IDs совпал. Общий Docker не перезапускался, prune не выполнялся; source/image cache сохранён для следующих проверок. Сводка и hashes тестовых исходников включены в bindings.

## История, конфликты и выбранный подход

До реализации проверены CHANGELOG и Git history текущего DRP, инфраструктуры и исходного AELEV: `db06e6f`, `024d600`, `d080c33`, `3792fcd`, `9ae915f`, `dfc9ac4`. Шесть provisioners, private-file delivery, durable executor и broker TLS уже существовали. Новый блок соединяет их и проверяет права, не создавая вторую реализацию этих механизмов.

Вариант 1 с прямыми operator-owned files оказался несовместим с nonroot UID `10001`. Пять native OS cases воспроизвели: PMS не читает root-owned `0600` даже с supplementary group; Scope/Deep читают root-owned `0640` только с объявленной группой. Вариант 2 применил существующий SQL handoff pattern PMS: раздельные offline admin/runtime preparers, локальные volumes UID `10001`, `0700/0600` и read-only runtime mounts. Scope/Deep подключили собственную `SECRET_GID`; SDK permissions и строгие private-key проверки PMS сохранены.

Первый общий trial выполнил обе identity-задачи, затем воспроизвёл invalid зависимость unprofiled runtime от выключенного `provision`. Вариант 3 оставил порядок в явном workflow DAG, как в SQL-фазе, и убрал только новые автоматические `depends_on`. Полная модель без wildcard profiles теперь валидна. Этот подход выбран и прошёл native проверку; четвёртой смены архитектуры не потребовалось.

Следующий trial выполнил все восемь задач и topic replay, но ошибочная проверка инструмента потребовала неизменности всего набора receipts, включая разрешённые fresh read-only UUID. Исправлен только qualifier: прежние receipts остаются неизменными, новые effect receipts запрещены, число task receipts точное. SDK replay не менялся. Оба исходных FAIL и их успешный cleanup сохранены отдельно, не переименованы в PASS.

## Совместимость и проверки

Сравнение полных resolved Compose models подтвердило сохранность 25 соседних моделей, только добавление `group_add` в семи ролях Scope и четырёх Deep, неизменность base PMS и совместимость SQL + Kafka overlays. В четырёх Kafka-ролях PMS разрешены только env paths, secrets и mounts своей identity; SQL/telemetry mounts сохраняются. Admin/runtime не монтируют identity друг друга. Две новые операции не являются постоянными сервисами: catalog сохраняет прежние **48 runtime IDs**, opaque flags и kinds и содержит теперь **40 operations**. Base quickstart, canonical volumes, endpoints, Kafka schemas и принятого стека блок не меняет.

Native Linux/Python 3.13.7: **174 tools tests** (включая четыре cleanup safety cases) и **13 PMS identity tests** passed. Проверены private modes/ownership, repeat bytes/metadata, сохранение обновлённого leaf, отказ на чужие purpose/CA/key, partial/foreign state, links, испорченную pair и permission drift. Ruff, Pyright, Black, Markdown links, JSON и secret scan проходят. Bandit **1.8.6**, **475** файлов — без расширения baseline.

| Решение/действие | Официальное основание | Внутренний контракт | Прогноз до реализации |
|---|---|---|---|
| Native owner workflow и раздельные broker/client networks | [Kafka SSL/PEM](https://kafka.apache.org/39/security/encryption-and-authentication-using-ssl/), [librdkafka configuration](https://docs.confluent.io/platform/current/clients/librdkafka/html/md_CONFIGURATION.html) | [Workflow API](../api/platform-workflow.md), [network broker proof](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/9ae915f22f8da12d0146fa05747d0efd439ea14f/kafka/test/network-profile-result-20261118.md) | 60–90 минут |
| Offline PMS handoff с закрытыми ключами | [File-backed Compose secrets](https://docs.docker.com/reference/compose-file/services/#secrets), [Python ownership](https://docs.python.org/3.13/library/os.html#os.chown) | [PMS SPEC](../../services/research-management/policy-management/SPEC.md#подготовка-kafka-identity), прежний SQL bootstrap | Дополнительно 30–45 минут |
| Собственная supplementary group Scope/Deep | [Compose group_add](https://docs.docker.com/reference/compose-file/services/#group_add) | [Scope SPEC](../../services/research-management/discovery-scope/SPEC.md), [Deep SPEC](../../services/discovery-engine/deep-screening/SPEC.md) | В составе handoff блока |
| Явный DAG без cross-profile dependency | [Compose profile dependencies](https://docs.docker.com/compose/how-tos/profiles/#auto-starting-profiles-and-dependency-resolution) | [Workflow API](../api/platform-workflow.md) | 10–15 минут с native repeat |
| Scoped Create и отказ runtime/foreign operation | [Kafka principals/ACL](https://kafka.apache.org/39/security/authorization-and-acls/) | Owner topic declarations и отдельные credentials | В составе native блока |

Owner/purpose binding, запрет ремонта частичного volume, immutable receipt policy и точные source/image checks — правила продукта, не требования Apache/Docker. PKI выдаётся только в изолированной fixture; permanent SPIRE/issuer admission, rotation/revoke deployment и actual telemetry delivery этим прогоном не проверены. Обязательные telemetry inputs задач подготовлены отдельно, но telemetry sender не запускался. Проверка read/write domain consumers, качество моделей и малая реальная зона остаются следующими областями общей цели.

## Воспроизведение

[Qualifier](../../tools/qualify_research_kafka_workflow.py) использует root-оператора Python 3.13.7, пустой disposable native Linux Engine, шесть заранее проверенных owner image IDs и прежний native Kafka image. Sources и private native evidence должны быть доступны выбранному daemon по тем же абсолютным путям. Ни соседи AELEV, ни production secret roots не используются.

```sh
python tools/qualify_research_kafka_workflow.py \
  --root /explicit/frozen/research-source \
  --infrastructure-source /explicit/frozen/infrastructure-source \
  --client-images /private/six-owner-image-ids.json \
  --broker-image sha256:EXACT_NATIVE_IMAGE_ID \
  --expected-engine-id EXACT_DISPOSABLE_ENGINE_ID \
  --docker-config /private/docker-config \
  --evidence /run/private-owner-kafka-evidence
```

Источники закреплены base commits и hashes фактически квалифицированных файлов; последующие docs/graph changes не выдаются за новый runtime proof. `lock.sources=[]` и qualification Context явно не выполняют общий release preflight. Root production CLI сохраняет обязательный signed-release admission; lock инфраструктуры не обновлялся ради обхода этой проверки. Физические разные компьютеры остаются в [TODO-MVP](../../TODO-MVP.md). Все шесть верхнеуровневых результатов цели остаются открытыми до полной соответствующей приёмки.
