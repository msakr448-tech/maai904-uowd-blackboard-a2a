"""Add a test student to the local database, and optionally enrol their face from a photo.

Personal data stays on this machine: nothing is written to the repository. The face template is encrypted with this
installation's key, so it must be created on the computer that runs the app.

    python scripts/add_student.py --id 7299163 --name "Mohamed Sakr" --password "MyPass@123"
    python scripts/add_student.py --id 7299163 --name "Mohamed Sakr" --password "MyPass@123" --photo me.jpg --consent

Run it while the app is stopped, or restart the app afterwards.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True, help="7-digit student number")
    ap.add_argument("--name", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--program", default="Master of Applied Artificial Intelligence")
    ap.add_argument("--email", default="")
    ap.add_argument("--photo", help="front-facing photo to enrol for face sign-in")
    ap.add_argument("--consent", action="store_true", help="the student consents to a face template being created")
    a = ap.parse_args()
    from app import db, security
    from app.services import biometrics as bio
    problem = security.password_policy(a.password)
    if problem:
        print("Password rejected:", problem)
        return 1
    db.conn()
    email = a.email or f"{a.id}@student.local"
    if db.one("SELECT id FROM users WHERE username=?", (a.id,)):
        db.execute("UPDATE users SET full_name=?, password_hash=?, program=?, status='active' WHERE username=?",
                   (a.name, security.hash_password(a.password), a.program, a.id))
        print(f"Updated student {a.id}")
    else:
        db.execute("INSERT INTO users(username,email,full_name,role,program,password_hash,created_at) "
                   "VALUES (?,?,?,?,?,?,?)", (a.id, email, a.name, "student", a.program,
                                               security.hash_password(a.password), db.now()))
        print(f"Added student {a.id} ({a.name})")
    if a.photo:
        if not a.consent:
            print("Add --consent to confirm the student agreed to face enrolment.")
            return 1
        u = db.one("SELECT * FROM users WHERE username=?", (a.id,))
        try:
            r = bio.enrol(u["id"], [Path(a.photo).read_bytes()], consent=True, actor=u)
        except bio.BiometricError as exc:
            print("Face enrolment failed:", exc)
            return 1
        print(f"Face template created (engine {r['engine']}).")
        if not r["production_models"]:
            print("Warning: demo engine. Run `python scripts/download_models.py` and enrol again for real sign-in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
