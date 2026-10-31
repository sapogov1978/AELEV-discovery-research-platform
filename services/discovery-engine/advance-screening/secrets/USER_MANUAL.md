# Руководство: Состав секретов Advance Screening

Значения здесь не публикуются. Все файлы кроме этой описи игнорируются Git и исключаются из Docker context.

`retired-runtime-credentials`, если он существует, сохраняет исходный файл прежней связанной установки единственным экземпляром с правами `0600`. Это закрытый архив для восстановления старых credentials, не env-файл действующего сервиса: Compose его не читает и не монтирует. Рабочая конфигурация находится только в `../.env`, а поддерживаемые ключи — в `../.env.example`.

| Каталог | Файлы |
|---|---|
| `database/` | `url`, `ca.crt`, `client.crt`, `client.key`: только собственная роль и БД |
| `identity/` | `ca.crt`: публичный trust anchor Keycloak |
| `qwen/` | собственные экспортированные `api.key`, `owner.json`, `config.json`, `connection.json`, `status.json`: ограниченный клиентский доступ worker к своему вычислителю; не полный нативный каталог, не CA и не ключи соседей |
| `grafana/` | `token`, `grafana-ca.crt`: собственный ограниченный токен и публичный CA только одноразового `dashboard-publisher`, не API/worker |
| `grafana-admin/` | закрытые операторские сведения выдачи токена; временная операторская сессия удаляется после настройки и не монтируется ни в одну роль |
| `egress/` | собственные рабочие `ca.crt`, `client.crt`, `client.key`; CSR и запрос grant остаются у владельца, CA key и права изменения gateway сюда не поступают |
| `egress-experiment/` | только отдельные `ca.crt`, `client.crt`, `client.key` и локальные CSR/grant для явно разрешённого ограниченного опыта чтения; не монтируются в рабочие роли, grant отзывается после сбора |
| `kafka/` | собственные `ca.crt`, `client.crt`, `client.key` для `SSL`; в изолированном local с `PLAINTEXT` каталог может быть пустым |
| `kafka-admin/` | отдельные `ca.crt`, `client.crt`, `client.key` только SSL-задачи `topic-provisioner`; не монтируются в рабочие роли, административные права ограничены двумя собственными topics. Только для явного local/PLAINTEXT каталог пуст, фиктивные ключи не создаются; broker этого локального профиля не предоставляет разграничения identity/ACL |
| `status/` | `identity-ca.crt`, `shell-ca.crt`, собственные `publisher.crt`/`publisher.key` и выдаваемый provisioner `client-secret` |
| `status-admin/` | `admin-user`, `admin-password`: только одноразовые задачи настройки, не runtime API |
| `telemetry/client/` | `sender-ca.crt`, собственные `runtime.crt`/`runtime.key` |
| `telemetry/sender/` | сертификат/ключ sender, отдельные local-write/local-query identities и CA, `health-ca.crt` с публичными цепочками server и local-query, центральный trust anchor и собственная central-write identity |

Приватные ключи и URL читаются только владельцем или выбранной secret-группой, не остальными пользователями. Локальный issuer хранится отдельно от рабочих mount; production использует approved PKI и ротацию. Не копируйте runtime credentials другого функционального сервиса. Настройка общего PostgreSQL, SSO и подпись отдельной identity требуют административного разрешения оператора.
