"""Сухой прогон напоминалки о зависших чатах: что бы ушло в Telegram.

Ничего не отправляет и в БД не пишет — транспорт подменён заглушкой, дедуп считается
на копии базы в /tmp.

Запуск (бот ОСТАНОВЛЕН): .venv/bin/python scripts/dry_stale_reminders.py --profile llm
"""
from __future__ import annotations

import argparse
import asyncio
import shutil
import tempfile
from pathlib import Path

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.site.hh import HhAdapter
from autopilot.store import Store
from autopilot.tasks.chat_reminder import StaleChatReminder
from autopilot.tasks.notifier import OutcomeNotifier


class DryTransport:
    enabled = True

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> int:
        self.sent.append(text)
        return len(self.sent)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="llm")
    args = ap.parse_args()

    s = Settings()
    s.profile_name = args.profile
    s.headless = True
    if args.profile != "fullstack":
        s.browser_profile_dir = s.db_path.parent / "profiles" / args.profile / "browser-profile"
    bundle = load_site_bundle(s.config_path, s.config_path.parent / "profiles" / f"{args.profile}.yaml")

    tmp = Path(tempfile.mkdtemp()) / "dry.db"
    shutil.copy(s.db_path, tmp)  # копия: отметки дедупа не попадут в боевую базу
    store = Store(tmp)
    tx = DryTransport()
    notifier = OutcomeNotifier(tx, store, args.profile, s.db_path.parent, bundle.resume_url)

    async with BrowserSession(s.browser_profile_dir, s.headless, 0) as session:
        adapter = HhAdapter(await session.page(), bundle.site, s.cv_path)
        await adapter.open_chat()
        await adapter.set_unread_filter(False)
        sent = await StaleChatReminder(adapter, store, notifier).run()

    store.close()
    print(f"\n=== ушло бы напоминаний: {sent} ===")
    for text in tx.sent:
        print("-" * 70)
        print(text)


if __name__ == "__main__":
    asyncio.run(main())
