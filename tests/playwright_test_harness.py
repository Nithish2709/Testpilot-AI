"""Test-only child worker harness for offline Playwright workflow action tests.

Mounts an in-memory Playwright route handler for https://authorized-app.example.com/**
so Chromium renders real HTML DOM pages and executes actions without network traffic.
"""

import argparse
import os
from pathlib import Path
import sys
import time

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.execution.playwright_worker import run_worker_from_files  # noqa: E402

OFFLINE_APP_HTML = """<!doctype html>
<html>
<head><title>TestPilot Offline Target</title></head>
<body>
  <main data-testid="app-shell">
    <h1 id="page-title">Offline Workspace</h1>
    <form id="demo-form">
      <label for="email-input">Work Email</label>
      <input id="email-input" name="email" type="text" placeholder="Enter your email" />

      <label for="password-input">Password</label>
      <input id="password-input" name="password" type="password" value="pw_field_secret_888" />

      <label for="role-select">Account Role</label>
      <select id="role-select" name="role">
        <option value="viewer">Viewer</option>
        <option value="editor">Editor</option>
        <option value="admin">Admin</option>
      </select>

      <input id="agree-terms" type="checkbox" />
      <label for="agree-terms">Accept Terms</label>

      <input id="subscribe-news" type="checkbox" checked />
      <label for="subscribe-news">Subscribe Updates</label>

      <button id="submit-btn" type="button" data-action="save">Save Preferences</button>
    </form>

    <div id="status-banner" data-testid="status-banner" style="display:none;">Preferences Saved</div>
    <div id="hidden-secret-panel" data-testid="hidden-secret-panel" style="display:none;">tok_live_SuperSensitive999</div>
    <div id="sensitive-box" data-testid="sensitive-box">Account Key: tok_live_SuperSensitive999</div>
    <p class="hint-text">Interactive Offline Mode</p>
  </main>

  <script>
    document.getElementById("submit-btn").addEventListener("click", function () {
      setTimeout(function () {
        document.getElementById("status-banner").style.display = "block";
      }, 150);
    });
  </script>
</body>
</html>
"""

SLOW_PAGE_HTML = """<!doctype html>
<html>
<body>
  <h1>Slow Control Page</h1>
  <button id="slow-btn" type="button">Continue</button>
</body>
</html>
"""


def _install_offline_routes(context, _ctx_idx: int) -> None:
    signal_file = os.environ.get("TESTPILOT_PW_STEP1_SIGNAL_FILE")

    def _handle_route(route):
        req_url = route.request.url
        if req_url.endswith("/slow"):
            time.sleep(0.4)
            route.fulfill(status=200, content_type="text/html", body=SLOW_PAGE_HTML)
        elif req_url.endswith("/empty"):
            route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body></body></html>")
        else:
            route.fulfill(status=200, content_type="text/html", body=OFFLINE_APP_HTML)
            if signal_file:
                try:
                    Path(signal_file).write_text("ready", encoding="utf-8")
                except Exception:
                    pass

    context.route("https://authorized-app.example.com/**", _handle_route)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stop-flag", required=True)
    args = parser.parse_args()

    return run_worker_from_files(
        Path(args.input),
        Path(args.output),
        Path(args.stop_flag),
        context_init_hook=_install_offline_routes,
    )


if __name__ == "__main__":
    raise SystemExit(main())
