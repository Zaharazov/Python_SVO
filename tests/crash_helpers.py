import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

async def run_crash_worker(schema, raw, context, directory, point):
    payload = directory / "crash_input.json"
    state = directory / "crash_state.json"
    payload.write_text(json.dumps({"submission": raw, "context": asdict(context)}, ensure_ascii=False), encoding="utf-8")
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name("crash_worker.py")),
        "--schema", schema, "--input", str(payload), "--state", str(state), "--point", point,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 40)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == (73 if point == "before_save" else 74), (
        f"Crash worker stopped unexpectedly: {process.returncode}; diagnostic: "
        f"{stderr.decode('utf-8', errors='replace').strip()}"
    )
    assert not stdout
    events = [json.loads(line) for line in stderr.decode("utf-8").splitlines()]
    assert events and all("job_id" in event and "correlation_id" in event for event in events)
    result = json.loads(state.read_text(encoding="utf-8"))
    assert result["point"] == point and result["calls"] == 2
    result["events"] = events
    return result