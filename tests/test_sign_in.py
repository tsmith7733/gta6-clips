"""The owner's YouTube sign-in goes to finished-stream lookups only when it's set."""

from gta6clips import sources
from gta6clips.config import load_config


def _cfg(tmp_path, body: str):
    p = tmp_path / "config.yaml"
    p.write_text(body, encoding="utf-8")
    return load_config(p, load_env=False)


def test_no_sign_in_by_default(tmp_path):
    assert sources.set_sign_in(_cfg(tmp_path, "youtube_sign_in:\n  browser: ''\n")) == {}
    assert "cookiesfrombrowser" not in sources.ytdlp_opts(quiet=True)


def test_browser_sign_in_reaches_every_lookup(tmp_path):
    try:
        got = sources.set_sign_in(_cfg(tmp_path, "youtube_sign_in:\n  browser: Firefox:abc.default\n"))
        assert got["cookiesfrombrowser"] == ("firefox", "abc.default", None, None)
        assert "node" in got["js_runtimes"]
        assert sources.ytdlp_opts(format="b")["cookiesfrombrowser"][0] == "firefox"
    finally:
        sources.set_sign_in(_cfg(tmp_path, "{}\n"))


def test_cookies_file_is_relative_to_the_config(tmp_path):
    try:
        got = sources.set_sign_in(_cfg(tmp_path, "youtube_sign_in:\n  cookies_file: secrets/yt.txt\n"))
        assert got["cookiefile"] == str(tmp_path / "secrets" / "yt.txt")
    finally:
        sources.set_sign_in(_cfg(tmp_path, "{}\n"))
