# ADR-0007: Инъекция владельческого UI и идентичность

- **Статус:** Принят; частично заменён [DRP-ADR-0016](20261124-0016-owner-managed-mtls-without-spire.md) в обязательности SPIRE/SVID/Workload API; mTLS и владельческое сопровождение сертификатов сохраняются
- **Дата:** 2026-11-01

## Решение

Platform UI не содержит список функциональных сервисов. Владелец публикует свою декларацию и состояние отдельной machine identity и предоставляет самостоятельный UI с собственным origin и OIDC client.

Оболочка передаёт только проверенный presentation context без access token и предметных команд. Workload identity использует короткоживущие SPIFFE/SPIRE credentials; человеческий доступ использует Keycloak/OIDC и owner roles.
