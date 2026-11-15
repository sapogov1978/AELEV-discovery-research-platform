# Модель угроз Discovery Research Platform

Документ описывает самостоятельный DRP и не является доказательством production-допуска конкретной площадки. Источниками обязательных ограничений остаются [ADR-0017](../adr/20260803-0017-zero-trust-and-operational-security.md), [ADR-0154](../adr/20261020-0154-spire-workload-identity-provider.md), [контракт удостоверений](../api/workload-identity.md) и владельческие спецификации; эта модель связывает их с проверяемыми угрозами и остаточными рисками.

## Защищаемые активы

- версии политики и области исследования, их история и ссылки происхождения;
- авторитетные zone-файлы, снимки публичных документов, результаты стадий и Research Package;
- Kafka events, inbox/outbox, leases, checkpoints и журналы восстановления;
- ключи OIDC, TLS и SPIFFE, provider credentials и точные grants исходящего доступа;
- PostgreSQL, MinIO и owner-local SQLite состояния, резервные копии и ключи их шифрования;
- release digests, lock-файлы, SBOM, подписи и журналы admission.

## Потоки и границы доверия

```mermaid
flowchart LR
    Operator["Операторский браузер"] -->|OIDC authorization code + PKCE| IdP["Keycloak"]
    Operator -->|JWT over TLS| Shell["Platform UI"]
    Shell -->|owner-declared HTTPS modules| OwnerAPI["Owner UI / API"]
    OwnerAPI -->|domain events only| Kafka["Kafka"]
    Kafka -->|read_committed owner topics| Workers["Owner workers"]
    Workers -->|exact mTLS grant| Egress["Public Egress Gateway"]
    Egress -->|validated DNS/IP + HTTPS| Public["Public Web"]
    Workers -->|owner credentials| Stores["PostgreSQL / MinIO / owner SQLite"]
    Workers -->|bounded task protocol| Compute["Opaque compute provider"]
    Workload["Service workload"] -->|Workload API| SPIRE["SPIRE"]
    SPIRE -->|short-lived X.509-SVID| Workload
    Secrets["Owner secret mechanism"] -->|read-only files| Workload
```

| Граница | Недоверенный вход | Обязательная проверка | Отказ |
|---|---|---|---|
| Браузер → Keycloak/Platform UI | URL, cookie, authorization response, JWT | HTTPS CA/SAN, issuer, audience, expiry, PKCE, exact role | 401/403 без резервного anonymous-пути |
| Сервис → Kafka | event key, headers, schema, offset | exact topic ACL, schema compatibility, owner, idempotency, `read_committed` | quarantine либо отсутствие commit |
| Worker → Public Egress Gateway | URL, DNS answer, redirect, client identity | exact grant, URI SAN, scheme, DNS/IP after every resolution and redirect, special-use deny | deny без прямого обхода egress |
| Сервис → хранилище | SQL/object key/path | owner credentials, bound values, quoted closed identifiers, digest and generation | transaction rollback или blocked readiness |
| Control → compute provider | release descriptor, bounded task input, response | exact release digest, mTLS identity, timeout and reconciliation | dependent work remains unavailable |
| Operator helper → Docker | exact local daemon and owner objects | explicit root-equivalent approval, immutable helper image, exact labels/volumes, no network | refuse before first daemon call |

## STRIDE и защитные меры

| Угроза | Сценарий | Мера | Проверяемое доказательство |
|---|---|---|---|
| Подмена identity | чужой workload использует допустимый CA | exact SPIFFE URI, trust domain, audience, scope, expiry и owner prefix | тесты authorization и workload identity |
| Изменение данных | повтор или подмена event/snapshot | SHA-256, immutable generation, inbox/outbox idempotency, Kafka transaction | contract tests, restore verification |
| Отказ от действия | потерянный ответ внешнего воздействия | intent и request hash до воздействия, stable operation ID, reconciliation | recovery и operator tests |
| Раскрытие | secret попадает в Git, image layer, browser или telemetry | read-only secret files, secret scan, redaction, запрет credentials в URL/labels | `tools/check_secrets.py`, image/history review |
| Отказ в обслуживании | неограниченный body, очередь, retry или worker | bounded body/timeouts, leases, backpressure, pause revision, finite recovery budget | load profile и chaos drill |
| Повышение полномочий | Docker socket helper либо broad Kafka/DB role | explicit operator approval, short-lived helper, exact ACL/role, no runtime socket | container gate и площадочный privilege review |
| SSRF/DNS rebinding | публичный URL разрешается во внутренний адрес | gateway-only egress, повторная DNS/IP validation, special-use deny, redirect limit | gateway unit и network E2E tests |
| Supply-chain substitution | mutable action/image/package | lock files, full GitHub action SHA, image digest, SBOM, signature and admission policy | CI plus release evidence |

## Злоупотребления и остаточные риски

- Оператор с root-equivalent доступом к Docker может обойти контейнерные ограничения; такие операции допустимы только на доверенной административной машине и не становятся runtime API.
- Локальный quickstart создаёт локальную PKI и не доказывает защищённость внешнего issuer, HSM/KMS, registry или multi-host сети.
- Внешний opaque compute provider остаётся отдельной зоной доверия; отсутствие закреплённого выпуска, identity или bounded live test блокирует зависимую обработку.
- Текущий продукт поддерживает только изолированную установку одного владельца; совместное multi-tenant размещение не допускается без нового ADR и контрактов tenant isolation.
- До появления подписанных SBOM и image-scan evidence release не проходит supply-chain gate независимо от результата unit tests.

## Пересмотр

Модель пересматривается при изменении trust boundary, нового внешнего провайдера, нового протокола между сервисами, расширения полномочий operator helper, поддержки нескольких владельцев в одной установке либо после инцидента. Изменение архитектурного решения оформляется новым ADR, а не редактированием принятого решения задним числом.
