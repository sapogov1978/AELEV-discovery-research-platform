# Архитектура

- [Самостоятельные сервисы Discovery](05-discovery-services.md)
- [Готовность](19-services-readiness.md)
- [Хранилища](20-storage.md)
- [Развёртывание](21-deployment.md)
- [Platform UI](22-platform-ui.md)
- [Каскад Discovery](23-discovery-cascade.md)
- [Оценка моделей](24-discovery-model-evaluation.md)
- [Policy Management](25-policy-management.md)
- [Модель изоляции владельца](26-tenancy.md)
- [Модель угроз](../security/threat-model.md)
- [Показатели и цели эксплуатации](../operations/service-objectives.md)
- [Ёмкость и испытания устойчивости](../operations/capacity-and-resilience.md)
- [Сквозная проверка и restore-drill](../operations/end-to-end-and-restore.md)

## Диаграммы

- [Каталог представлений и проверка достаточности](diagrams/README.md)
- [Контекст системы](diagrams/system-context.mmd)
- [Карта владельцев и основных потоков](diagrams/architecture.mmd)
- [Инфраструктурная оркестрация и границы развёртывания](diagrams/infrastructure-orchestration.mmd)
- [Поток технической наблюдаемости](diagrams/infrastructure-observability.mmd)
- [Владение хранилищами](diagrams/storage-ownership.mmd)
- [Границы доверия](diagrams/security-trust-boundaries.mmd)
- [Публикация и встраивание Platform UI](diagrams/platform-ui-flow.mmd)
- [Передача управления при восстановлении](diagrams/recovery-handoff.mmd)
- [Жизненный цикл вычислительного выпуска](diagrams/model-lifecycle.mmd)

Композиционные диаграммы находятся рядом с исполняемыми Compose-группами: [инфраструктура](https://github.com/sapogov1978/platform-infrastructure/blob/eb6fb39fd9111d63ea4898890f82b38039a4f2ba/services/infrastructure/infrastructure.mmd), [наблюдаемость](https://github.com/sapogov1978/platform-infrastructure/blob/eb6fb39fd9111d63ea4898890f82b38039a4f2ba/services/infrastructure/observability/observability.mmd), [управление исследованием](../../services/research-management/research-management.mmd) и [Discovery Engine](../../services/discovery-engine/discovery-engine.mmd). Узлы этих диаграмм содержат переходы к подробным схемам владельцев.
