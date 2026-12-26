import os, hmac, hashlib, secrets, time
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from .db import get_db
from .models import User

TOKEN_TTL = 60 * 60 * 24 * 30


def _load_secret() -> str:
    s = os.getenv("TAJIRLY_SECRET")
    if s:
        return s
    path = os.getenv("TAJIRLY_SECRET_FILE", ".secret")
    if os.path.exists(path):
        return open(path).read().strip()
    s = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(s)
    os.chmod(path, 0o600)
    return s


SECRET = _load_secret()
_bearer = HTTPBearer(auto_error=False)
ITERATIONS = 200_000


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), ITERATIONS).hex()
    return f"pbkdf2${ITERATIONS}${salt}${dk}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
        return hmac.compare_digest(calc, dk)
    except Exception:
        return False


def make_token(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "exp": int(time.time()) + TOKEN_TTL}, SECRET, algorithm="HS256")


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Session = Depends(get_db)) -> User:
    if not cred:
        raise HTTPException(401, "يلزم تسجيل الدخول")
    try:
        payload = jwt.decode(cred.credentials, SECRET, algorithms=["HS256"])
        user = db.get(User, int(payload["sub"]))
    except Exception:
        raise HTTPException(401, "انتهت الجلسة، سجّل الدخول من جديد")
    if not user:
        raise HTTPException(401, "المستخدم غير موجود")
    return user
