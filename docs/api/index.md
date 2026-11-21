# API и контракты

- [Установочный интерфейс инфраструктуры](installation.md) — проекция публичного контракта владельца закреплённого выпуска; не предметный межсервисный транспорт.
- [Проверка общей поставки и inventory](platform-preflight.md) — pinned releases, image signatures и объявленное размещение; полный startup проверяется отдельно.
- [Подготовленный owner workflow](platform-workflow.md) — порядок явных owner operations/runtime steps и сохранённые receipts; конфигурационная подготовка и owner readiness проверяются отдельно.
- [Полная приватная сборка owner workflow](platform-assembly.md) — явные подготовленные inputs всех instances/replicas, операции и readiness; используется прежний workflow, старт выполняется отдельно.
- [SPIRE bootstrap в общем workflow](platform-bootstrap.md) — повторное использование прежних export/import и node local/SSH SDK без model installer.
- [Установка PostgreSQL node fencer](postgresql-node-bootstrap.md) — фиксированная owner operation через отдельный административный SSH с явными SQL/DCS/fencer dependencies.
- [Объявленные runtime gates](platform-readiness.md) — fresh Docker health и bounded HTTP/TLS/mTLS probes перед зависимыми шагами; quality/admission остаются отдельными.
- [Подготовка нативных owner images](platform-build.md) — build descriptors inventory через pinned infrastructure builder; native receipts отделены от image admission и старта.
- [Подготовка нативных образов](platform-build.md) — source descriptors inventory, exact owner contexts и node build receipts через закреплённый инфраструктурный API.

- [Внутренние события](internal-events.md)
- [Каскад Discovery](discovery-cascade.md)
- [Устойчивая доставка Discovery](discovery-delivery.md)
- [Policy Management](policy-management.md)
- [Перевод](translation.md)
- [Административный API Zone Ingestion](zone-ingestion-admin.md)
- [Административный API Base Screening](base-screening-admin.md)
- [Инъекция Platform UI](platform-ui-injection.md)
- [Модули Platform UI](platform-ui-modules.md)
- [Живость и готовность](health-readiness.md)
- [Телеметрия](telemetry.md)
- [Идентичность рабочих нагрузок](workload-identity.md)
- [Вычислительный модуль модели](model-compute.md)
- [Допустимые gRPC/HTTP-границы](grpc.md)
