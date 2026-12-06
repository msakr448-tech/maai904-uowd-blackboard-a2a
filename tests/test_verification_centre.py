"""Verification centre: staff desk identity checks and employer graduation verification with graduate consent."""
import base64

import pytest
from starlette.testclient import TestClient

from app import db
from app.main import app

REQ = dict(organisation="Acme Analytics", contact_name="Lina Haddad", contact_email="lina@acme.example",
           student_number="1122334", graduate_name="Aisha Rahman", award="Bachelor of Computer Science", year="2024",
           purpose="Pre-employment screening", declaration=True)


def signin(c, username, password):
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def submit(**over):
    with TestClient(app) as c:
        r = c.post("/api/vcentre/employer/requests", json={**REQ, **over})
        assert r.status_code == 200, r.text
        return r.json()


def entries(ref):
    pid = db.one("SELECT problem_id FROM employer_requests WHERE id=?", (ref,))["problem_id"]
    return pid, db.query("SELECT * FROM bb_entries WHERE problem_id=? ORDER BY created_at", (pid,))


def consent(username, ref, decision):
    with TestClient(app) as c:
        signin(c, username, "Student@12345")
        r = c.post(f"/api/vcentre/my-requests/{ref}/consent", json={"decision": decision})
        assert r.status_code == 200, r.text
        return r.json()


def status(ref, code):
    with TestClient(app) as c:
        return c.post("/api/vcentre/employer/status", json={"reference": ref, "access_code": code})


def test_nothing_is_checked_or_shared_before_consent_then_minimal_disclosure_after():
    r = submit()
    assert r["status"] == "awaiting_consent" and r["disclosed"] == {}
    _, rows = entries(r["reference"])
    assert not [e for e in rows if e["topic"] == "graduation_record"], "Registry must not be read before consent"
    out = consent("1122334", r["reference"], "grant")
    assert out["status"] == "confirmed"
    s = status(r["reference"], r["access_code"]).json()
    assert s["status"] == "confirmed"
    assert s["disclosed"] == {"graduated": True, "award": "Bachelor of Computer Science", "conferral_date": "15 November 2024"}
    pid, rows = entries(r["reference"])
    assert db.one("SELECT epoch FROM bb_problems WHERE problem_id=?", (pid,))["epoch"] == 1   # consent re-opened it
    assert [e for e in rows if e["topic"] == "graduation_record" and e["epoch"] == 1]
    finals = [e for e in rows if e["topic"] == "final"]
    assert [f["version"] for f in finals] == [1, 2]          # the reply was revised, not overwritten


def test_declined_consent_shares_nothing_and_never_reads_the_registry():
    r = submit()
    assert consent("1122334", r["reference"], "decline")["status"] == "declined"
    s = status(r["reference"], r["access_code"]).json()
    assert s["status"] == "declined" and s["disclosed"] == {}
    _, rows = entries(r["reference"])
    assert not [e for e in rows if e["topic"] == "graduation_record"]


def test_details_that_do_not_match_are_not_disclosed_and_go_to_the_registry():
    r = submit(student_number="7654321", graduate_name="Omar Khalid", award="Master of Business Administration", year="2025")
    out = consent("7654321", r["reference"], "grant")
    assert out["status"] == "not_confirmed" and out["disclosed"] == {}
    t = db.one("SELECT ticket_id FROM employer_requests WHERE id=?", (r["reference"],))["ticket_id"]
    assert t and db.one("SELECT department FROM tickets WHERE id=?", (t,))["department"] == "registry"


def test_expired_consent_request_shares_nothing():
    r = submit()
    db.execute("UPDATE employer_requests SET consent_deadline=? WHERE id=?", (db.now() - 1, r["reference"]))
    s = status(r["reference"], r["access_code"]).json()
    assert s["status"] == "expired" and s["disclosed"] == {}


def test_employer_and_graduate_access_is_scoped():
    r = submit()
    assert status(r["reference"], "WRONG123").status_code == 404
    with TestClient(app) as c:      # another student cannot answer for this graduate
        signin(c, "7654321", "Student@12345")
        assert c.post(f"/api/vcentre/my-requests/{r['reference']}/consent", json={"decision": "grant"}).status_code == 404
        assert c.get("/api/vcentre/requests").status_code == 403
        assert c.get("/api/vcentre/desk").status_code == 403
    with TestClient(app) as c:
        assert c.post("/api/vcentre/employer/requests", json={**REQ, "declaration": False}).status_code == 400
        assert c.get("/api/vcentre/my-requests").status_code == 403


def test_staff_desk_check_records_a_human_decision_on_the_blackboard():
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")
        png = c.get("/api/vcentre/desk/card.png?username=1122334").content
        img = "data:image/png;base64," + base64.b64encode(png).decode()
        r = c.post("/api/vcentre/desk", json={"username": "1122334", "card_image": img})
        assert r.status_code == 200, r.text
        chk = r.json()
        assert chk["card"]["qr_valid"] and chk["card"]["card_matches"]
        # a decision other than "confirmed" needs a note; a referral raises a Registry case
        assert c.post(f"/api/vcentre/desk/{chk['id']}/decision", json={"decision": "refer"}).status_code == 400
        d = c.post(f"/api/vcentre/desk/{chk['id']}/decision", json={"decision": "refer", "note": "photo unclear"}).json()
        assert d["decision"] == "refer" and d["ticket_id"]
        assert c.post(f"/api/vcentre/desk/{chk['id']}/decision", json={"decision": "confirmed"}).status_code == 400
        # someone else's card presented for this number does not match
        r2 = c.post("/api/vcentre/desk", json={"username": "7654321", "card_image": img}).json()
        assert not r2["card"]["card_matches"]
    e = db.one("SELECT * FROM bb_entries WHERE problem_id=? AND topic='desk_decision'", (chk["problem_id"],))
    assert e and e["source_agent"] == "human_reviewer"


def test_registry_officer_can_confirm_or_uphold_an_unconfirmed_request():
    r = submit(student_number="7654321", graduate_name="Omar Khalid", award="Bachelor of Business", year="2025")
    assert consent("7654321", r["reference"], "grant")["status"] == "not_confirmed"
    with TestClient(app) as c:
        signin(c, "S10002", "Staff@12345")       # IT staff may not decide Registry matters
        assert c.post(f"/api/vcentre/requests/{r['reference']}/review",
                      json={"decision": "confirm", "note": "x"}).status_code == 403
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")       # Registry
        assert c.post(f"/api/vcentre/requests/{r['reference']}/review", json={"decision": "confirm"}).status_code == 400
        out = c.post(f"/api/vcentre/requests/{r['reference']}/review",
                     json={"decision": "confirm", "note": "award abbreviated by the employer"}).json()
        assert out["status"] == "confirmed" and out["reviewed"]
        assert c.post(f"/api/vcentre/requests/{r['reference']}/review",
                      json={"decision": "uphold", "note": "again"}).status_code == 400
    s = status(r["reference"], r["access_code"]).json()
    assert s["status"] == "confirmed"
    assert s["disclosed"] == {"graduated": True, "award": "Bachelor of Business - Finance", "conferral_date": "20 March 2025"}
    t = db.one("SELECT status FROM tickets WHERE id=(SELECT ticket_id FROM employer_requests WHERE id=?)", (r["reference"],))
    assert t["status"] == "resolved"
    # an officer can also keep the answer "not confirmed"; nothing is disclosed
    r2 = submit(student_number="7654321", graduate_name="Omar Khalid", award="Master of Finance", year="2025")
    consent("7654321", r2["reference"], "grant")
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")
        out = c.post(f"/api/vcentre/requests/{r2['reference']}/review",
                     json={"decision": "uphold", "note": "no such award"}).json()
        assert out["status"] == "not_confirmed"
    assert status(r2["reference"], r2["access_code"]).json()["disclosed"] == {}
