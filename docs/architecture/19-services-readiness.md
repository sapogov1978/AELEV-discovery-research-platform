# Готовность сервисов

Этот audit snapshot фиксирует код и документацию, но не утверждает production readiness без повторного прохождения владельческих gate на целевой инфраструктуре.

| Группа | Компоненты | Состояние audit snapshot |
|---|---|---|
| Infrastructure | Kafka, PostgreSQL, MinIO, Keycloak, SPIRE, Observability, Platform UI, Public Egress Gateway, Translator | Код и владельческие проверки включены |
| Research Management | Policy Management, Discovery Scope | Код и контракты включены |
| Discovery Engine | Zone, Base, Advance, Deep Screening | Код и контракты включены |

Аппаратная приёмка моделей, рабочая PKI, внешние credentials, registry digests, длительные recovery-испытания и production Kafka/PostgreSQL/MinIO остаются средовыми gate и не доказываются наличием исходного кода.
