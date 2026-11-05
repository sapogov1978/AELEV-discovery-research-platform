# Модель изоляции владельца

Текущая поставка DRP является single-owner deployment: одна установка обслуживает одну административную организацию и один изолированный набор policy, research scope, identities, topics, databases, buckets, volumes и encryption keys. Поля tenant ID нет в канонических контрактах, поэтому совместное размещение независимых владельцев внутри одной установки не поддерживается и не должно имитироваться префиксами строк.

Для второго независимого владельца создаётся отдельная установка с отдельными trust domain/issuer, Keycloak realm/clients, Kafka ACL/topics, PostgreSQL roles/databases, MinIO buckets/keys, Compose/Kubernetes namespace и backup chain. Общие физические кластеры допустимы только если площадка доказывает эти границы и владелец не получает прямого доступа к storage другого владельца.

Поддержка настоящего multi-tenancy потребует нового ADR, tenant-aware контрактов, правил partitioning и quota, матрицы cross-tenant authorization, миграции данных, negative isolation tests и отдельного incident/erasure процесса. До принятия такого решения запрос на совместное размещение закрыто отклоняется.
