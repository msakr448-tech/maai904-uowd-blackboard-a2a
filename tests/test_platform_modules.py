"""Biometric sign-in and the document-verification dashboard, tested through the HTTP API."""
import base64
import io

import cv2
import numpy as np
import pytest
import skimage.data as sd
from starlette.testclient import TestClient

from app.config import settings
from app.main import app
from app.services import biometrics as bio

SAMPLES = settings.runtime_dir / "samples"


def b64(img, ext=".jpg"):
    return "data:image/jpeg;base64," + base64.b64encode(cv2.imencode(ext, img)[1]).decode()


def face():   # a real photograph bundled with scikit-image (astronaut Eileen Collins, public domain)
    return cv2.cvtColor(sd.astronaut(), cv2.COLOR_RGB2BGR)


def shifted(img, dx):
    return cv2.warpAffine(img, np.float32([[1, 0, dx], [0, 1, 0]]), (img.shape[1], img.shape[0]),
                          borderMode=cv2.BORDER_REPLICATE)


def signin(c, username, password):
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r


@pytest.fixture
def fallback_allowed(monkeypatch, tmp_path):
    from app.models.vision import faces

    monkeypatch.setattr(settings, "biometric_allow_fallback", True)
    monkeypatch.setattr(faces, "YUNET", tmp_path / "yunet.onnx")
    monkeypatch.setattr(faces, "SFACE", tmp_path / "sface.onnx")
    monkeypatch.setattr(faces, "_ENGINE", None)

    assert bio.engine().engine.startswith("fallback-lbp")

    yield


# ------------------------------------------------------------------------------------------------ biometrics
def test_templates_are_encrypted_and_round_trip():
    v = np.random.RandomState(0).rand(128).astype(np.float32)
    tok = bio.encrypt_template(v)
    assert "[" not in tok and str(float(v[0]))[:6] not in tok
    assert np.allclose(bio.decrypt_template(tok), v)


def test_quality_check_rejects_blur_and_non_faces(fallback_allowed):
    assert bio.quality_check(face())["ok"]
    assert not bio.quality_check(cv2.GaussianBlur(face(), (31, 31), 12))["ok"]
    assert bio.quality_check(np.full((480, 640, 3), 200, np.uint8))["reason"] == "No face was found."
    assert bio.quality_check(None)["ok"] is False


def test_enrolment_requires_consent_and_login_flow(fallback_allowed):
    with TestClient(app) as c:
        signin(c, "1122334", "Student@12345")
        r = c.post("/api/biometric/enrol", json={"images": [b64(face())], "consent": False})
        assert r.status_code == 400 and "consent" in r.json()["error"].lower()
        r = c.post("/api/biometric/enrol", json={"images": [b64(face()), b64(cv2.convertScaleAbs(face(), alpha=1.1))],
                                                 "consent": True})
        assert r.status_code == 200 and r.json()["samples_used"] == 2
        assert c.get("/api/biometric/me").json()["enrolled"]
        c.post("/api/auth/logout", json={})
        # live sequence: the face moves between the prompts
        frames = {"center": [b64(face())], "left": [b64(shifted(face(), -50))], "right": [b64(shifted(face(), 50))]}
        r = c.post("/api/biometric/login", json={"username": "1122334", "frames": frames}).json()
        assert r["ok"] and r["score"] >= r["threshold"] and r["liveness"]["passed"]
        assert c.get("/api/auth/me").json()["user"]["username"] == "1122334"
        c.post("/api/auth/logout", json={})
        # a static photo held up to the camera fails the liveness challenge
        static = {k: [b64(face())] for k in ("center", "left", "right")}
        r = c.post("/api/biometric/login", json={"username": "1122334", "frames": static}).json()
        assert not r["ok"] and r["liveness"]["passed"] is False
        # another person's face (camera-man photograph) does not match the template
        cam = cv2.cvtColor(sd.camera(), cv2.COLOR_GRAY2BGR)
        other = {"center": [b64(cam)], "left": [b64(shifted(cam, -50))], "right": [b64(shifted(cam, 50))]}
        r = c.post("/api/biometric/login", json={"username": "1122334", "frames": other}).json()
        assert not r["ok"]
        # the attempts are in the authentication log, visible to the administrator only
        signin(c, "A00001", "Admin@12345")
        logs = c.get("/api/biometric/admin/logs?username=1122334&method=face").json()["logs"]
        assert [l["success"] for l in logs][:3] == [0, 0, 1]
        studs = {s["username"]: s for s in c.get("/api/biometric/admin/students").json()["students"]}
        assert studs["1122334"]["enrolled"]
        # withdrawal of consent deletes the template
        signin(c, "1122334", "Student@12345")
        assert c.delete("/api/biometric/me").json()["deleted"]
        assert not c.get("/api/biometric/me").json()["enrolled"]


def test_face_login_refused_without_production_models():
    if bio.engine().engine == "yunet+sface":
        pytest.skip("production face models installed")
    with TestClient(app) as c:
        r = c.post("/api/biometric/login", json={"username": "7654321", "frames": {}})
        assert r.status_code == 503 and "download_models" in r.json()["error"]


def test_lockout_after_repeated_failures_and_admin_unlock():
    with TestClient(app) as c:
        for _ in range(settings.login_max_failures):
            assert c.post("/api/auth/login", json={"username": "lockme", "password": "x"}).status_code == 401
        assert c.post("/api/auth/login", json={"username": "lockme", "password": "x"}).status_code == 423
        signin(c, "A00001", "Admin@12345")
        assert "lockme" in c.get("/api/biometric/admin/summary").json()["locked_accounts"]
        assert c.post("/api/biometric/admin/students/lockme/unlock", json={}).status_code == 200
        assert not bio.lockout("lockme")["locked"]


def test_biometric_admin_is_admin_only():
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")
        assert c.get("/api/biometric/admin/summary").status_code == 403
        assert c.get("/api/biometric/admin/logs").status_code == 403


# ------------------------------------------------------------------------------------------------ documents
META = {"student_name": "Aisha Rahman", "university": "University of Wollongong in Dubai",
        "degree_title": "Bachelor of Computer Science", "graduation_date": "15 November 2024",
        "reference_number": "UOWD-2024-AR7K2Q"}


def upload(c, name, data, mime="image/jpeg", meta=META):
    return c.post("/api/verification/submissions",
                  json={"file": f"data:{mime};base64," + base64.b64encode(data).decode(), "filename": name,
                        "metadata": meta})


def test_document_dashboard_end_to_end():
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")
        g = upload(c, "genuine.jpg", (SAMPLES / "1_genuine_certificate.jpg").read_bytes()).json()
        assert g["label"] == "likely_authentic" and g["confidence"] >= 0.8
        assert all(f["result"] == "match" for f in g["result"]["metadata_check"])
        assert g["result"]["elements"]["qr_is_uowd"] and g["result"]["registry"]["signature_valid"]
        for name in ("2_edited_award.jpg", "3_copy_move_seal.jpg", "4_fake_template.jpg"):
            r = upload(c, name, (SAMPLES / name).read_bytes()).json()
            assert r["label"] == "potentially_fraudulent", (name, r["result"]["explanation"])
            assert r["result"]["explanation"] and r["result"]["next_steps"]
        # wrong details typed in by staff are reported against the Registry record
        wrong = upload(c, "genuine.jpg", (SAMPLES / "1_genuine_certificate.jpg").read_bytes(),
                       meta={**META, "student_name": "Mohammed Ali"}).json()
        assert wrong["label"] != "likely_authentic"
        assert any(f["field"] == "student_name" and f["result"] == "mismatch" for f in wrong["result"]["metadata_check"])
        # a UOWD certificate submitted as another university's award: the conflict is reported
        other = upload(c, "genuine.jpg", (SAMPLES / "1_genuine_certificate.jpg").read_bytes(),
                       meta={"university": "Example State University"}).json()
        assert any(f["field"] == "university" and f["result"] == "mismatch" for f in other["result"]["metadata_check"])
        assert other["label"] != "likely_authentic"
        # review workflow + audit trail + report
        bad = c.get("/api/verification/submissions?label=potentially_fraudulent").json()["submissions"][0]
        assert c.post(f"/api/verification/submissions/{bad['id']}/decision", json={"action": "approve"}).status_code == 400
        d = c.post(f"/api/verification/submissions/{bad['id']}/decision",
                   json={"action": "escalate", "note": "QR valid but seal looks pasted"}).json()
        assert d["status"] == "escalated" and any(a["action"] == "registry case raised" for a in d["audit"])
        pdf = c.get(f"/api/verification/submissions/{bad['id']}/report.pdf")
        assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
        a = c.get("/api/verification/analytics").json()
        assert a["total"] >= 6 and a["flagged"] >= 3 and a["pending_review"] >= 1


def test_pdf_upload_and_invalid_files():
    from PIL import Image
    with TestClient(app) as c:
        signin(c, "S10001", "Staff@12345")
        img = Image.open(SAMPLES / "1_genuine_certificate.jpg").convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "PDF", resolution=150)
        r = upload(c, "certificate.pdf", buf.getvalue(), "application/pdf").json()
        assert r["mime"] == "application/pdf" and r["label"] == "likely_authentic"
        assert upload(c, "notes.txt", b"hello world").json()["error"].startswith("Unsupported file type")
        tiny = cv2.imencode(".png", np.full((120, 160, 3), 255, np.uint8))[1].tobytes()
        assert "too small" in upload(c, "tiny.png", tiny, "image/png").json()["error"]
        assert upload(c, "broken.pdf", b"%PDF-1.4 broken", "application/pdf").status_code == 400


def test_document_dashboard_is_staff_only():
    with TestClient(app) as c:
        signin(c, "1122334", "Student@12345")
        assert c.get("/api/verification/submissions").status_code == 403
        assert upload(c, "x.jpg", (SAMPLES / "1_genuine_certificate.jpg").read_bytes()).status_code == 403


def test_admin_creates_student_account_that_can_sign_in():
    import uuid
    sn = str(9000000 + uuid.uuid4().int % 999999)
    with TestClient(app) as c:
        new = {"student_no": sn, "full_name": "Test Student", "program": "Master of AI", "password": "Tester@2026"}
        assert c.post("/api/biometric/admin/students", json=new).status_code == 403   # not signed in
        signin(c, "S10001", "Staff@12345")
        assert c.post("/api/biometric/admin/students", json=new).status_code == 403   # staff, not admin
        signin(c, "A00001", "Admin@12345")
        assert c.post("/api/biometric/admin/students", json={**new, "password": "short"}).status_code == 400
        assert c.post("/api/biometric/admin/students", json={**new, "student_no": "12ab"}).status_code == 400
        assert c.post("/api/biometric/admin/students", json=new).status_code == 201
        assert c.post("/api/biometric/admin/students", json=new).status_code == 409    # duplicate ID
        studs = {s["username"]: s for s in c.get("/api/biometric/admin/students").json()["students"]}
        assert studs[sn]["full_name"] == "Test Student" and not studs[sn]["enrolled"]
        c.post("/api/auth/logout", json={})
        r = c.post("/api/auth/login", json={"username": sn, "password": "Tester@2026"})
        assert r.status_code == 200 and r.json()["user"]["role"] == "student"
