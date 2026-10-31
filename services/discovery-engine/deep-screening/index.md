# Deep Screening: карта каталога

| Что искать | Где находится |
|---|---|
| Назначение, состав и быстрый запуск | [README.md](README.md) |
| Предметный конвейер, вычислительный контракт и запрет исполнения снятой модели | [SPEC.md](SPEC.md) |
| Требуемые возможности провайдера, состояние допуска выпуска и собственная LoRA | [model-selection.json](model-selection.json) |
| Самостоятельная вычислительная станция | [compute-runtime/README.md](compute-runtime/README.md), `compose.compute.yml` |
| Точный шлюз режима `REMOTE_PILOT` | [compute-module/remote-pilot/README.md](compute-module/remote-pilot/README.md) |
| Текущее состояние, сохранение данных и ворота нового запуска | [USER_MANUAL.md](USER_MANUAL.md) |
| Незавершённые работы | [TASKS.md](TASKS.md) |
| История изменений | [CHANGELOG.md](CHANGELOG.md) |
| Рабочие роли и безопасный модельный соединитель | `src/deep_screening/` |
| Публикация функционального раздела и технического состояния | `src/deep_screening/status_publisher.py` |
| Owner-local сбор и устойчивая доставка метрик | `observability/` |
| Самостоятельный операторский интерфейс | [ui](ui/README.md) |
| Проверки | `tests/` и `test/` |

Kafka и операторские формы стадии определены в [контракте каскада](../../../docs/api/discovery-cascade.md), общая архитектура — в [docs/architecture/23-discovery-cascade.md](../../../docs/architecture/23-discovery-cascade.md).
