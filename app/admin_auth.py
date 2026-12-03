import hashlib
import hmac
import os
import secrets
import time

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials


SESSION_COOKIE = "catalog_admin_session"
SESSION_LIFETIME = 8 * 60 * 60
basic_auth = HTTPBasic(auto_error=False)


def configured_password():
    return os.environ.get("CATALOG_ADMIN_PASSWORD")


def verify_credentials(username: str, password: str) -> bool:
    expected_password = configured_password()
    if not expected_password:
        return False
    expected_username = os.environ.get("CATALOG_ADMIN_USER", "admin")
    user_matches = secrets.compare_digest(username.encode(), expected_username.encode())
    password_matches = secrets.compare_digest(password.encode(), expected_password.encode())
    return user_matches and password_matches


def sign_session(expires: str, nonce: str, password: str) -> str:
    user = os.environ.get("CATALOG_ADMIN_USER", "admin")
    message = f"catalog-admin-session\0{user}\0{expires}\0{nonce}"
    return hmac.new(password.encode(), message.encode(), hashlib.sha256).hexdigest()


def new_session(password: str) -> str:
    expires = str(int(time.time()) + SESSION_LIFETIME)
    nonce = secrets.token_hex(16)
    return f"{expires}.{nonce}.{sign_session(expires, nonce, password)}"


def has_session(request: Request) -> bool:
    password = configured_password()
    token = request.cookies.get(SESSION_COOKIE, "")
    parts = token.split(".")
    if not password or len(parts) != 3:
        return False
    expires, nonce, signature = parts
    if not expires.isascii() or not expires.isdecimal() or len(expires) > 12:
        return False
    if int(expires) <= time.time():
        return False
    return secrets.compare_digest(signature.encode(), sign_session(expires, nonce, password).encode())


def authenticate(request: Request, credentials: HTTPBasicCredentials | None = Depends(basic_auth)):
    if not configured_password():
        raise HTTPException(503, "Задайте CATALOG_ADMIN_PASSWORD в docker/.env")
    if has_session(request) or (credentials and verify_credentials(credentials.username, credentials.password)):
        return
    raise HTTPException(401, "Войдите в админку")
