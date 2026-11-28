# Документация Discovery Research Platform

Документация конкретного выпуска сохраняется в этом репозитории. Для установки, изменений и проверки поведения используйте документы из того же commit или тега, что и выбранный выпуск.

| Что искать | Локальный источник |
|---|---|
| Назначение, состав и быстрый запуск | [README.md](README.md) |
| Видение и неизменяемые границы | [Видение](docs/00-vision.md), [аксиомы](docs/01-axioms.md), [обзор](docs/03-system-overview.md) |
| Нормативные архитектурные решения | [Канонический маршрут ADR](docs/adr/CANONICAL.md), [полный реестр ADR](docs/adr/INDEX.md) |
| Архитектура и публичные интерфейсы | [Архитектура](docs/architecture/index.md), [API](docs/api/index.md) |
| Установка и подключение компонентов | [Отдельные репозитории](docs/operations/multiple-repositories.md), [полный запуск](docs/operations/full-runtime.md), [вычислительные станции](docs/operations/model-stations.md) |
| Документация самостоятельных владельцев | [Research Management](services/research-management/README.md), [Discovery Engine](services/discovery-engine/README.md); README и SPEC каждого сервиса остаются в его каталоге |
| Проверенные результаты и происхождение | [Трассируемость](docs/audit/TRACEABILITY.md), [валидация](docs/audit/VALIDATION.md), [происхождение](docs/audit/PROVENANCE.md) |
| История поставки | [CHANGELOG.md](CHANGELOG.md) |

Общая навигация находится в [карточке DRP в энциклопедии AELEV](https://github.com/sapogov1978/aelev/blob/main/docs/encyclopedia/drp.md). Версию зеркала определяют исходный commit и SHA-256, указанные в карточке и манифесте снимка; новые изменения этого репозитория не включаются в него автоматически. Зеркало может быть старше выбранного выпуска и не заменяет его локальные нормативные и эксплуатационные документы.

Ссылка на энциклопедию предназначена для чтения и навигации. Сборка, запуск и работа DRP не загружают её материалы и не зависят от её доступности.
