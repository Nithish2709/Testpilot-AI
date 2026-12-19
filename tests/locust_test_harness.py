"""Test-only child worker harness that patches gevent first, mounts an in-memory HTTP adapter,
and delegates execution to app.execution.locust_worker.run_worker_from_files().

Lives strictly under tests/ so production app/execution/ contains zero mock transports.
"""

from gevent import monkey  # noqa: E402

monkey.patch_all()

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402

from requests import Response  # noqa: E402
from requests.adapters import BaseAdapter  # noqa: E402

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.execution.locust_worker import run_worker_from_files  # noqa: E402


class _ControlledChildHTTPAdapter(BaseAdapter):
    """Deterministic in-memory adapter returning 200 OK or 500 JSON based on path/env."""

    def __init__(self, fail_path: str | None = None, delay_s: float = 0.005) -> None:
        self.fail_path = fail_path
        self.delay_s = delay_s

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if self.delay_s > 0:
            time.sleep(self.delay_s)

        path = request.path_url.split("?")[0]
        resp = Response()
        resp.request = request
        resp.url = request.url
        resp.headers["Content-Type"] = "application/json"

        if self.fail_path and path == self.fail_path:
            resp.status_code = 500
            resp._content = json.dumps({"error": "simulated failure", "status": "error"}).encode("utf-8")
        else:
            resp.status_code = 200
            resp._content = json.dumps({"status": "ok", "method": request.method, "path": path}).encode("utf-8")
        return resp

    def close(self) -> None:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stop-flag", required=True)
    args = parser.parse_args()

    fail_path = os.environ.get("TESTPILOT_MOCK_FAIL_PATH") or None
    delay_s = float(os.environ.get("TESTPILOT_MOCK_DELAY_S", "0.005"))
    ready_flag = os.environ.get("TESTPILOT_READY_FLAG")
    if ready_flag:
        try:
            Path(ready_flag).write_text("ready", encoding="utf-8")
        except OSError:
            pass

    return run_worker_from_files(
        Path(args.input),
        Path(args.output),
        Path(args.stop_flag),
        http_adapter_factory=lambda: _ControlledChildHTTPAdapter(fail_path=fail_path, delay_s=delay_s),
    )


if __name__ == "__main__":
    raise SystemExit(main())
