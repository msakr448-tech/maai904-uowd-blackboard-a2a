"""Demo data: users, issued documents and sample (genuine + tampered) document images."""
from __future__ import annotations

import hashlib

import logging

import cv2

from . import db
from .config import settings
from .security import hash_password
from .services import cards, signing

log = logging.getLogger("seed")

DEMO_USERS = [
    # username, uow_username, email, alt_email, name, role, department, program, dob, password
    ("1122334", "abc123", "abc123@uowmail.edu.au", "aisha.personal@example.com", "Aisha Rahman", "student", None,
     "Master of Computer Science", "2001-04-12", "Student@12345"),
    ("7654321", "ok456", "ok456@uowmail.edu.au", "omar.k@example.com", "Omar Khalid", "student", None,
     "Bachelor of Business - Finance", "2003-09-30", "Student@12345"),
    ("S10001", "sahmed", "s.ahmed@uowdubai.ac.ae", None, "Dr Sara Ahmed", "staff", "registry", None, None, "Staff@12345"),
    ("S10002", "rkumar", "r.kumar@uowdubai.ac.ae", None, "Ravi Kumar", "staff", "it_services", None, None, "Staff@12345"),
    ("S10003", "lnasser", "l.nasser@uowdubai.ac.ae", None, "Layla Nasser", "staff", "wellbeing", None, None, "Staff@12345"),
    ("S10004", "financedemo", "finance.demo@example.com", None, "Finance Demo Operator", "staff", "finance", None, None, "Staff@12345"),
    ("S10005", "admissionsdemo", "admissions.demo@example.com", None, "Admissions Demo Operator", "staff", "admissions", None, None, "Staff@12345"),
    ("A00001", "admin", "admin@uowdubai.ac.ae", None, "Platform Administrator", "admin", None, None, None, "Admin@12345"),
    ("1122335", "mohameddemo", "mohamed.demo@example.com", None, "Mohamed Sakr", "student", None,
     "Master of Artificial Intelligence", "2000-01-01", "Student@12345"),
    ("S10006", "saimademo", "saima.demo@example.com", None, "Saima Farooq", "staff", "it_services", None, None, "Staff@12345"),

]

DEMO_DOCS = [
    ("UOWD-2024-AR7K2Q", "degree", "Aisha Rahman", "1122334", "Bachelor of Computer Science", "15 November 2024"),
    ("UOWD-2025-OK93LM", "degree", "Omar Khalid", "7654321", "Bachelor of Business - Finance", "20 March 2025"),
    ("UOWD-2023-FZ11PA", "degree", "Fatima Zahra", "5566778", "Master of Business Administration", "12 October 2023"),
    ("UOWD-2022-JM55XR", "degree", "John Mathew", "4455667", "Master of Engineering Management", "08 April 2022"),
    ("UOWD-2026-MS11AI", "degree", "Mohamed Sakr", "1122335", "Master of Artificial Intelligence", "10 December 2026"),
]


def seed(force: bool = False) -> None:
    existing = bool(db.one("SELECT id FROM users LIMIT 1"))
    for (un, uow, email, alt, name, role, dep, prog, dob, pw) in DEMO_USERS:
        if existing and not force and db.one("SELECT id FROM users WHERE username=?", (un,)):
            continue
        db.execute("INSERT OR IGNORE INTO users(username,uow_username,email,alt_email,full_name,role,department,program,dob,"
                   "password_hash,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (un, uow, email, alt, name, role, dep, prog, dob, hash_password(pw), db.now()))
    _local_test_students()
    if not settings.id_verification:
        return
    for doc_id, typ, holder, sn, award, date in DEMO_DOCS:
        sig = signing.sign(doc_id, sn, holder, award, date)
        db.execute("INSERT OR IGNORE INTO issued_documents(doc_id,doc_type,holder_name,student_number,award,conferral_date,"
                   "signature,status,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (doc_id, typ, holder, sn, award, date, sig, "valid", db.now()))
    # the samples' QR codes are signed with this installation's SECRET_KEY: re-create them when the key changed
    # (e.g. the app ran once before scripts/init_demo_env.py wrote .env), or the genuine sample stops verifying
    stamp = settings.runtime_dir / "samples" / ".signing_key"
    key_id = hashlib.sha256(("samples|" + settings.secret_key).encode()).hexdigest()[:16]
    if force or not (settings.runtime_dir / "samples" / "4_fake_template.jpg").exists() \
            or not (settings.models_dir / "vision" / "template_mean.npy").exists() \
            or not stamp.exists() or stamp.read_text().strip() != key_id:
        make_samples()
        stamp.write_text(key_id)
    log.info("demo data seeded")


def make_samples() -> None:
    """Writes runtime/samples/*.jpg: one genuine certificate and three manipulated versions to try on /documents.html."""
    out = settings.runtime_dir / "samples"
    out.mkdir(parents=True, exist_ok=True)
    rec = db.one("SELECT * FROM issued_documents WHERE doc_id='UOWD-2024-AR7K2Q'")
    if not rec:
        return
    genuine = cards.render_certificate(rec)
    cv2.imwrite(str(out / "1_genuine_certificate.jpg"), genuine, [cv2.IMWRITE_JPEG_QUALITY, 92])
    # name edited (award upgraded) but QR left intact -> registry mismatch + pasted region
    from .services.doc_samples import tamper_text, tamper_copy_move, forged_template
    cv2.imwrite(str(out / "2_edited_award.jpg"), tamper_text(genuine, rec, seed=3), [cv2.IMWRITE_JPEG_QUALITY, 92])
    cv2.imwrite(str(out / "3_copy_move_seal.jpg"), tamper_copy_move(genuine, seed=5), [cv2.IMWRITE_JPEG_QUALITY, 92])
    cv2.imwrite(str(out / "4_fake_template.jpg"), forged_template(seed=7), [cv2.IMWRITE_JPEG_QUALITY, 92])
    _write_forensics_template()


def _write_forensics_template() -> None:
    """The document-forensics agent compares a scan against the Registry's clean certificate template.
    Written once here (replaces the old pipeline step)."""
    vdir = settings.models_dir / "vision"
    vdir.mkdir(parents=True, exist_ok=True)
    ref = cards.render_certificate({"doc_id": "UOWD-0000-TEMPLT", "holder_name": "Template Holder", "student_number": "0000000",
                                    "award": "Bachelor of Template Studies", "conferral_date": "01 January 2000"},
                                   style={"width": 900})
    cv2.imwrite(str(vdir / "template_ref.png"), ref)
    import numpy as np
    recs = [{"doc_id": f"UOWD-2024-SMPL{i:02d}", "holder_name": "Sample Holder", "student_number": "1000000",
             "award": "Bachelor of Computer Science", "conferral_date": "15 November 2024"} for i in range(8)]
    acc = np.mean([cv2.resize(cv2.cvtColor(cv2.resize(cards.render_certificate(r, style={"width": 900}),
                  (900, 636)), cv2.COLOR_BGR2GRAY), (64, 45)).astype(np.float32) for r in recs], axis=0)
    np.save(vdir / "template_mean.npy", acc)


def _local_test_students() -> None:
    """Optional local test students, never committed: data/demo_faces/students.csv (student_no,name,password) and a
    photo data/demo_faces/<student_no>.jpg given with the student's consent. The face template is encrypted with this
    installation's key and recreated when the face engine changes (e.g. after scripts/download_models.py)."""
    import csv
    from .services import biometrics as bio
    folder = settings.data_dir / "demo_faces"
    roster = folder / "students.csv"
    if not roster.exists():
        return
    for row in csv.DictReader(roster.open(encoding="utf-8")):
        sn, name, pw = (row.get("student_no") or "").strip(), (row.get("name") or "").strip(), row.get("password") or ""
        if not sn or not name or not pw:
            continue
        if not db.one("SELECT id FROM users WHERE username=?", (sn,)):
            db.execute("INSERT INTO users(username,email,full_name,role,program,password_hash,created_at) "
                       "VALUES (?,?,?,?,?,?,?)", (sn, f"{sn}@student.local", name, "student",
                                                   row.get("program") or "Master of Applied Artificial Intelligence",
                                                   hash_password(pw), db.now()))
        u = db.one("SELECT * FROM users WHERE username=?", (sn,))
        photo = folder / f"{sn}.jpg"
        t = db.one("SELECT engine FROM biometric_templates WHERE user_id=?", (u["id"],))
        if not photo.exists() or (t and t["engine"] == bio.engine().engine):
            continue
        try:
            bio.enrol(u["id"], [photo.read_bytes()], consent=True, actor={"id": 0})
            log.info("face template for local test student %s", sn)
        except bio.BiometricError as exc:
            log.warning("face enrolment for %s failed: %s", sn, exc)
