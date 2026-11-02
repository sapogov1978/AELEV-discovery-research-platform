# Каталог архитектурных диаграмм

Диаграммы дополняют нормативный текст и не создают новых владельцев или контрактов. При расхождении действует порядок источников истины из `AGENTS.md`.

| Архитектурный вопрос | Представление | Детализация |
|---|---|---|
| Кто взаимодействует с продуктом и где проходит внешняя граница? | [Контекст системы](system-context.mmd) | Композиции и диаграммы владельцев открываются кликом |
| Кто владеет стадиями и как проходят основные Kafka-потоки? | [Карта владельцев](architecture.mmd) | 21 диаграмма владельцев и четыре композиции |
| Как физические Compose-поставки размещаются и изолируются? | [Инфраструктурная оркестрация](infrastructure-orchestration.mmd) | Владелец env, secrets, volumes и networks показан отдельно |
| Кто владеет состоянием и как данные переходят между владельцами? | [Владение хранилищами](storage-ownership.mmd) | Owner-local PostgreSQL, object namespace, SQLite, inbox и outbox |
| Где проходят человеческие, workload, административные и сетевые границы доверия? | [Границы доверия](security-trust-boundaries.mmd) | Keycloak, SPIRE, Kafka identities, gateway и telemetry mTLS |
| Как UI публикуется без передачи предметного владения оболочке? | [Platform UI](platform-ui-flow.mmd) | Publisher acknowledgement, iframe origin и точный `postMessage` |
| Как устроена доставка метрик, журналов и трасс? | [Наблюдаемость](infrastructure-observability.mmd) | Семь самостоятельных владельцев Observability |
| Как восстановление сохраняет PAUSE и явный RESUME? | [Передача управления при восстановлении](recovery-handoff.mmd) | Drain, backup, restore, attestation и bounded smoke |
| Как вычислительный выпуск становится активным и откатывается? | [Жизненный цикл модели](model-lifecycle.mmd) | Candidate, validation, admission, installation, readiness и rollback |

Полноту набора, наличие диаграммы в каждом из 21 каталогов владельцев, четыре композиции, девять верхнеуровневых представлений и разрешимость локальных `click`-целей проверяет `python tools/check_mermaid_diagrams.py`.
