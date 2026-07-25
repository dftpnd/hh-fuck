"""Детект «уже откликались» на странице отклика hh.

25.07: после стирания истории (удалённая БД) бот заново открывал вакансии, куда
уже откликался. hh на таких страницах не показывает кнопку отправки, а статус
пишет плашкой: «Вы откликнулись» / «Вас пригласили» / «Вам отказали». Старый
паттерн знал только «вы откликнулись» — приглашение проходило мимо, и бот
готовил повторное письмо (отправку спасал лишь SubmitNotFound).
"""
import re

from autopilot.site.hh_listings import RESPONDED_PATTERN

RX = re.compile(RESPONDED_PATTERN, re.IGNORECASE)


def test_matches_all_response_states():
    assert RX.search("Вы откликнулись 14 июля")
    assert RX.search("Вас пригласили")
    assert RX.search("Вам отказали")
    assert RX.search("Смотреть отклик")


def test_not_matching_plain_response_form():
    assert not RX.search("Отклик на вакансию")
    assert not RX.search("Для отклика необходимо ответить на несколько вопросов")
    assert not RX.search("Скорее всего, будет отказ")
    assert not RX.search("На вакансию уже откликнулись 37 человек")
    assert not RX.search("Все равно откликнуться")
