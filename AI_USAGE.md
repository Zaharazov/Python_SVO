# Использование ИИ

**Использован Claude.ai:**
* **Этапы А и Б** - ИИ описывает пайплайн для выполнения лабораторной работы. Часть файлов создавалась на основе черновиков от Claude, которые нужно было дополнить или исправить в соответствии с заданием. Другая часть исходно состояла из моего кода, а Claude помог его доработать и исправить.

## Этап А

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для основного функционала - `adapters.py`, `parser.py`, `schemas.py`, `services.py`
* Черновики для тестов - `conftest.py`, `test_adapter.py`, `test_parser.py`, `test_service.py`

**Что сделано мной:**

* Отчетная часть и тестовые данные - `README.md`, `AI_USAGE.md`, `data`
* Основной функционал - `errors.py`, `hashing.py`, `models.py`, `repositories.py`
* Тесты - `test_hashing.py`
* Разбор, правки и доработки черновиков Claude

## Этап Б

**Что сделано ИИ:**

* Формирование пайплайна работы
* Черновики для тестов - `conftest.py`, `test_sources.py`, `test_analyzers.py`, `test_registry_service.py`, `test_importer.py`, `test_app.py`
* Основной функционал и его корректировки - `adapters.py`, `sources.py (load_assignment)`, `__main__.py`
* Небольшие правки моих черновиков

**Что сделано мной:**

* Отчетная часть и тестовые данные - `README.md`, `AI_USAGE.md`, `data/assignments.json`
* Основной функционал и его корректировки - `models.py`, `analyzers.py`, `registry.py`, `analysis_service.py`, `sources.py`, `errors.py`, `app.py`, `importer.py`
* Разбор, правки и доработки черновиков Claude