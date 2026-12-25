"""Run from backend with python -m scripts.timesfm_worker. HTTP steps use stdlib only."""

import argparse
import asyncio
import base64
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
import json
import math
import os
from pathlib import Path
import ssl
import sys
import time
from urllib.parse import urlsplit

from app.services.forecasting import TimesFMForecastProvider, predict_batch

MODEL = "google/timesfm-2.5-200m-pytorch"
SKIPS = {"non_final_session", "already_complete", "insufficient_history"}
MAX_RESPONSE = 16 * 1024 * 1024


@dataclass(frozen=True)
class ModelSettings:
    TIMESFM_CONTEXT_LENGTH: int
    TIMESFM_MODEL_ID: str = MODEL


class WorkerError(Exception):
    """Only fixed, non-sensitive diagnostics may be printed."""


def post(operation: str, data: dict) -> dict:
    base = urlsplit(os.environ["FORECAST_API_URL"])
    if (base.scheme != "https" or not base.hostname or base.username is not None
            or base.query or base.fragment or base.path not in ("", "/")):
        raise WorkerError("invalid_https_origin")
    token = os.environ["FORECAST_WORKER_TOKEN"]
    if not token:
        raise WorkerError("missing_token")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Cache-Control": "no-store"}
    body = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
    ca = os.environ.get("FORECAST_CA_B64")
    # A dedicated installation may trust only its own issuer. Keep hostname,
    # chain and expiry verification enabled for both trust configurations.
    context = ssl.create_default_context(
        cadata=base64.b64decode(ca, validate=True).decode("ascii") if ca else None
    )
    for delay in (0, 15, 45, 90):
        if delay:
            time.sleep(delay)
        # HTTPSConnection verifies the server certificate and never follows redirects.
        conn = HTTPSConnection(base.hostname, base.port, timeout=60, context=context)
        try:
            conn.request("POST", "/api/internal/tag-forecasts/" + operation, body, headers)
            response = conn.getresponse()
            if response.status in (408, 429, 500, 502, 503, 504):
                continue
            if response.status != 200:
                raise WorkerError(f"http_{response.status}")
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise WorkerError("oversize_response")
            result = json.loads(raw)
            if operation == "prepare" and result.get("status") == "data_not_ready":
                continue
            return result
        except (OSError, HTTPException):
            continue
        finally:
            conn.close()
    raise WorkerError("transient_error_or_data_not_ready")


def write_private(path: Path, data: dict):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(data, out, allow_nan=False)


def prepare(path: Path, retry: bool):
    batch = post("prepare", {"retry": retry})
    status = batch["status"]
    if status not in SKIPS and status != "ready":
        raise WorkerError("calendar_unavailable" if status == "calendar_unavailable" else "invalid_status")
    if status == "ready":
        if not batch["items"] or batch["model_version"] != MODEL:
            raise WorkerError("invalid_batch")
        write_private(path, batch)
    else:
        print("predicted=0 inserted=0")
    print(f"status={status} eligible={len(batch['items'])} already_saved={int(batch['already_saved'])}")


async def infer(batch: dict, provider=None) -> dict:
    identity = {key: batch[key] for key in
                ("as_of_date", "target_sessions", "model_version", "context_length", "digest")}
    series = {row["tag_id"]: row["log_returns"] for row in batch["items"]}
    horizon = len(identity["target_sessions"])
    length = identity["context_length"]
    if (identity["model_version"] != MODEL or not 1 <= length <= 252 or not 1 <= horizon <= 5
            or not series or len(series) != len(batch["items"])
            or any(not 1 <= len(values) <= length or not all(map(math.isfinite, values))
                   for values in series.values())):
        raise WorkerError("invalid_series")
    provider = provider or TimesFMForecastProvider(ModelSettings(length))
    results = await predict_batch(provider, series, horizon)
    return dict(**identity, predictions=[
        dict(tag_id=key, predicted_return_pct=value) for key, value in results.items()
    ])


def compute(path: Path, output: Path, publish: bool):
    result = asyncio.run(infer(json.loads(path.read_bytes())))
    if publish:
        write_private(output, result)
    else:
        print("inserted=0")
    print(f"predicted={len(result['predictions'])} dry_run={not publish}")


def submit(path: Path):
    payload = json.loads(path.read_bytes())
    counts = post("submit", payload)
    inserted, saved = counts["inserted"], counts["already_saved"]
    if (type(inserted) is not int or type(saved) is not int or min(inserted, saved) < 0
            or inserted + saved != len(payload["predictions"])):
        raise WorkerError("incomplete_write")
    print(f"inserted={inserted} already_saved={saved}")


async def smoke():
    from importlib.metadata import version
    import torch

    if version("timesfm") != "2.0.2" or torch.version.cuda is not None:
        raise WorkerError("invalid_cpu_environment")
    provider = TimesFMForecastProvider(ModelSettings(252))
    for length, horizon in ((20, 4), (252, 5)):
        inputs = [0.01 * math.sin(i / 7) for i in range(length)]
        await predict_batch(provider, {1: inputs}, horizon)
        print(f"smoke=ok context={length} horizon={horizon} predicted=1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["prepare", "infer", "submit", "smoke"])
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    start = time.monotonic()
    try:
        if args.step == "smoke":
            asyncio.run(smoke())
        else:
            folder = Path(os.environ["TIMESFM_WORKDIR"])
            inputs, output = folder / "inputs.json", folder / "predictions.json"
            if args.step == "prepare":
                prepare(inputs, args.retry)
            elif args.step == "infer":
                compute(inputs, output, args.publish)
            elif args.publish:
                submit(output)
            else:
                raise WorkerError("publish_flag_required")
    except Exception as exc:
        reason = str(exc) if isinstance(exc, WorkerError) else type(exc).__name__
        print(f"step={args.step} failures=1 reason={reason}", file=sys.stderr)
        return 1
    finally:
        print(f"elapsed_s={time.monotonic() - start:.2f}")
    print(f"step={args.step} failures=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
