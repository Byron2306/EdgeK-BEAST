"""Bridge resilience: secret redaction in logs and poll backoff."""

from __future__ import annotations

import logging

from ara_mcp import ara_bridge as bridge

FAKE_TOKEN = "bot" + "1234567890" + ":" + "AAFakeTokenValue_abcdefghijklmnopqrstuv-123"


def test_redact_secrets_scrubs_bot_token_in_url():
    text = f"HTTPSConnectionPool: Max retries exceeded with url: /{FAKE_TOKEN}/getUpdates"
    out = bridge.redact_secrets(text)
    assert "AAFakeTokenValue" not in out
    assert "/bot<redacted>/getUpdates" in out


def test_redact_secrets_scrubs_xai_key():
    out = bridge.redact_secrets("Authorization failed for xai-AbCdEf0123456789ZZ")
    assert "AbCdEf0123456789ZZ" not in out and "xai-<redacted>" in out


def test_formatter_redacts_args_and_tracebacks():
    formatter = bridge._RedactingFormatter("%(levelname)s %(message)s")
    try:
        raise RuntimeError(f"failed https://api.telegram.org/{FAKE_TOKEN}/getUpdates")
    except RuntimeError:
        import sys
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "poll error: %s", (f"/{FAKE_TOKEN}/x",), sys.exc_info())
    rendered = formatter.format(record)
    assert "AAFakeTokenValue" not in rendered
    assert "bot<redacted>" in rendered


def test_poll_backoff_grows_and_caps():
    delays = [bridge.poll_backoff(n) for n in range(1, 10)]
    assert delays[:4] == [5.0, 10.0, 20.0, 40.0]
    assert delays == sorted(delays)
    assert max(delays) == bridge.POLL_BACKOFF_MAX

