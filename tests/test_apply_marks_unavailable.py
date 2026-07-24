import asyncio
from types import SimpleNamespace

import numpy as np

from autopilot import embed
from autopilot.site.base import ResponseUnavailable
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store):
    flt = SimpleNamespace(daily_limit=200, max_per_run=42)
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def test_apply_marks_unavailable_and_continues(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Первая", "u1", "rust", _vec())
    store.enqueue("p", "Rust", "2", "Вторая", "u2", "rust", _vec())
    store.enrich_row("p", "1", "полное описание один", "2026-07-01", _vec())
    store.enrich_row("p", "2", "полное описание два", "2026-07-02", _vec())

    hunter = _hunter(store)
    seen = []

    async def fake_handle_one(listing):
        seen.append(listing.id)
        raise ResponseUnavailable(listing.title)

    hunter._handle_one = fake_handle_one
    handled = asyncio.run(hunter.apply_from_queue())

    assert handled == 2, "проход не должен прерываться на недоступной"
    assert set(seen) == {"1", "2"}
    assert store.candidates_for("p") == [], "обе помечены unavailable и ушли из пула"
