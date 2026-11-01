# Руководство: Развёртывание Base Screening

Поставка собирается только из `services/discovery-engine/base-screening` и использует закреплённые локальные артефакты технических библиотек, UI-kit и contract bundle. PostgreSQL, Kafka, OIDC, Public Egress Gateway, Grafana и внешний приёмник телеметрии являются отдельными платформенными возможностями и не включаются в Compose приложения.

Compose без профилей запускает `migrator`, отдельный одноразовый `topic-provisioner`, `api`, `ui`, `telemetry-sender`, `outbox-publisher` и резервный `triage-worker`, оставленный миграцией в `PAUSED`. Topic provisioner создаёт и сверяет только `discovery.stage-commands.v1` отдельной deployment identity, после чего publisher запускается обязательной зависимостью; runtime identity не получает административных полномочий. Такой запуск предназначен для проверки схемы, UI, OIDC и наблюдаемости, не читает доменные очереди или Web, но продолжает доставлять в Kafka уже сформированные результаты. Профиль `intake` добавляет `delta-consumer` и `policy-projection-consumer`: очередь становится видимой, а обработка остаётся выключенной без остановки publisher. Профиль `ui` добавляет только publisher состояния в Platform UI. Профиль `provision` содержит одноразовые задачи OIDC, Platform UI, telemetry volume и dashboard. Профиль `active` добавляет восстановительные роли и полный набор доменных consumers; состояние буквального Web worker управляется отдельно через owner-local Process Control.

Активные роли:

- `delta-consumer` принимает изменения зон;
- `policy-projection-consumer` принимает версии и локализации PMS;
- `triage-worker` выполняет ограниченное чтение и буквальное сравнение;
- `outbox-publisher` публикует запросы локализации и передачи;
- `delivery-worker` повторно принимает точные сообщения из неизменяемого архива устойчивой доставки;
- `snapshot-recovery-worker` восстанавливает входную проекцию Base Screening из проверенного полного состава опубликованной ревизии Zone Ingestion и не сравнивает файлы зон.

В поставке нет модельного runtime, trainer, evaluator, человеческой разметки или переводчика. Секреты передаются только файлами из owner-scoped каталогов; `.env` не коммитится.

Production-сеть применяет default-deny. Только `triage-worker` получает маршрут к Public Egress Gateway и его mTLS identity; прямой публичный egress запрещён. Kafka-роли получают точные topic ACL, API — PostgreSQL и OIDC/JWKS, telemetry sender — только локальную очередь и внешний telemetry endpoint.

Перед `RESUME` роли `triage` обязательны: успешная миграция, точный Alembic head, OIDC smoke, актуальная политика PMS, gateway grant, mTLS, backup/restore, dashboard и правила оповещения. Для полного активного профиля дополнительно обязательны Kafka ACL. Успешный пассивный запуск сам по себе не разрешает обработку backlog.

Release workflow принимает только `base-screening-v*` либо защищённый `main`, выполняет изолированные unit/integration проверки, реальный Kafka roundtrip, PostgreSQL backup/restore, создаёт SBOM и provenance точного digest и применяет [`release-admission-policy.json`](release-admission-policy.json). Автоматически блокируются исправимые `HIGH`/`CRITICAL` уязвимости; неисправимые требуют решения защищённого GitHub environment `base-screening-production-release` с переменной `AELEV_BSS_RELEASE_ADMISSION=reviewed-v1`. Это admission конкретного выпуска и не заменяет проверку целевой площадки из [ADR-0139](../../../../docs/adr/20261016-0139-base-screening-product-readiness-boundary.md).
