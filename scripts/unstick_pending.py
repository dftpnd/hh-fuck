"""Точечная расклейка застрявших чатов (DRY_RUN — БЕЗ ОТПРАВКИ, только правит БД).

Для каждого свежего (≤2д) чата: читает тред. Если последнее сообщение — от работодателя
(ход НАШ, значит мы не ответили), и это не финал/не отказ — снимает возможную метку
`seen` с этого сообщения и сбрасывает отпечаток, чтобы боевой бот переобработал его
новой логикой (кнопка/текст). Чаты с формой — тоже сбрасывает отпечаток (бот откроет
и отдаст в обработчик формы). Наши-последние / финалы / отказы не трогает.
"""
import asyncio
import os

os.environ["DRY_RUN"] = "true"

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.orchestrator import _build
from autopilot.tasks import chat_rules


async def main() -> None:
    settings = Settings()
    # Оверлей профиля обязателен: в нём target_role, без которого конфиг с
    # включённым порогом судьи заголовка не валиден (см. SiteBundle).
    bundle = load_site_bundle(
        settings.config_path,
        settings.config_path.parent / "profiles" / f"{settings.profile_name}.yaml",
    )
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, _l, store = await _build(session, settings, bundle)
        conn = store._conn  # прямой доступ для снятия метки/отпечатка
        try:
            await chat._adapter.open_chat()
            entries = await chat._adapter.chat_list_entries(recent_only=True)
            recent = [e for e in entries if chat_rules.within_2days(e.when_text)]
            unstuck = forms = kept = 0
            for e in recent:
                try:
                    msgs = await chat._adapter.read_chat(e.id)
                except Exception as ex:  # noqa: BLE001
                    print(f"  ! {e.id}: read_chat error {ex}")
                    continue
                if not msgs:
                    continue
                last = msgs[-1]
                if chat_rules.find_form_url(msgs):
                    conn.execute("UPDATE chats SET fingerprint='' WHERE chat_id=?", (e.id,))
                    conn.commit(); forms += 1
                    print(f"  [ФОРМА]   {e.employer}: сброшен отпечаток")
                    continue
                pending = (
                    last.author == "employer"
                    and not chat_rules.looks_final(last.text)
                    and not chat_rules.reject_keyword_hit(last.text)
                )
                if pending:
                    conn.execute("DELETE FROM handled_messages WHERE message_id=?", (last.id,))
                    conn.execute("UPDATE chats SET fingerprint='' WHERE chat_id=?", (e.id,))
                    conn.commit(); unstuck += 1
                    print(f"  [РАСКЛЕЙ] {e.employer}: '{(last.text or '')[:55]}'")
                else:
                    kept += 1
            print(f"\nИтог: расклеено {unstuck}, форм {forms}, оставлено как есть {kept}")
        finally:
            store.close()


asyncio.run(main())
