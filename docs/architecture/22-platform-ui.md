# Platform UI

Platform UI является технической оболочкой состояния и навигации. Функциональный сервис сам публикует свою декларацию, состояние, URL разделов и порядок; центрального реестра продуктовых сервисов нет.

Каждый UI остаётся самостоятельным web-приложением с собственным origin, OIDC-клиентом, ролями и сессией. Оболочка не передаёт access token и не выполняет предметные команды владельца. `postMessage` ограничен точным origin, source, типом, версией и разрешёнными полями контекста.

Общий presentation SDK и stylesheet являются версионированными техническими артефактами. Они не переносят предметное владение в инфраструктуру.

## Публикация модулей

Owner status publisher сохраняет declaration и heartbeat в собственном durable journal до отправки. Platform UI принимает их только от exact machine identity и применяет монотонный `status_sequence`. Повтор тех же байтов идемпотентен; регресс и конфликт identity закрыто отклоняются.

`service_kind`, sections и `navigation_order` являются presentation metadata. Они не разрешают shell вызывать owner commands, читать owner database или публиковать события от имени сервиса.

По [ADR-0009](../adr/20261102-0009-functional-navigation-sequence.md) владельцы публикуют согласованный порядок левого меню: Policy Management (`100`), Discovery Scope (`200`), Zone Ingestion (`300`), Base Screening (`400`), Advance Screening (`500`), Deep Screening (`2147483647`). Platform UI не знает этот перечень и применяет только общий алгоритм сортировки из контракта; каждое значение остаётся частью декларации соответствующего владельца.

## Browser boundary

Owner UI использует собственный origin, OIDC client, roles и browser session. Shell не получает его token. `postMessage` проверяет exact origin, iframe window, protocol version, type и bounded payload.

Shell передаёт язык, digest-pinned stylesheet и техническую фазу общего refresh indicator. Owner UI самостоятельно обновляет свои данные и сообщает только bounded state без URL, policy text, document content или arbitrary error.

## Presence и withdrawal

Истечение heartbeat показывает модуль недоступным, но не удаляет declaration history и не создаёт owner withdrawal. Штатное снятие публикует отдельную монотонную запись. Повторная публикация текущей declaration не восстанавливает утраченные receiver tombstones или sequence boundaries.

## Совместимость

Presentation SDK и stylesheet версионируются отдельно от module declaration и browser bridge. Owner закрепляет точную версию и digest; несовместимая major-версия закрыто оставляет модуль изолированным без изменения его backend.

## Нормативные ссылки

- [Контракт инъекции](../api/platform-ui-injection.md)
- [Контракт модулей](../api/platform-ui-modules.md)
- [ADR-0073](../adr/20261004-0073-pluggable-platform-ui.md)
- [ADR-0009](../adr/20261102-0009-functional-navigation-sequence.md)
- [ADR-0101](../adr/20261009-0101-provider-injected-platform-ui.md)
- [ADR-0105](../adr/20261010-0105-publisher-presence-and-graceful-withdrawal.md)
- [ADR-0161](../adr/20261027-0161-owner-declared-platform-navigation-order.md)
