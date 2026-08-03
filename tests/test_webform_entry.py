from autopilot.site.webform import is_google_form


def test_google_hosts_route_to_gform():
    assert is_google_form("https://forms.gle/abc123")
    assert is_google_form("https://docs.google.com/forms/d/e/xyz/viewform")


def test_other_hosts_are_not_google():
    assert not is_google_form("https://global-generations.com/careers/jobs/fullstack")
    assert not is_google_form("https://forms.yandex.ru/u/123/")
    assert not is_google_form("")
