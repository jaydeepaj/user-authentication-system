# SecureAuth X — Security Documentation

## Overview

SecureAuth X is designed from the ground up following **OWASP Top 10** guidelines and production security best practices. The backend is built with **Python FastAPI** and **MongoDB**, replacing all Express/Node dependencies.

---

## 1. Authentication Security

### 1.1 Password Hashing
- **Algorithm:** bcrypt via `passlib[bcrypt]` with cost factor **12**
- Raw passwords are **never stored or logged**
- Hashing occurs in `app/core/security.py → hash_password()`
- `verify_password()` uses constant-time comparison via passlib

### 1.2 JWT Strategy
- **Library:** `PyJWT`
- **Access Token:** Short-lived (**15 minutes**), signed with `JWT_SECRET` using HS256
- **Refresh Token:** Long-lived (**7 days**), signed with `JWT_REFRESH_SECRET`, stored as SHA-256 hash in MongoDB
- Access tokens returned in response body (stored in memory by frontend)
- Refresh tokens set via **HTTP-only, Secure, SameSite=Strict** cookie — inaccessible to JavaScript

### 1.3 Refresh Token Rotation
- Each use of a refresh token issues a **brand new refresh token**
- The old token is marked `isUsed = true` in the database
- **Reuse Detection:** If a used or revoked token is submitted again, the **entire session is revoked immediately**
- A `CRITICAL` severity security alert is triggered and logged to the audit trail

### 1.4 Session Management
- Sessions are tracked in MongoDB with IP address, user agent, device info, and timestamps
- Sessions can be individually or bulk-terminated by user or admin
- Setting `isActive: false` invalidates a session server-side immediately

---

## 2. Multi-Factor Authentication (MFA)

### 2.1 TOTP (Time-Based One-Time Password)
- Uses **pyotp** (RFC 6238 compliant)
- Secrets generated per-user with `pyotp.random_base32()` and stored in MongoDB
- Compatible with **Google Authenticator, Authy, Microsoft Authenticator**
- Verification window allows ±30 seconds clock drift

### 2.2 Backup Recovery Codes
- **8 single-use** backup codes generated on MFA enrollment
- Stored as **SHA-256 hashes** — raw codes shown once and never stored again
- Used codes are immediately removed (burned) from the database

### 2.3 Email OTP
- 6-digit OTP with **10-minute TTL** (15 minutes for password reset)
- Auto-invalidated — new OTP request deletes any existing pending code
- Sent via `smtplib` using Gmail SMTP (configurable via `.env`)

---

## 3. CSRF Protection

- **Double-Submit Cookie** pattern implemented
- CSRF token generated using `secrets.token_hex(32)` — cryptographically secure
- Token set in a readable (non-httpOnly) cookie, read by frontend JavaScript
- Frontend sends token in `x-csrf-token` header with every mutating request
- Backend validates header matches cookie value
- Implemented in `app/api/deps.py → verify_csrf_token()`

---

## 4. Rate Limiting

| Route | Limit | Window |
|-------|-------|--------|
| Auth routes (login, register) | 10 requests | 15 minutes |
| General API routes | 100 requests | 15 minutes |
| Admin routes | 50 requests | 15 minutes |

- Implemented via `slowapi` (FastAPI-compatible rate limiter)
- Returns `429 Too Many Requests` with `Retry-After` header

---

## 5. Account Lockout

- After **5 consecutive failed login attempts**, account is locked for **30 minutes**
- Lock stored in `user.lockUntil` field in MongoDB
- Lock checked and cleared automatically when the timer expires
- A `MEDIUM` security alert is triggered on lockout
- Admin can view locked accounts via the admin dashboard

---

## 6. Input Validation & Sanitization

### 6.1 Server-Side Validation
- All request bodies validated via **Pydantic models** (FastAPI's built-in request validation)
- Email format, password complexity, name length checked automatically
- Returns descriptive validation errors with `422 Unprocessable Entity` status

### 6.2 MongoDB Injection Protection
- MongoDB queries use **Motor's async document API** with typed field access
- No raw query string interpolation
- Pydantic schemas enforce type safety before data reaches DB layer

### 6.3 XSS Protection
- FastAPI returns JSON only — no server-side HTML rendering
- React's JSX escaping handles all frontend XSS prevention
- Content-Type headers enforced by FastAPI

---

## 7. Security Headers (FastAPI Middleware)

The following headers are set via `fastapi.middleware` on every response:

| Header | Value | Purpose |
|--------|-------|---------|
| `X-Content-Type-Options` | `nosniff` | Prevent MIME sniffing |
| `X-Frame-Options` | `DENY` | Prevent clickjacking |
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | Force HTTPS |
| `Access-Control-Allow-Origin` | Whitelist only | CORS protection |
| `Referrer-Policy` | `no-referrer` | Limit referrer leakage |

CORS is configured in `main.py` via `CORSMiddleware` with explicit `allow_origins` whitelist.

---

## 8. Audit Logging

Every security-relevant action is recorded in the `audit_logs` MongoDB collection:

- `REGISTER`, `LOGIN`, `LOGOUT`, `EMAIL_VERIFIED`
- `MFA_ENABLED`, `MFA_DISABLED`, `MFA_LOGIN`
- `PASSWORD_CHANGE`, `PASSWORD_RESET`, `FORGOT_PASSWORD`
- `PROFILE_UPDATE`, `SESSION_REVOCATION`, `ALL_SESSIONS_REVOCATION`
- `ACCOUNT_BLOCKED`, `ACCOUNT_UNBLOCKED`, `ROLE_CHANGE`, `USER_DELETED`
- `ALERT_RESOLVED`, `ADMIN_SESSION_TERMINATE`

Each log record includes: `userId`, `userEmail`, `action`, `details`, `ipAddress`, `userAgent`, `timestamp`

---

## 9. Security Alert System

Alerts are triggered automatically and stored in the `security_alerts` collection:

| Alert Type | Severity | Trigger |
|------------|----------|---------|
| `ACCOUNT_LOCKED` | MEDIUM | 5 consecutive failed login attempts |
| `MFA_FAILED` | HIGH | Invalid TOTP code during login |
| `REFRESH_TOKEN_REUSE` | CRITICAL | Used/revoked refresh token resubmitted |
| `ACCOUNT_BLOCKED` | HIGH | Admin manually blocked account |
| `MFA_DISABLED` | HIGH | User disabled 2FA |
| `FAILED_PASSWORD_CHANGE` | MEDIUM | Wrong current password submitted |

---

## 10. Threat Model

### Mitigated Threats

| Threat | Mitigation |
|--------|-----------|
| Credential Stuffing | Rate limiting (slowapi) + account lockout |
| Brute Force | bcrypt slowness + lockout after 5 attempts |
| Session Hijacking | HTTP-only cookies + token rotation + reuse detection |
| Token Theft | Short-lived access tokens (15 min) + refresh rotation |
| CSRF | Double-submit cookie pattern |
| XSS | React JSX escaping + JSON-only API responses |
| NoSQL Injection | Pydantic typed schemas + Motor typed queries |
| Man-in-the-Middle | HSTS + Secure cookies |
| Clickjacking | X-Frame-Options: DENY |
| Privilege Escalation | Role check via `require_admin` dependency on every admin route |

### Remaining Considerations for Production
- Use **Redis** for distributed rate limit state (instead of in-memory)
- Enable **MongoDB encryption at rest** (WiredTiger encrypted storage)
- Use **AWS Secrets Manager** or **HashiCorp Vault** for JWT secret management
- Deploy behind **Nginx TLS termination** with valid SSL certificate
- Implement **IP allowlisting** for admin endpoints
- Set up **real-time alerting** (Slack webhook / PagerDuty) for CRITICAL severity alerts
- Regular **penetration testing** every 6 months

---

## 11. OWASP Top 10 Compliance

| OWASP Category | Status | Implementation |
|----------------|--------|----------------|
| A01 — Broken Access Control | ✅ | `require_admin` dependency, JWT role check |
| A02 — Cryptographic Failures | ✅ | bcrypt (passlib), HTTPS, HTTP-only cookies, PyJWT HS256 |
| A03 — Injection | ✅ | Pydantic validation, Motor typed queries |
| A04 — Insecure Design | ✅ | Defense in depth, audit logging, alert system |
| A05 — Security Misconfiguration | ✅ | CORSMiddleware whitelist, env vars, security headers |
| A06 — Vulnerable Components | ⚠️ | Run `pip audit` regularly to check for CVEs |
| A07 — Authentication Failures | ✅ | MFA (pyotp), lockout, refresh token rotation |
| A08 — Software Integrity Failures | ✅ | `requirements.txt` pinned, Docker image checksums |
| A09 — Logging & Monitoring | ✅ | Full audit logs in MongoDB, admin dashboard alerts |
| A10 — SSRF | ✅ | No external URL fetching from user-controlled input |
