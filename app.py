from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import math
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from getpass import getpass
from pathlib import Path
from typing import Any, Generator
from urllib.parse import quote, urlparse

import uvicorn
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, create_engine, text
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
DEFAULT_MAX_UPLOAD_BYTES = 30 * 1024 * 1024 * 1024
DEFAULT_CHUNK_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_FILES = 1000
MAX_RELATIVE_PATH_LENGTH = 1024
MAX_PATH_SEGMENT_LENGTH = 255


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_env_file(ENV_PATH)


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if not value:
        return default
    return int(value)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


class Settings:
    def __init__(self) -> None:
        self.port = env_int("PORT", 9080)
        self.host = os.environ.get("HOST", "0.0.0.0")
        self.base_url = os.environ.get("BASE_URL", f"http://localhost:{self.port}").rstrip("/")
        self.app_secret = os.environ.get("APP_SECRET", "change-me-generate-a-long-random-secret")
        self.data_dir = Path(os.environ.get("DATA_DIR", ROOT / "data")).resolve()
        self.database_url = os.environ.get("DATABASE_URL", f"sqlite:///{self.data_dir / 'app.db'}")
        self.max_upload_bytes = env_int("MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES)
        self.default_expiry_days = env_int("DEFAULT_EXPIRY_DAYS", 7)
        self.max_expiry_days = env_int("MAX_EXPIRY_DAYS", 10)
        self.chunk_bytes = env_int("CHUNK_BYTES", DEFAULT_CHUNK_BYTES)
        self.login_rate_limit_attempts = env_int("LOGIN_RATE_LIMIT_ATTEMPTS", 6)
        self.login_rate_limit_window_seconds = env_int("LOGIN_RATE_LIMIT_WINDOW_SECONDS", 300)
        self.cookie_secure = env_bool("COOKIE_SECURE", False)
        self.trusted_hosts = [
            item.strip()
            for item in os.environ.get("TRUSTED_HOSTS", "*").split(",")
            if item.strip()
        ]

    @property
    def transfers_dir(self) -> Path:
        return self.data_dir / "transfers"

    @property
    def partials_dir(self) -> Path:
        return self.data_dir / "partials"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "tmp"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.transfers_dir.mkdir(parents=True, exist_ok=True)
        self.partials_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_dirs()

engine_kwargs: dict[str, Any] = {}
if settings.database_url.startswith("sqlite"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}
engine = create_engine(settings.database_url, **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
Base = declarative_base()
password_hasher = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(80), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class SiteSetting(Base):
    __tablename__ = "site_settings"

    key = Column(String(80), primary_key=True)
    value = Column(String(255), nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class InviteToken(Base):
    __tablename__ = "invite_tokens"

    id = Column(Integer, primary_key=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    token_suffix = Column(String(8), nullable=False)
    label = Column(String(160), nullable=False, default="")
    expires_at = Column(DateTime, nullable=True)
    max_uses = Column(Integer, nullable=True)
    use_count = Column(Integer, default=0, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class Transfer(Base):
    __tablename__ = "transfers"

    id = Column(Integer, primary_key=True)
    upload_id = Column(String(48), unique=True, nullable=False, index=True)
    upload_secret_hash = Column(String(64), nullable=False)
    share_token_hash = Column(String(64), unique=True, nullable=False, index=True)
    share_token = Column(String(96), unique=True, nullable=True)
    share_token_suffix = Column(String(8), nullable=False)
    password_hash = Column(String(255), nullable=True)
    status = Column(String(20), default="uploading", nullable=False, index=True)
    total_size = Column(Integer, default=0, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    download_count = Column(Integer, default=0, nullable=False)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    invite_token_id = Column(Integer, ForeignKey("invite_tokens.id"), nullable=True)

    files = relationship("TransferFile", back_populates="transfer", cascade="all, delete-orphan", order_by="TransferFile.id")


class TransferFile(Base):
    __tablename__ = "transfer_files"

    id = Column(Integer, primary_key=True)
    file_id = Column(String(48), unique=True, nullable=False, index=True)
    transfer_id = Column(Integer, ForeignKey("transfers.id"), nullable=False, index=True)
    original_name = Column(String(255), nullable=False)
    safe_name = Column(String(255), nullable=False)
    relative_path = Column(String(1024), nullable=False, default="")
    size = Column(Integer, nullable=False)
    chunk_size = Column(Integer, nullable=False)
    total_chunks = Column(Integer, nullable=False)
    received_chunks = Column(Integer, default=0, nullable=False)
    completed = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    transfer = relationship("Transfer", back_populates="files")
    chunks = relationship("UploadChunk", back_populates="file", cascade="all, delete-orphan")


class UploadChunk(Base):
    __tablename__ = "upload_chunks"
    __table_args__ = (UniqueConstraint("transfer_file_id", "chunk_index", name="uq_file_chunk"),)

    id = Column(Integer, primary_key=True)
    transfer_file_id = Column(Integer, ForeignKey("transfer_files.id"), nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    size = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    file = relationship("TransferFile", back_populates="chunks")


def init_db() -> None:
    settings.ensure_dirs()
    Base.metadata.create_all(bind=engine)
    migrate_db()


def migrate_db() -> None:
    if not settings.database_url.startswith("sqlite"):
        return
    with engine.begin() as conn:
        columns = [row[1] for row in conn.execute(text("PRAGMA table_info(transfer_files)"))]
        if "relative_path" not in columns:
            conn.execute(text("ALTER TABLE transfer_files ADD COLUMN relative_path VARCHAR(1024) NOT NULL DEFAULT ''"))
            conn.execute(text("UPDATE transfer_files SET relative_path = safe_name WHERE relative_path = ''"))
        transfer_columns = [row[1] for row in conn.execute(text("PRAGMA table_info(transfers)"))]
        if "share_token" not in transfer_columns:
            conn.execute(text("ALTER TABLE transfers ADD COLUMN share_token VARCHAR(96)"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def make_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_hash(raw: str, hashed: str) -> bool:
    try:
        return password_hasher.verify(hashed, raw)
    except VerifyMismatchError:
        return False


class RateLimiter:
    def __init__(self) -> None:
        self.events: dict[str, list[float]] = {}

    def _current(self, key: str, window_seconds: int) -> list[float]:
        now = time.time()
        cutoff = now - window_seconds
        events = [ts for ts in self.events.get(key, []) if ts >= cutoff]
        self.events[key] = events
        return events

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        events = self._current(key, window_seconds)
        if len(events) >= limit:
            return False
        self.record(key, window_seconds)
        return True

    def record(self, key: str, window_seconds: int) -> None:
        events = self._current(key, window_seconds)
        events.append(time.time())
        self.events[key] = events

    def retry_after(self, key: str, limit: int, window_seconds: int) -> int:
        events = self._current(key, window_seconds)
        if len(events) < limit:
            return 0
        return max(1, math.ceil((events[0] + window_seconds) - time.time()))

    def reset(self, key: str) -> None:
        self.events.pop(key, None)


login_limiter = RateLimiter()
unlock_limiter = RateLimiter()
upload_init_limiter = RateLimiter()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_rate(limiter: RateLimiter, request: Request, name: str, limit: int, window: int) -> None:
    key = f"{name}:{client_ip(request)}"
    retry_after = limiter.retry_after(key, limit, window)
    if retry_after:
        raise HTTPException(status_code=429, detail="Too many attempts", headers={"Retry-After": str(retry_after)})
    limiter.record(key, window)


def login_rate_keys(request: Request, username: str) -> list[str]:
    username_hash = hash_token(username.strip().lower()[:160])
    return [f"login-ip:{client_ip(request)}", f"login-user:{username_hash}"]


def enforce_login_rate(request: Request, username: str) -> None:
    retry_after = 0
    for key in login_rate_keys(request, username):
        retry_after = max(
            retry_after,
            login_limiter.retry_after(
                key,
                settings.login_rate_limit_attempts,
                settings.login_rate_limit_window_seconds,
            ),
        )
    if retry_after:
        raise HTTPException(status_code=429, detail="Too many login attempts", headers={"Retry-After": str(retry_after)})


def record_failed_login(request: Request, username: str) -> None:
    for key in login_rate_keys(request, username):
        login_limiter.record(key, settings.login_rate_limit_window_seconds)


def reset_login_rate(request: Request, username: str) -> None:
    for key in login_rate_keys(request, username):
        login_limiter.reset(key)


SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._ ()\[\]-]+")


def validate_upload_name(raw_name: str) -> str:
    if not raw_name or raw_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid filename")
    if "/" in raw_name or "\\" in raw_name or "\x00" in raw_name:
        raise HTTPException(status_code=400, detail="Invalid filename")
    if len(raw_name) > 255:
        raise HTTPException(status_code=400, detail="Filename too long")
    safe = SAFE_NAME_RE.sub("_", raw_name).strip(" .")
    return safe[:180] or "download"


def validate_relative_path(raw_path: str | None, fallback_name: str) -> tuple[str, str, str]:
    raw = str(raw_path or fallback_name).replace("\\", "/").strip()
    if not raw or len(raw) > MAX_RELATIVE_PATH_LENGTH:
        raise HTTPException(status_code=400, detail="Invalid file path")
    if raw.startswith("/") or raw.startswith("~") or "\x00" in raw or ":" in raw:
        raise HTTPException(status_code=400, detail="Invalid file path")
    parts = raw.split("/")
    if any(not part or part in {".", ".."} or len(part) > MAX_PATH_SEGMENT_LENGTH for part in parts):
        raise HTTPException(status_code=400, detail="Invalid file path")
    safe_parts = [validate_upload_name(part) for part in parts]
    safe_path = "/".join(safe_parts)
    if len(safe_path) > MAX_RELATIVE_PATH_LENGTH:
        raise HTTPException(status_code=400, detail="Invalid file path")
    safe_name = safe_parts[-1]
    original_name = parts[-1]
    return original_name, safe_name, safe_path


def guess_file_mime(file: "TransferFile") -> str:
    return mimetypes.guess_type(file.relative_path or file.safe_name)[0] or "application/octet-stream"


def preview_kind_for_mime(mime_type: str) -> str:
    if mime_type == "application/pdf":
        return "pdf"
    if mime_type.startswith("image/") and mime_type != "image/svg+xml":
        return "image"
    if mime_type.startswith("video/"):
        return "video"
    if mime_type.startswith("audio/"):
        return "audio"
    return "blocked"


def preview_kind(file: "TransferFile") -> str:
    return preview_kind_for_mime(guess_file_mime(file))


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = make_token(32)
        request.session["csrf_token"] = token
    return token


def require_csrf(request: Request, token: str | None = None) -> None:
    expected = request.session.get("csrf_token")
    supplied = token or request.headers.get("x-csrf-token")
    if not expected or not supplied or not hmac.compare_digest(str(expected), str(supplied)):
        raise HTTPException(status_code=403, detail="CSRF check failed")


def get_current_user(request: Request, db: Session) -> User | None:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.query(User).filter(User.id == user_id).first()


def get_site_setting(db: Session, key: str, default: str = "") -> str:
    setting = db.query(SiteSetting).filter(SiteSetting.key == key).first()
    return setting.value if setting else default


def set_site_setting(db: Session, key: str, value: str) -> None:
    setting = db.query(SiteSetting).filter(SiteSetting.key == key).first()
    if setting:
        setting.value = value
        setting.updated_at = utcnow()
    else:
        db.add(SiteSetting(key=key, value=value))
    db.commit()


def public_uploads_enabled(db: Session) -> bool:
    return get_site_setting(db, "public_uploads_enabled", "false").lower() == "true"


def public_base_url(db: Session) -> str:
    return get_site_setting(db, "public_base_url", settings.base_url).rstrip("/")


def public_host(db: Session) -> str:
    parsed = urlparse(public_base_url(db))
    return parsed.hostname or "yourdomain.com"


def normalize_public_base_url(raw_url: str) -> str:
    value = raw_url.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Public URL must start with http:// or https://")
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        raise HTTPException(status_code=400, detail="Public URL must not include a path, query, or fragment")
    return value


def valid_invite(db: Session, raw_token: str | None) -> InviteToken | None:
    if not raw_token:
        return None
    invite = db.query(InviteToken).filter(InviteToken.token_hash == hash_token(raw_token)).first()
    if not invite:
        return None
    now = utcnow()
    if invite.revoked_at:
        return None
    if invite.expires_at and invite.expires_at <= now:
        return None
    if invite.max_uses is not None and invite.use_count >= invite.max_uses:
        return None
    return invite


def authorize_upload(request: Request, db: Session, transfer: Transfer) -> None:
    user = get_current_user(request, db)
    if user:
        return
    upload_secret = request.headers.get("x-upload-secret")
    if upload_secret and hmac.compare_digest(hash_token(upload_secret), transfer.upload_secret_hash):
        return
    raise HTTPException(status_code=403, detail="Upload not allowed")


def transfer_path(transfer: Transfer) -> Path:
    return settings.transfers_dir / transfer.upload_id


def partial_path(transfer: Transfer, file: TransferFile) -> Path:
    return settings.partials_dir / transfer.upload_id / file.file_id


def final_file_path(transfer: Transfer, file: TransferFile) -> Path:
    return transfer_path(transfer) / f"{file.file_id}.bin"


def remove_transfer_files(transfer: Transfer) -> None:
    shutil.rmtree(transfer_path(transfer), ignore_errors=True)
    shutil.rmtree(settings.partials_dir / transfer.upload_id, ignore_errors=True)


def unique_zip_name(transfer: Transfer, file: TransferFile, used: set[str]) -> str:
    candidate = file.relative_path or file.safe_name
    parts = [validate_upload_name(part) for part in candidate.replace("\\", "/").split("/") if part]
    name = "/".join(parts) or file.safe_name
    base = name
    suffix = 2
    while name in used:
        stem, dot, ext = base.rpartition(".")
        if "/" in stem:
            directory, _, leaf = stem.rpartition("/")
            name = f"{directory}/{leaf} ({suffix}){dot}{ext}" if dot else f"{directory}/{leaf} ({suffix})"
        else:
            name = f"{stem} ({suffix}){dot}{ext}" if dot else f"{base} ({suffix})"
        suffix += 1
    used.add(name)
    return name


def ensure_ready_transfer(db: Session, raw_share_token: str) -> Transfer:
    transfer = db.query(Transfer).filter(Transfer.share_token_hash == hash_token(raw_share_token)).first()
    if not transfer or transfer.status not in {"ready", "expired"}:
        raise HTTPException(status_code=404, detail="Not found")
    if transfer.expires_at <= utcnow() or transfer.status == "expired":
        transfer.status = "expired"
        remove_transfer_files(transfer)
        db.commit()
        raise HTTPException(status_code=404, detail="Not found")
    return transfer


def is_unlocked(request: Request, share_token: str, transfer: Transfer) -> bool:
    if not transfer.password_hash:
        return True
    return request.session.get(f"unlock:{hash_token(share_token)}") is True


def share_url(db: Session, raw_share_token: str) -> str:
    return f"{public_base_url(db)}/s/{raw_share_token}"


def admin_share_url(db: Session, transfer: Transfer) -> str:
    if not transfer.share_token:
        return ""
    return share_url(db, transfer.share_token)


def serialize_transfer(
    transfer: Transfer,
    raw_share_token: str | None = None,
    upload_secret: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    files = []
    for file in transfer.files:
        received = sorted(chunk.chunk_index for chunk in file.chunks)
        files.append(
            {
                "file_id": file.file_id,
                "name": file.safe_name,
                "path": file.relative_path or file.safe_name,
                "size": file.size,
                "mime": guess_file_mime(file),
                "preview_kind": preview_kind(file),
                "chunk_size": file.chunk_size,
                "total_chunks": file.total_chunks,
                "received_chunks": received,
                "completed": file.completed,
            }
        )
    payload: dict[str, Any] = {
        "upload_id": transfer.upload_id,
        "status": transfer.status,
        "expires_at": transfer.expires_at.isoformat() + "Z",
        "files": files,
    }
    if raw_share_token:
        payload["share_token"] = raw_share_token
        payload["share_url"] = share_url(db, raw_share_token) if db else f"{settings.base_url}/s/{raw_share_token}"
    if upload_secret:
        payload["upload_secret"] = upload_secret
    return payload


def build_template_context(request: Request, db: Session, **extra: Any) -> dict[str, Any]:
    context = {
        "request": request,
        "csrf_token": csrf_token(request),
        "user": get_current_user(request, db),
        "settings": settings,
        "public_uploads_enabled": public_uploads_enabled(db),
        "public_base_url": public_base_url(db),
        "public_host": public_host(db),
        "home_notice": request.session.pop("home_notice", ""),
    }
    context.update(extra)
    return context


def render(request: Request, db: Session, template_name: str, **context: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, template_name, build_template_context(request, db, **context))


def create_invite(db: Session, label: str, expires_days: int | None, max_uses: int | None) -> str:
    raw = make_token(32)
    invite = InviteToken(
        token_hash=hash_token(raw),
        token_suffix=raw[-8:],
        label=label[:160],
        expires_at=utcnow() + timedelta(days=expires_days) if expires_days else None,
        max_uses=max_uses,
    )
    db.add(invite)
    db.commit()
    return raw


def create_admin_user(username: str, password: str) -> None:
    init_db()
    with SessionLocal() as db:
        existing = db.query(User).filter(User.username == username).first()
        if existing:
            raise SystemExit(f"Admin user already exists: {username}")
        user = User(username=username, password_hash=password_hasher.hash(password))
        db.add(user)
        db.commit()


def cleanup_expired() -> int:
    init_db()
    count = 0
    now = utcnow()
    cutoff = now - timedelta(hours=24)
    with SessionLocal() as db:
        stale = (
            db.query(Transfer)
            .filter(Transfer.status.in_(["ready", "uploading"]))
            .filter((Transfer.expires_at <= now) | ((Transfer.status == "uploading") & (Transfer.created_at <= cutoff)))
            .all()
        )
        for transfer in stale:
            remove_transfer_files(transfer)
            transfer.status = "expired"
            count += 1
        db.commit()
    return count


async def cleanup_loop() -> None:
    while True:
        cleanup_expired()
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    cleanup_expired()
    task = asyncio.create_task(cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def format_bytes(value: int) -> str:
    size = float(value or 0)
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def share_file_views(transfer: Transfer, share_token: str) -> list[dict[str, Any]]:
    views = []
    for file in transfer.files:
        kind = preview_kind(file)
        views.append(
            {
                "file_id": file.file_id,
                "name": file.safe_name,
                "path": file.relative_path or file.safe_name,
                "size": file.size,
                "size_label": format_bytes(file.size),
                "mime": guess_file_mime(file),
                "preview_kind": kind,
                "preview_url": f"/s/{share_token}/preview/{file.file_id}" if kind != "blocked" else "",
                "download_url": f"/s/{share_token}/download/{file.file_id}",
            }
        )
    return views


def share_tree_entries(transfer: Transfer) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen_dirs: set[str] = set()
    files = sorted(transfer.files, key=lambda item: (item.relative_path or item.safe_name).lower())
    for file in files:
        path = file.relative_path or file.safe_name
        parts = path.split("/")
        for depth, directory in enumerate(parts[:-1]):
            key = "/".join(parts[: depth + 1])
            if key in seen_dirs:
                continue
            seen_dirs.add(key)
            entries.append({"type": "dir", "name": directory, "depth": min(depth, 6), "path": key})
        entries.append(
            {
                "type": "file",
                "name": file.safe_name,
                "file_id": file.file_id,
                "depth": min(len(parts) - 1, 6),
                "path": path,
                "size": file.size,
                "size_label": format_bytes(file.size),
            }
        )
    return entries


templates = Jinja2Templates(directory=str(ROOT / "templates"))
templates.env.filters["filesize"] = format_bytes
templates.env.globals["share_file_views"] = share_file_views
templates.env.globals["share_tree_entries"] = share_tree_entries
templates.env.globals["preview_kind"] = preview_kind
app = FastAPI(lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.app_secret,
    https_only=settings.cookie_secure,
    same_site="lax",
    session_cookie="drop_session",
    max_age=60 * 60 * 12,
)
if settings.trusted_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' https://static.cloudflareinsights.com; connect-src 'self' https://cloudflareinsights.com https://*.cloudflareinsights.com; style-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; frame-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
    )
    return response


@app.get("/", response_class=HTMLResponse)
def upload_page(request: Request, invite: str | None = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    invite_ok = valid_invite(db, invite)
    public_ok = public_uploads_enabled(db)
    if not user and not invite_ok and not public_ok:
        return render(request, db, "gate.html", invalid_invite=bool(invite), has_users=db.query(User).count() > 0)
    return render(request, db, "upload.html", invite_token=invite if invite_ok else "")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "login.html", error="", has_users=db.query(User).count() > 0)


@app.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    enforce_login_rate(request, username)
    user = db.query(User).filter(User.username == username).first()
    if not user or not verify_hash(password, user.password_hash):
        record_failed_login(request, username)
        return render(request, db, "login.html", error="Invalid login", has_users=db.query(User).count() > 0)
    reset_login_rate(request, username)
    request.session.clear()
    request.session["user_id"] = user.id
    csrf_token(request)
    return RedirectResponse("/admin", status_code=303)


@app.post("/logout")
def logout(request: Request, csrf_token_value: str = Form(..., alias="csrf_token")):
    require_csrf(request, csrf_token_value)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=303)
    transfers = db.query(Transfer).order_by(Transfer.created_at.desc()).limit(200).all()
    invites = db.query(InviteToken).order_by(InviteToken.created_at.desc()).limit(100).all()
    new_invite_url = request.session.pop("new_invite_url", "")
    admin_notice = request.session.pop("admin_notice", "")
    return render(
        request,
        db,
        "admin.html",
        transfers=transfers,
        invites=invites,
        new_invite_url=new_invite_url,
        admin_notice=admin_notice,
        admin_share_url=lambda transfer: admin_share_url(db, transfer),
    )


@app.post("/admin/settings/site")
def admin_set_site_settings(
    request: Request,
    public_url: str = Form(...),
    public_uploads: str | None = Form(None),
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    set_site_setting(db, "public_base_url", normalize_public_base_url(public_url))
    set_site_setting(db, "public_uploads_enabled", "true" if public_uploads == "on" else "false")
    request.session["admin_notice"] = "Live server settings saved"
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/settings/public-mode")
def admin_set_public_mode(
    request: Request,
    public_uploads: str | None = Form(None),
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    set_site_setting(db, "public_uploads_enabled", "true" if public_uploads == "on" else "false")
    request.session["admin_notice"] = "Public upload mode saved"
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/invites")
def admin_create_invite(
    request: Request,
    label: str = Form(""),
    expires_days: int = Form(10),
    max_uses: str = Form(""),
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    expires_days = max(1, min(settings.max_expiry_days, int(expires_days or settings.max_expiry_days)))
    uses = int(max_uses) if max_uses.strip() else None
    raw = create_invite(db, label, expires_days, uses)
    request.session["new_invite_url"] = f"{public_base_url(db)}/?invite={raw}"
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/invites/{invite_id}/revoke")
def admin_revoke_invite(
    invite_id: int,
    request: Request,
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    invite = db.query(InviteToken).filter(InviteToken.id == invite_id).first()
    if invite:
        invite.revoked_at = utcnow()
        db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/transfers/{transfer_id}/delete")
def admin_delete_transfer(
    transfer_id: int,
    request: Request,
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    transfer = db.query(Transfer).filter(Transfer.id == transfer_id).first()
    if transfer and transfer.status != "deleted":
        remove_transfer_files(transfer)
        transfer.status = "deleted"
        db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/transfers/delete")
def admin_bulk_delete_transfers(
    request: Request,
    csrf_token_value: str = Form(..., alias="csrf_token"),
    transfer_ids: list[int] = Form(default=[]),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    unique_ids = sorted(set(transfer_ids))
    deleted = 0
    if unique_ids:
        transfers = db.query(Transfer).filter(Transfer.id.in_(unique_ids)).all()
        for transfer in transfers:
            if transfer.status == "deleted":
                continue
            remove_transfer_files(transfer)
            transfer.status = "deleted"
            deleted += 1
        db.commit()
    request.session["admin_notice"] = f"Deleted {deleted} transfer{'s' if deleted != 1 else ''}"
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/transfers/clear-history")
def admin_clear_transfer_history(
    request: Request,
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    if not get_current_user(request, db):
        raise HTTPException(status_code=403, detail="Admin required")
    stale_transfers = db.query(Transfer).filter(
        (Transfer.status.in_(["deleted", "expired"])) | (Transfer.expires_at <= utcnow())
    ).all()
    cleared = 0
    for transfer in stale_transfers:
        remove_transfer_files(transfer)
        db.delete(transfer)
        cleared += 1
    db.commit()
    request.session["admin_notice"] = f"Cleared {cleared} transfer history item{'s' if cleared != 1 else ''}"
    return RedirectResponse("/admin", status_code=303)


@app.post("/api/uploads/init")
async def api_upload_init(request: Request, db: Session = Depends(get_db)):
    require_csrf(request)
    enforce_rate(upload_init_limiter, request, "upload-init", 30, 3600)
    payload = await request.json()
    files = payload.get("files") or []
    if not files:
        raise HTTPException(status_code=400, detail="No files selected")
    if len(files) > DEFAULT_MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Too many files selected. Max {DEFAULT_MAX_FILES} files.")

    user = get_current_user(request, db)
    invite = None
    if not user:
        invite = valid_invite(db, payload.get("invite_token"))
        if not invite and not public_uploads_enabled(db):
            raise HTTPException(status_code=403, detail="Upload invite required")

    total_size = 0
    file_specs: list[dict[str, Any]] = []
    for item in files:
        raw_name = str(item.get("name") or "")
        original_name, safe_name, relative_path = validate_relative_path(item.get("path"), raw_name)
        try:
            size = int(item.get("size"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid file size") from None
        if size <= 0:
            raise HTTPException(status_code=400, detail="Empty files are not supported")
        total_size += size
        file_specs.append({"original_name": original_name, "safe_name": safe_name, "relative_path": relative_path, "size": size})
    if total_size > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Transfer too large")

    expiry_days = int(payload.get("expiry_days") or settings.default_expiry_days)
    expiry_days = max(1, min(settings.max_expiry_days, expiry_days))
    raw_password = str(payload.get("password") or "")
    if len(raw_password) > 128:
        raise HTTPException(status_code=400, detail="Password too long")

    raw_share_token = make_token(32)
    upload_secret = make_token(32)
    transfer = Transfer(
        upload_id=make_token(18),
        upload_secret_hash=hash_token(upload_secret),
        share_token_hash=hash_token(raw_share_token),
        share_token=raw_share_token,
        share_token_suffix=raw_share_token[-8:],
        password_hash=password_hasher.hash(raw_password) if raw_password else None,
        total_size=total_size,
        expires_at=utcnow() + timedelta(days=expiry_days),
        created_by_user_id=user.id if user else None,
        invite_token_id=invite.id if invite else None,
    )
    db.add(transfer)
    db.flush()
    for spec in file_specs:
        db.add(
            TransferFile(
                file_id=make_token(18),
                transfer_id=transfer.id,
                original_name=spec["original_name"],
                safe_name=spec["safe_name"],
                relative_path=spec["relative_path"],
                size=spec["size"],
                chunk_size=settings.chunk_bytes,
                total_chunks=math.ceil(spec["size"] / settings.chunk_bytes),
            )
        )
    if invite:
        invite.use_count += 1
    db.commit()
    db.refresh(transfer)
    transfer_path(transfer).mkdir(parents=True, exist_ok=True)
    (settings.partials_dir / transfer.upload_id).mkdir(parents=True, exist_ok=True)
    return JSONResponse(serialize_transfer(transfer, raw_share_token=raw_share_token, upload_secret=upload_secret, db=db))


@app.get("/api/uploads/{upload_id}/status")
def api_upload_status(upload_id: str, request: Request, db: Session = Depends(get_db)):
    transfer = db.query(Transfer).filter(Transfer.upload_id == upload_id).first()
    if not transfer:
        raise HTTPException(status_code=404, detail="Not found")
    authorize_upload(request, db, transfer)
    return JSONResponse(serialize_transfer(transfer))


@app.put("/api/uploads/{upload_id}/files/{file_id}/chunks/{index}")
async def api_upload_chunk(upload_id: str, file_id: str, index: int, request: Request, db: Session = Depends(get_db)):
    transfer = db.query(Transfer).filter(Transfer.upload_id == upload_id).first()
    if not transfer or transfer.status != "uploading":
        raise HTTPException(status_code=404, detail="Not found")
    authorize_upload(request, db, transfer)
    file = db.query(TransferFile).filter(TransferFile.transfer_id == transfer.id, TransferFile.file_id == file_id).first()
    if not file or index < 0 or index >= file.total_chunks:
        raise HTTPException(status_code=404, detail="Not found")

    expected_size = file.chunk_size
    if index == file.total_chunks - 1:
        expected_size = file.size - (index * file.chunk_size)

    chunk_dir = partial_path(transfer, file)
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunk_file = chunk_dir / str(index)
    temp_file = chunk_dir / f".{index}.{secrets.token_hex(8)}.tmp"

    written = 0
    try:
        with temp_file.open("wb") as out:
            async for part in request.stream():
                written += len(part)
                if written > expected_size:
                    raise HTTPException(status_code=413, detail="Chunk too large")
                out.write(part)
        if written != expected_size:
            raise HTTPException(status_code=400, detail="Chunk size mismatch")
        existing = db.query(UploadChunk).filter(
            UploadChunk.transfer_file_id == file.id,
            UploadChunk.chunk_index == index,
        ).first()
        if existing:
            temp_file.unlink(missing_ok=True)
            if existing.size != written:
                raise HTTPException(status_code=409, detail="Chunk already exists with different size")
            return JSONResponse({"ok": True, "duplicate": True})
        temp_file.replace(chunk_file)
        db.add(UploadChunk(transfer_file_id=file.id, chunk_index=index, size=written))
        db.flush()
        file.received_chunks = db.query(UploadChunk).filter(UploadChunk.transfer_file_id == file.id).count()
        db.commit()
        return JSONResponse({"ok": True, "duplicate": False})
    except HTTPException:
        temp_file.unlink(missing_ok=True)
        raise
    except ClientDisconnect:
        temp_file.unlink(missing_ok=True)
        return Response(status_code=499)


@app.post("/api/uploads/{upload_id}/complete")
def api_upload_complete(upload_id: str, request: Request, db: Session = Depends(get_db)):
    require_csrf(request)
    transfer = db.query(Transfer).filter(Transfer.upload_id == upload_id).first()
    if not transfer or transfer.status != "uploading":
        raise HTTPException(status_code=404, detail="Not found")
    authorize_upload(request, db, transfer)

    transfer_dir = transfer_path(transfer)
    transfer_dir.mkdir(parents=True, exist_ok=True)
    for file in transfer.files:
        chunks = db.query(UploadChunk).filter(UploadChunk.transfer_file_id == file.id).count()
        if chunks != file.total_chunks:
            raise HTTPException(status_code=400, detail=f"Missing chunks for {file.safe_name}")
        final_path = final_file_path(transfer, file)
        if not file.completed:
            with final_path.open("wb") as out:
                for index in range(file.total_chunks):
                    chunk_file = partial_path(transfer, file) / str(index)
                    if not chunk_file.exists():
                        raise HTTPException(status_code=400, detail=f"Missing chunk {index}")
                    with chunk_file.open("rb") as src:
                        shutil.copyfileobj(src, out, length=1024 * 1024)
            if final_path.stat().st_size != file.size:
                final_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="Final file size mismatch")
            file.completed = True
    shutil.rmtree(settings.partials_dir / transfer.upload_id, ignore_errors=True)
    transfer.status = "ready"
    transfer.completed_at = utcnow()
    db.commit()
    return JSONResponse(serialize_transfer(transfer))


@app.get("/s/{share_token}", response_class=HTMLResponse)
def share_page(share_token: str, request: Request, db: Session = Depends(get_db)):
    try:
        transfer = ensure_ready_transfer(db, share_token)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        request.session["home_notice"] = "Link doesn't exist or has expired."
        return RedirectResponse("/", status_code=303)
    unlocked = is_unlocked(request, share_token, transfer)
    return render(request, db, "share.html", transfer=transfer, share_token=share_token, unlocked=unlocked, error="")


@app.post("/s/{share_token}/unlock")
def unlock_share(
    share_token: str,
    request: Request,
    password: str = Form(...),
    csrf_token_value: str = Form(..., alias="csrf_token"),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    enforce_rate(unlock_limiter, request, "unlock", 10, 300)
    transfer = ensure_ready_transfer(db, share_token)
    if not transfer.password_hash or verify_hash(password, transfer.password_hash):
        request.session[f"unlock:{hash_token(share_token)}"] = True
        return RedirectResponse(f"/s/{share_token}", status_code=303)
    return render(request, db, "share.html", transfer=transfer, share_token=share_token, unlocked=False, error="Wrong password")


def parse_range(range_header: str | None, size: int) -> tuple[int, int] | None | str:
    if not range_header:
        return None
    if not range_header.startswith("bytes="):
        return "invalid"
    spec = range_header[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return "invalid"
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                return "invalid"
            start = max(size - suffix, 0)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
    except ValueError:
        return "invalid"
    if start < 0 or start >= size or end < start:
        return "invalid"
    return start, min(end, size - 1)


def iter_file(path: Path, start: int, end: int):
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def stream_file_response(path: Path, file: TransferFile, request: Request, inline: bool) -> Response:
    size = path.stat().st_size
    range_result = parse_range(request.headers.get("range"), size)
    if range_result == "invalid":
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    start, end = range_result if range_result else (0, size - 1)
    content_length = end - start + 1
    mime_type = guess_file_mime(file)
    quoted_name = quote(file.safe_name)
    disposition = "inline" if inline else "attachment"
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quoted_name}",
    }
    status_code = 206 if range_result else 200
    if range_result:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(iter_file(path, start, end), media_type=mime_type, headers=headers, status_code=status_code)


def iter_temp_file(path: Path):
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
    finally:
        path.unlink(missing_ok=True)


def build_transfer_zip(transfer: Transfer, files: list[TransferFile] | None = None) -> Path:
    settings.temp_dir.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f"{transfer.upload_id}-", suffix=".zip", dir=settings.temp_dir)
    os.close(fd)
    zip_path = Path(temp_name)
    used: set[str] = set()
    zip_files = files if files is not None else list(transfer.files)
    try:
        with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for file in zip_files:
                if not file.completed:
                    continue
                source = final_file_path(transfer, file)
                if not source.exists():
                    continue
                archive.write(source, arcname=unique_zip_name(transfer, file, used))
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    return zip_path


@app.get("/s/{share_token}/preview/{file_id}")
def preview_file(share_token: str, file_id: str, request: Request, db: Session = Depends(get_db)):
    transfer = ensure_ready_transfer(db, share_token)
    if not is_unlocked(request, share_token, transfer):
        raise HTTPException(status_code=403, detail="Password required")
    file = db.query(TransferFile).filter(TransferFile.transfer_id == transfer.id, TransferFile.file_id == file_id).first()
    if not file or not file.completed:
        raise HTTPException(status_code=404, detail="Not found")
    if preview_kind(file) == "blocked":
        raise HTTPException(status_code=415, detail="Preview not available")
    path = final_file_path(transfer, file)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return stream_file_response(path, file, request, inline=True)


@app.get("/s/{share_token}/download.zip")
def download_transfer_zip(share_token: str, request: Request, db: Session = Depends(get_db)):
    transfer = ensure_ready_transfer(db, share_token)
    if not is_unlocked(request, share_token, transfer):
        raise HTTPException(status_code=403, detail="Password required")
    if not any(file.completed and final_file_path(transfer, file).exists() for file in transfer.files):
        raise HTTPException(status_code=404, detail="No files available")
    zip_path = build_transfer_zip(transfer)
    transfer.download_count += 1
    db.commit()
    filename = f"todo-media-transfer-{transfer.share_token_suffix}.zip"
    headers = {
        "Content-Length": str(zip_path.stat().st_size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
    }
    return StreamingResponse(iter_temp_file(zip_path), media_type="application/zip", headers=headers)


@app.post("/s/{share_token}/download.zip")
def download_selected_transfer_zip(
    share_token: str,
    request: Request,
    csrf_token_value: str = Form(..., alias="csrf_token"),
    file_ids: list[str] = Form([]),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token_value)
    transfer = ensure_ready_transfer(db, share_token)
    if not is_unlocked(request, share_token, transfer):
        raise HTTPException(status_code=403, detail="Password required")
    requested_ids = list(dict.fromkeys(file_ids))
    if not requested_ids:
        raise HTTPException(status_code=400, detail="No files selected")

    files_by_id = {file.file_id: file for file in transfer.files}
    selected: list[TransferFile] = []
    for file_id in requested_ids:
        file = files_by_id.get(file_id)
        if not file or not file.completed or not final_file_path(transfer, file).exists():
            raise HTTPException(status_code=404, detail="Not found")
        selected.append(file)

    zip_path = build_transfer_zip(transfer, selected)
    transfer.download_count += 1
    db.commit()
    filename = f"todo-media-selected-{transfer.share_token_suffix}.zip"
    headers = {
        "Content-Length": str(zip_path.stat().st_size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
    }
    return StreamingResponse(iter_temp_file(zip_path), media_type="application/zip", headers=headers)


@app.get("/s/{share_token}/download/{file_id}")
def download_file(share_token: str, file_id: str, request: Request, db: Session = Depends(get_db)):
    transfer = ensure_ready_transfer(db, share_token)
    if not is_unlocked(request, share_token, transfer):
        raise HTTPException(status_code=403, detail="Password required")
    file = db.query(TransferFile).filter(TransferFile.transfer_id == transfer.id, TransferFile.file_id == file_id).first()
    if not file or not file.completed:
        raise HTTPException(status_code=404, detail="Not found")
    path = final_file_path(transfer, file)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")

    transfer.download_count += 1
    db.commit()
    return stream_file_response(path, file, request, inline=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Secure temporary file-share app")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    sub = parser.add_subparsers(dest="command")
    create_admin = sub.add_parser("create-admin", help="Create an admin account")
    create_admin.add_argument("username")
    create_admin.add_argument("--password", default="")
    cleanup = sub.add_parser("cleanup", help="Delete expired uploads now")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.command == "create-admin":
        password = args.password or getpass("Admin password: ")
        if len(password) < 10:
            raise SystemExit("Password must be at least 10 characters")
        create_admin_user(args.username, password)
        print(f"Created admin user: {args.username}")
        return
    if args.command == "cleanup":
        print(f"Expired transfers cleaned: {cleanup_expired()}")
        return
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
