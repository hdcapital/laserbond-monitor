"""A short outage at a source should be retried, and reported clearly."""
import pytest

from lbl_tracker.ingest import abs_sdmx, tungsten_news

RSS = (b"<rss><channel><item><title>China tungsten curbs</title><link>x</link>"
       b"<pubDate>Tue, 29 Dec 2026 01:00:00 GMT</pubDate></item></channel></rss>")


class Response:
    content = RSS


@pytest.fixture
def tungsten(monkeypatch):
    waits = []
    monkeypatch.setattr(tungsten_news.time, "sleep", waits.append)
    monkeypatch.setattr(tungsten_news, "cfg", lambda *a, **k: ["a", "b"])
    monkeypatch.setattr("lbl_tracker.store.log_gap", lambda *a, **k: None)
    return waits


def test_tungsten_recovers_on_the_second_pass(monkeypatch, tungsten):
    calls = []

    def fake_get(url, session=None):
        calls.append(url)
        if len(calls) <= 2:
            raise RuntimeError("503")
        return Response()

    monkeypatch.setattr(tungsten_news, "get", fake_get)
    assert len(tungsten_news.fetch_flags()) == 2
    assert tungsten.count(tungsten_news.RETRY_WAIT_SECONDS) == 1


def test_tungsten_still_fails_when_the_outage_lasts(monkeypatch, tungsten):
    def fake_get(url, session=None):
        raise RuntimeError("503")

    monkeypatch.setattr(tungsten_news, "get", fake_get)
    with pytest.raises(RuntimeError, match="no items for any keyword"):
        tungsten_news.fetch_flags()


def test_abs_error_names_every_host(monkeypatch):
    def fake_get(url, **kwargs):
        raise RuntimeError("503 maintenance" if "data.api.abs" in url else "no such host")

    monkeypatch.setattr(abs_sdmx, "get", fake_get)
    abs_sdmx.resolve_base.cache_clear()
    with pytest.raises(RuntimeError, match="503 maintenance.*no such host"):
        abs_sdmx.resolve_base()
