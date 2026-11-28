# Deep: снятие общего лимита страниц — проверка Source

Дата: 2026-11-27. Основание: [DRP-ADR-0018](../adr/20261126-0018-incremental-deep-research.md).
Эта запись подтверждает Source, совместимость native-образов и восстановление копии. Рабочее переключение фиксируется отдельной квитанцией.

## История и область

Исторический AELEV commit `a0ec173f96e45d14aaa2509b88cc276187607b0a` ввёл `MAX_PAGES=8`; standalone commit `6ea31362c7208a3dd9e7cde2547faee2a30739ea` перенёс его. В просмотренной истории реализованное снятие не найдено. Это не опровергает прежнее требование владельца: исправляется сохранившийся общий предел, а не согласуется новый предел сайта.

Deep сохраняет собственные frontier, cache references и порции. Общих численных пределов страниц, запросов и глубины нет. Восемь документов и один MiB ограничивают один inference envelope; прежние exact target, robots, resource bounds, UNKNOWN и publication hold сохраняются. Первый квалифицированный MODEL SUITABLE создаёт один пакет по доказательствам своей порции. Непосещённый frontier и накопленные ограничения остаются unknown coverage. Исчерпание без положительного ответа создаёт owner REVIEW, без выдуманного автоматического вердикта.

## Противоречия, проверенные до поставки

- Журнал допускает один POST на `(job_id, attempt)`: продолжение использует существующий монотонный attempt, отдельный batch ordinal и атомарный checkpoint; failure budget не расходуется.
- Финальный RECEIVED не завершается заранее: обычный commit результата сам атомарно создаёт пакет, outbox и hold.
- Аренда 300 секунд продлевается с полной SQL authority; heartbeat не считается health progress. Ожидание main-thread lock и остановка renewal ограничены; зависший renewal запрещает финальную запись.
- Новая authoritative selection получает новое поколение; прежние снимки/ответы не переписываются. Незавершённый exact single-step продолжается только тем же UUID. UNKNOWN не повторяется.
- Полный накопленный список omissions хранится отдельно от ограниченной проекции текущего input. Независимое ревью обнаружило и проверило исправление потери ранних ограничений.
- Schema14 добавляет три таблицы. Старые SQL-роли schema13 не допускаются поверх14; обновление всех четырёх постоянных ролей и migrator согласованное. Другие владельцы и provider не меняются.

Основания механизмов: [атомарные транзакции PostgreSQL17](https://www.postgresql.org/docs/17/tutorial-transactions.html), [блокировки строк PostgreSQL17](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS), [robots cache RFC9309 §2.4](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.4), [ограничения URL parsing Python3.13](https://docs.python.org/3.13/library/urllib.parse.html#url-parsing-security). Внутренние нормативные границы: [SPEC](../../services/discovery-engine/deep-screening/SPEC.md), [compute port](../api/model-compute.md) и ADR0018.

## Проверенные результаты

Полный Deep suite: **465 PASS, 0 failures/errors/skips**, временная PostgreSQL17.6 `test_dss`. JUnit: `/private/tmp/aelev-incremental-research-pg-20261126/deep-suite-final.xml`, SHA-256 `27ffecd537bfcf929a7157d9fa5ec03d02e8e2c111982b38384402de97ba4304`. Отсутствующий schema-validator использован из уже установленного test environment; зависимости продукта не изменялись.

Проверен реальный collector → worker → PostgreSQL на синтетических источниках: 12 страниц, глубина11, 13 разных fetch с robots, две порции8+4, REVIEW→SUITABLE, один удержанный пакет. Другой SQL-тест прошёл10 порций и глубину10 при суммарном материале больше одного MiB, соблюдая предел каждого запроса. Проверены потеря ACK, stale lease, UNKNOWN, отзыв Scope/PMS, hold, неизменяемость cache, robots TTL и смена selection.

После полного suite только type annotation `Generator[None,None,None]` сокращена до эквивалентной Python3.13 `Generator[None]` по Ruff. Повторные18 guard/worker проверок прошли; Black/Ruff и строгий Pyright проверили затронутые файлы. Новый независимый concurrency counterexample подтвердил остановку до финальной записи при зависшем renewal.

Финальный локальный arm64 core: `sha256:c233cdd1dd90a7c251876ce7e3058b14f4e1d21be1a561f169288bb4ed8093c5`. От прежнего `82c06f61…` отличаются ровно восемь объявленных Python/migration файлов. Python3.13.7, установленные пакеты, UID/GID10001 и runtime configuration сохранены. Независимый network-none probe прежнего provider `65256f48…` принял три настоящих input нового collector8+8+3, null caps и metadata; девять документов отклонены. Четырнадцать проверок PASS, model calls0; это структурная совместимость, не новая семантическая квалификация.

Согласованный read-only backup содержит2938 строк26 таблиц schema13. Native restore→migration14 во временной БД сохранила все прежние неверсионные строки, UNKNOWN, Process Control и review history; добавлены ровно три пустые таблицы. Backup SHA-256 `9e7fad2e8bbaf45ee1bf54fe40a9dc4d7a10b1c4e145f2f192ce75da84d445be`. Рабочая БД на этом этапе не мигрировала.

## Прогноз и границы

До реализации объявлена оценка4–6 часов на согласованные storage/collector/worker и проверки. Перед локальным переключением отдельно объявлены10–15 минут на backup/restore, preflight и согласованную замену ролей. Срок получения пользовательских подтверждений и исчерпания произвольного сайта не обещается. Frontier JSON растёт с количеством URL; O(1) память и конечность бесконечного пространства адресов не утверждаются.

Production admission, новые CI/security scans и реальные положительные исходящие результаты этой проверкой не заявляются. Цель15 уникальных подтверждённых пакетов, включая ACTOR, сохраняется отдельно; до нового ручного решения счётчик10 не меняется.
