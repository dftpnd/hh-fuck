import json
import os
import subprocess
import sys

from autopilot.store import Store


def test_summary_cli_prints_json_without_torch(tmp_path):
    db = tmp_path / "autopilot.db"
    store = Store(db)
    store.enqueue("fullstack", "Fullstack Python", "a", "Py dev", "u", "body")
    store.log_event("fullstack", "applied")
    store.close()

    env = dict(os.environ, DB_PATH=str(db))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys, autopilot.__main__ as m; m.main(); "
        "assert 'torch' not in sys.modules, 'torch imported!'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, "summary", "--profile", "fullstack"],
        cwd=root, env=env, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["applied"]["total"] == 1
    assert payload["unenriched"] == 1


def test_summary_payload_shape(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("back", "Rust разработчик", "b", "Rust dev", "u", "body")
    store.log_event("back", "applied")
    store.set_top("back", ["Go dev"])
    p = store.summary_payload(
        "back", since=None, group_names=["Backend Go", "Rust разработчик"], daily_limit=200
    )
    assert p["applied"]["total"] == 1
    assert {g["name"]: g["new"] for g in p["groups"]} == {"Backend Go": 1, "Rust разработчик": 1}
    assert p["unenriched"] == 2
    assert p["top"] == ["Go dev"]
    assert p["daily_limit"] == 200
    assert "captcha" in p and "expired" in p
    store.close()
