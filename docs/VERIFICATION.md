# ID card and certificate verification

Two checks run as problems on the Blackboard, solved by their own agents and recorded with full provenance like every
other problem. Open them from **Verification** in the top menu (any signed-in user).

| Check | Who uses it | What happens |
|---|---|---|
| **ID card** | a student checks their own card; staff and admins check anyone's card at a desk | the card image goes on the board -> `ocr_agent` reads the number and name (Tesseract) and the QR code (OpenCV), and checks the QR's university signature against the student record -> the card is verified only if the signature is valid **and** the card belongs to the claimed student / staff number |
| **Certificate** | anyone (e.g. an employer) | the image goes on the board -> `ocr_agent` reads text and QR -> `registry_records_agent` looks the certificate up in the Registry's signed records; `forensics_agent` estimates the chance it was edited; `vlm_agent` adds a vision-model opinion if one is installed -> `document_verification_agent` decides **VALID / SUSPICIOUS / INVALID**; anything not VALID automatically raises a Registry review case |
| **Live face check** (optional second step) | identity checks that need a person present | webcam frames -> `liveness_agent` (head-turn challenge) -> `face_match_agent` (live face vs card photo vs registry photo) -> `id_verification_agent` decides. Runs as a separate problem linked to the card check |

## Results (from the project itself)

All screenshots are in [screenshots/verification/](screenshots/verification).

| # | What | Result |
|---|---|---|
| 01-02 | Student checks her own ID card | **Card verified** - number 1122334 and name read from the image, QR signature valid |
| 07 | Staff check a card against the wrong student number | **Card not verified** - the card is genuine (QR valid) but belongs to someone else |
| 03 | Genuine certificate | **VALID** - registry record found, signature valid, tamper probability 8% |
| 04 | Certificate with the name edited | **INVALID** - printed name differs from the Registry record |
| 05 | Certificate with the seal copied and pasted | **SUSPICIOUS** - signature valid but tamper probability 100%, sent to a Registry officer |
| 06 | Fake certificate on an invented template | **INVALID** - no Registry record, tamper probability 100% |
| 08 | Registry staff desk | the three bad certificates arrived as review cases automatically |
| 09-12 | Blackboard console | the certificate check on the board (5 cycles, 5 agents), its timeline, the ID card check, and the 8 verification agents |
| 13 | Tests | all verification tests pass; whole suite **84 passed, 3 skipped** |
| 14 | Live face check | **not working in the packaging environment** - see below |

## What does not work yet

* **Live face check.** The backend flow works end to end on the Blackboard, but it needs two face models from the
  OpenCV Zoo (`python scripts/download_models.py`, needs internet) and a webcam. In the cloud environment used to
  build this project the download is blocked, so no face can be detected and the check always answers *not verified*
  (screenshot 14). There is no web page for the face step yet; it is available through `/api/identity/live`.
* **Edited text is hard to see in the image alone.** On held-out synthetic certificates the forensics classifier
  catches 100% of fake templates and 93% of copy-pasted seals, but only 60% of re-typed names. Those are still caught
  by the Registry check (the printed name does not match the signed record), which is why the verdict combines both.
* Text recognition on certificates is imperfect (the OCR text on the board is noisy); the decision relies on the QR
  code and the Registry signature, not on the OCR text.

## Verification centre

The Verification centre (`/vcentre.html`, `/employer-verify.html`, `app/services/vcentre.py`) combines two checks:

* **Desk identity check (staff).** The card presented is checked by the ID-card agents (`identity` problem). An
  optional live face check compares the person with the face template they enrolled for face sign-in, after the
  head-turn liveness check; it is not a sign-in attempt and nothing from the camera is stored. The staff member
  then records *confirmed*, *not confirmed* (note required) or *refer to the Registry* (note required, Registry case
  raised). The decision is written to the Blackboard by `human_reviewer`.
* **Employer graduation verification (public, with consent).** An employer submits a request and receives a
  reference and a one-time access code. A `graduation` problem is opened: `consent_agent` states that consent is
  pending and `graduation_reply_agent` answers "awaiting consent". The graduate sees the request (who asks, why, what
  would be shared) and agrees or declines within 14 days. The decision is written to the board and a request asks
  for `consent_status` again, so the problem re-opens in a new epoch. Only with consent does
  `graduation_records_agent` read the Registry record; the reply then confirms the award and conferral date when
  the stated name, award and year match a valid record, and otherwise discloses nothing and raises a Registry case.
  A confirmed answer stays visible to the employer for 30 days. A Registry officer can review a request that was not confirmed: *confirm*
  discloses the degree as held in the Registry record (the graduate has already consented), *cannot confirm*
  keeps the answer; the decision is a `human_reviewer` entry and the reply agent reconsiders in a new epoch.

Tests: `tests/test_verification_centre.py`.

## Set-up notes

* On by default (`VERIFICATION_FEATURES=true`). Account recovery, face login and the other archived features stay off
  (`LEGACY_FEATURES=false`).
* The forensics classifier (`models/vision/doc_forensics.joblib`, 1.2 MB) is included. To retrain it on new synthetic
  data: `python scripts/train_doc_models.py` (no internet needed, about 3 minutes).
* Students can only check their own card; signing in is required; staff and admins can check any card.
