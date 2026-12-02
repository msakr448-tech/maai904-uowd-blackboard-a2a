"""Student submits a request or complaint -> the right department's staff and the administrator see it, with its
category. Reproduces the reviewer's scenario: a Registry case must be visible to Registry staff and to the admin."""
from starlette.testclient import TestClient

from app.main import app
from app.services import tickets


def login(c, user, pw):
    assert c.post("/api/auth/login", json={"username": user, "password": pw}).status_code == 200


def test_classifier():
    assert tickets.classify("I want to complain, nobody responded to my email") == "complaint"
    assert tickets.classify("I want to appeal my exam result") == "appeal"
    assert tickets.classify("Please issue my transcript") == "request"
    assert tickets.classify("What are the library opening hours?") == "enquiry"
    assert tickets.classify("anything", priority="P1") == "urgent"


def test_student_request_reaches_registry_staff_and_admin():
    with TestClient(app) as student, TestClient(app) as registry, TestClient(app) as it, TestClient(app) as admin:
        login(student, "1122334", "Student@12345")
        r = student.post("/api/requests", json={"category": "complaint", "department": "registry",
                                                "subject": "No reply about my transcript",
                                                "description": "I asked three weeks ago and nobody responded."}).json()
        tid = r["ticket"]["id"]
        assert r["ticket"]["category"] == "Complaint"
        mine = {t["id"]: t for t in student.get("/api/tickets/mine").json()["tickets"]}
        assert mine[tid]["category_name"] == "Complaint" and mine[tid]["department"] == "registry"

        login(registry, "S10001", "Staff@12345")
        q = registry.get("/api/staff/queue").json()
        assert tid in [t["id"] for t in q["tickets"]] and q["category_counts"]["complaint"] >= 1
        assert tid in [t["id"] for t in registry.get("/api/staff/queue?category=complaint").json()["tickets"]]
        assert tid not in [t["id"] for t in registry.get("/api/staff/queue?category=enquiry").json()["tickets"]]
        assert registry.post(f"/api/staff/tickets/{tid}", json={"category": "appeal"}).json()["ticket"]["category"] == "appeal"
        assert registry.post(f"/api/staff/tickets/{tid}", json={"department": "finance"}).status_code == 403

        login(it, "S10002", "Staff@12345")  # another department never sees it
        assert tid not in [t["id"] for t in it.get("/api/staff/queue").json()["tickets"]]

        login(admin, "A00001", "Admin@12345")  # the administrator sees every department
        assert tid in [t["id"] for t in admin.get("/api/staff/queue?department=all").json()["tickets"]]
        assert tid in [t["id"] for t in admin.get("/api/staff/queue?department=registry").json()["tickets"]]
        moved = admin.post(f"/api/staff/tickets/{tid}", json={"department": "finance"}).json()["ticket"]
        assert moved["department"] == "finance"
        assert tid in [t["id"] for t in admin.get("/api/staff/queue?department=finance").json()["tickets"]]


def test_auto_routing_and_visitor_case_link():
    with TestClient(app) as v:
        r = v.post("/api/requests", json={"category": "request", "department": "auto", "subject": "Fees",
                                          "description": "Can I pay my tuition fees in instalments?",
                                          "full_name": "Guest", "email": "g@example.com", "consent": True}).json()
        assert r["auto_routed"] and r["ticket"]["department_id"] == "finance" and r["token"]
        assert v.get(f"/api/tickets/{r['ticket']['id']}?view=requester&token={r['token']}").status_code == 200
        assert v.post("/api/requests", json={"subject": "x", "description": "y"}).status_code == 400  # name/consent needed


def test_chat_raised_case_is_categorised_and_visible():
    with TestClient(app) as student, TestClient(app) as registry:
        login(student, "7654321", "Student@12345")
        r = student.post("/api/chat", json={"message": "please change my grade in CSCI235 to an A"}).json()
        assert r["decision"]["kind"] in ("auto_raise", "collect_then_raise")
        if r.get("ticket"):
            login(registry, "S10001", "Staff@12345")
            row = next(t for t in registry.get("/api/staff/queue").json()["tickets"] if t["id"] == r["ticket"]["id"])
            assert row["category"] in tickets.CATEGORIES
