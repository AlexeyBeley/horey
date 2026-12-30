"""
Fixtures: fake GitHub client, fake clock, configuration, monitor, app client.
"""

# pylint: disable=missing-function-docstring, redefined-outer-name

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from horey.github_ui.github_ui_configuration_policy import GithubUIConfigurationPolicy
from horey.github_ui.monitor import GithubUIMonitor

OWNER = "org-horey"
PAT = "pat-horey-0000000000"
CONTROL_TOKEN = "control-token-horey-0000"
START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    """
    Callable returning a settable tz-aware UTC time.
    """

    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def make_run(run_id, run_number=None, status="completed", conclusion="success", created_at=None,
             head_branch="main", event="workflow_dispatch", display_title="component_horey", run_attempt=1):
    created_at = created_at or START
    if isinstance(created_at, datetime):
        created_at = created_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": run_id, "run_number": run_number if run_number is not None else run_id,
            "run_attempt": run_attempt, "status": status, "conclusion": conclusion,
            "created_at": created_at, "updated_at": created_at, "head_branch": head_branch, "event": event,
            "display_title": display_title,
            "html_url": f"https://github.com/{OWNER}/repo-horey/actions/runs/{run_id}"}


class FakeGithubClient:
    """
    Scripted get_conditional / analyze_workflow_run_failures with call counters.

    runs[(repo, workflow_file)] = [run dicts]; pages are split by per_page.
    errors[(repo, workflow_file)] = exception to raise.
    """

    def __init__(self):
        self.runs = {}
        self.errors = {}
        self.calls = []
        self.note_calls = []
        self.notes = {}
        self.note_errors = {}
        self.headers = {"X-RateLimit-Remaining": "4900", "X-RateLimit-Limit": "5000", "X-RateLimit-Reset": "1767272400"}
        self.block_event = None
        self.entered_event = threading.Event()
        self.lock = threading.Lock()

    @staticmethod
    def key_of(path):
        parts = path.strip("/").split("/")
        return parts[2], parts[5]

    def get_conditional(self, request_path, params=None, etag=None, timeout=60):
        with self.lock:
            self.calls.append({"path": request_path, "params": dict(params or {}), "etag": etag, "timeout": timeout})
        self.entered_event.set()
        if self.block_event is not None:
            self.block_event.wait(5)
        key = self.key_of(request_path)
        if key in self.errors:
            raise self.errors[key]
        per_page = params["per_page"]
        page = params.get("page", 1)
        runs = self.runs.get(key, [])[(page - 1) * per_page: page * per_page]
        new_etag = '"' + hashlib.sha256(json.dumps(runs, sort_keys=True).encode()).hexdigest()[:16] + '"'
        if etag == new_etag:
            return 304, new_etag, None, dict(self.headers)
        return 200, new_etag, {"total_count": len(runs), "workflow_runs": runs}, dict(self.headers)

    def analyze_workflow_run_failures(self, repo_name, run_id, run_attempt=None, context_lines=10):
        with self.lock:
            self.note_calls.append((repo_name, run_id, run_attempt, context_lines))
        if run_id in self.note_errors:
            raise self.note_errors[run_id]
        return self.notes.get(run_id, [{"job_name": "build", "failed_steps": [{"name": "compile"}],
                                        "errors": [{"line": "##[error]Process completed with exit code 1."}]}])


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def configuration():
    configuration = GithubUIConfigurationPolicy()
    configuration.github_owner = OWNER
    configuration.github_pat = PAT
    configuration.control_token = CONTROL_TOKEN
    return configuration


@pytest.fixture
def github_client():
    return FakeGithubClient()


@pytest.fixture
def monitor(configuration, github_client, clock):
    return GithubUIMonitor(configuration, github_client=github_client, clock=clock)


@pytest.fixture
def client(configuration, monitor):
    # pylint: disable=import-outside-toplevel
    from fastapi.testclient import TestClient
    from horey.github_ui.server import create_app
    return TestClient(create_app(configuration, monitor), base_url="http://127.0.0.1:8080")


@pytest.fixture
def auth():
    return {"X-GitHub-UI-Token": CONTROL_TOKEN}
