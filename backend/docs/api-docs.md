# SecureAuth X — API Documentation

**Version:** 2.0.0  
**Backend:** Python 3.11 / FastAPI  
**Base URL:** `http://localhost:5000/api`  
**Interactive Docs (Swagger UI):** `http://localhost:5000/docs`  
**Authentication:** Bearer JWT (access token in `Authorization` header)

---

## Authentication Headers

All protected routes require:
```
Authorization: Bearer <access_token>
```

Mutating requests (POST/PUT/DELETE) also require the CSRF token:
```
x-csrf-token: <csrf_token>
```

---

## Health Check

### `GET /`
Returns server online status.

**Response:**
```json
{
  "status": "online",
  "app": "SecureAuth X",
  "version": "2.0.0"
}
```

### `GET /api/health`
Returns backend service health.

**Response:**
```json
{ "status": "healthy", "service": "Backend API" }
```

---

## Auth Module `/api/auth`

### `GET /api/auth/csrf-token`
Generates a fresh CSRF token and sets it as a browser cookie.
Call this on page load before any mutating requests.

**Response:**
```json
{ "success": true, "csrfToken": "abc123..." }
```

---

### `POST /api/auth/register`
Creates a new user account. Sends a 6-digit OTP to the provided email for verification.

**Request Body:**
```json
{
  "firstName": "Jaydeep",
  "lastName": "Wajave",
  "email": "jaydeep@example.com",
  "password": "SecureP@ss123"
}
```

**Response `200`:**
```json
{
  "success": true,
  "message": "Registration successful. Please verify your email with the OTP sent.",
  "requiresEmailVerification": true,
  "email": "jaydeep@example.com",
  "csrfToken": "abc123..."
}
```

**Error `400`:** Email already registered.

---

### `POST /api/auth/verify-email`
Verifies user email using the 6-digit OTP code (valid 10 minutes).

**Request Body:**
```json
{ "email": "jaydeep@example.com", "otp": "482931" }
```

**Response `200`:**
```json
{ "success": true, "message": "Email verified successfully! You can now log in." }
```

**Error `400`:** Invalid or expired OTP.

---

### `POST /api/auth/resend-verification`
Sends a fresh verification OTP. Invalidates any previous unused codes.

**Request Body:**
```json
{ "email": "jaydeep@example.com" }
```

**Response `200`:**
```json
{ "success": true, "message": "A new verification code has been sent to your email." }
```

---

### `POST /api/auth/login`
Authenticates user with email and password.

**Requires:** CSRF token header

**Request Body:**
```json
{
  "email": "jaydeep@example.com",
  "password": "SecureP@ss123"
}
```

**Response — Success (No MFA):**
```json
{
  "success": true,
  "message": "Login successful.",
  "accessToken": "<jwt>",
  "csrfToken": "<token>",
  "user": {
    "_id": "...",
    "email": "jaydeep@example.com",
    "firstName": "Jaydeep",
    "lastName": "Wajave",
    "role": "User",
    "mfaEnabled": false,
    "isVerified": true
  }
}
```
A `refreshToken` HTTP-only cookie is also set automatically.

**Response — MFA Required:**
```json
{
  "success": true,
  "requiresMfa": true,
  "userId": "<id>",
  "message": "Enter your 2FA authentication code to complete login."
}
```

**Response — Email Not Verified:**
```json
{
  "success": true,
  "requiresEmailVerification": true,
  "email": "jaydeep@example.com"
}
```

**Error `401`:** Invalid email or password.  
**Error `423`:** Account temporarily locked (30 minutes) — 5 consecutive failed attempts.  
**Error `403`:** Account blocked by administrator.

---

### `POST /api/auth/mfa/verify-login`
Second step of login when 2FA is enabled.
Accepts a Google Authenticator TOTP code **or** an emergency backup recovery code.

**Requires:** CSRF token header

**Request Body:**
```json
{ "userId": "<id>", "code": "482931" }
```

**Response:** Same as successful login response (issues tokens and session).

**Error `401`:** Invalid 2FA code.

---

### `POST /api/auth/refresh`
Exchanges a valid refresh token cookie for a new JWT access token.
Uses **Refresh Token Rotation** — each token can only be used once.

> ⚠️ If a previously used token is submitted (replay attack), ALL sessions are immediately revoked and a CRITICAL security alert is triggered.

**Response:**
```json
{
  "success": true,
  "accessToken": "<new_jwt>",
  "csrfToken": "<new_csrf>"
}
```

**Error `401`:** Token expired or revoked.

---

### `POST /api/auth/logout`
Logs out the authenticated user. Revokes the refresh token, deactivates the active session, and clears browser cookies.

**Requires:** Bearer token + CSRF token (implicitly via cookie)

**Response:**
```json
{ "success": true, "message": "Logged out successfully." }
```

---

### `POST /api/auth/forgot-password`
Sends a 6-digit password reset OTP to the user's registered email (valid 15 minutes).
Always returns success to prevent email enumeration attacks.

**Request Body:**
```json
{ "email": "jaydeep@example.com" }
```

**Response:**
```json
{ "success": true, "message": "If an account matches this email, a reset code has been sent." }
```

---

### `POST /api/auth/verify-reset-otp`
Verifies the password reset OTP and returns a temporary reset token (valid 15 minutes).

**Request Body:**
```json
{ "email": "jaydeep@example.com", "otp": "391024" }
```

**Response:**
```json
{ "success": true, "resetToken": "<temp_token>" }
```

**Error `400`:** Invalid or expired OTP.

---

### `POST /api/auth/reset-password`
Sets a new password using the verified reset token.
On success, terminates all active sessions and revokes all refresh tokens.

**Requires:** CSRF token header

**Request Body:**
```json
{
  "email": "jaydeep@example.com",
  "token": "<reset_token>",
  "newPassword": "NewSecureP@ss456"
}
```

**Response:**
```json
{ "success": true, "message": "Password updated successfully. You can now log in with your new password." }
```

---

## User Module `/api/user`

All routes require `Authorization: Bearer <access_token>`.

### `GET /api/user/me`
Returns the current authenticated user's profile.

**Response:**
```json
{
  "success": true,
  "user": {
    "_id": "...",
    "email": "jaydeep@example.com",
    "firstName": "Jaydeep",
    "lastName": "Wajave",
    "role": "User",
    "mfaEnabled": false,
    "isVerified": true,
    "createdAt": "2025-01-01T00:00:00Z"
  }
}
```

---

### `PUT /api/user/me`
Updates first name and/or last name.

**Requires:** CSRF token header

**Request Body:**
```json
{ "firstName": "Jaydeep", "lastName": "Wajave" }
```

**Response:**
```json
{ "success": true, "message": "Profile updated successfully." }
```

---

### `PUT /api/user/change-password`
Changes account password. Requires current password for verification.

**Requires:** CSRF token header

**Request Body:**
```json
{
  "currentPassword": "OldP@ss123",
  "newPassword": "NewP@ss456"
}
```

**Response:**
```json
{ "success": true, "message": "Password changed successfully." }
```

---

### `POST /api/user/mfa/setup`
Initiates 2FA setup. Returns a QR code and 8 backup recovery codes.

**Requires:** CSRF token header

**Response:**
```json
{
  "success": true,
  "secret": "BASE32SECRET",
  "qrCode": "data:image/png;base64,...",
  "backupCodes": ["XXXX-XXXX", "XXXX-XXXX"]
}
```

---

### `POST /api/user/mfa/confirm`
Confirms 2FA setup by validating 6-digit code from authenticator app.

**Requires:** CSRF token header

**Request Body:**
```json
{ "code": "482931" }
```

**Response:**
```json
{ "success": true, "message": "Two-Factor Authentication has been successfully enabled." }
```

---

### `DELETE /api/user/mfa/disable`
Disables 2FA on user account.

**Requires:** CSRF token header

**Response:**
```json
{ "success": true, "message": "Two-Factor Authentication disabled." }
```

---

### `GET /api/user/sessions`
Lists all active login sessions for current user.

**Response:**
```json
{
  "success": true,
  "sessions": [
    {
      "_id": "...",
      "ipAddress": "192.168.1.1",
      "deviceInfo": { "browser": "Chrome", "os": "Windows", "device": "Desktop" },
      "createdAt": "...",
      "lastActiveAt": "..."
    }
  ]
}
```

---

### `DELETE /api/user/sessions`
Terminates ALL active sessions and revokes all refresh tokens.

**Requires:** CSRF token header

---

### `DELETE /api/user/sessions/{session_id}`
Terminates a specific session by ID.

**Requires:** CSRF token header

---

### `GET /api/user/login-history`
Returns last 50 login attempts (success and failures).

---

### `GET /api/user/audit-log`
Returns last 50 personal audit trail events.

---

### `GET /api/user/security-alerts`
Returns last 20 security notifications for the user.

---

## Admin Module `/api/admin`

All routes require Admin role. `Authorization: Bearer <admin_jwt>`

### `GET /api/admin/stats`
Returns platform-wide metrics dashboard.

**Response:**
```json
{
  "success": true,
  "stats": {
    "totalUsers": 120,
    "activeSessions": 45,
    "unresolvedAlerts": 3,
    "mfaUsers": 78,
    "lockedUsers": 2,
    "registrationTrends": [...],
    "loginBreakdown": { "SUCCESS": 900, "FAILED": 45 },
    "systemStatus": "OPTIMAL"
  }
}
```

---

### `GET /api/admin/users`
Lists all registered users (max 100, sorted newest first).

### `GET /api/admin/users/{user_id}`
Returns details of a specific user.

### `PUT /api/admin/users/{user_id}/block`
Blocks or unblocks a user account. Blocking immediately revokes all active sessions.

**Requires:** CSRF token header

**Request Body:**
```json
{ "isBlocked": true }
```

### `PUT /api/admin/users/{user_id}/role`
Changes user role between `User` and `Admin`.

**Requires:** CSRF token header

**Request Body:**
```json
{ "role": "Admin" }
```

### `DELETE /api/admin/users/{user_id}`
Permanently deletes a user and all associated sessions/tokens/OTPs.

**Requires:** CSRF token header

### `GET /api/admin/sessions`
Lists all active sessions across the entire platform.

### `DELETE /api/admin/sessions/{session_id}`
Force-terminates any session by ID.

**Requires:** CSRF token header

### `GET /api/admin/security-alerts`
Returns all unresolved security alerts across the platform.

### `PUT /api/admin/security-alerts/{alert_id}/resolve`
Marks a security alert as resolved.

**Requires:** CSRF token header

### `GET /api/admin/audit-logs`
Returns platform-wide audit log trail (max 100 records).

### `GET /api/admin/login-history`
Returns platform-wide login history (max 100 records).

---

## Security Alert Types

| Alert Type | Severity | Trigger |
|---|---|---|
| `ACCOUNT_LOCKED` | MEDIUM | 5 consecutive failed login attempts |
| `MFA_FAILED` | HIGH | Invalid 2FA code during login |
| `REFRESH_TOKEN_REUSE` | CRITICAL | Expired/used refresh token resubmitted (possible token theft) |
| `ACCOUNT_BLOCKED` | HIGH | Admin blocked user account |

---

## HTTP Status Code Reference

| Code | Meaning |
|---|---|
| `200` | OK — Request succeeded |
| `400` | Bad Request — Invalid input or OTP |
| `401` | Unauthorized — Invalid or expired token |
| `403` | Forbidden — CSRF mismatch or account blocked |
| `404` | Not Found |
| `423` | Locked — Account temporarily locked (brute-force protection) |
| `500` | Internal Server Error |
