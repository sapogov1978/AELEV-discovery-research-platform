# Endpoints

| Метод | Путь | Назначение |
|---|---|---|
| `GET` | `/healthz` | liveness API-процесса |
| `GET` | `/readyz` | готовность схемы owner-local БД |
| `GET` | `/scope` | текущая редакция режима и полный список точных целей с origin |
| `PUT` | `/scope` | идемпотентная замена режима и полного `targets`; `domains` остаётся переходным alias |
| `GET` | `/metrics` | владельческие метрики списка и outbox |
| `GET` | `/internal/statusz` | owner-private свежесть outbox для status publisher |
