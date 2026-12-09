"""Validate remote schemas in a killable process, never on the agent thread."""

import asyncio
import json
import sys
from pathlib import Path


async def validate_arguments(schema, arguments, stop_event, *, timeout=5):
    if stop_event.is_set():
        raise InterruptedError("MCP validation stopped")
    try:
        payload = json.dumps({"schema": schema, "arguments": arguments}, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False
    if len(payload) > 1_048_576:
        return False
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(Path(__file__).resolve()),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)

    async def stopped():
        while not stop_event.is_set():
            await asyncio.sleep(0.05)

    communication = asyncio.create_task(process.communicate(payload))
    cancellation = asyncio.create_task(stopped())
    try:
        done, _ = await asyncio.wait((communication, cancellation), timeout=timeout,
                                     return_when=asyncio.FIRST_COMPLETED)
        if cancellation in done:
            raise InterruptedError("MCP validation stopped")
        if communication not in done:
            raise TimeoutError("MCP validation timed out")
        output, _ = communication.result()
        return process.returncode == 0 and output == b"valid"
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        cancellation.cancel()
        await asyncio.gather(communication, cancellation, return_exceptions=True)
        await process.wait()


def _main():
    from jsonschema.validators import validator_for
    from referencing import Registry

    try:
        payload = json.loads(sys.stdin.buffer.read(1_048_577))
        schema = payload["schema"]
        cls = validator_for(schema)
        cls.check_schema(schema)
        cls(schema, registry=Registry()).validate(payload["arguments"])
    except Exception:
        sys.stdout.write("invalid")
    else:
        sys.stdout.write("valid")


if __name__ == "__main__":
    _main()
