import cv2
import pytest
from app.config import settings
pytestmark = pytest.mark.skipif(not settings.legacy_features, reason="Archived biometric/document features are disabled in the focused portal")

from app import db
from app.services import cards, flows, signing


def test_signed_qr_roundtrip_on_id_card():
    from app.models.vision import ocr
    u = db.one("SELECT * FROM users WHERE username='1122334'")
    img = cards.render_id_card(u)
    payload = signing.parse_payload(ocr.read_qr(img))
    assert payload["id"] == "1122334" and signing.valid(payload["sig"], u["username"], u["full_name"])


def test_document_verdicts_on_samples():
    from app.config import settings
    d = settings.runtime_dir / "samples"
    genuine = flows.verify_document(cv2.imencode(".jpg", cv2.imread(str(d / "1_genuine_certificate.jpg")))[1].tobytes())
    fake = flows.verify_document(cv2.imencode(".jpg", cv2.imread(str(d / "4_fake_template.jpg")))[1].tobytes())
    assert genuine["verdict"] == "VALID"
    assert fake["verdict"] in ("INVALID", "SUSPICIOUS")


def test_otp_flow():
    from app.a2a.client import A2AClient
    c = A2AClient("tester")
    st = c.send("account_recovery_agent", {"action": "start", "identifier": "7654321"})
    sent = c.send("account_recovery_agent", {"action": "send_code", "user_id": st["user_id"], "method": "email_only"})
    assert sent["ok"]
    bad = c.send("account_recovery_agent", {"action": "verify_code", "user_id": st["user_id"], "code": "000000"})
    assert not bad["ok"]
