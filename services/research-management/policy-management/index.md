# Policy Management: карта каталога

| Что искать | Где находится |
|---|---|
| Назначение, состав и быстрый запуск | [README.md](README.md) |
| Нормативные инварианты | [SPEC.md](SPEC.md) |
| Работа с политикой, запуск, диагностика и восстановление | [USER_MANUAL.md](USER_MANUAL.md) |
| Все HTTP endpoints и права | [ENDPOINTS.md](ENDPOINTS.md) |
| Текущие задачи и допуск площадки | [TASKS.md](TASKS.md) |
| История изменений | [CHANGELOG.md](CHANGELOG.md) |
| Backend и миграции | `src/policy_management/`, `alembic/` |
| Самостоятельный интерфейс | `ui/` |
| Контрактные материалы поставки | `contracts/` |
| Наблюдаемость и панель | `observability/` |
| Секреты | [secrets/README.md](secrets/README.md) |
| Проверки | `tests/` |
| Проверенная согласованная установка и сохранность данных | [Протокол 23 октября](tests/runtime-rollout-20261023.md) |

Архитектурная граница находится в [docs/architecture/25-policy-management.md](../../../docs/architecture/25-policy-management.md), Kafka и операторские контракты — в [docs/api/policy-management.md](../../../docs/api/policy-management.md).
