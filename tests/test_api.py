"""HTTP API tests against a real uvicorn server (validation, SSE, approval flow)."""
import json
import os
import socket
import subprocess
import sys
import time

import pytest
import requests

from tests.conftest import ROOT


@pytest.fixture
def server(env, monkeypatch):
    """A live server; module-level requests.get/post/put go through a session signed in as the test editor."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--port", str(port), "--log-level",
                             "warning"], cwd=ROOT, env={**os.environ}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            requests.get(base + "/api/health", timeout=1)
            break
        except requests.ConnectionError:
            time.sleep(0.2)
    from tests.conftest import login_session
    s = login_session(base)
    for verb in ("get", "post", "put", "delete"):
        monkeypatch.setattr(requests, verb, getattr(s, verb))
    yield base
    proc.terminate()
    proc.wait(10)


def wait(base, rid, statuses=("awaiting_approval", "completed", "failed")):
    for _ in range(120):
        v = requests.get(f"{base}/api/runs/{rid}").json()
        if v["status"] in statuses:
            return v
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_validation_errors(server):
    assert requests.post(server + "/api/runs", data="{bad").status_code == 400
    r = requests.post(server + "/api/runs", json={"manuscript_id": "MS-001", "unexpected": 1})
    assert r.status_code == 422
    assert requests.post(server + "/api/runs", json={"manuscript_id": "NOPE"}).status_code == 404
    r = requests.post(server + "/api/manuscripts", json={"title": "x", "abstract": "short", "authors": []})
    assert r.status_code == 422 and r.json()["details"]
    assert requests.get(server + "/api/runs/run-missing").status_code == 404


def test_create_manuscript_run_stream_and_approve(server):
    ms = {"id": "MS-NEW", "title": "Graph neural networks for traffic forecasting on road sensor graphs",
          "abstract": "We study traffic forecasting with graph neural networks and spectral graph convolution over "
                      "road sensor graphs, and show gains on two public benchmarks.",
          "keywords": ["traffic forecasting", "graph neural networks"],
          "authors": [{"name": "New Author", "email": "new@nowhere.org"}]}
    assert requests.post(server + "/api/manuscripts", json=ms).status_code == 201
    assert requests.post(server + "/api/manuscripts", json=ms).status_code == 409
    rid = requests.post(server + "/api/runs", json={"manuscript_id": "MS-NEW"}).json()["run_id"]
    seen, end = set(), None
    with requests.get(f"{server}/api/runs/{rid}/events", stream=True, timeout=90) as s:
        ev = None
        for line in s.iter_lines(decode_unicode=True):
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                d = json.loads(line[5:])
                if ev == "end":
                    end = d
                    break
                seen.add(d["type"])
    assert end["status"] == "awaiting_approval"
    assert {"node_start", "candidate_vetted", "interrupt"} <= seen
    v = wait(server, rid)
    # The new author is not in the database -> nothing may be CLEAR (unresolved author rule).
    assert any("not found" in w for w in v["warnings"]) and v["shortlist"] == []


def test_full_approval_over_http(server):
    rid = requests.post(server + "/api/runs", json={"manuscript_id": "MS-002"}).json()["run_id"]
    v = wait(server, rid)
    top = v["shortlist"][0]["author_id"]
    r = requests.post(f"{server}/api/runs/{rid}/approve", json={"reviewer_ids": [top], "editor": "t"})
    assert r.status_code == 202
    v = wait(server, rid, ("completed", "failed"))
    assert v["status"] == "completed" and v["invitations"][0]["reviewer_id"] == top
    rep = requests.get(f"{server}/api/runs/{rid}/report").json()
    assert rep["totals"]["tool_calls"] > 0 and "send_invitations" in rep["node_ms"]
    assert requests.post(f"{server}/api/runs/{rid}/approve", json={"reviewer_ids": [top]}).status_code == 409
