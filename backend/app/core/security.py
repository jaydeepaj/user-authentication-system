import hashlib
import secrets
import io
import base64
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
import jwt
from passlib.context import CryptContext
import pyotp
import qrcode
from app.core.config import settings

# Password hashing configuration using Bcrypt
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def hash_password(password: str) -> str:
    """Hashes plain text password using bcrypt."""
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Compares plain password against stored bcrypt hash."""
    try:
        return pwd_context.verify(plain_password, hashed_password)
    except Exception:
        return False

def hash_sha256(data: str) -> str:
    """Generates standard SHA-256 hash (used for OTPs and tokens)."""
    return hashlib.sha256(data.encode('utf-8')).hexdigest()

def generate_csrf_token() -> str:
    """Generates a secure random 32-byte hex token for CSRF protection."""
    return secrets.token_hex(32)

def generate_otp_code(length: int = 6) -> str:
    """Generates random 6-digit numeric OTP code."""
    return "".join(secrets.choice("0123456789") for _ in range(length))

def create_access_token(user_id: str, role: str) -> str:
    """Creates short-lived JWT token with expiration time."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_ACCESS_EXPIRY_MINUTES)
    payload = {
        "id": user_id,
        "role": role,
        "exp": expire,
        "iat": datetime.now(timezone.utc)
    }
    return jwt.encode(payload, settings.JWT_ACCESS_SECRET, algorithm="HS256")

def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Decodes and validates JWT token signature and expiration."""
    try:
        return jwt.decode(token, settings.JWT_ACCESS_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None

def create_refresh_token() -> str:
    """Generates 40-byte cryptographically random string for refresh token."""
    return secrets.token_hex(40)

# =====================================================================
# TWO-FACTOR AUTHENTICATION (TOTP / GOOGLE AUTHENTICATOR)
# =====================================================================
def generate_totp_secret() -> str:
    """Generates Base32 secret string for Google Authenticator."""
    return pyotp.random_base32()

def get_totp_uri(secret: str, email: str) -> str:
    """Generates standard otpauth:// URL for authenticator apps."""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=email, issuer_name=settings.MFA_APP_NAME)

def generate_qr_code_data_url(uri: str) -> str:
    """Generates Base64 encoded PNG image data URL for displaying QR code."""
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode('utf-8')
    return f"data:image/png;base64,{b64}"

def verify_totp_code(secret: str, code: str) -> bool:
    """Validates 6-digit TOTP code against secret with a 30s window tolerance."""
    totp = pyotp.TOTP(secret)
    return totp.verify(code, valid_window=1)

def generate_backup_codes(count: int = 8) -> Dict[str, Any]:
    """Generates emergency one-time recovery codes and their hashes."""
    raw_codes: List[str] = []
    hashed_codes: List[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(4)}-{secrets.token_hex(4)}".upper()
        raw_codes.append(raw)
        hashed_codes.append(hash_sha256(raw))
    return {"raw_codes": raw_codes, "hashed_codes": hashed_codes}
