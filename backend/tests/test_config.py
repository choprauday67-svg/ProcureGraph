from app.config import Settings


def test_production_url_works_with_or_without_a_trailing_slash():
    for url in ("https://x.onrender.com", "https://x.onrender.com/", " https://x.onrender.com/ "):
        s = Settings(_env_file=None, frontend_url=url)
        assert s.frontend_url == "https://x.onrender.com" and s.cookie_secure


def test_sending_to_real_vendors_is_locked_unless_someone_turns_it_off(monkeypatch):
    monkeypatch.delenv("SANDBOX_ONLY", raising=False)
    assert Settings(_env_file=None).sandbox_only is True
