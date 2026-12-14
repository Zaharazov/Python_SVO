import asyncio
from typing import cast

from asyncpg import PostgresError
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..storage.models import AnalysisAttemptRow, AnalysisJobRow, AnalysisReportRow, SubmissionRow, TeacherDecisionRow
from .routes import ApiRuntime

router = APIRouter()

async def check_database(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as session:
        for model in (SubmissionRow, AnalysisJobRow, AnalysisReportRow, AnalysisAttemptRow, TeacherDecisionRow):
            await session.execute(select(model).limit(0))

@router.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "alive"}

@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    runtime = cast(ApiRuntime | None, getattr(request.app.state, "runtime", None))
    ready = runtime is not None
    try:
        async with asyncio.timeout(2):
            if runtime is not None:
                if runtime.executor_ready is not None:
                    ready = runtime.executor_ready()
                if ready and runtime.check_database is not None:
                    await runtime.check_database()
    except (SQLAlchemyError, PostgresError, OSError, TimeoutError):
        ready = False
    return JSONResponse({"status": "ready" if ready else "not_ready"}, status_code=200 if ready else 503)