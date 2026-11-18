# SQL-клиенты Research Management — 18 ноября 2026

В полном каталоге больше не требуются две одиночные PostgreSQL management quickstart. PMS и Discovery Scope получили клиентский профиль существующего HA-кластера: файловый multi-host DSN, `verify-full`, `target_session_attrs=read-write`, собственная database/user и отдельная подготовка четырёх credentials-файлов инкарнации. Кластерные серверы, quorum и fencing остаются в Platform Infrastructure. Это компонентное доказательство SQL-клиентов, а не production admission всей платформы.

## Предварительная сверка и совместимость

Проверены история DRP и прежнего AELEV, owner/group Compose, клиентская конфигурация, ADR-0098/0104/0015 и история генератора каталога. Серверный TLS и HA уже реализованы инфраструктурой. Первоначальное отнесение owner-local серверов к полному профилю оказалось неверным; scope исправлен до коммита, серверные рецепты оставлены только в `test/`. Исходные диагностические прогоны сохранены отдельно. Не создавался второй production SQL-контур и не менялись прежние runtime endpoints.

В генераторе каталога ранее отсутствовало различение quickstart и полного состава. Новая явная owner label `io.aelev.deployment.scope: quickstart` исключает только обозначенные совместимые роли; неизменённые runtime-роли остаются обязательными. Конфликтующие/неизвестные scopes, исключение opaque/node и пустой полный каталог отклоняются. Source hashes сохраняют в том числе Compose исключённых ролей. Схема каталога 1 и runtime validator совместимы; новый DRP-каталог содержит 48 runtime и 38 operations.

Прежние host/port/URL настройки и management quickstart сохранены. Полный SQL-рецепт выбирает файл DSN явно, отключает quickstart-БД по умолчанию и сбрасывает локальные `depends_on` SQL-ролей: их порядок задаёт workflow. Ошибочный файл не подменяется Docker alias или legacy endpoint. Подготовка UID `10001` повторяет прежний Deep-подход: exclusive creation, проверка ключевой пары, immutable bindings URI/CA/key, flush/fsync файлов и сохранение установленного renewed leaf. Частичный/чужой том не восстанавливается молча. Каждой инкарнации требуются собственные credentials/project/native volume.

## Выполненные проверки

[Машинный отчёт](research-sql-clients-20261118.json) скопирован побайтно из финального прогона. SHA-256: `93c7c46e2ac77f3018484d31a5017d454f2dd6ddac3705330508db664fafc9d5`. Hashes всех перечисленных owner-файлов и квалификатора проверены относительно текущего worktree; hash квалификатора — `00509635896def22249c635191ab49e1ee37b2c78b1abe7d9bfdac4e2350f7d3`.

Настоящий native ARM64 прогон прошёл 32 сценария, по 16 на владельца, за 214.131 секунды. Проверены SQL через опубликованный порт из отдельного bridge, UID `10001`, обновлённый leaf и повтор подготовки без отката, отказы plaintext/отсутствующего/чужого сертификата/неверного CN/hostname/CA/пароля, multi-port fallback libpq, отказ read-only узла и сохранение тестовых данных после пересоздания контейнера. Причина CN mismatch подтверждена серверным журналом, а не только общим сообщением клиента.

Текущие `database_url()` обоих владельцев сделали настоящие SQL-запросы с файловым трёхадресным DSN, своим native credential volume и проверкой hostname. Использованы существующие owner images с текущими исходниками read-only; проверены Python 3.13.7, SQLAlchemy 2.0.43 и psycopg 3.2.9. Это не сборка/допуск нового release image. При переносе из Docker Desktop index ID в тестовый Engine config ID сверены полностью одинаковые Config/RootFS layers; исходные образы не изменены.

Нативные сервисные suite на Python 3.13.7: Scope 53 passed; PMS 74 passed, 13 skipped. Пропуски opt-in SQL suite не объявлены выполненными. Стандартный `tools/run_ci_suite.py:run` обеспечивает PYTHONPATH дочерних процессов. DRP tools: 166 passed в закреплённом Linux. SDK tools: 258 passed с PyYAML 6.0.3 на нативной Linux `/tmp`; первый прогон через host bind не подтвердил два lock-теста и сохранён отдельно. Неподтверждённая семантика host-mounted locks не заменяет требование надёжной локальной FS узла. SAST/типы/ссылки/архитектурные проверки учитываются отдельно от native SQL.

## Область и пределы

Тестовые SQL-серверы — TLS-фикстура, не HA-приёмка. Multi-host fallback и read-write selection не доказывают replication/fencing; прежняя полная инфраструктурная qualification принадлежит exact source `2d597d875cc868dfd3adee91dcaf9a177a2e96d8`. Новая метадата генератора не переименовывает тот source и не даёт новому инфраструктурному выпуску прежний whole-source PASS.

Финальный SQL-прогон вернул исходные containers/volumes/networks и набор образов своего изолированного Engine. Два отдельно импортированных owner image удалены контроллером с проверкой прежних 57 images; осталось 0 containers, 0 volumes и 3 стандартные networks. Собственный тестовый Engine остановлен, watchdog завершён. Рабочие установки, очереди и их pause state не менялись. Канонический `RESUME`, вызовы OpenAI, публикация и remote CI не выполнялись.

Открыты полный installer workflow шести владельцев с настоящим HA provisioning/migrations, lifecycle/issuer admission, очередями, UI/метриками и небольшим реальным зонным E2E, а также применимые release/restore/soak gates. Физический multi-host proof остаётся TODO-MVP по прежнему решению владельца. Компонентный SQL PASS не закрывает эти пункты.

## Основания и прогноз

Применены [ADR-0098](../adr/20261009-0098-clustered-infrastructure-postgresql.md), [владельческие Compose-рецепты](../adr/20261010-0104-owner-contained-compose-recipes.md) и [независимое размещение](../adr/20261113-0015-independent-component-placement.md). Сверка исправила scope одиночных серверов, сохранив архитектуру инфраструктурного HA и собственность функциональных данных.

Официальные алгоритмы и интерфейсы: [libpq multi-host/writer selection](https://www.postgresql.org/docs/17/libpq-connect.html#LIBPQ-MULTIPLE-HOSTS), [SQLAlchemy fallback hosts](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#specifying-multiple-fallback-hosts), [TLS/hostname libpq](https://www.postgresql.org/docs/17/libpq-ssl.html), [серверный clientcert/CN](https://www.postgresql.org/docs/17/ssl-tcp.html), [причины auth failure в PostgreSQL 17.6](https://github.com/postgres/postgres/blob/REL_17_6/src/backend/libpq/auth.c), [Python key-pair validation](https://docs.python.org/3.13/library/ssl.html#ssl.SSLContext.load_cert_chain), [fsync](https://docs.python.org/3.13/library/os.html#os.fsync), [Compose merge/reset](https://docs.docker.com/reference/compose-file/merge/) и [labels](https://docs.docker.com/reference/compose-file/services/#labels). Политика исключения quickstart и immutable bootstrap bindings — решения продукта; документация компонентов не утверждается их автором.

До изменений объявлены 15–20 минут сверки, затем 90–120 минут SQL-блока; после выявленного противоречия отдельно объявлены 60–90 минут корректировки, включая 15–25 минут генератора. Финальная сверка/фиксация оценена в 10–15 минут. Оценки не обозначают production admission и не сбрасывают суточный review deadline 19 ноября, 11:42:27 UTC.
