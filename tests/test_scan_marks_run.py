import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from autopilot import orchestrator
from autopilot.store import Store


def _bundle(names):
    groups = [SimpleNamespace(name=n) for n in names]
    site = SimpleNamespace(groups=lambda: groups)
    return SimpleNamespace(site=site)


def test_run_scan_marks_one_run_for_all_groups(tmp_path):
    store = Store(tmp_path / "t.db")
    settings = SimpleNamespace(profile_name="back")
    bundle = _bundle(["Backend Go", "Rust"])

    listings = SimpleNamespace(scan_group=AsyncMock(return_value=0))
    gate = SimpleNamespace(wait_if_paused=AsyncMock())

    class _Session:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    with patch.object(orchestrator, "_install_pause_gate", return_value=gate), \
         patch.object(orchestrator, "BrowserSession", return_value=_Session()), \
         patch.object(orchestrator, "_build",
                      AsyncMock(return_value=(None, listings, store))), \
         patch.object(store, "close", lambda: None):
        settings.browser_profile_dir = tmp_path
        settings.headless = True
        settings.browser_slow_mo_ms = 0
        asyncio.run(orchestrator.run_scan(settings, bundle))

    assert store.last_scan_date("back") == \
        store._conn.execute("SELECT date('now','localtime')").fetchone()[0]
    assert listings.scan_group.await_count == 2
    # Прогон скана — одна отметка, сколько бы групп он ни обошёл: иначе суточный
    # бюджет сканов (SCANS_PER_DAY в виджете) выгорает за один проход по группам.
    assert store.scans_today("back") == 1
    store.close()
