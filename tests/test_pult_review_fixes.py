"""Regression tests of the client review of 05.12.2026 — the analyst backend (pult).

Synthetic settings and an in-memory job journal; no Outlook, server or recipient."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import time
import urllib.error

import pytest

# conftest also prepends pult/ for its standalone helpers; package imports need root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pult import desk_backend as backend  # noqa: E402
from pult.core import api, mailer  # noqa: E402
from test_pult_mailer_admission import NOW, _setup  # noqa: E402  (shared harness)


def _http_error(code, payload):
    return urllib.error.HTTPError("https://h/x", code, "msg", {}, io.BytesIO(json.dumps(payload).encode()))


# --- P2: «Доступ отозван» в пульте Аналитика после отзыва токена на сервере -----------
def test_no_empty_master_key_header_is_sent():
    assert "X-Admin-Key" not in api.auth_headers("", "")
    assert api.auth_headers("k", "")["X-Admin-Key"] == "k"
    assert "X-Admin-Key" not in api.auth_headers("k", "account:abc")


def test_account_admin_access_denied_is_a_revocation(monkeypatch):
    def refuse(req, **_kw):
        raise _http_error(403, {"error": "account_admin_access_denied"})
    with pytest.raises(api.AccessRevoked) as revoked:
        api.request("https://h/", "GET", "/admin/managers", device_token="account:abc", opener=refuse)
    assert "отозван" in str(revoked.value)


def test_other_forbidden_answers_are_not_a_revocation(monkeypatch):
    for token in ("", "account:abc"):
        def refuse(req, _token=token, **_kw):
            raise _http_error(403, {"error": "Первичный профиль владельца: имя, роль и удаление не меняются здесь."})
        with pytest.raises(RuntimeError) as refused:
            api.request("https://h/", "POST", "/admin/manager", {"telegram_id": 1}, key="master" if not token else "",
                        device_token=token, opener=refuse)
        assert not isinstance(refused.value, api.AccessRevoked)
        assert "403" in str(refused.value)


def test_admin_wrapper_clears_a_revoked_account_token(monkeypatch):
    from pult.core import settings as settings_module
    calls = []
    profile = {"url": "https://h", "device_token": "account:abc"}
    monkeypatch.setattr(backend, "_profile", lambda: profile)

    def refuse(*_a, **_k):
        calls.append(1)
        raise api.AccessRevoked(api.ACCESS_REVOKED_TEXT)
    monkeypatch.setattr(backend.api_client, "request", refuse)
    monkeypatch.setattr(backend, "_persist_settings", lambda: None)
    with pytest.raises(api.AccessRevoked):
        backend.admin("GET", "/admin/managers")
    assert backend._profile()["device_token"] == "" and calls == [1]


# --- P3: причина отказа задачи вместо «нет такой задачи» ----------------------------
def _dispatch(path, body):
    handler = backend.Handler.__new__(backend.Handler)
    handler.path = path
    raw = json.dumps(body).encode()
    handler.headers = {"X-Local-Secret": backend.SECRET, "Content-Length": str(len(raw))}
    handler.rfile = io.BytesIO(raw)
    sent = []
    handler._send = lambda status, payload: sent.append((status, payload))
    handler.do_POST()
    return sent[0]


def test_refusal_before_start_says_so(monkeypatch):
    def busy(path, body):
        raise backend.JobBusyError("Дожидайтесь завершения текущей операции.")
    monkeypatch.setattr(backend, "route", busy)
    status, payload = _dispatch("/admin/import.json", {})
    assert status == 200 and payload == {"ok": False, "error": "Дожидайтесь завершения текущей операции.",
                                         "not_started": True}

    def bad_id(path, body):
        raise ValueError("request_id")
    monkeypatch.setattr(backend, "route", bad_id)
    assert _dispatch("/job", {})[1]["not_started"] is True

    def other(path, body):
        raise RuntimeError("Сервер ответил 500 на /admin/x")
    monkeypatch.setattr(backend, "route", other)
    status, payload = _dispatch("/admin/x", {})
    assert payload == {"ok": False, "error": "Сервер ответил 500 на /admin/x"}


# --- P3: рассылка — повтор сбоя до Outlook и уборка книг из %TEMP% --------------------
class _Clock:
    @staticmethod
    def now():
        return NOW


def _mail_world(monkeypatch, tmp_path, download):
    """Scheduled «day» book due at NOW; temp folder isolated; download as given."""
    cfg, journal = _setup(monkeypatch)
    monkeypatch.setattr(backend, "datetime", _Clock)      # mail_send stamps «now»
    monkeypatch.setattr(backend.api_client, "download", download)
    monkeypatch.setattr(backend, "_profile", lambda: {"url": "https://invalid.example", "device_token": "synthetic"})
    monkeypatch.setattr(mailer, "summary_from_book", lambda _: [])
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    return cfg, journal


def _down(*_a, **_k):
    raise RuntimeError("net down")


def _backdate(journal, jid):
    job, profile, fingerprint = journal.jobs[jid]
    journal.jobs[jid] = ({**job, "failed_at": time.time() - 10 ** 7}, profile, fingerprint)


def test_failure_before_outlook_is_retried_after_the_delay(monkeypatch, tmp_path):
    cfg, journal = _mail_world(monkeypatch, tmp_path, _down)
    backend._schedule_due_mail(NOW)
    base = next(iter(journal.jobs))
    assert journal.jobs[base][0]["state"] == "failed" and cfg["last"] == {}
    assert len(journal.jobs) == 1, "the retry must wait MAIL_RETRY_DELAY, not hammer every tick"

    sent = []
    monkeypatch.setattr(backend.api_client, "download", lambda *a, **kw: b"synthetic book")
    monkeypatch.setattr(mailer, "send_outlook", lambda *a, **kw: sent.append(kw["operation_id"]))
    _backdate(journal, base)
    backend._schedule_due_mail(NOW)
    assert sent == [f"{base}-r1"]
    assert journal.jobs[f"{base}-r1"][0]["state"] == "done"
    assert journal.jobs[f"{base}-r1"][0]["attempt"] == 1
    assert cfg["last"] == {"day": NOW.date().isoformat()}
    backend._schedule_due_mail(NOW)
    assert sent == [f"{base}-r1"] and len(journal.jobs) == 2      # the day is recorded; nothing else goes


def test_retries_of_a_failure_before_outlook_are_capped(monkeypatch, tmp_path):
    cfg, journal = _mail_world(monkeypatch, tmp_path, _down)
    backend._schedule_due_mail(NOW)
    base = next(iter(journal.jobs))
    for attempt in range(1, backend.MAIL_RETRY_MAX + 1):
        _backdate(journal, base if attempt == 1 else f"{base}-r{attempt - 1}")
        backend._schedule_due_mail(NOW)
        job = journal.jobs[f"{base}-r{attempt}"][0]
        assert job["state"] == "failed" and job["attempt"] == attempt
    _backdate(journal, f"{base}-r{backend.MAIL_RETRY_MAX}")
    backend._schedule_due_mail(NOW)
    assert len(journal.jobs) == backend.MAIL_RETRY_MAX + 1 and cfg["last"] == {}
    with pytest.raises(RuntimeError, match="net down"):
        backend.mail_send("day", manual=False)


def test_uncertain_send_is_never_retried(monkeypatch):
    cfg, journal = _setup(monkeypatch)
    attempted = []

    def ambiguous_send(book, *, manual, say, operation_id):
        say(backend.OUTLOOK_MARKER)                 # Outlook was called; the outcome is unknown
        attempted.append(operation_id)
        raise RuntimeError("synthetic Outlook outcome unknown")
    monkeypatch.setattr(backend, "mail_send", ambiguous_send)
    backend._schedule_due_mail(NOW)
    backend._schedule_due_mail(NOW)
    assert len(attempted) == 1 and len(journal.jobs) == 1
    job = next(iter(journal.jobs.values()))[0]
    assert job["state"] == "uncertain" and cfg["last"] == {} and mailer.due(cfg, NOW) == ["day"]


def test_sent_book_is_removed_and_old_books_are_cleaned(monkeypatch, tmp_path):
    cfg, journal = _mail_world(monkeypatch, tmp_path, lambda *a, **kw: b"synthetic book")
    monkeypatch.setattr(mailer, "send_outlook", lambda *a, **kw: None)
    folder = tmp_path / "Хард-рассылка"
    folder.mkdir()
    old = folder / "old-book.xlsx"
    old.write_bytes(b"old")
    stale = time.time() - (backend.MAIL_KEEP_DAYS + 1) * 86400
    import os
    os.utime(old, (stale, stale))
    fresh = folder / "fresh-book.xlsx"
    fresh.write_bytes(b"fresh")

    backend._schedule_due_mail(NOW)
    files = sorted(p.name for p in folder.iterdir())
    assert files == ["fresh-book.xlsx"], files            # the sent book and the stale one are gone
    assert cfg["last"] == {"day": NOW.date().isoformat()}


def test_cleanup_only_touches_old_files(tmp_path):
    folder = tmp_path / "Хард-рассылка"
    folder.mkdir()
    (folder / "keep.xlsx").write_bytes(b"k")
    gone = folder / "gone.xlsx"
    gone.write_bytes(b"g")
    import os
    stale = time.time() - 3 * 86400
    os.utime(gone, (stale, stale))
    backend._mail_cleanup(folder, keep_days=1, now=time.time())
    assert [p.name for p in folder.iterdir()] == ["keep.xlsx"]
    backend._mail_cleanup(folder, keep_days=7, now=time.time())
    assert [p.name for p in folder.iterdir()] == ["keep.xlsx"]
