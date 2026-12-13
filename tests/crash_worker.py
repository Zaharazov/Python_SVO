import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import async_sessionmaker

from school_lab.analyzers import LengthAnalyzer
from school_lab.app import build_application
from school_lab.jobs.failures import TransientAnalysisFailure
from school_lab.jobs.persistent import PersistentJobService
from school_lab.jobs.retry import RetryPolicy
from school_lab.models import AnalysisContext
from school_lab.parser import parse_submission
from school_lab.storage.database import open_database
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

async def crash(args):
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    value = parse_submission(payload["submission"])
    context = TypeAdapter(AnalysisContext).validate_json(json.dumps(payload["context"]), strict=True)
    release = asyncio.Event()

    class Adapter:
        calls = 0

        async def run(self, submission_id, analyzer_name, config):
            self.calls += 1
            await release.wait()
            if self.calls == 1:
                raise TransientAnalysisFailure("controlled transient failure")
            return LengthAnalyzer().analyze(value, config)

    adapter = Adapter()

    class Repository(PostgresJobRepository):
        pending_id = None

        async def complete_if_running(self, identifier, report):
            if args.point == "after_save":
                await super().complete_if_running(identifier, report)
            Path(args.state).write_text(json.dumps({
                "job_id": identifier, "pending_id": self.pending_id, "report_id": report.report_id,
                "point": args.point, "calls": adapter.calls,
            }), encoding="utf-8")
            os._exit(73 if args.point == "before_save" else 74)

    async with open_database(os.environ["TEST_DATABASE_URL"]) as database:
        engine = database.engine.execution_options(schema_translate_map={None: args.schema})
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        repository = Repository(sessions)
        await PostgresSubmissionRepository(sessions).accept(value)
        async with PersistentJobService(
            repository, adapter, build_application().analysis_service.registry,
            concurrency_limit=1, queue_limit=1, job_timeout=20,
            retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        ) as service:
            await service.submit(value.submission_id, "length", context, requested_by="user-1", idempotency_key="crash-main")
            pending = await service.submit(value.submission_id, "length", context,
                                           requested_by="user-1", idempotency_key="crash-pending")
            repository.pending_id = pending.job.job_id
            release.set()
            await service.join()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--schema", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--point", choices=("before_save", "after_save"), required=True)
    try:
        asyncio.run(crash(parser.parse_args()))
    except Exception as error:
        print(type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None