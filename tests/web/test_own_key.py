import hashlib
import hmac
import time

import pytest
import requests
from fastapi.testclient import TestClient
from conftest import FAKE_KEY
from test_routes import (FULL, ID, PASSCODE, SECRET, TURN, env, env_file, ev,  # noqa: F401 (env)
                              finished_session, make_app, ready, session_of, started, wait, write_log)

from qfit.web import app as web_app
from qfit.web import keycheck
from qfit.agent.events import ORCHESTRATOR
from qfit.web.guard import RENDER, SpendLedger, load_settings, make_cookie
from qfit.web.keycheck import BAD_FORMAT, REFUSED, UNREACHABLE, KeyRefused, key_owner
from qfit.web.sessions import NO_SESSION

CODE = "open sesame"
OWNER = "o" * 24
MARKER = "sk-ant-marker-123"
OWN_ID = "ownownownown"
SIGN_IN_AGAIN = "Sign in again with your Anthropic key."
OTHER_ACCOUNT = ("This key belongs to a different Anthropic account than the one you signed in with. Sign out and sign "
                 "in again.")


@pytest.fixture
def seen(monkeypatch):
    """Stands in for the check with Anthropic: records each key it is given and answers OWNER."""
    keys = []

    def fake(api_key):
        keys.append(api_key)
        return OWNER

    monkeypatch.setattr(web_app, "key_owner", fake)
    return keys


def refuse_with(monkeypatch, sentence, status):
    def fake(api_key):
        raise KeyRefused(sentence, status)

    monkeypatch.setattr(web_app, "key_owner", fake)


def key_login(c, code=CODE, key="sk-ant-x"):
    return c.post("/api/login/key", json={"access_code": code, "api_key": key})


def test_old_passcode_cookie_still_works(tmp_path):
    expiry = str(int(time.time() + 600))
    message = f"{expiry}.{hashlib.sha256(PASSCODE.encode()).hexdigest()}"
    old = f"{expiry}.{hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()}"
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        r = c.get("/api/config", headers={"Cookie": f"qfit_auth={old}"})
        assert r.status_code == 200 and r.json()["who"] == "demo"


def test_key_login_sets_owner_cookie(tmp_path, seen):
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        assert key_login(c).status_code == 204
        assert c.get("/api/config").json() == {"live_enabled": True, "who": "own-key", "own_key": True}


def test_key_login_trims_the_key(tmp_path, seen):
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        assert key_login(c, key="  sk-ant-x\n").status_code == 204
    assert seen == ["sk-ant-x"]


def test_wrong_access_code(tmp_path, seen, monkeypatch):
    monkeypatch.setattr(web_app, "WRONG_DELAY_S", 0)
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        r = key_login(c, code="open sesamE")
        assert r.status_code == 401 and r.json() == {"detail": "That access code is not right."}
    assert seen == []


def test_refused_key_sentence(tmp_path, monkeypatch):
    refuse_with(monkeypatch, REFUSED, 401)
    monkeypatch.setattr(web_app, "WRONG_DELAY_S", 0.3)
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        began = time.monotonic()
        r = key_login(c)
        assert time.monotonic() - began >= 0.3  # a refused key waits like a wrong code
        assert r.status_code == 401 and r.json() == {"detail": REFUSED}
        assert "set-cookie" not in r.headers
        assert c.get("/api/config").status_code == 401


def test_door_off_without_code(tmp_path, seen):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<!doctype html>\n<html lang="en"><head><title>Client</title></head></html>')
    with TestClient(make_app(tmp_path, dist=dist), base_url="https://testserver") as c:
        assert key_login(c).status_code == 404
        page = c.get("/").text
        assert '<html data-own-key="off" lang="en">' in page
        assert c.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        assert c.get("/api/config").json()["own_key"] is False
    with TestClient(make_app(tmp_path, dist=dist, key_code=CODE), base_url="https://testserver") as c:
        assert 'data-own-key="on"' in c.get("/login").text
    assert seen == []


def test_unreachable_is_503(tmp_path, monkeypatch):
    refuse_with(monkeypatch, UNREACHABLE, 503)
    monkeypatch.setattr(web_app, "WRONG_DELAY_S", 5)
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        began = time.monotonic()
        r = key_login(c)
        assert time.monotonic() - began < 1  # an outage answers at once, without the wrong-code wait
        assert r.status_code == 503 and r.json() == {"detail": UNREACHABLE}


def test_own_key_cookie_lasts_30_days(tmp_path, seen):
    with TestClient(make_app(tmp_path, key_code=CODE), base_url="https://testserver") as c:
        cookie = key_login(c).headers["set-cookie"]
    assert "Max-Age=2592000" in cookie
    for attr in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
        assert attr in cookie


def test_short_key_code_refused(tmp_path, monkeypatch):
    path = env_file(tmp_path, monkeypatch, QFIT_KEY_CODE="x" * 7)
    with pytest.raises(RuntimeError, match="QFIT_KEY_CODE"):
        load_settings(path)
    path = env_file(tmp_path, monkeypatch, QFIT_KEY_CODE="x" * 8)
    assert load_settings(path).key_code == "x" * 8


def test_changed_key_code_signs_out_own_key_users(tmp_path):
    cookie = make_cookie(SECRET, time.time(), PASSCODE, OWNER, "code A long enough")
    renderer = make_cookie(SECRET, time.time(), PASSCODE, RENDER)
    for code, status in (("code A long enough", 200), ("code B long enough", 401), ("", 401)):
        with TestClient(make_app(tmp_path, key_code=code), base_url="https://testserver") as c:
            assert c.get("/api/config", headers={"Cookie": f"qfit_auth={cookie}"}).status_code == status, code
            # the renderer gets in whatever the code
            r = c.get("/api/config", headers={"Cookie": f"qfit_auth={renderer}"})
            assert r.status_code == 200 and r.json()["who"] == "demo"


class Answer:
    def __init__(self, status_code, headers=None):
        self.status_code, self.headers = status_code, headers or {}


def fake_get(monkeypatch, answer):
    calls = []

    def get(url, headers, timeout, allow_redirects=True):
        calls.append((url, headers, timeout, allow_redirects))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(keycheck.requests, "get", get)
    return calls


def test_key_owner_reads_the_organization(monkeypatch):
    calls = fake_get(monkeypatch, Answer(200, {"anthropic-organization-id": "org-1"}))
    assert key_owner(" sk-ant-abc\n") == hashlib.sha256(b"org-1").hexdigest()[:24]
    assert calls == [("https://api.anthropic.com/v1/models",
                      {"x-api-key": "sk-ant-abc", "anthropic-version": "2023-06-01"}, 15, False)]


@pytest.mark.parametrize("answer, sentence, status", [
    (Answer(401), REFUSED, 401),
    (Answer(403), REFUSED, 401),
    (requests.Timeout("slow"), UNREACHABLE, 503),
    (requests.ConnectionError("down"), UNREACHABLE, 503),
    (Answer(429), UNREACHABLE, 503),
    (Answer(529), UNREACHABLE, 503),
    (Answer(200), UNREACHABLE, 503),
    (Answer(302, {"location": "https://elsewhere.example/"}), UNREACHABLE, 503),
])
def test_key_owner_refusals(monkeypatch, answer, sentence, status):
    fake_get(monkeypatch, answer)
    with pytest.raises(KeyRefused) as e:
        key_owner("sk-ant-abc")
    assert str(e.value) == sentence and e.value.status == status


@pytest.mark.parametrize("key", ["hello", "", "sk-ant-", "sk-ant-ab cd", "sk-ant-ab\r\nX: y", "sk-ant-é"])
def test_key_owner_format(monkeypatch, key):
    calls = fake_get(monkeypatch, Answer(200, {"anthropic-organization-id": "org-1"}))
    with pytest.raises(KeyRefused) as e:
        key_owner(key)
    assert str(e.value) == BAD_FORMAT and e.value.status == 401 and calls == []


def as_owner(owner=OWNER):
    """The Cookie header of a login as owner: the demo passcode, an own-key login or the renderer."""
    return {"Cookie": f"qfit_auth={make_cookie(SECRET, time.time(), PASSCODE, owner, CODE)}"}


def start_as(c, app, owner=OWNER, key=MARKER, **body):
    ready(app)
    headers = as_owner(owner) | ({"X-Anthropic-Key": key} if key is not None else {})
    return c.post("/api/sessions", json={"mode": "live", **body}, headers=headers)


def own_app(tmp_path, **kw):
    return TestClient(make_app(tmp_path, key_code=CODE, **kw), base_url="https://testserver")


def test_own_key_session_uses_the_given_key(tmp_path, seen):
    clients = []
    app = make_app(tmp_path, clients=clients, key_code=CODE)
    with TestClient(app, base_url="https://testserver") as c:
        r = start_as(c, app)
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        assert clients[-1].options.env["ANTHROPIC_API_KEY"] == MARKER and seen == [MARKER]
        assert session_of(app, sid).log.events[0]["data"]["owner"] == OWNER
        r = start_as(c, app, owner="demo")  # the demo ignores the header and runs on the site's key
        assert r.status_code == 201 and seen == [MARKER]
        assert clients[-1].options.env["ANTHROPIC_API_KEY"] == FAKE_KEY
        assert session_of(app, r.json()["id"]).log.events[0]["data"]["owner"] == "demo"


def test_key_never_reaches_disk(tmp_path, seen):
    """Covers what the app itself writes under runs/; the real CLI subprocess and the journal are checked live."""
    app = make_app(tmp_path, turns=[TURN], key_code=CODE)
    with TestClient(app, base_url="https://testserver") as c:
        sid = start_as(c, app).json()["id"]
        assert c.post(f"/api/sessions/{sid}/messages", data={"text": "Hi"}, headers=as_owner()).status_code == 202
        wait(lambda: not session_of(app, sid).busy)
        assert c.post(f"/api/sessions/{sid}/close", headers=as_owner()).status_code == 204
    files = [p for p in (tmp_path / "runs").rglob("*") if p.is_file()]
    assert files and not [p for p in files if MARKER.encode() in p.read_bytes()]


def test_start_without_key_header(tmp_path, seen):
    with own_app(tmp_path) as c:
        r = start_as(c, c.app, key=None)
        assert r.status_code == 401 and r.json() == {"detail": SIGN_IN_AGAIN}
        r = start_as(c, c.app, key="   ")
        assert r.status_code == 401 and r.json() == {"detail": SIGN_IN_AGAIN}
    assert seen == [] and not [p for p in (tmp_path / "runs").glob("*") if p.is_dir()]


def test_key_from_another_account(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "key_owner", lambda api_key: "x" * 24)
    with own_app(tmp_path) as c:
        r = start_as(c, c.app)
        assert r.status_code == 403 and r.json() == {"detail": OTHER_ACCOUNT}
        for sentence, status in ((REFUSED, 401), (UNREACHABLE, 503)):
            refuse_with(monkeypatch, sentence, status)
            r = start_as(c, c.app)
            assert r.status_code == status and r.json() == {"detail": sentence}
    assert not [p for p in (tmp_path / "runs").glob("*") if p.is_dir()]


def test_other_owner_sees_404(tmp_path, seen):
    runs = tmp_path / "runs"
    finished_session(runs)
    write_log(runs, OWN_ID, [started(2.0, owner=OWNER), ev("session.closed", reason="idle")])
    with own_app(tmp_path) as c:
        for owner, mine, theirs in ((OWNER, OWN_ID, ID), ("demo", ID, OWN_ID)):
            who = as_owner(owner)
            assert c.get(f"/api/sessions/{mine}/files", headers=who).status_code == 200
            for method, path in (("get", "events"), ("get", "files"), ("get", "artifacts"), ("get", "quantum/q1"),
                                 ("post", "messages"), ("post", "close"), ("post", "stop")):
                kw = {"data": {"text": "Hi"}} if path == "messages" else {}
                r = getattr(c, method)(f"/api/sessions/{theirs}/{path}", headers=who, **kw)
                assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}, (owner, path)
            r = start_as(c, c.app, owner=owner, continue_from=theirs)
            assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}, owner
        r = c.get("/api/sessions/zzzzzzzzzzzz/quantum/q1", headers=as_owner())  # the same answer as no session
        assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}
        live = start_as(c, c.app).json()["id"]
        r = c.get(f"/api/sessions/{live}/events", headers=as_owner("demo"))
        assert r.status_code == 404 and r.json() == {"detail": NO_SESSION}


def replied_log(runs, id, at, **data):
    write_log(runs, id, [started(at, **data), ev("user.message", at + 1, "user", text="Question"),
                         ev("agent.text", at + 2, ORCHESTRATOR, text="An answer"),
                         ev("session.closed", at + 3, reason="idle")])


def test_history_is_per_owner(tmp_path):
    runs = tmp_path / "runs"
    replied_log(runs, "aaaaaaaaaaaa", 100.0)  # from before owners, so the demo's
    replied_log(runs, "bbbbbbbbbbbb", 200.0, owner="demo")
    replied_log(runs, "cccccccccccc", 300.0, owner=OWNER)
    with own_app(tmp_path) as c:
        listed = {o: [h["id"] for h in c.get("/api/history", headers=as_owner(o)).json()]
                  for o in ("demo", OWNER, "y" * 24, RENDER)}
    assert listed == {"demo": ["bbbbbbbbbbbb", "aaaaaaaaaaaa"], OWNER: ["cccccccccccc"], "y" * 24: [], RENDER: []}


def test_own_key_spend_skips_the_site_cap(tmp_path, seen):
    runs = tmp_path / "runs"
    SpendLedger(runs / "spend.jsonl").add("old", 100.0)
    app = make_app(tmp_path, turns=[TURN], key_code=CODE)
    with TestClient(app, base_url="https://testserver") as c:
        assert start_as(c, app, owner="demo").status_code == 403
        r = start_as(c, app)
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        assert c.post(f"/api/sessions/{sid}/messages", data={"text": "Hi"}, headers=as_owner()).status_code == 202
        wait(lambda: not session_of(app, sid).busy)
    assert SpendLedger(runs / "spend-own-key.jsonl").booked(sid) == 0.05
    assert SpendLedger(runs / "spend.jsonl").booked(sid) == 0


def test_settle_books_each_owner_to_its_ledger(tmp_path):
    runs = tmp_path / "runs"
    write_log(runs, "demodemodemo", [started(1.0), ev("user.message", 2.0, "user", text="Go")])
    write_log(runs, OWN_ID, [started(1.0, owner=OWNER), ev("user.message", 2.0, "user", text="Go")])
    SpendLedger(runs / "spend-own-key.jsonl").add(OWN_ID, 1.0)
    with own_app(tmp_path):
        pass
    assert SpendLedger(runs / "spend.jsonl").booked("demodemodemo") == 6.0
    assert SpendLedger(runs / "spend.jsonl").booked(OWN_ID) == 0
    assert SpendLedger(runs / "spend-own-key.jsonl").booked(OWN_ID) == 6.0


def test_full_site_answer_hides_other_owners_session(tmp_path, seen):
    app = make_app(tmp_path, key_code=CODE)
    with TestClient(app, base_url="https://testserver") as c:
        first, second = (start_as(c, app, owner="demo").json()["id"] for _ in range(2))
        session_of(app, first).busy = session_of(app, second).busy = True
        r = start_as(c, app)
        assert r.status_code == 429 and r.json() == {"detail": "Both sessions on this site are busy with other people's "
                                                     "requests right now. Try again in a few minutes."}
        r = start_as(c, app, owner="demo")
        assert r.status_code == 429 and r.json() == {"detail": FULL, "session": first}
        session_of(app, first).busy = False
        own = start_as(c, app).json()["id"]  # first made room
        session_of(app, own).busy = True
        r = start_as(c, app, owner="demo")
        assert r.status_code == 429 and r.json() == {"detail": FULL, "session": second}
        r = start_as(c, app)
        assert r.status_code == 429 and r.json() == {"detail": FULL, "session": own}


def test_renderer_cookie_reaches_own_key_session(tmp_path):
    write_log(tmp_path / "runs", OWN_ID, [started(2.0, owner=OWNER), ev("session.closed", reason="idle")])
    with own_app(tmp_path) as c:
        assert c.get(f"/api/sessions/{OWN_ID}/artifacts", headers=as_owner(RENDER)).status_code == 200
        assert c.get(f"/api/sessions/{OWN_ID}/artifacts", headers=as_owner("y" * 24)).status_code == 404
