# Обучающий компонент Mac

Изолированное окружение MLX для обучения собственной LoRA Advance Screening на Apple Silicon. Исполнение модели остаётся на llama.cpp/Metal.

## Возможности

- Обучение по бинарным решениям оператора этого сервиса.
- Раздельные обучающая и проверочные выборки.
- Сохранение происхождения адаптера и экспорт в GGUF.
- Восстанавливаемый цикл с независимым допуском либо откатом.

## Запуск

Из корня Advance Screening на Mac:

```sh
python3.13 host-runtime/asc_host_training.py install --root models/training-runtime
```

Загрузка исходных весов и выполнение обучения описаны в [руководстве](USER_MANUAL.md). Реальная проверка 8B-обучения остаётся явно отложенной по `TODO_MVP_ASC_LORA_REAL_VALIDATION`; установка окружения не допускает новый адаптер.

## Навигация

- [USER_MANUAL.md](USER_MANUAL.md) — происхождение, данные, обучение, экспорт и проверки.
- [pyproject.toml](pyproject.toml), [poetry.lock](poetry.lock) — закреплённые зависимости.
- [source-lock.json](source-lock.json) — опись исходных весов.
- [NVIDIA trainer](../cuda-training-runtime/README.md) — отдельная аппаратная ветвь.
