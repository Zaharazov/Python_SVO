import asyncio
import json
import math
import platform
from collections import Counter
from dataclasses import asdict, dataclass
from statistics import median
from time import perf_counter, sleep

from ..analyzers import LengthAnalyzer
from ..app import build_application
from ..hashing import stable_hash
from ..models import AIDeclaration, AnalysisContext, AnalysisReport, Assignment, Submission
from .app import build_job_application
from .models import JobStatus

class _DelayedLengthAnalyzer(LengthAnalyzer):
    analyzer_id = "delayed-length"

    def __init__(self, delay: float) -> None:
        self.delay = delay

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        sleep(self.delay)
        return super().analyze(submission, context)

@dataclass(frozen=True, slots=True)
class _BatchRun:
    seconds: float
    throughput_jobs_per_second: float | None
    statuses: dict[str, int]
    errors: int
    outcome_hash: str

async def _run_batch(
    corpus: list[Submission], context: AnalysisContext, *, concurrency: int,
    analyzer: str, delay: float, job_timeout: float,
) -> _BatchRun:
    base = build_application()
    if analyzer == "delayed-length":
        base.analysis_service.registry.register(analyzer, lambda: _DelayedLengthAnalyzer(delay))
    async with build_job_application(
        application=base, concurrency_limit=concurrency, queue_limit=len(corpus), job_timeout=job_timeout,
    ) as app:
        for submission in corpus:
            base.submission_service.accept(submission)
        started = perf_counter()
        jobs = [app.service.submit(s.submission_id, analyzer, context) for s in corpus]
        await app.executor.join()
        elapsed = perf_counter() - started
        statuses = Counter(app.service.get(job.job_id).status.value for job in jobs)
        outcomes = []
        for job in jobs:
            report = app.service.get_report(job.job_id)
            error = app.service.get_error(job.job_id)
            outcomes.append({
                "submission_id": job.submission_id, "status": app.service.get(job.job_id).status.value,
                "error": None if error is None else asdict(error),
                "findings": None if report is None else [asdict(f) for f in report.findings],
            })
        return _BatchRun(
            seconds=elapsed,
            throughput_jobs_per_second=len(jobs) / elapsed if elapsed else None,
            statuses={status.value: statuses[status.value] for status in JobStatus},
            errors=len(jobs) - statuses[JobStatus.SUCCEEDED.value],
            outcome_hash=stable_hash(outcomes),
        )

async def run_benchmark(
    *, jobs: int = 20, concurrency_limit: int = 3, repeats: int = 3,
    source_lines: int = 1000, delay_seconds: float = 0.02, job_timeout: float = 5,
) -> dict[str, object]:
    for name, value, minimum in (
        ("jobs", jobs, 1), ("concurrency_limit", concurrency_limit, 2),
        ("repeats", repeats, 3), ("source_lines", source_lines, 1),
    ):
        if type(value) is not int or value < minimum:
            raise ValueError(f"{name} должен быть целым числом не меньше {minimum}")
    for name, duration in (("delay_seconds", delay_seconds), ("job_timeout", job_timeout)):
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
            raise ValueError(f"Некорректное значение {name}")
    if job_timeout == 0:
        raise ValueError("job_timeout должен быть положительным")
    source = "".join(f"value_{i} = {i}\n" for i in range(source_lines))
    context = AnalysisContext(Assignment("benchmark", "", ()))
    corpus = [Submission(
        schema_version=1, submission_id=f"load-{i}", student_id=f"student-{i}",
        assignment_id="benchmark", submitted_at="2026-01-01T00:00:00+00:00", text="", code=source,
        template_id=None, ai_declaration=AIDeclaration(False, None, None, True),
    ) for i in range(jobs)]
    workloads = []
    for workload, analyzer in (("cpu", "length"), ("delayed", "delayed-length")):
        runs: dict[str, list[dict[str, object]]] = {"sequential": [], "concurrent": []}
        seconds: dict[str, list[float]] = {"sequential": [], "concurrent": []}
        hashes: set[str] = set()
        for repeat in range(repeats):
            order = ("sequential", "concurrent") if repeat % 2 == 0 else ("concurrent", "sequential")
            for mode in order:
                result = await _run_batch(
                    corpus, context, concurrency=1 if mode == "sequential" else concurrency_limit,
                    analyzer=analyzer, delay=delay_seconds, job_timeout=job_timeout,
                )
                runs[mode].append(asdict(result))
                seconds[mode].append(result.seconds)
                hashes.add(result.outcome_hash)
        sequential, concurrent = median(seconds["sequential"]), median(seconds["concurrent"])
        workloads.append({
            "workload": workload, "analyzer_id": analyzer, "analyzer_version": "1.0",
            "description": "LengthAnalyzer on synthetic Python text" if workload == "cpu" else
                           "Fixed blocking delay followed by the same LengthAnalyzer; simulated waiting, not real network I/O",
            "config_hash": stable_hash(context.config_payload()),
            "modes": {mode: {
                "concurrency_limit": 1 if mode == "sequential" else concurrency_limit,
                "runs": runs[mode], "seconds_median": median(seconds[mode]),
                "throughput_median": median(jobs / elapsed for elapsed in seconds[mode]) if all(seconds[mode]) else None,
            } for mode in runs},
            "speedup_sequential_over_concurrent": sequential / concurrent if concurrent else None,
            "outcomes_equivalent": len(hashes) == 1,
        })
    return {
        "schema_version": 1, "implementation_version": "1",
        "execution_model": "ThreadPoolExecutor; one worker for sequential, concurrency_limit workers for concurrent",
        "timing_scope": "job_submission_through_physical_completion; cold_thread_start_included",
        "excluded_from_timing": ["application_setup", "submission_loading", "shutdown", "result_export"],
        "throughput_definition": "all completed jobs, including errors, divided by wall time",
        "errors_definition": "all jobs whose final status is not succeeded",
        "durability": "in_memory_only; jobs_and_reports_are_lost_on_restart",
        "seed": None, "randomness": "none; fixed deterministic corpus; alternating mode order",
        "environment": {"python": platform.python_version(), "platform": platform.platform(), "processor": platform.processor()},
        "parameters": {"jobs": jobs, "concurrency_limit": concurrency_limit, "queue_limit": jobs,
                       "repeats": repeats, "source_lines": source_lines,
                       "delay_seconds": delay_seconds, "job_timeout": job_timeout},
        "corpus_hash": stable_hash([asdict(s) for s in corpus]), "workloads": workloads,
    }

if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_benchmark()), ensure_ascii=False, indent=2))