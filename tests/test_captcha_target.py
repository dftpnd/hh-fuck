"""Предупреждение о капче всегда идёт оператору (dftpnd / fullstack), а не персоне
профиля: капчу решает живой человек в браузере, кто бы на неё ни напоролся."""
from pathlib import Path

from autopilot.config import Settings, load_site_bundle
from autopilot.orchestrator import captcha_target

CFG = Path(__file__).parent.parent / "config" / "config.yaml"
DFTPND = "505943801"


def _bundle(profile):
    return load_site_bundle(CFG, CFG.parent / "profiles" / f"{profile}.yaml")


def _profiles():
    """Профили с диска, а не списком в тесте: направления заводят и закрывают."""
    return sorted(
        p.stem for p in (CFG.parent / "profiles").glob("*.yaml")
        if not p.name.endswith(".example.yaml")
    )


def test_captcha_goes_to_operator_for_every_profile():
    s = Settings(captcha_chat_id=DFTPND)
    assert _profiles(), "не найдено ни одного профиля"
    for prof in _profiles():
        assert captcha_target(s, _bundle(prof)) == DFTPND


def test_default_settings_target_is_dftpnd():
    assert Settings().captcha_chat_id == DFTPND


def test_empty_captcha_id_falls_back_to_profile():
    s = Settings(captcha_chat_id="")
    b = _bundle("back")
    assert captcha_target(s, b) == b.telegram_chat_id
