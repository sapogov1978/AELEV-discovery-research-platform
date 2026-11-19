# Суточный пересмотр подхода — 19 ноября 2026

Срок ранее установленного review: **11:42:27 UTC / 12:42:27 Europe/Belgrade**. Все шесть результатов [общей цели](production-ready-goal-20261119.md) остаются открытыми. Следующий source-блок Platform UI не начат; выполнена только предварительная проверка. Подтверждение подхода запрашивается у владельца; само создание этого документа не начинает новый суточный интервал.

## Полученный результат и сохранённые границы

В текущем рабочем цикле завершены и отправлены в feature branches:

| Результат | Точное подтверждение |
|---|---|
| Canonical Base API/UI/sender | [component report](base-operator-network-20261119.md), commit `cd5eb26`; SQL, JWT/SSE, real scrape, durable receipts и restart |
| Canonical Advance API/UI/sender | [component report](advance-operator-network-20261119.md), commit `c7eb27f`; SQL, JWT, truthful readiness, real scrape и pending bytes после restart |
| Canonical PMS API/UI/sender и instance resources | [component report](pms-canonical-operator-20261119.md), commit `c71cd55`; 107 host/121 packaged tests, 176 root checks, isolated networks и 105 bindings |
| Keycloak current-directory recovery | [infrastructure `1ae4103`](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/1ae4103/keycloak/test/recovery-directory-result-20261119.md); 78 host tests и 13 native DAC checks |
| Независимый сетевой Keycloak/PostgreSQL | [infrastructure `696a190`](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/696a190f17e1cb1154c8f169e3e2b2e54f3d8227/keycloak/test/network-profile-result-20261119.md); 83 host/83 packaged tests, real JDBC/mTLS/OIDC, direct JDBC trust/name failures и fresh SQL/journal/identity restore |

Ранее выполненные SPIRE bootstrap, canonical SQL/Kafka workflows и 12-function full-local `2d597d8` используются повторно с прежними source bindings. Они не переписывались и не переименованы в допуск новых окончательных выпусков. Доказательства компонентов не выданы за общий запуск, populated E2E, distributed recovery или replica admission. Физические разные компьютеры остаются TODO-MVP.

В последнем native блоке собственный Engine/watch остановлены; удалены временные projects/volumes и три temporary images, 228 synthetic private files проверены в закрытом архиве перед удалением. Все 159 остальных контейнеров и все первоначальные 160 IDs сохранены. Canonical RESUME, рабочее переключение, OpenAI-вызовы и смена lock/pins в этом блоке отсутствуют.

## Почему следующий шаг — Platform UI

История `09ebda2`, `b48d214`, `151132f`, `7bfb08d`, owner CHANGELOG и прежний AELEV проверены. HTTPS/mTLS, OIDC, владелец страницы, SQLite ownership/serialization и потеря связи уже реализованы. Их не требуется создавать заново.

Незакрытый scope подтверждён текущими исходниками инфраструктуры `696a190`:

1. `platform-ui-api` не имеет самостоятельного published endpoint.
2. `nginx.conf` фиксирует `platform-ui-api:8444` и такой же SNI, `status_publisher.py` использует тот же внутренний probe URL.
3. `prepare.settings` принимает строго прежний набор env; новый сетевой ввод должен быть добавочным, с проверяемой совместимостью no-argument render.
4. Backend получает подтверждение publisher mTLS через `X-Verified-Publisher`; TLS-канал отдельно принимает transport CA, включая собственный probe client. Простая публикация порта расширяет границу доверия заголовка. Перед доступным сетевым endpoint необходимо связать подтверждение с идентичностью настоящего TLS peer, не с присланным HTTP-полем. Это вывод из кода и требований к новому профилю, не заявление о доказанном внешнем exploit существующей установки.

## Предлагаемый следующий scope: 4–6 часов

| Изменение | Ожидаемый результат | Прогноз |
|---|---|---|
| Привязка доверенного proxy к TLS peer | Текущий Uvicorn 0.35.0 передаёт сертификат соединения через ASGI TLS extension; существующий cryptography 50.0.1 проверяет точный ожидаемый SPIFFE URI. Другой leaf той же CA, probe certificate или поддельный заголовок не дают publish/read metadata через proxy-only boundary. Health остаётся самостоятельным техническим маршрутом | 1.5–2.5 ч с unit/native отрицательными случаями |
| Явный API origin, SNI и published endpoint; независимый probe | Добавочный network profile, owner-private keys, отдельные instances/resources, доступный API на другом узле. Старый render/base profile сохраняется. Nginx health не зависит от доступности API, readiness зависит | 1–1.5 ч с конфигурационными и маршрутными проверками |
| Canonical native integration | Реальные OIDC JWT, publisher mTLS, UI/API/publisher в разных сетях, отказ spoofed header/foreign peer/CA/name, truthful loss/recovery и сохранение own metadata/journal | 1.5–2 ч |

Точные API/config поля и окончательный список файлов фиксируются отдельным owner-планом после подтверждения подхода, перед source edits. Стек и зависимости уже содержат Python 3.13.7, FastAPI 0.141.1, Starlette 1.3.1, Uvicorn 0.35.0 и cryptography 50.0.1; их версии не требуется менять. Стандартное ASGI TLS extension предоставляет certificate chain, а не HTTP-заголовок от клиента. Проверяемая совместимость с конкретным pinned H11Protocol обязательна; это небольшой owner adapter, не новая HTTP-библиотека или fork Uvicorn.

## Проверка совместного scope до реализации

- Сертификаты и JWT остаются отдельными проверками. Nginx передаёт publisher assertion только после своей проверки publisher CA; backend дополнительно проверяет саму proxy identity. Передача сертификата через ASGI scope не заменяет `CERT_REQUIRED` и CA verification.
- Разделяются trust publisher → Nginx и trust Nginx → API. Существующий probe client не превращается в доверенный proxy. Private keys между ролями не разделяются, добавляются только собственные identity/config inputs.
- Уже реализованные metadata ownership, revisions, sequence, tombstone, TTL и WAL/FULL serialization не меняются. Replica writers поверх разных SQLite остаются недопустимыми по существующему SPEC; профиль не объявляет неподтверждённую HA.
- Browser PKCE, issuer/audience/roles, CSP, iframe origins и технический UI protocol сохраняются. Swagger у Platform UI намеренно отключён; его не добавляют ради одинаковой картинки.
- Root co-location overlays сохраняются как ограниченная совместимость. Полный workflow выбирает явный reachable endpoint; internal aliases не заменяют операторский адрес.
- До публикации доступного порта обязана пройти проверка foreign-peer + forged-header. Если совместимый вариант не выбран за три подхода, зависимая реализация останавливается для интервью. Сейчас до source edits выбран проверяемый кандидат в текущем стеке, его native proof ещё не выполнен.

## Официальные и внутренние основания

- [RFC 9440, security considerations](https://www.rfc-editor.org/rfc/rfc9440.html#section-4): доверие к TLS-терминирующему proxy и недопустимость неаутентифицированных forwarded assertions. Используется принцип границы доверия; соответствие формату `Client-Cert` не заявляется для текущего `X-Verified-Publisher`.
- [ASGI TLS extension 0.3](https://asgi.readthedocs.io/en/latest/specs/tls.html): certificate chain в server-generated scope и запрет extension для non-TLS.
- [Python 3.13 SSL peer certificate](https://docs.python.org/3.13/library/ssl.html#ssl.SSLSocket.getpeercert): сертификат и raw chain реального соединения; [SPIFFE X.509-SVID](https://spiffe.io/docs/latest/spiffe-specs/x509-svid/): workload identity в URI SAN.
- [Uvicorn 0.35.0 Config](https://github.com/encode/uvicorn/blob/0.35.0/uvicorn/config.py), [pinned H11Protocol](https://github.com/encode/uvicorn/blob/0.35.0/uvicorn/protocols/http/h11_impl.py): выбор protocol class и per-connection transport/app, подлежащие проверке. GitHub connector не прочитал эти tag files, поэтому проверены официальные raw sources того же tag.
- [Nginx TLS upstream verification](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_verify), [SNI/name](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_name): CA, имя и client certificate для отдельного backend endpoint.
- [DRP ADR 0015](../adr/20261113-0015-independent-component-placement.md), [workflow API](../api/platform-workflow.md), [Scope/Deep server review](operator-api-server-review-20261119.md), [infrastructure SPEC](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/696a190f17e1cb1154c8f169e3e2b2e54f3d8227/platform-ui/SPEC.md), [injection contract](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/696a190f17e1cb1154c8f169e3e2b2e54f3d8227/docs/api/platform-ui-injection.md).

## Оставшийся критический путь

1. Завершить Platform UI network block и решить прежний открытый вопрос об HTTP server Scope/Deep; рекомендуемая ASGI унификация там оценивается в прежние **6–8 часов**, требует выбора до смены их dependency/runtime scope.
2. Связать проверенные owner profiles, credentials и operations в окончательный full-role workflow и доказать общий запуск. Изолированные component receipts сами этого не делают.
3. Выполнить настоящий проход действующей политики и небольшой реальной зоны, с реальными материалами и AI-провайдерами в явно ограниченной области.
4. Закрыть интегральные recovery/soak, exact-source security/independent-verifier, затем инфраструктурный и DRP releases/locks/clean-checkout install. Каждый новый scope проходит history review и получает отдельный прогноз до правок; завершённые механизмы повторно не реализуются.

Решение суточного review: **подтверждено владельцем «ок, делай» 19 ноября 2026**. Подтверждение принято в 12:54:53 UTC / 13:54:53 Europe/Belgrade: порядок работ и ASGI-унификация Scope/Deep согласованы. Следующий суточный review — 20 ноября 2026, 12:54:53 UTC / 13:54:53 Europe/Belgrade. Первым выполняется Platform UI, затем Scope/Deep; отдельные source scopes и проверки сохраняются.
