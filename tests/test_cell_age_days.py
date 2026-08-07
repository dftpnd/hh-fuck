"""Возраст ячейки чата по её тексту времени.

hh пишет в ячейке «17:48» (сегодня), «вчера», день недели («вт») для последних дней и
дату («27.07») дальше. Без разбора дня недели чат 2–6 дней от роду выглядел
свежесозданным (0 дней) — напоминалка о зависших диалогах его не видела.
"""
from datetime import date

from autopilot.site.hh_selectors import age_days

# вторник
TODAY = date(2026, 8, 4)


def test_time_means_today():
    assert age_days("17:48", TODAY) == 0


def test_yesterday():
    assert age_days("вчера", TODAY) == 1
    assert age_days("Вчера", TODAY) == 1


def test_weekday_names():
    assert age_days("вс", TODAY) == 2   # воскресенье
    assert age_days("сб", TODAY) == 3
    assert age_days("пт", TODAY) == 4
    assert age_days("ср", TODAY) == 6   # прошлая среда
    assert age_days("вт", TODAY) == 7   # ровно неделю назад, а не сегодня


def test_dates():
    assert age_days("27.07", TODAY) == 8
    assert age_days("04.08", TODAY) == 0
    assert age_days("31.12", TODAY) == 216  # без года и «в будущем» → прошлый год


def test_garbage_is_zero():
    assert age_days("", TODAY) == 0
    assert age_days("незнамо что", TODAY) == 0
