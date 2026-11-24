# Готовность сервисов

Этот audit snapshot фиксирует код и документацию, но не утверждает production readiness без повторного прохождения владельческих gate на целевой инфраструктуре.

| Группа | Компоненты | Состояние audit snapshot |
|---|---|---|
| Infrastructure | Kafka, PostgreSQL, MinIO, Keycloak, Observability, Platform UI, Public Egress Gateway, Translator | Код и владельческие проверки включены |
| Research Management | Policy Management, Discovery Scope | Код и контракты включены |
| Discovery Engine | Zone, Base, Advance, Deep Screening | Код и контракты включены |

Аппаратная приёмка моделей, рабочая PKI, внешние credentials, registry digests, длительные recovery-испытания и production Kafka/PostgreSQL/MinIO остаются средовыми gate и не доказываются наличием исходного кода.

## Значение состояний

`Code included` означает наличие owner implementation, migrations, operational documentation и локальных проверок в snapshot. Это не означает, что сервис развёрнут, имеет credentials либо допущен к production data.

`Contract included` означает наличие нормативного API document и service-local executable artifact либо явно отмеченного Python contract source. Документ без schema/test chain не считается доказательством исполняемости.

`Production ready` может быть заявлен только владельцем после проверки точного release digest, target environment, identities, dependencies, backup/restore, observability, recovery и bounded end-to-end flow. Audit repository сам такой статус не выдаёт.

## Общие gates

- exact image/artifact digests и supply-chain evidence;
- владельческие mTLS identities и certificate lifecycle, Keycloak clients/roles, TLS chains и owner secrets;
- Kafka topics/ACL/consumer groups и compatibility verification;
- PostgreSQL migration heads, MinIO buckets/policies и verified backup/restore;
- Public Egress Gateway exact grants и bounded destination smoke;
- model release, hardware, calibration и timeout/reconciliation evidence;
- owner Process Control revision, zero active leases перед handoff и explicit resume;
- dashboards, alerts, durable telemetry delivery и operator runbook.

## Audit gaps

Deep Screening и Discovery Scope реализуют точные event contracts в Python, но пока не экспортируют собственный standalone AsyncAPI/schema bundle. Их code и tests являются текущим исполняемым источником; отсутствие export artifact зафиксировано в трассируемости и не компенсируется ручной второй схемой.

Compose render для owner trees требует локальных `.env`, secret mounts, certificates и существующих external volumes. Отсутствие этих файлов в Git является требованием безопасности, а не дефектом snapshot.

## Evidence

Полный список архитектурных связей находится в [трассируемости](../audit/TRACEABILITY.md), выполненные и внешние проверки — в [validation record](../audit/VALIDATION.md), а устранение замечаний независимого review — в [remediation matrix](../audit/REMEDIATION.md). Состояние конкретного сервиса уточняется только его `README.md`, `SPEC.md`, `USER_MANUAL.md` и test evidence.
