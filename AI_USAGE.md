# Использование ИИ

## Лабораторная работа 1

**Использован Claude.ai:**

* **Этапы А и Б** - ИИ описывает пайплайн для выполнения лабораторной работы. Часть файлов создавалась на основе черновиков от Claude, которые нужно было дополнить или исправить в соответствии с заданием. Другая часть исходно состояла из моего кода, а Claude помог его доработать и исправить.

### Этап А

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для основного функционала - `adapters.py`, `parser.py`, `schemas.py`, `services.py`
* Черновики для тестов - `conftest.py`, `test_adapter.py`, `test_parser.py`, `test_service.py`

**Что сделано мной:**

* Отчетная часть и тестовые данные - `README.md`, `AI_USAGE.md`, `data`
* Основной функционал - `errors.py`, `hashing.py`, `models.py`, `repositories.py`
* Тесты - `test_hashing.py`
* Разбор, правки и доработки черновиков Claude

### Этап Б

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов - `conftest.py`, `test_sources.py`, `test_analyzers.py`, `test_registry_service.py`, `test_importer.py`, `test_app.py`
* Основной функционал и его корректировки - `adapters.py`, `sources.py (load_assignment)`, `__main__.py`
* Небольшие правки моих черновиков

**Что сделано мной:**

* Отчетная часть и тестовые данные - `README.md`, `AI_USAGE.md`, `data/assignments.json`
* Основной функционал и его корректировки - `models.py`, `analyzers.py`, `registry.py`, `analysis_service.py`, `sources.py`, `errors.py`, `app.py`, `importer.py`
* Разбор, правки и доработки черновиков Claude

## Лабораторная работа 2

**Использован Codex (ChatGPT):**

* **Этапы А и Б** - ИИ описывает пайплайн для выполнения лабораторной работы. Часть файлов создавалась на основе черновиков от Codex, которые нужно было дополнить или исправить в соответствии с заданием. Другая часть исходно состояла из моего кода, а Codex помог его доработать и исправить.

### Этап А

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов - `test_similarity_cache.py`, `test_similarity_sources.py`, `test_similarity_configuration.py`, `test_similarity_repositories.py`, `test_similarity_cli.py`, `test_similarity_data.py`, `test_similarity_benchmark.py`
* Черновики основного функционала и их корректировки - `similarity/models.py`, `similarity/configuration.py`, `similarity/repositories.py`, `similarity/cli.py`, `similarity/__main__.py`, `similarity/__init__.py`
* Отчетная часть и тестовые данные - `README.md`, `lab2_pairs.jsonl`, `lab2_cases.jsonl`, `lab2_split.json`, `lab2_config.json`
* Правки моих черновиков

**Что сделано мной:**

* Черновики для тестов - `test_similarity_features.py`, `test_similarity_comparison.py`, `test_similarity_service.py`
* Отчетная часть и тестовые данные - `AI_USAGE.md`, `lab2_submissions.jsonl`, `lab2_assignments.json`
* Черновики основного функционала и их корректировки - `similarity/features.py`, `similarity/comparison.py`, `similarity/service.py`, `similarity/sources.py`, `similarity/cache.py`, `similarity/benchmark.py`
* Разбор, правки и доработки черновиков Codex

### Этап Б

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов - `test_similarity_index.py`, `test_similarity_experiments.py`, `test_similarity_retrieval_experiment.py`, `test_similarity_diagnostics.py`, `test_similarity_profiling.py`, `test_similarity_service.py`, `test_similarity_cli.py`
* Черновики основного функционала и их корректировки - `similarity/experiments.py`, `similarity/diagnostics.py`, `similarity/profiling.py`, `similarity/service.py`, `similarity/cli.py`
* Отчетная часть - `README.md`
* Правки моих черновиков

**Что сделано мной:**

* Черновики для тестов - `test_similarity_evaluation.py`, `test_similarity_benchmark.py`
* Отчетная часть - `AI_USAGE.md`
* Черновики основного функционала и их корректировки - `similarity/index.py`, `similarity/evaluation.py`, `similarity/retrieval_experiment.py`, `similarity/benchmark.py`
* Разбор, правки и доработки черновиков Codex

## Лабораторная работа 3

**Использован Codex (ChatGPT):**

* **Этапы А и Б** - ИИ описывает пайплайн для выполнения лабораторной работы. Большинство файлов создавалось на основе черновиков от Codex, которые нужно было дополнить или исправить в соответствии с заданием.

### Этап А

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов - `job_helpers.py`, `test_jobs.py`, `test_job_adapters.py`, `test_job_executor.py`, `test_job_service.py`, `test_job_app.py`, `test_job_benchmark.py`
* Черновики основного функционала и их корректировки - `jobs/__init__.py`, `jobs/models.py`, `jobs/repository.py`, `jobs/adapters.py`, `jobs/executor.py`, `jobs/service.py`, `jobs/app.py`, `jobs/benchmark.py`
* Отчетная часть - `README.md`

**Что сделано мной:**

* Отчетная часть - `AI_USAGE.md`
* Разбор, правки и доработки черновиков Codex

### Этап Б

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов API - `api_helpers.py`, `test_api_access.py`, `test_api_auth.py`, `test_api_postgresql.py`, `test_api_routes.py`
* Черновики для тестов заданий - `test_job_requests.py`, `test_jobs.py`, `test_persistent_jobs.py`, `test_persistent_jobs_postgresql.py`
* Черновики для тестов хранения и миграций - `postgres_helpers.py`, `test_database.py`, `test_migrations.py`, `test_migrations_postgresql.py`, `test_postgres_job_requests.py`, `test_postgres_repositories.py`, `test_storage_models.py`, `test_storage_serialization.py`
* Черновики основного функционала API и их корректировки - `api/__init__.py`, `api/access.py`, `api/app.py`, `api/auth.py`, `api/routes.py`, `api/schemas.py`
* Черновики основного функционала заданий и их корректировки - `jobs/persistent.py`, `jobs/repository.py`, `jobs/requests.py`
* Черновики основного функционала хранения и их корректировки - `storage/__init__.py`, `storage/app.py`, `storage/database.py`, `storage/models.py`, `storage/repositories.py`, `storage/serialization.py`
* Настройка зависимостей и миграций - `pyproject.toml`, `alembic.ini`, `migrations/env.py`, `migrations/script.py.mako`, `migrations/versions/0001_initial_storage.py`
* Отчетная часть - `README.md`

**Что сделано мной:**

* Отчетная часть - `AI_USAGE.md`
* Разбор, правки и доработки черновиков Codex
* Установка и настройка локальной PostgreSQL, запуск миграций, тестов и проверка HTTP API

## Лабораторная работа 4

**Использован Codex (ChatGPT):**

* **Этапы А и Б** - ИИ описывает пайплайн для выполнения лабораторной работы. Большинство файлов создавалось на основе черновиков от Codex, которые нужно было дополнить или исправить в соответствии с заданием.

### Этап А

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов API - `api_helpers.py`, `test_api_correlation.py`, `test_api_health.py`, `test_api_postgresql.py`, `test_health_postgresql.py`
* Черновики для тестов заданий и повторов - `test_job_failures.py`, `test_job_retry.py`, `test_job_telemetry.py`, `test_persistent_jobs.py`, `test_persistent_jobs_postgresql.py`, `test_persistent_retries_postgresql.py`
* Черновики для crash-проверок и сохранения результатов - `crash_helpers.py`, `crash_worker.py`, `test_crash_recovery_postgresql.py`, `test_result_recovery_postgresql.py`
* Черновики для тестов хранения, миграций и журналов - `test_database.py`, `test_migrations.py`, `test_migrations_postgresql.py`, `test_storage_models.py`, `test_telemetry_postgresql.py`
* Черновики основного функционала API и их корректировки - `api/app.py`, `api/correlation.py`, `api/health.py`, `api/routes.py`
* Черновики основного функционала заданий и их корректировки - `jobs/adapters.py`, `jobs/failures.py`, `jobs/models.py`, `jobs/persistent.py`, `jobs/retry.py`, `jobs/telemetry.py`
* Черновики основного функционала хранения и их корректировки - `storage/app.py`, `storage/database.py`, `storage/models.py`, `storage/repositories.py`
* Настройка проверки типов и миграций - `pyproject.toml`, `migrations/versions/0002_analysis_attempts.py`
* Отчетная часть - `README.md`

**Что сделано мной:**

* Отчетная часть - `AI_USAGE.md`
* Разбор, правки и доработки черновиков Codex

### Этап Б

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов API - `api_helpers.py`, `test_api_decisions.py`, `test_api_decisions_postgresql.py`
* Черновики для тестов решений, хранения и миграций - `test_teacher_decisions.py`, `test_decisions_postgresql.py`, `test_storage_models.py`, `test_migrations.py`, `test_migrations_postgresql.py`
* Черновики для тестов Docker-запуска - `test_container_entrypoint.py`, `test_compose_integration.py`
* Доработка тестов исполнителя заданий - `test_job_executor.py`
* Черновики модели решения преподавателя и их корректировки - `models.py`
* Черновики основного функционала API и их корректировки - `api/access.py`, `api/app.py`, `api/health.py`, `api/routes.py`, `api/schemas.py`, `api/entrypoint.py`
* Черновики основного функционала хранения и их корректировки - `storage/models.py`, `storage/repositories.py`
* Исправление отмены заданий при закрытии исполнителя - `jobs/executor.py`
* Настройка миграций - `migrations/versions/0003_teacher_decisions.py`
* Настройка Docker-запуска - `Dockerfile`, `compose.yaml`, `.env.example`, `.dockerignore`, `.gitignore`
* Отчетная часть - `README.md`

**Что сделано мной:**

* Отчетная часть - `AI_USAGE.md`
* Разбор, правки и доработки черновиков Codex