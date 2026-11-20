# Развёртывание Zone Ingestion

Конфигурация и порядок развёртывания сервиса загрузки доменных зон.

## Основные возможности

- Подготовка инфраструктурных подключений.
- Миграции и последовательный запуск ролей.
- Обновление, резервирование и проверка допуска.

## Запуск и проверки

Независимый sender ingress и private Delivery configuration: [инструкция](USER_MANUAL.md#независимый-telemetry-sender), `compose.telemetry-network.yml`, `prepare_telemetry_network.py`, `telemetry-network.env.example`. Прежний operator-network профиль остаётся владельцем HTTPS scrape.

Локальный запуск — в [README сервиса](../README.md#запуск); порядок и требования развёртывания — в [руководстве](USER_MANUAL.md).

## Навигация

- [USER_MANUAL.md](USER_MANUAL.md) — подробные интерфейсы, условия и ограничения.
- [Родительский каталог](../) — остальной состав поставки.
