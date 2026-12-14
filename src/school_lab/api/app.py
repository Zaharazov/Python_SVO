import os
from asyncpg import PostgresError
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError, TimeoutError as PoolTimeoutError

from ..errors import AnalysisFailure, ErrorCode, SubmissionError
from ..jobs.executor import QueueFullError
from ..jobs.failures import FailureKind, classify_failure
from ..sources import load_assignment
from ..storage.app import build_persistent_application
from ..storage.database import open_database
from ..storage.repositories import PostgresDecisionRepository
from .access import ObjectNotFoundError
from .auth import TokenAuthAdapter
from .correlation import CorrelationMiddleware
from .health import check_database, router as health_router
from .routes import ApiRuntime, router

@asynccontextmanager
async def configured_runtime() -> AsyncIterator[ApiRuntime]:
    path = os.environ.get("AUTH_CONFIG")
    if not path:
        raise ValueError("Не задан AUTH_CONFIG")
    auth = TokenAuthAdapter.from_file(Path(path))
    assignment = load_assignment(Path(os.environ.get("ASSIGNMENTS_PATH", "data/assignments.json")))
    async with open_database() as database:
        async with build_persistent_application(database.sessions) as application:
            yield ApiRuntime(application.submissions, application.repository, application.service,
                             auth, {assignment.assignment_id: assignment},
                             check_database=lambda: check_database(database.sessions),
                             executor_ready=lambda: application.service.ready,
                             decisions=PostgresDecisionRepository(database.sessions))

def create_app(
    *, runtime_factory: Callable[[], AbstractAsyncContextManager[ApiRuntime]] | None = None,
) -> FastAPI:
    factory = configured_runtime if runtime_factory is None else runtime_factory

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            async with factory() as runtime:
                app.state.runtime = runtime
                try:
                    yield
                finally:
                    del app.state.runtime
        except (SQLAlchemyError, PostgresError, OSError):
            raise RuntimeError("Хранилище недоступно при запуске или остановке приложения") from None

    app = FastAPI(title="School Lab", lifespan=lifespan)
    app.add_middleware(CorrelationMiddleware)
    app.include_router(router)
    app.include_router(health_router)

    async def not_found(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Объект не найден"})

    async def submission_error(request: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, SubmissionError)
        return JSONResponse(status_code=409 if error.code == ErrorCode.CONFLICT else 422,
                            content={"detail": error.message, "code": error.code.value, "field": error.field})

    async def analysis_error(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    async def queue_full(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Очередь анализа заполнена"})

    async def storage_error(request: Request, error: Exception) -> JSONResponse:
        unavailable = isinstance(error, (PostgresError, OSError, TimeoutError, PoolTimeoutError)) or classify_failure(error).kind == FailureKind.TRANSIENT
        return JSONResponse(status_code=503 if unavailable else 500,
                            content={"detail": "Хранилище недоступно" if unavailable else "Ошибка хранилища"})

    app.add_exception_handler(ObjectNotFoundError, not_found)
    app.add_exception_handler(KeyError, not_found)
    app.add_exception_handler(SubmissionError, submission_error)
    app.add_exception_handler(AnalysisFailure, analysis_error)
    app.add_exception_handler(QueueFullError, queue_full)
    for error_type in (SQLAlchemyError, PostgresError, OSError, TimeoutError):
        app.add_exception_handler(error_type, storage_error)
    return app