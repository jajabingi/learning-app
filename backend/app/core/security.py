import logging
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db

settings = get_settings()
log = logging.getLogger("recall.security")
bearer = HTTPBearer(auto_error=False)
ALGO = "HS256"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=settings.bcrypt_rounds)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


def _make_token(user_id: uuid.UUID, kind: str, delta: timedelta, version: int = 0) -> str:
    now = datetime.now(timezone.utc)
    # `tv` = the user's token_version at issue time; bumping it server-side revokes every older token
    payload = {"sub": str(user_id), "type": kind, "iat": now, "exp": now + delta, "jti": uuid.uuid4().hex, "tv": version}
    return jwt.encode(payload, settings.secret_key, algorithm=ALGO)


def create_access_token(user_id: uuid.UUID, version: int = 0) -> str:
    return _make_token(user_id, "access", timedelta(minutes=settings.access_token_minutes), version)


def create_refresh_token(user_id: uuid.UUID, version: int = 0) -> str:
    return _make_token(user_id, "refresh", timedelta(days=settings.refresh_token_days), version)


def create_media_token(attachment_id: uuid.UUID, minutes: int = 360) -> str:
    """Short-lived signed token that lets a <video> tag stream ONE attachment without an Authorization header.
    It is only ever handed out while serving a lesson the caller is already authorised to read."""
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(attachment_id), "type": "media", "iat": now, "exp": now + timedelta(minutes=minutes)},
                      settings.secret_key, algorithm=ALGO)


def decode_media_token(token: str) -> uuid.UUID:
    try:
        p = jwt.decode(token, settings.secret_key, algorithms=[ALGO])
        if p.get("type") != "media":
            raise ValueError
        return uuid.UUID(p["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired media link")


def decode_token_payload(token: str, kind: str) -> dict:
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGO])
        if payload.get("type") != kind:
            raise ValueError("wrong token type")
        uuid.UUID(payload["sub"])
        return payload
    except (jwt.PyJWTError, ValueError, KeyError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")


def decode_token(token: str, kind: str) -> uuid.UUID:
    return uuid.UUID(decode_token_payload(token, kind)["sub"])


def user_for_token(db: Session, token: str, kind: str):
    """The user a token belongs to, only if the account is active and the token has not been revoked."""
    from app.models.user import User

    payload = decode_token_payload(token, kind)
    user = db.get(User, uuid.UUID(payload["sub"]))
    if user is None or user.status != "active" or int(payload.get("tv", 0)) != user.token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid user")
    return user


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
):
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user_for_token(db, creds.credentials, "access")


def client_ip(request: Request) -> str:
    """The caller's IP. With TRUSTED_PROXY_HOPS = n, the n-th address from the right of X-Forwarded-For is the one our
    outermost trusted proxy saw; everything to its left was sent by the client and can be forged."""
    peer = request.client.host if request.client else "unknown"
    hops = settings.trusted_proxy_hops
    if hops <= 0:
        return peer
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if not chain:
        return peer
    return chain[-hops] if len(chain) >= hops else chain[0]


def _caller_key(request: Request) -> str:
    """Per user when the request carries a valid access token (a classroom behind one IP is not one caller), else per
    IP. The token signature is checked; revocation is not (the route's own auth does that), which is fine for counting."""
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        try:
            payload = jwt.decode(auth[7:].strip(), settings.secret_key, algorithms=[ALGO])
            if payload.get("type") == "access" and payload.get("sub"):
                return f"u:{payload['sub']}"
        except jwt.PyJWTError:
            pass
    return f"ip:{client_ip(request)}"


class MemoryCounter:
    """Sliding one-minute window in this process. Correct for one worker only."""

    def __init__(self):
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str, limit: int) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


class RedisCounter:
    """Fixed one-minute windows in Redis, shared by every worker and replica. Fails open: if Redis is unreachable the
    request is allowed and a warning is logged, so a cache outage never locks users out."""

    def __init__(self, client):
        self.client = client

    def hit(self, key: str, limit: int) -> bool:
        k = f"rl:{key}:{int(time.time() // 60)}"
        try:
            n = self.client.incr(k)
            if n == 1:
                self.client.expire(k, 120)
        except Exception as e:  # any client/network error: degrade to "allowed"
            log.warning("Rate-limit store unavailable (%s); allowing the request", type(e).__name__)
            return True
        return n <= limit


_counter = None


def get_counter():
    global _counter
    if _counter is None:
        if settings.redis_url:
            import redis

            _counter = RedisCounter(redis.Redis.from_url(settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5))
        else:
            _counter = MemoryCounter()
    return _counter


def set_counter(counter) -> None:
    """Tests swap the store (and reset counts between tests)."""
    global _counter
    _counter = counter


class RateLimiter:
    """Per-minute limit for one bucket, counted per user (signed in) or per client IP (anonymous)."""

    def __init__(self, bucket: str, per_minute_getter):
        self.bucket = bucket
        self.get_limit = per_minute_getter

    def __call__(self, request: Request):
        limit = self.get_limit()
        if limit <= 0:
            return
        if not get_counter().hit(f"{self.bucket}:{_caller_key(request)}", limit):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests, slow down")


auth_limiter = RateLimiter("auth", lambda: settings.rate_limit_auth_per_min)
ai_limiter = RateLimiter("ai", lambda: settings.rate_limit_ai_per_min)
public_limiter = RateLimiter("public", lambda: settings.rate_limit_public_per_min)
exam_limiter = RateLimiter("exam", lambda: settings.rate_limit_exam_per_min)
