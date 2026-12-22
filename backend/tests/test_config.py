from app.config import Settings


def test_production_url_works_with_or_without_a_trailing_slash():
    for url in ("https://x.onrender.com", "https://x.onrender.com/", " https://x.onrender.com/ "):
        s = Settings(_env_file=None, frontend_url=url)
        assert s.frontend_url == "https://x.onrender.com" and s.cookie_secure


def test_sending_to_real_vendors_is_locked_unless_someone_turns_it_off(monkeypatch):
    monkeypatch.delenv("SANDBOX_ONLY", raising=False)
    assert Settings(_env_file=None).sandbox_only is True


def test_stray_line_breaks_in_pasted_settings_are_ignored(monkeypatch):
    callback = "https://x.onrender.com/api/auth/gmail/callback"
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", callback + "\n")
    monkeypatch.setenv("GEMINI_API_KEY", " key\r\n")
    monkeypatch.setenv("SANDBOX_ONLY", "true\n")
    monkeypatch.setenv("MAX_VENDORS", "5\n")
    s = Settings(_env_file=None)
    assert s.google_redirect_uri == callback
    assert s.gemini_api_key == "key"
    assert s.sandbox_only is True
    assert s.max_vendors == 5
