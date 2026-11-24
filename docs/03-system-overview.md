# Обзор системы

Discovery Research Platform состоит из общей технической инфраструктуры, двух независимых владельцев постановки исследования и четырёх независимых стадий Discovery.

Канонический инфраструктурный код выпускается самостоятельным продуктом Platform Infrastructure; DRP содержит только прикладные сервисы и закреплённую опись зависимости. При запуске отсутствующий пакет получается автоматически, а существующая общая установка сохраняет единственного владельца жизненного цикла. [Границы репозиториев](architecture/diagrams/repositories.mmd), [DRP-ADR-0011](adr/20261105-0011-independent-infrastructure-dependency.md) и [порядок запуска](operations/multiple-repositories.md) определяют доставку и область остановки без изменения предметных потоков.

```mermaid
flowchart LR
    OP[Operator] --> PMS[Policy Management]
    OP --> DS[Discovery Scope]
    PMS -->|Kafka policy snapshots| BS[Base Screening]
    DS -->|Kafka exact target admission| DEEP[Deep Screening]
    ZI[Zone Ingestion] -->|Kafka authoritative frontier| BS
    BS -->|Kafka admitted material| ADV[Advance Screening]
    ADV -->|Kafka accepted sites| DEEP
    DEEP -->|Kafka research package| OUT[Downstream consumer boundary]
    DEEP -->|verified temporary zone file| ZI
    INFRA[Infrastructure capabilities] -.-> PMS
    INFRA -.-> DS
    INFRA -.-> ZI
    INFRA -.-> BS
    INFRA -.-> ADV
    INFRA -.-> DEEP
```

Внешний потребитель не входит в продукт и получает только опубликованный контракт Research Package. Он не может читать внутренние базы, управлять стадиями или обходить последовательность каскада.

Назначение внешнего потребителя остаётся непрозрачным для DRP. В составе системы нет сервисов, контрактов, хранилищ или runtime-ролей трейдинга, инвестирования, финансовых рынков, рыночных данных, портфеля, капитала, брокерского обслуживания и исполнения ордеров.

Инфраструктура предоставляет Kafka, PostgreSQL, MinIO, Keycloak, наблюдаемость, перевод, Platform UI и контролируемый публичный egress. Машинные соединения используют mTLS с автоматическим владельческим сопровождением сертификатов по [DRP-ADR-0016](adr/20261124-0016-owner-managed-mtls-without-spire.md). Конкретные политики, идентификаторы функциональных сервисов, их базы, buckets, секреты и жизненный цикл остаются внутри владельческих деревьев.

Нормативные детали находятся в [архитектурном реестре](architecture/index.md), [API-контрактах](api/index.md), [полном реестре ADR](adr/INDEX.md) и [исполняемой трассируемости](audit/TRACEABILITY.md). Сводные документы не заменяют конкретный ADR, service-local schema artifact или consumer test.
