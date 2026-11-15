# DRP-ADR-0013 — Исходящая сеть и секрет непрозрачных вычислительных провайдеров

- **Статус:** Принят
- **Дата:** 2026-11-09
- **Уточняет:** DRP-ADR-0012

## Контекст

Advance Screening и Deep Screening используют отдельные black-box images,
реализующие стабильные задачи `SITE_RELEVANCE` и `SENSOR_SURFACE`. Выбранные
провайдеры вызывают OpenAI Responses API и поэтому не могут работать в прежней
Compose-сети `internal: true`. Передача model ID, prompt, endpoint или ключа в
DRP нарушила бы opaque-границу.

## Решение

- Канонические реализации выпускаются отдельными продуктами
  `sapogov1978/AELEV-advance-screening-provider` и
  `sapogov1978/AELEV-deep-screening-provider`.
- Каждый provider image получает собственную неразделяемую исходящую Compose-сеть
  и один generic read-only файл `/run/secrets/provider/credential.env`.
- DRP не задаёт provider environment, command, entrypoint, model ID, endpoint,
  prompt или значение credential. Image продолжает предъявлять только owner,
  task, capability, fresh status и exact release digest по DRP-ADR-0012.
- Advance и Deep используют разные secret-файлы и ключи. Placeholder допустим
  для безопасной подготовки, но provider сообщает `BLOCKED` и не выполняет API
  request.
- Прямой egress ограничен отдельными immutable image digest, dropped
  capabilities, read-only root filesystem, mTLS входом и admission. Он не
  расширяет сетевые права основного runtime и не заменяет Public Egress Gateway
  для владельческого чтения публичных материалов.

## Последствия

DRP может запускать тот же owner-neutral compute contract с удалённым API, не
получая provider-specific конфигурацию. Компрометация provider image даёт ему
исходящий HTTPS-доступ, поэтому подпись, SBOM, provenance, bounded live-eval и
точный digest остаются обязательными воротами. Placeholder не делает обработку
доступной, а успешный локальный status не доказывает quota или качество.

## Проверка и откат

Compose tests требуют exact image digest, generic secret mount, отдельную
egress-сеть и отсутствие environment/command/entrypoint. Provider tests
проверяют `store=false`, strict structured output, отказ placeholder и отсутствие
implementation identity в opaque response. Откат меняет только image/release
digest после `PAUSE` и нулевых leases; он не очищает очередь и не означает
`RESUME`.

