import secrets
from datetime import datetime, timezone, timedelta
from bson import ObjectId
from fastapi import APIRouter, Request, Response, HTTPException, status, Depends

from app.core.config import settings
from app.core.database import get_database
from app.core.security import (
    hash_password, verify_password, hash_sha256,
    generate_csrf_token, generate_otp_code,
    create_access_token, create_refresh_token,
    verify_totp_code
)
from app.services.email_service import (
    send_verification_otp_email, send_password_reset_email
)
from app.services.login_activity_service import (
    record_login_activity, mark_logout_activity
)
from app.api.deps import parse_user_agent, get_client_ip, get_current_user, verify_csrf
from app.models.schemas import (
    RegisterRequest, LoginRequest, VerifyEmailRequest, ResendVerificationRequest,
    MfaLoginRequest, ForgotPasswordRequest,
    VerifyResetOtpRequest, ResetPasswordRequest
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

# Helper function to create user session and set authentication cookies
async def create_user_session(user: dict, request: Request, response: Response):
    db = get_database()
    user_id = user["_id"]
    ip_addr = get_client_ip(request)
    ua = request.headers.get("user-agent", "")
    device_info = parse_user_agent(ua)

    # 1. Create a new active session record in database
    session_token = secrets.token_hex(32)
    session_result = await db.sessions.insert_one({
        "userId": user_id,
        "sessionToken": hash_sha256(session_token),
        "ipAddress": ip_addr,
        "userAgent": ua,
        "deviceInfo": device_info,
        "isActive": True,
        "lastActiveAt": datetime.now(timezone.utc),
        "createdAt": datetime.now(timezone.utc)
    })

    # 2. Generate Refresh Token and store its hash in database
    raw_refresh_token = create_refresh_token()
    await db.refreshtokens.insert_one({
        "userId": user_id,
        "sessionId": session_result.inserted_id,
        "tokenHash": hash_sha256(raw_refresh_token),
        "isUsed": False,
        "isRevoked": False,
        "expiresAt": datetime.now(timezone.utc) + timedelta(days=settings.JWT_REFRESH_EXPIRY_DAYS),
        "createdAt": datetime.now(timezone.utc)
    })

    # 3. Create short-lived JWT Access Token and CSRF Token
    access_token = create_access_token(str(user_id), user.get("role", "User"))
    csrf_token = generate_csrf_token()

    # 4. Set secure HTTP-only cookie for refresh token
    response.set_cookie(
        key="refreshToken",
        value=raw_refresh_token,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=settings.JWT_REFRESH_EXPIRY_DAYS * 24 * 3600,
        path="/"
    )
    # Set readable CSRF cookie for client-side headers
    response.set_cookie(
        key="csrf-token",
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=False,
        path="/"
    )

    # 5. Log successful login in history, login_activity, and audit log
    await db.loginhistories.insert_one({
        "userId": user_id,
        "emailAttempted": user["email"],
        "ipAddress": ip_addr,
        "userAgent": ua,
        "deviceInfo": device_info,
        "status": "SUCCESS",
        "failureReason": None,
        "createdAt": datetime.now(timezone.utc)
    })
    await record_login_activity(
        db,
        user=user,
        email=user["email"],
        request=request,
        status="SUCCESS",
        session_id=session_result.inserted_id,
    )

    await db.auditlogs.insert_one({
        "userId": user_id,
        "userEmail": user["email"],
        "action": "LOGIN",
        "details": f"Logged in from {device_info.get('browser', 'Browser')} on {device_info.get('os', 'OS')}",
        "ipAddress": ip_addr,
        "userAgent": ua,
        "createdAt": datetime.now(timezone.utc)
    })

    return {
        "success": True,
        "message": "Login successful.",
        "accessToken": access_token,
        "csrfToken": csrf_token,
        "user": {
            "_id": str(user["_id"]),
            "email": user["email"],
            "firstName": user["firstName"],
            "lastName": user["lastName"],
            "role": user.get("role", "User"),
            "mfaEnabled": user.get("mfaEnabled", False),
            "isVerified": user.get("isVerified", True)
        }
    }


# =====================================================================
# 1. CSRF TOKEN
# =====================================================================
@router.get("/csrf-token")
async def get_csrf_token(response: Response):
    """Provides a fresh CSRF token stored in a client cookie."""
    token = generate_csrf_token()
    response.set_cookie(
        key="csrf-token",
        value=token,
        httponly=False,
        samesite="lax",
        secure=False,
        path="/"
    )
    return {"success": True, "csrfToken": token}


# =====================================================================
# 2. USER REGISTRATION
# =====================================================================
@router.post("/register")
async def register(req: RegisterRequest, request: Request, response: Response):
    """
    Step-by-step registration:
    1. Check if email already registered
    2. Hash password with bcrypt
    3. Save user to MongoDB with unverified status
    4. Generate 6-digit OTP and send verification email
    5. Write audit log
    """
    db = get_database()
    email = req.email.lower().strip()

    # Step 1: Check existing account
    existing = await db.users.find_one({"email": email})
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists.")

    # Step 2: Hash user password
    hashed_pw = hash_password(req.password)

    # Step 3: Insert new user into database
    new_user = {
        "email": email,
        "password": hashed_pw,
        "firstName": req.firstName.strip(),
        "lastName": req.lastName.strip(),
        "role": "User",
        "isVerified": False,
        "loginAttempts": 0,
        "lockUntil": None,
        "mfaEnabled": False,
        "mfaSecret": None,
        "mfaBackupCodes": [],
        "isBlocked": False,
        "createdAt": datetime.now(timezone.utc),
        "updatedAt": datetime.now(timezone.utc)
    }
    result = await db.users.insert_one(new_user)
    user_id = result.inserted_id

    # Step 4: Create verification OTP (valid for 10 minutes)
    otp = generate_otp_code()
    await db.otps.insert_one({
        "userId": user_id,
        "otpHash": hash_sha256(otp),
        "type": "EMAIL_VERIFICATION",
        "isUsed": False,
        "expiresAt": datetime.now(timezone.utc) + timedelta(minutes=10),
        "createdAt": datetime.now(timezone.utc)
    })

    # Step 5: Send email OTP (wrapped in try/except so email issues don't crash registration)
    try:
        await send_verification_otp_email(email, req.firstName, otp)
    except Exception as e:
        print(f"[EMAIL] Notice: Verification email could not be sent: {e}")

    # Step 6: Log registration event
    await db.auditlogs.insert_one({
        "userId": user_id,
        "userEmail": email,
        "action": "REGISTER",
        "details": "User account created. Verification OTP dispatched.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    # Return response with CSRF token
    csrf_token = generate_csrf_token()
    response.set_cookie(key="csrf-token", value=csrf_token, httponly=False, samesite="lax", secure=False, path="/")

    return {
        "success": True,
        "message": "Registration successful. Please verify your email with the OTP sent.",
        "requiresEmailVerification": True,
        "email": email,
        "csrfToken": csrf_token
    }


# =====================================================================
# 3. EMAIL VERIFICATION VIA OTP
# =====================================================================
@router.post("/verify-email")
async def verify_email(req: VerifyEmailRequest, request: Request):
    """Verifies user email using the 6-digit OTP code."""
    db = get_database()
    email = req.email.lower().strip()

    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=400, detail="User not found.")

    # Match hashed OTP with active database records
    otp_hash = hash_sha256(req.otp.strip())
    otp_record = await db.otps.find_one({
        "userId": user["_id"],
        "otpHash": otp_hash,
        "type": "EMAIL_VERIFICATION",
        "isUsed": False,
        "expiresAt": {"$gt": datetime.now(timezone.utc)}
    })

    if not otp_record:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")

    # Mark OTP used and user verified
    await db.otps.update_one({"_id": otp_record["_id"]}, {"$set": {"isUsed": True}})
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"isVerified": True, "updatedAt": datetime.now(timezone.utc)}})

    # Log successful verification
    await db.auditlogs.insert_one({
        "userId": user["_id"],
        "userEmail": user["email"],
        "action": "EMAIL_VERIFIED",
        "details": "User email address successfully verified via OTP.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Email verified successfully! You can now log in."}


# =====================================================================
# 4. RESEND VERIFICATION OTP
# =====================================================================
@router.post("/resend-verification")
async def resend_verification(req: ResendVerificationRequest):
    """Generates and sends a new verification OTP code."""
    db = get_database()
    email = req.email.lower().strip()

    user = await db.users.find_one({"email": email})
    if not user or user.get("isVerified"):
        return {"success": True, "message": "If the account exists and is unverified, a new code has been sent."}

    # Invalidate previous codes and insert new one
    otp = generate_otp_code()
    await db.otps.delete_many({"userId": user["_id"], "type": "EMAIL_VERIFICATION"})
    await db.otps.insert_one({
        "userId": user["_id"],
        "otpHash": hash_sha256(otp),
        "type": "EMAIL_VERIFICATION",
        "isUsed": False,
        "expiresAt": datetime.now(timezone.utc) + timedelta(minutes=10),
        "createdAt": datetime.now(timezone.utc)
    })

    try:
        await send_verification_otp_email(user["email"], user["firstName"], otp)
    except Exception as e:
        print(f"[EMAIL] Notice: Resend email failed: {e}")

    return {"success": True, "message": "A new verification code has been sent to your email."}


# =====================================================================
# 5. USER LOGIN
# =====================================================================
@router.post("/login")
async def login(req: LoginRequest, request: Request, response: Response, _csrf: bool = Depends(verify_csrf)):
    """
    Login workflow:
    1. Check if user account is locked due to 5+ failed attempts
    2. Validate password
    3. Check if email is verified
    4. Check if account is blocked by admin
    5. If 2FA enabled -> prompt for 2FA code
    6. If all checks pass -> generate JWT tokens & active session
    """
    db = get_database()
    email = req.email.lower().strip()
    ip_addr = get_client_ip(request)
    ua = request.headers.get("user-agent", "")
    device_info = parse_user_agent(ua)

    user = await db.users.find_one({"email": email})

    # Step 1: Check account lockout status
    if user and user.get("lockUntil"):
        lock_until = user["lockUntil"]
        if isinstance(lock_until, datetime):
            if lock_until.tzinfo is None:
                lock_until = lock_until.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) < lock_until:
                minutes_left = max(1, int((lock_until - datetime.now(timezone.utc)).total_seconds() / 60))
                await record_login_activity(
                    db,
                    user=user,
                    email=email,
                    request=request,
                    status="FAILED",
                    failure_reason="Account temporarily locked",
                )
                raise HTTPException(
                    status_code=423,
                    detail=f"Account is temporarily locked due to multiple failed attempts. Try again in {minutes_left} minutes."
                )
            else:
                # Lockout time has expired, reset attempt counter
                await db.users.update_one({"_id": user["_id"]}, {"$set": {"loginAttempts": 0, "lockUntil": None}})
                user["loginAttempts"] = 0
                user["lockUntil"] = None

    # Step 2: Validate password hash
    is_valid_pw = verify_password(req.password, user["password"]) if user else False

    if not user or not is_valid_pw:
        if user:
            attempts = user.get("loginAttempts", 0) + 1
            update_data = {"loginAttempts": attempts}
            # Lock account for 30 minutes after 5 consecutive failed attempts
            if attempts >= 5:
                update_data["lockUntil"] = datetime.now(timezone.utc) + timedelta(minutes=30)
                await db.securityalerts.insert_one({
                    "userId": user["_id"],
                    "alertType": "ACCOUNT_LOCKED",
                    "severity": "MEDIUM",
                    "message": f"Account locked after 5 consecutive failed logins from IP: {ip_addr}.",
                    "ipAddress": ip_addr,
                    "isResolved": False,
                    "createdAt": datetime.now(timezone.utc)
                })
            await db.users.update_one({"_id": user["_id"]}, {"$set": update_data})

        # Record failed login in history and login_activity
        await db.loginhistories.insert_one({
            "userId": user["_id"] if user else None,
            "emailAttempted": email,
            "ipAddress": ip_addr,
            "userAgent": ua,
            "deviceInfo": device_info,
            "status": "FAILED",
            "failureReason": "Invalid credentials",
            "createdAt": datetime.now(timezone.utc)
        })
        await record_login_activity(
            db,
            user=user,
            email=email,
            request=request,
            status="FAILED",
            failure_reason="Invalid credentials",
        )
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    # Step 3: Check if email is verified
    if not user.get("isVerified", False):
        await record_login_activity(
            db,
            user=user,
            email=email,
            request=request,
            status="FAILED",
            failure_reason="Email not verified",
        )
        return {
            "success": True,
            "requiresEmailVerification": True,
            "email": email,
            "message": "Please verify your email address to continue."
        }

    # Step 4: Check if admin has blocked this user
    if user.get("isBlocked", False):
        await record_login_activity(
            db,
            user=user,
            email=email,
            request=request,
            status="FAILED",
            failure_reason="Account suspended by administrator",
        )
        raise HTTPException(status_code=403, detail="Account has been suspended by an administrator.")

    # Reset failed attempts counter on successful credential check
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"loginAttempts": 0, "lockUntil": None}})

    # Step 5: Check if Multi-Factor Authentication (2FA) is turned on
    if user.get("mfaEnabled", False):
        return {
            "success": True,
            "requiresMfa": True,
            "userId": str(user["_id"]),
            "message": "Enter your 2FA authentication code to complete login."
        }

    # Step 6: All checks passed - create session & return auth tokens
    return await create_user_session(user, request, response)


# =====================================================================
# 6. MFA LOGIN VERIFICATION
# =====================================================================
@router.post("/mfa/verify-login")
async def verify_mfa_login(req: MfaLoginRequest, request: Request, response: Response, _csrf: bool = Depends(verify_csrf)):
    """Verifies TOTP authenticator code or one-time backup recovery code."""
    db = get_database()
    try:
        user = await db.users.find_one({"_id": ObjectId(req.userId)})
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid User ID.")

    if not user:
        raise HTTPException(status_code=400, detail="User not found.")

    ip_addr = get_client_ip(request)
    code = req.code.strip()
    is_valid = False

    # Check 1: Google Authenticator TOTP code
    if user.get("mfaSecret") and verify_totp_code(user["mfaSecret"], code):
        is_valid = True
    else:
        # Check 2: Pre-generated emergency backup codes
        code_hash = hash_sha256(code.upper())
        backup_codes = user.get("mfaBackupCodes", [])
        if code_hash in backup_codes:
            is_valid = True
            # Burn backup code once used
            await db.users.update_one(
                {"_id": user["_id"]},
                {"$pull": {"mfaBackupCodes": code_hash}}
            )

    if not is_valid:
        await db.securityalerts.insert_one({
            "userId": user["_id"],
            "alertType": "MFA_FAILED",
            "severity": "HIGH",
            "message": f"Failed 2FA code entered from IP: {ip_addr}.",
            "ipAddress": ip_addr,
            "isResolved": False,
            "createdAt": datetime.now(timezone.utc)
        })
        await record_login_activity(
            db,
            user=user,
            email=user.get("email", ""),
            request=request,
            status="FAILED",
            failure_reason="Invalid 2FA or backup code",
        )
        raise HTTPException(status_code=401, detail="Invalid 2FA code or backup code.")

    return await create_user_session(user, request, response)


# =====================================================================
# 7. TOKEN REFRESH (AUTOMATIC TOKEN ROTATION)
# =====================================================================
@router.post("/refresh")
async def refresh_token(request: Request, response: Response):
    """
    Exchanges a valid refresh token cookie for a new JWT access token.
    Uses token rotation: once used, a refresh token cannot be used again.
    """
    db = get_database()
    raw_token = request.cookies.get("refreshToken")
    if not raw_token:
        raise HTTPException(status_code=401, detail="No refresh token cookie found.")

    token_hash = hash_sha256(raw_token)
    stored_token = await db.refreshtokens.find_one({"tokenHash": token_hash})

    if not stored_token or stored_token.get("isRevoked"):
        raise HTTPException(status_code=401, detail="Session expired or revoked.")

    user_id = stored_token["userId"]

    # Security check: if token was already used once, possible replay attack!
    if stored_token.get("isUsed"):
        # Revoke all sessions for this user as a safeguard
        await db.sessions.update_many({"userId": user_id}, {"$set": {"isActive": False}})
        await db.refreshtokens.update_many({"userId": user_id}, {"$set": {"isRevoked": True}})
        await mark_logout_activity(db, user_id=user_id)
        await db.securityalerts.insert_one({
            "userId": user_id,
            "alertType": "REFRESH_TOKEN_REUSE",
            "severity": "CRITICAL",
            "message": f"Old refresh token reuse detected from IP: {get_client_ip(request)}. Terminated all sessions.",
            "ipAddress": get_client_ip(request),
            "isResolved": False,
            "createdAt": datetime.now(timezone.utc)
        })
        raise HTTPException(status_code=401, detail="Security alert: Token reuse detected. Please log in again.")

    # Mark current token as consumed
    await db.refreshtokens.update_one({"_id": stored_token["_id"]}, {"$set": {"isUsed": True}})

    user = await db.users.find_one({"_id": user_id})
    if not user or user.get("isBlocked"):
        raise HTTPException(status_code=403, detail="Account is disabled.")

    # Issue a brand new refresh token
    new_refresh_raw = create_refresh_token()
    await db.refreshtokens.insert_one({
        "userId": user_id,
        "sessionId": stored_token["sessionId"],
        "tokenHash": hash_sha256(new_refresh_raw),
        "isUsed": False,
        "isRevoked": False,
        "expiresAt": datetime.now(timezone.utc) + timedelta(days=settings.JWT_REFRESH_EXPIRY_DAYS),
        "createdAt": datetime.now(timezone.utc)
    })

    # Generate new access token and CSRF token
    new_access_token = create_access_token(str(user_id), user.get("role", "User"))
    csrf_token = generate_csrf_token()

    response.set_cookie(
        key="refreshToken",
        value=new_refresh_raw,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=settings.JWT_REFRESH_EXPIRY_DAYS * 24 * 3600,
        path="/"
    )
    response.set_cookie(
        key="csrf-token",
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=False,
        path="/"
    )

    return {
        "success": True,
        "accessToken": new_access_token,
        "csrfToken": csrf_token
    }


# =====================================================================
# 8. LOGOUT
# =====================================================================
@router.post("/logout")
async def logout(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    """Logs out user, deactivates active session, and clears cookies."""
    db = get_database()
    raw_token = request.cookies.get("refreshToken")

    if raw_token:
        token_hash = hash_sha256(raw_token)
        stored_token = await db.refreshtokens.find_one({"tokenHash": token_hash})
        if stored_token:
            await db.refreshtokens.update_one({"_id": stored_token["_id"]}, {"$set": {"isRevoked": True}})
            await db.sessions.update_one({"_id": stored_token["sessionId"]}, {"$set": {"isActive": False}})
            await mark_logout_activity(db, session_id=stored_token["sessionId"], user_id=current_user["_id"])
        else:
            await mark_logout_activity(db, user_id=current_user["_id"])
    else:
        await mark_logout_activity(db, user_id=current_user["_id"])

    # Remove cookies from browser
    response.delete_cookie(key="refreshToken", path="/")
    response.delete_cookie(key="csrf-token", path="/")

    # Record logout in audit log
    await db.auditlogs.insert_one({
        "userId": current_user["_id"],
        "userEmail": current_user["email"],
        "action": "LOGOUT",
        "details": "User logged out successfully.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Logged out successfully."}


# =====================================================================
# 9. PASSWORD RESET FLOW
# =====================================================================
@router.post("/forgot-password")
async def forgot_password(req: ForgotPasswordRequest):
    """Sends a 6-digit password reset OTP to user's registered email."""
    db = get_database()
    email = req.email.lower().strip()
    user = await db.users.find_one({"email": email})

    if user:
        otp = generate_otp_code()
        # Invalidate any pending reset codes
        await db.otps.delete_many({"userId": user["_id"], "type": "PASSWORD_RESET"})
        await db.otps.insert_one({
            "userId": user["_id"],
            "otpHash": hash_sha256(otp),
            "type": "PASSWORD_RESET",
            "isUsed": False,
            "expiresAt": datetime.now(timezone.utc) + timedelta(minutes=15),
            "createdAt": datetime.now(timezone.utc)
        })

        try:
            await send_password_reset_email(user["email"], otp)
        except Exception as e:
            print(f"[EMAIL] Notice: Password reset email error: {e}")

    # Return success message regardless of existence to prevent email enumeration
    return {"success": True, "message": "If an account matches this email, a reset code has been sent."}


@router.post("/verify-reset-otp")
async def verify_reset_otp(req: VerifyResetOtpRequest):
    """Verifies the reset code and issues a temporary password reset token."""
    db = get_database()
    email = req.email.lower().strip()
    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=400, detail="Invalid email or code.")

    otp_hash = hash_sha256(req.otp.strip())
    record = await db.otps.find_one({
        "userId": user["_id"],
        "otpHash": otp_hash,
        "type": "PASSWORD_RESET",
        "isUsed": False,
        "expiresAt": {"$gt": datetime.now(timezone.utc)}
    })
    if not record:
        raise HTTPException(status_code=400, detail="Invalid or expired reset code.")

    # Create temporary one-time reset token (valid 15 minutes)
    reset_token = secrets.token_hex(32)
    await db.passwordresets.insert_one({
        "userId": user["_id"],
        "token": hash_sha256(reset_token),
        "expiresAt": datetime.now(timezone.utc) + timedelta(minutes=15),
        "createdAt": datetime.now(timezone.utc)
    })
    await db.otps.update_one({"_id": record["_id"]}, {"$set": {"isUsed": True}})

    return {"success": True, "resetToken": reset_token}


@router.post("/reset-password")
async def reset_password(req: ResetPasswordRequest, request: Request, _csrf: bool = Depends(verify_csrf)):
    """Sets a new password using the validated reset token."""
    db = get_database()
    email = req.email.lower().strip()
    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=400, detail="Invalid request.")

    # Verify reset token
    token_hash = hash_sha256(req.token)
    reset_record = await db.passwordresets.find_one({
        "userId": user["_id"],
        "token": token_hash,
        "expiresAt": {"$gt": datetime.now(timezone.utc)}
    })
    if not reset_record:
        raise HTTPException(status_code=400, detail="Password reset token has expired or is invalid.")

    # Hash new password and update user in database
    new_hash = hash_password(req.newPassword)
    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"password": new_hash, "updatedAt": datetime.now(timezone.utc)}}
    )
    # Remove consumed reset token
    await db.passwordresets.delete_many({"userId": user["_id"]})

    # Invalidate all current active sessions for security
    await db.sessions.update_many({"userId": user["_id"]}, {"$set": {"isActive": False}})
    await db.refreshtokens.update_many({"userId": user["_id"]}, {"$set": {"isRevoked": True}})
    await mark_logout_activity(db, user_id=user["_id"])

    # Write audit log
    await db.auditlogs.insert_one({
        "userId": user["_id"],
        "userEmail": user["email"],
        "action": "PASSWORD_RESET",
        "details": "Password reset completed successfully.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Password updated successfully. You can now log in with your new password."}
