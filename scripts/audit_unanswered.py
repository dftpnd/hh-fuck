"""Read-only аудит чатов профиля: какие диалоги остались БЕЗ НАШЕГО ответа.

Ничего не отправляет и не закрывает: только читает список диалогов и треды.
Для каждого чата определяет автора последнего сообщения; «без ответа» = последнее
сообщение от работодателя. Дополнительно помечает контакты (тг/почта/телефон/ссылка).

Запуск (бот ОСТАНОВЛЕН):
  .venv/bin/python scripts/audit_unanswered.py --profile llm [--max-age 30] [--list-only]
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.site.hh import HhAdapter
from autopilot.tasks import chat_rules


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="llm")
    ap.add_argument("--max-age", type=int, default=60, help="не смотреть чаты старше N дней")
    ap.add_argument("--list-only", action="store_true", help="только список ячеек, не открывать чаты")
    ap.add_argument("--all", action="store_true",
                    help="открывать даже чаты со статусом «Отклик на вакансию» (нет входящих)")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    s = Settings()
    s.profile_name = args.profile
    s.headless = True
    if args.profile != "fullstack":
        s.browser_profile_dir = s.db_path.parent / "profiles" / args.profile / "browser-profile"
    overlay = s.config_path.parent / "profiles" / f"{args.profile}.yaml"
    bundle = load_site_bundle(s.config_path, overlay)

    async with BrowserSession(s.browser_profile_dir, s.headless, 0) as session:
        page = await session.page()
        hh = HhAdapter(page, bundle.site, s.cv_path)
        await hh.open_chat()
        await hh.set_unread_filter(False)
        entries = await hh.chat_list_entries(recent_only=False)
        print(f"всего ячеек в списке: {len(entries)}")
        fresh = [e for e in entries if (e.age_days is None or e.age_days <= args.max_age)]
        print(f"из них не старше {args.max_age} дн.: {len(fresh)}")
        if not args.all:
            skip = ("отклик на вакансию", "компания заблокирована")
            before = len(fresh)
            fresh = [e for e in fresh if (e.status or "").strip().lower() not in skip]
            print(f"с входящими сообщениями (без «Отклик на вакансию»): {len(fresh)} из {before}")
        if args.list_only:
            for e in fresh:
                print(f"{e.id}\t{e.when_text}\t{e.age_days}\t{e.employer}\t{e.title}\t| {e.status}")
            return

        report = []
        for i, e in enumerate(fresh, 1):
            try:
                msgs = await hh.read_chat(e.id)
            except Exception as exc:  # noqa: BLE001 — диагностика не должна падать
                print(f"[{i}/{len(fresh)}] {e.id} ОШИБКА чтения: {exc}")
                continue
            if not msgs:
                print(f"[{i}/{len(fresh)}] {e.id} пусто")
                continue
            last = msgs[-1]
            unanswered = last.author != "me"
            mine_any = any(m.author == "me" for m in msgs)
            rec = {
                "id": e.id,
                "when": e.when_text,
                "age_days": e.age_days,
                "employer": e.employer,
                "title": e.title,
                "cell_status": e.status,
                "rejected": e.rejected,
                "unanswered": unanswered,
                "we_ever_wrote": mine_any,
                "last_author": last.author,
                "last_author_name": last.author_name,
                "last_text": last.text,
                "has_contacts": chat_rules.has_contacts(last.text),
                "msg_count": len(msgs),
            }
            report.append(rec)
            mark = "БЕЗ ОТВЕТА" if unanswered else "отвечено"
            print(f"[{i}/{len(fresh)}] {e.id} {mark} | {e.employer} | {last.author_name!r} | "
                  f"{last.text[:80]!r}")

        out = Path(args.out or f"/tmp/claude-1000/audit_{args.profile}.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("отчёт:", out)


if __name__ == "__main__":
    asyncio.run(main())
