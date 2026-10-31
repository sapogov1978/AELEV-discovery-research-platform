# Zone Ingestion: карта каталога

| Что искать | Где находится |
|---|---|
| Назначение, состав и быстрый запуск | [README.md](README.md) |
| Нормативные инварианты и состояния | [SPEC.md](SPEC.md) |
| Настройка, запуск, работа оператора, восстановление | [USER_MANUAL.md](USER_MANUAL.md) |
| Все HTTP endpoints и права | [ENDPOINTS.md](ENDPOINTS.md) |
| Production-контракт и параметры среды | [deployment](deployment/README.md) |
| Текущие задачи и допуск площадки | [TASKS.md](TASKS.md) |
| История изменений | [CHANGELOG.md](CHANGELOG.md) |
| Backend | `src/zone_ingestion/` |
| Закреплённые Python-артефакты и их происхождение | [vendor](vendor/README.md) |
| Сгенерированный контрактный артефакт | `contracts/manifest.json` и `contracts/manifest.sha256` |
| Миграции PostgreSQL | `alembic/` |
| Самостоятельный интерфейс | [ui](ui/README.md) |
| Закреплённый UI-артефакт | [ui/vendor](ui/vendor/README.md) |
| Метрики, правила и панель | `observability/` |
| Конфигурация egress и темы Kafka | `config/` |
| Автоматические проверки | `test/` |
| Сохраняющее обновление ролей, сетевого удостоверения и наблюдения | [Протокол 23 октября](test/runtime-rollout-20261023.md) |
| Закреплённый форматтер и результаты автономной проверки | [Протокол 21 октября](test/validation-20261021.md) |

Нормативная граница и поведение сервиса описаны в [SPEC.md](SPEC.md), операторский контракт — в [docs/api/zone-ingestion-admin.md](../../../docs/api/zone-ingestion-admin.md), Kafka-события — в [docs/api/internal-events.md](../../../docs/api/internal-events.md).
