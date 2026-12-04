# Biometric sign-in and document verification

The project gains two modules that sit on top of the Blackboard-on-A2A system and share its database, users,
roles, sessions and agents:

1. **Biometric sign-in**: students can sign in with their face as well as with a password.
2. **Document verification dashboard**: a workspace where staff check degrees and certificates.

Both modules follow two rules:

* **A model's guess never decides on its own.** Face sign-in needs a liveness check and a match with the template
  the student enrolled. A degree is "likely authentic" only when it matches the Registry's signed record.
* **Every decision is logged, and a person stays in charge.**

## What was added

| Area | Files |
|---|---|
| Face sign-in service | `app/services/biometrics.py` |
| Document verification service | `app/services/docverify.py` |
| HTTP API (role-based) | `app/platform_api.py`, wired into `app/main.py` |
| Database tables | `biometric_templates`, `auth_log`, `biometric_audit`, `doc_submissions`, `doc_audit` (in `app/db.py`) |
| Pages | `face-login.html`, `face.html`, `biometrics.html`, `docverify.html`, `assets/js/platform.js`, `assets/css/platform.css` |
| Password sign-in | the login now goes through the shared lockout check and is written to the authentication log |
| Tests | `tests/test_platform_modules.py` (9 tests) |
| Evaluation | `scripts/evaluate_documents.py`, `scripts/evaluate_face.py`; results in `docs/evaluation/` |

The tech stack stays as it was: Python/Starlette, SQLite and plain JavaScript pages. That keeps the existing
system and its 84 tests unchanged, and the whole platform still runs with one command. The data model is ordinary
SQL, so moving to PostgreSQL later only means replacing `app/db.py`.

## 1. Biometric sign-in

### Pages

| Page | Who uses it | What it does |
|---|---|---|
| `/face-login.html` | anyone | enter a student ID, then follow the camera prompts to sign in. Also linked from the normal sign-in page |
| `/face.html` | signed-in students | consent, enrolment (camera or upload), template status, and "withdraw consent and delete" |
| `/biometrics.html` | admins | enrolment rate, sign-in charts, students table (unlock, delete template), desk enrolment with consent confirmation, authentication log |

### Enrolment

1. The student ticks an explicit consent statement. Without it the server refuses to enrol (HTTP 400).
2. The student provides 1 to 5 photos, from the camera or as uploads.
3. Each photo goes through a quality check:
   * exactly one face;
   * the face is at least 90 px;
   * sharpness, measured as Laplacian variance, is at least 25;
   * brightness is between 45 and 215;
   * contrast is at least 18;
   * the face is fully inside the frame;
   * with the production models, the student is facing the camera and the detector is confident (score ≥ 0.8).
4. The system computes an embedding for each usable photo and checks that all photos show the same person. It then
   averages them, normalises the result to length 1, and stores it **encrypted** in `biometric_templates`.
   Encryption uses Fernet (AES-128 + HMAC-SHA256). The key comes from `BIOMETRIC_KEY`, or is derived from
   `SECRET_KEY`.
5. **Raw photos are not kept.** The table stores the engine name, the number of photos used, the quality report,
   when consent was given, who enrolled the student and an expiry date.
6. Administrators can enrol a student at a desk. They must confirm that written consent was given. Every enrolment,
   deletion and unlock is written to `biometric_audit`.

### Sign-in

```
student ID -> lockout check -> template lookup -> live capture (look straight, turn left, turn right)
 -> active liveness: a face in every pose, real head movement, the picture changes, the same person throughout
 -> optional passive anti-spoofing model -> SFace embedding -> cosine similarity with the decrypted template
 -> score >= threshold ? session cookie : denial + log entry (+ attempts left)
```

* **Threshold.** `FACE_MATCH_THRESHOLD` defaults to 0.363, the value OpenCV recommends for SFace. The
  administrator dashboard shows the value in use.
* **Lockout.** After `LOGIN_MAX_FAILURES` failed attempts (default 5, password and face combined), the account is
  locked for `LOGIN_LOCKOUT_MINUTES` (default 15). It unlocks automatically, or an administrator can unlock it. On
  top of this, the existing per-device rate limiter still applies.
* **No account enumeration.** An unknown ID and an ID with no enrolled face get the same answer.
* **Fallback.** Password sign-in is always available, and the face page links back to it.

### Models

| Purpose | Model | Notes |
|---|---|---|
| Face detection + 5 landmarks | **YuNet** (OpenCV Zoo, `face_detection_yunet_2023mar.onnx`) | |
| Face recognition | **SFace** (OpenCV Zoo, `face_recognition_sface_2021dec.onnx`) | 128-d embedding, trained with an ArcFace-style margin loss |
| Fallback | Haar or LBP cascade + LBP histogram | demo only. **Refused for sign-in** unless `BIOMETRIC_ALLOW_FALLBACK=true` |
| Passive anti-spoofing (optional) | any MiniFASNet-style ONNX model (e.g. a conversion of Silent-Face-Anti-Spoofing) | set `ANTI_SPOOF_MODEL=path.onnx`. The input is an 80×80 BGR crop at 2.7× the face box; `ANTI_SPOOF_REAL_INDEX` is the class for "real" |

Get the production models with `python scripts/download_models.py` (about 37 MB, Apache-2.0).

**Why SFace and not InsightFace or DeepFace.** SFace runs on OpenCV, which the project already depends on. It
needs no PyTorch or GPU, installs on Windows without build tools, and its licence allows use in a product.
InsightFace's pretrained ArcFace weights are for non-commercial research only, and DeepFace pulls in TensorFlow.
The pipeline is engine-agnostic: another embedding model can be added in `faces.py`.

### Privacy and retention

| Rule | How it is enforced |
|---|---|
| Consent is explicit and recorded | the consent text is stored with the template |
| Templates are encrypted at rest | Fernet |
| Raw images are discarded | only the embedding is kept |
| Templates expire | after `BIOMETRIC_RETENTION_DAYS` (default 365). Expired templates are purged at start-up and whenever the admin pages load |
| Students can withdraw consent | withdrawing deletes the template immediately |
| Access is restricted | only administrators see other people's data and the log |
| There is an alternative | password sign-in stays available for students who cannot or do not want to use their face |

## 2. Document verification dashboard

The dashboard is at `/docverify.html` and is open to staff and admins only.

### Pipeline

| Step | Implementation |
|---|---|
| 1. Upload | The file type is checked from its first bytes (`%PDF`, JPEG, PNG), not from the file name. Limit: 10 MB. PDFs are rendered with pdfium (page 1, 2.5×), and encrypted or damaged PDFs are rejected. Images under 600×400 and blank pages are rejected. Blur and bad lighting produce warnings. A SHA-256 hash of the file is recorded |
| 2. Preprocessing | Portrait pages are rotated (using Tesseract's orientation detection), the page is deskewed with a Hough line estimate (0.3° to 15°), and upscaled to at least 1400 px. A second copy gets CLAHE contrast equalisation and denoising **for OCR only**. The forensic agents receive the geometry-corrected image without those changes, because sharpening or denoising would hide or invent signs of editing |
| 3. OCR | Tesseract, run twice: once by the Blackboard `ocr_agent` and once on the enhanced copy. The QR code is decoded with OpenCV |
| 4. Feature extraction | QR code and whether it is a UOWD verification QR; seal or stamp (Hough circles); signature lines (morphology); header ink; issuer name in the text; reference number |
| 5. AI detection | A Blackboard problem is opened and these agents work on it: `ocr_agent`, `registry_records_agent` (signed-record lookup), `forensics_agent` (trained scikit-learn classifier on 26 features: error level analysis, block noise, copy-move evidence, alignment to the issuer template), `vlm_agent` (only if a vision model is installed) and `document_verification_agent`. Suspicious areas are then located by aligning the page to the clean issuer template; the marked regions differ from the template outside the variable fields, or show a background step around the name, award or date line (a sign of a pasted patch) |
| 6. Assessment | The verdict is combined with the details the staff member typed in, compared field by field with the Registry record (or with the document text when there is no record). The result is one of three outcomes, with a confidence score, an explanation and recommended next steps |
| 7. Report | A PDF report: the result, why, the next steps, extracted information, the field comparison, forensics, the annotated image, the processing steps and the audit trail |

### How the three outcomes are decided

The Registry's signed record is the only thing that can support "authentic". The image analysis can only lower
trust.

* **Potentially fraudulent** when any of these hold:
  * the Blackboard verdict is INVALID;
  * the record is revoked;
  * a record exists but the signature doesn't match it;
  * the signed record is genuine but the image was probably edited (tamper probability ≥ 0.6);
  * a field the staff member entered clearly conflicts with the record;
  * there is no record and the tamper probability is ≥ 0.8.
* **Likely authentic** only when the signed record matches, the image shows no sign of editing, and the details
  entered by staff agree.
* **Inconclusive, manual review required** in every other case. Examples: a UOWD-looking document with no record;
  small field differences; a degree from another university, which UOWD records cannot confirm. For those, the next
  steps tell staff to use the issuing institution's own verification service.

Every result carries this disclaimer: *"decision support, not an official verification"*.

### Staff workflow

* **Approve, reject or escalate.** Rejecting, or approving a document that was flagged, requires a written reason.
  Escalating raises a P1 case in the Registry queue.
* **Every action is written to `doc_audit`.** This includes downloading the report.
* **The list can be filtered** by status or outcome, and searched.
* **Analytics.** Totals, likely authentic, flagged, inconclusive, pending review, and a 30-day chart.

## API

| Method & path | Role |
|---|---|
| `GET /api/biometric/engine` | anyone |
| `POST /api/biometric/login` `{username, frames:{center,left,right}}` | anyone (rate-limited, lockout) |
| `GET /api/biometric/me`, `POST /api/biometric/enrol` `{images, consent}`, `DELETE /api/biometric/me` | signed-in user |
| `GET /api/biometric/admin/summary`, `GET /api/biometric/admin/students`, `GET /api/biometric/admin/logs` | admin |
| `POST /api/biometric/admin/enrol`, `DELETE /api/biometric/admin/students/{id}`, `POST /api/biometric/admin/students/{id}/unlock` | admin |
| `POST /api/verification/submissions` `{file, filename, metadata}` | staff, admin |
| `GET /api/verification/submissions`, `GET /api/verification/submissions/{id}`, `GET /api/verification/analytics` | staff, admin |
| `POST /api/verification/submissions/{id}/decision` `{action: approve, reject or escalate, note}` | staff, admin |
| `GET /api/verification/submissions/{id}/report.pdf`, `GET /api/verification/submissions/{id}/image/{corrected or annotated}` | staff, admin |

## Datasets and their limits

* **Documents.** There is no public dataset of real degree certificates (privacy). Training and evaluation use the
  project's synthetic SPECIMEN certificate generator, with separate seed ranges for training (1000+), the demo
  samples (3, 5, 7) and evaluation (50000+), plus scanner and phone variation. Results on real scans, other
  issuers and skilled forgeries will be lower. Public ID-document forgery sets (SIDTD, FantasyID, MIDV-2020) can be
  used to test the forensic features on other layouts.
* **Faces.** SFace is pretrained by OpenCV on public face data. `scripts/evaluate_face.py` measures it on **LFW**
  (6,000 pairs) through scikit-learn. LFW under-represents Middle-Eastern and South-Asian faces, so accuracy for
  UOWD's population should be checked with consenting volunteers before any real use.

## Configuration (.env)

```
BIOMETRIC_LOGIN=true              # switch face sign-in on or off
BIOMETRIC_ALLOW_FALLBACK=false    # never true outside a demo
BIOMETRIC_KEY=                    # optional separate encryption key for templates
BIOMETRIC_RETENTION_DAYS=365
FACE_MATCH_THRESHOLD=0.363
LOGIN_MAX_FAILURES=5
LOGIN_LOCKOUT_MINUTES=15
ANTI_SPOOF_MODEL=                 # optional ONNX passive anti-spoofing model
DOCVERIFY_MAX_MB=10
```

## Known limitations

* **Liveness is an active challenge** (turn your head left and right) plus motion and consistency checks. It stops
  printed photos and static screens. A replayed video of the person turning their head could pass unless the
  optional passive anti-spoofing model is installed.
* **The face models must be downloaded once** (`scripts/download_models.py`). Without them, face sign-in is
  refused rather than run with a weak model.
* **Only page 1 of a PDF is analysed.** The number of pages is recorded.
* **Edited names are not always visible in the image.** When the image alone doesn't show the edit, the Registry
  comparison is what catches it, and no region is marked.
