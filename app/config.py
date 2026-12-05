"""Central configuration. Every value can be overridden with an environment variable or a .env file."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).lower() in {"1", "true", "yes", "on"}


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)))
    except ValueError:
        return default


class Settings:
    app_name = "UOWD SmartAssist - Blackboard A2A Assistant"
    host = env("HOST", "127.0.0.1")
    port = int(env("PORT", "8000"))
    base_url = env("BASE_URL", f"http://localhost:{env('PORT', '8000')}")
    secret_key = env("SECRET_KEY") or secrets.token_urlsafe(32)  # set SECRET_KEY in .env for stable sessions
    a2a_shared_key = env("A2A_SHARED_KEY") or secret_key

    data_dir = ROOT / "data"
    raw_dir = data_dir / "raw"
    curated_dir = data_dir / "curated"
    processed_dir = data_dir / "processed"
    synthetic_dir = data_dir / "synthetic"
    models_dir = ROOT / "models"
    runtime_dir = ROOT / "runtime"
    db_path = Path(env("DB_PATH", str(ROOT / "runtime" / "uowd.db")))
    uploads_dir = ROOT / "runtime" / "uploads"

    # ---- Local LLM (Ollama) -------------------------------------------------
    ollama_url = env("OLLAMA_URL", "http://localhost:11434")
    llm_model = env("LLM_MODEL", "qwen2.5:7b-instruct")        # reasoning / answer drafting
    llm_fast_model = env("LLM_FAST_MODEL", "qwen2.5:3b-instruct")  # cheap planning / rewriting
    vlm_model = env("VLM_MODEL", "qwen2.5vl:7b")                 # vision-language second opinion
    embed_model = env("EMBED_MODEL", "nomic-embed-text")
    llm_enabled = env_bool("LLM_ENABLED", True)
    llm_timeout = env_float("LLM_TIMEOUT", 60.0)
    llm_temperature = env_float("LLM_TEMPERATURE", 0.0)

    # ---- A2A transport --------------------------------------------------------
    # "inproc": agents call each other through the A2A JSON-RPC handler in-process (fast, default)
    # "http"  : every A2A call goes over HTTP to /a2a/<agent> (agents can be split into processes)
    a2a_mode = env("A2A_MODE", "inproc")
    a2a_base = env("A2A_BASE", f"http://127.0.0.1:{env('PORT', '8000')}")
    blackboard_a2a_base = env("BLACKBOARD_A2A_BASE", "")
    # Optional directory of agents hosted in OTHER processes / languages: "name=http://host:port,name2=..."
    # Each entry is reached over HTTP JSON-RPC at <url>/a2a/<name>; its Agent Card is discovered at
    # <url>/a2a/<name>/.well-known/agent-card.json and it is scheduled by the controller like a local agent.
    a2a_remote_agents = env("A2A_REMOTE_AGENTS", "")
    a2a_task_timeout = env_float("A2A_TASK_TIMEOUT", 120.0)

    # ---- Publish/Subscribe broker ----------------------------------------------
    # Empty -> embedded broker in this process. Set to e.g. http://127.0.0.1:8002 to use the standalone
    # broker service (python -m uvicorn app.pubsub.service:app --port 8002).
    pubsub_url = env("PUBSUB_URL", "").rstrip("/")
    pubsub_retention = int(env("PUBSUB_RETENTION", "20000"))

    # ---- Blackboard controller -------------------------------------------------
    max_cycles = int(env("BB_MAX_CYCLES", "40"))
    max_epochs = int(env("BB_MAX_EPOCHS", "3"))
    controller_timeout = env_float("BB_CONTROLLER_TIMEOUT", 180.0)   # wall-clock budget per problem
    quiescence_ms = int(env("BB_QUIESCENCE_MS", "350"))              # wait for event-driven agents before declaring a stall
    retrieval_threshold = env_float("RETRIEVAL_THRESHOLD", 0.36)
    router_confidence_threshold = env_float("ROUTER_THRESHOLD", 0.30)

    legacy_features = env_bool("LEGACY_FEATURES", False)
    # ID-card and document verification (card QR/OCR, live face check, certificate forensics) on the Blackboard
    verification_features = env_bool("VERIFICATION_FEATURES", True)

    @property
    def id_verification(self) -> bool:
        return self.legacy_features or self.verification_features

    # ---- Identity verification -------------------------------------------------
    face_match_threshold = env_float("FACE_MATCH_THRESHOLD", 0.363)   # SFace cosine (OpenCV zoo recommended)
    face_fallback_threshold = env_float("FACE_FALLBACK_THRESHOLD", 0.55)
    # ---- Biometric sign-in (face login) ----------------------------------------
    biometric_login = env_bool("BIOMETRIC_LOGIN", True)
    # the LBP fallback engine is demo-grade only; real sign-in needs YuNet + SFace (scripts/download_models.py)
    biometric_allow_fallback = env_bool("BIOMETRIC_ALLOW_FALLBACK", False)
    biometric_key = env("BIOMETRIC_KEY", "")                 # empty -> derived from SECRET_KEY
    biometric_retention_days = int(env("BIOMETRIC_RETENTION_DAYS", "365"))
    login_max_failures = int(env("LOGIN_MAX_FAILURES", "5"))
    login_lockout_minutes = int(env("LOGIN_LOCKOUT_MINUTES", "15"))
    anti_spoof_model = env("ANTI_SPOOF_MODEL", "")           # optional passive anti-spoofing ONNX (see docs/PLATFORM.md)
    anti_spoof_real_index = int(env("ANTI_SPOOF_REAL_INDEX", "1"))
    anti_spoof_threshold = env_float("ANTI_SPOOF_THRESHOLD", 0.5)
    # ---- Document verification dashboard ---------------------------------------
    docverify_max_mb = env_float("DOCVERIFY_MAX_MB", 10)
    otp_ttl_seconds = int(env("OTP_TTL", "600"))
    otp_max_attempts = int(env("OTP_MAX_ATTEMPTS", "5"))

    # ---- Mail ---------------------------------------------------------------
    smtp_host = env("SMTP_HOST", "")  # empty -> emails go to the in-app Dev Inbox (/inbox.html)
    smtp_port = int(env("SMTP_PORT", "587"))
    smtp_user = env("SMTP_USER", "")
    smtp_password = env("SMTP_PASSWORD", "")
    mail_from = env("MAIL_FROM", "no-reply@uowdubai.local")


settings = Settings()
for d in (settings.runtime_dir, settings.uploads_dir, settings.processed_dir, settings.models_dir, settings.synthetic_dir):
    d.mkdir(parents=True, exist_ok=True)
