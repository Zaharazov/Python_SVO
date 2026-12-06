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

* **Этап А** - ИИ описывает пайплайн для выполнения лабораторной работы. Часть файлов создавалась на основе черновиков от Codex, которые нужно было дополнить или исправить в соответствии с заданием. Другая часть исходно состояла из моего кода, а Codex помог его доработать и исправить.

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
