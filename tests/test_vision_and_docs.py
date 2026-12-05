import cv2
import pytest
from app.config import settings
verification = pytest.mark.skipif(not settings.id_verification, reason="ID-card / document verification switched off")
legacy = pytest.mark.skipif(not settings.legacy_features, reason="Archived account-recovery feature is disabled in the focused portal")

from app import db
from app.services import cards, flows, signing


@verification
def test_signed_qr_roundtrip_on_id_card():
    from app.models.vision import ocr
    u = db.one("SELECT * FROM users WHERE username='1122334'")
    img = cards.render_id_card(u)
    payload = signing.parse_payload(ocr.read_qr(img))
    assert payload["id"] == "1122334" and signing.valid(payload["sig"], u["username"], u["full_name"])


@verification
def test_document_verdicts_on_samples():
    from app.config import settings
    d = settings.runtime_dir / "samples"
    genuine = flows.verify_document(cv2.imencode(".jpg", cv2.imread(str(d / "1_genuine_certificate.jpg")))[1].tobytes())
    fake = flows.verify_document(cv2.imencode(".jpg", cv2.imread(str(d / "4_fake_template.jpg")))[1].tobytes())
    assert genuine["verdict"] == "VALID"
    assert fake["verdict"] in ("INVALID", "SUSPICIOUS")


@legacy
def test_otp_flow():
    from app.a2a.client import A2AClient
    c = A2AClient("tester")
    st = c.send("account_recovery_agent", {"action": "start", "identifier": "7654321"})
    sent = c.send("account_recovery_agent", {"action": "send_code", "user_id": st["user_id"], "method": "email_only"})
    assert sent["ok"]
    bad = c.send("account_recovery_agent", {"action": "verify_code", "user_id": st["user_id"], "code": "000000"})
    assert not bad["ok"]


@verification
def test_id_card_check_runs_on_the_blackboard_and_rejects_someone_elses_card():
    from app.services import flows
    aisha = db.one("SELECT * FROM users WHERE username='1122334'")
    omar = db.one("SELECT * FROM users WHERE username='7654321'")
    card = flows.id_card_png(aisha["id"])
    own = flows.identity_start(aisha, "verify", card)
    assert own["card_matches"] and own["card"]["qr_valid"] and own["card"]["student_number"] == "1122334"
    assert not flows.identity_start(omar, "verify", card)["card_matches"]      # Aisha's card, claimed by Omar


@verification
def test_all_four_sample_certificates_get_the_right_verdict():
    from app.config import settings as s
    from app.services import flows
    d = s.runtime_dir / "samples"
    verdict = {p.name: flows.verify_document(p.read_bytes())["verdict"] for p in sorted(d.glob("*.jpg"))}
    assert verdict["1_genuine_certificate.jpg"] == "VALID"
    assert verdict["2_edited_award.jpg"] == "INVALID"
    assert verdict["3_copy_move_seal.jpg"] in ("SUSPICIOUS", "INVALID")    # needs the trained forensics model
    assert verdict["4_fake_template.jpg"] == "INVALID"


@verification
def test_students_can_only_check_their_own_card(client=None):
    from starlette.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert c.post("/api/identity/start", json={"username": "1122334", "card_image": "x"}).status_code == 401
        c.post("/api/auth/login", json={"username": "7654321", "password": "Student@12345"})
        r = c.post("/api/identity/start", json={"username": "1122334", "card_image": "x"})
        assert r.status_code == 403


@verification
def test_card_check_closes_and_live_face_step_opens_a_linked_problem():
    import base64
    from app.a2a.client import A2AClient
    from app.services import flows
    u = db.one("SELECT * FROM users WHERE username='1122334'")
    png = flows.id_card_png(u["id"])
    card = flows.identity_start(u, "verify", png)
    c = A2AClient("console")
    assert c.send("blackboard", {"action": "get_problem_status", "problem_id": card["problem_id"]})["status"] == "solved"
    img = "data:image/png;base64," + base64.b64encode(png).decode()
    live = flows.identity_live(card["verification_id"], {"center": [img], "left": [img], "right": [img]})
    assert live["problem_id"] != card["problem_id"]
    assert c.send("blackboard", {"action": "get_problem_status", "problem_id": live["problem_id"]})["status"] == "solved"
    assert live["verified"] is False          # a printed card is not a live face: never verified
    assert live["final"]["checks"]["card_matches_claim"] is True


@verification
def test_samples_are_resigned_when_the_secret_key_changes(monkeypatch):
    """Reproduces a laptop where the app first ran with another SECRET_KEY: the old samples must be replaced."""
    from app.config import settings as s
    from app.seed import seed
    from app.services import flows
    stamp = s.runtime_dir / "samples" / ".signing_key"
    stamp.write_text("stale-key")                       # samples made with a different key
    seed()
    assert stamp.read_text() != "stale-key"
    assert flows.verify_document((s.runtime_dir / "samples" / "1_genuine_certificate.jpg").read_bytes())["verdict"] == "VALID"
