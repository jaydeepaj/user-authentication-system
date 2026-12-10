from fastapi import APIRouter, Request, Response, HTTPException, status, Depends
from datetime import datetime, timezone
from bson import ObjectId

from app.core.database import get_database
from app.core.security import (
    hash_password, verify_password, hash_sha256,
    generate_totp_secret, get_totp_uri, generate_qr_code_data_url,
    verify_totp_code, generate_backup_codes
)
from app.api.deps import get_current_user, verify_csrf, get_client_ip
from app.services.login_activity_service import mark_logout_activity
from app.models.schemas import (
    UpdateProfileRequest, ChangePasswordRequest, ConfirmMfaRequest
)

router = APIRouter(prefix="/api/user", tags=["User"])

# =====================================================================
# 1. USER PROFILE (GET & UPDATE)
# =====================================================================
@router.get("/me")
async def get_profile(current_user: dict = Depends(get_current_user)):
    """Returns profile details of the currently authenticated user."""
    return {
        "success": True,
        "user": {
            "_id": str(current_user["_id"]),
            "email": current_user["email"],
            "firstName": current_user["firstName"],
            "lastName": current_user["lastName"],
            "role": current_user.get("role", "User"),
            "mfaEnabled": current_user.get("mfaEnabled", False),
            "isVerified": current_user.get("isVerified", True),
            "createdAt": current_user.get("createdAt")
        }
    }


@router.put("/me")
async def update_profile(
    req: UpdateProfileRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """Updates user first name and last name."""
    db = get_database()
    update_data = {}
    if req.firstName is not None:
        update_data["firstName"] = req.firstName.strip()
    if req.lastName is not None:
        update_data["lastName"] = req.lastName.strip()

    if update_data:
        update_data["updatedAt"] = datetime.now(timezone.utc)
        await db.users.update_one({"_id": current_user["_id"]}, {"$set": update_data})

    return {"success": True, "message": "Profile updated successfully."}


# =====================================================================
# 2. CHANGE PASSWORD
# =====================================================================
@router.put("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """
    Password change flow:
    1. Verify current password matches database hash
    2. Hash new password
    3. Save updated password hash to MongoDB
    4. Log action in audit trail
    """
    db = get_database()

    # Step 1: Verify current password
    if not verify_password(req.currentPassword, current_user["password"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    # Step 2: Hash new password
    new_hash = hash_password(req.newPassword)

    # Step 3: Update database record
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {"$set": {"password": new_hash, "updatedAt": datetime.now(timezone.utc)}}
    )

    # Step 4: Write audit log
    await db.auditlogs.insert_one({
        "userId": current_user["_id"],
        "userEmail": current_user["email"],
        "action": "PASSWORD_CHANGE",
        "details": "Password changed successfully from user settings.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Password changed successfully."}


# =====================================================================
# 3. TWO-FACTOR AUTHENTICATION (MFA / TOTP)
# =====================================================================
@router.post("/mfa/setup")
async def setup_mfa(
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """
    Initiates 2FA setup:
    1. Generates random Base32 secret key
    2. Builds QR code URL compatible with Google Authenticator
    3. Generates 8 one-time emergency backup recovery codes
    """
    db = get_database()
    secret = generate_totp_secret()
    uri = get_totp_uri(secret, current_user["email"])
    qr_data_url = generate_qr_code_data_url(uri)
    backup_data = generate_backup_codes(8)

    # Save pending secret temporarily until verified with 6-digit code
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {"$set": {
            "pendingMfaSecret": secret,
            "pendingBackupCodes": backup_data["hashed_codes"]
        }}
    )

    return {
        "success": True,
        "secret": secret,
        "qrCode": qr_data_url,
        "backupCodes": backup_data["raw_codes"]
    }


@router.post("/mfa/confirm")
async def confirm_mfa(
    req: ConfirmMfaRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """Verifies user entered 6-digit code to enable 2FA permanently."""
    db = get_database()
    secret = current_user.get("pendingMfaSecret")
    if not secret:
        raise HTTPException(status_code=400, detail="MFA setup has not been initiated.")

    # Validate code against pending secret
    if not verify_totp_code(secret, req.code.strip()):
        raise HTTPException(status_code=400, detail="Invalid verification code. Check your authenticator app.")

    # Activate MFA on user account
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {
            "$set": {
                "mfaEnabled": True,
                "mfaSecret": secret,
                "mfaBackupCodes": current_user.get("pendingBackupCodes", []),
                "updatedAt": datetime.now(timezone.utc)
            },
            "$unset": {
                "pendingMfaSecret": "",
                "pendingBackupCodes": ""
            }
        }
    )

    # Log MFA activation
    await db.auditlogs.insert_one({
        "userId": current_user["_id"],
        "userEmail": current_user["email"],
        "action": "MFA_ENABLED",
        "details": "Two-Factor Authentication enabled via TOTP app.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Two-Factor Authentication has been successfully enabled."}


@router.delete("/mfa/disable")
async def disable_mfa(
    request: Request,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """Turns off Two-Factor Authentication."""
    db = get_database()
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {"$set": {
            "mfaEnabled": False,
            "mfaSecret": None,
            "mfaBackupCodes": [],
            "updatedAt": datetime.now(timezone.utc)
        }}
    )

    await db.auditlogs.insert_one({
        "userId": current_user["_id"],
        "userEmail": current_user["email"],
        "action": "MFA_DISABLED",
        "details": "Two-Factor Authentication disabled by user.",
        "ipAddress": get_client_ip(request),
        "userAgent": request.headers.get("user-agent", ""),
        "createdAt": datetime.now(timezone.utc)
    })

    return {"success": True, "message": "Two-Factor Authentication disabled."}


# =====================================================================
# 4. SESSIONS & DEVICE MANAGEMENT
# =====================================================================
@router.get("/sessions")
async def get_sessions(current_user: dict = Depends(get_current_user)):
    """Returns list of all active sessions for current user."""
    db = get_database()
    cursor = db.sessions.find({"userId": current_user["_id"], "isActive": True}).sort("createdAt", -1)
    sessions = []
    async for s in cursor:
        sessions.append({
            "_id": str(s["_id"]),
            "ipAddress": s.get("ipAddress"),
            "userAgent": s.get("userAgent"),
            "deviceInfo": s.get("deviceInfo", {}),
            "createdAt": s.get("createdAt"),
            "lastActiveAt": s.get("lastActiveAt")
        })
    return {"success": True, "sessions": sessions}


@router.delete("/sessions")
async def terminate_all_sessions(
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """Terminates all active login sessions and revokes refresh tokens."""
    db = get_database()
    await db.sessions.update_many({"userId": current_user["_id"]}, {"$set": {"isActive": False}})
    await db.refreshtokens.update_many({"userId": current_user["_id"]}, {"$set": {"isRevoked": True}})
    await mark_logout_activity(db, user_id=current_user["_id"])

    response.delete_cookie("refreshToken", path="/")
    return {"success": True, "message": "All sessions terminated."}


@router.delete("/sessions/{session_id}")
async def terminate_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
    _csrf: bool = Depends(verify_csrf)
):
    """Terminates a specific session by its ID."""
    db = get_database()
    try:
        s_oid = ObjectId(session_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid session ID.")

    await db.sessions.update_one({"_id": s_oid, "userId": current_user["_id"]}, {"$set": {"isActive": False}})
    await db.refreshtokens.update_many({"sessionId": s_oid}, {"$set": {"isRevoked": True}})
    await mark_logout_activity(db, session_id=s_oid, user_id=current_user["_id"])
    return {"success": True, "message": "Session terminated successfully."}


# =====================================================================
# 5. USER AUDIT & SECURITY LOGS
# =====================================================================
@router.get("/login-history")
async def get_login_history(current_user: dict = Depends(get_current_user)):
    """Returns recent login history for current user."""
    db = get_database()
    cursor = db.loginhistories.find({"userId": current_user["_id"]}).sort("createdAt", -1).limit(50)
    history = []
    async for h in cursor:
        history.append({
            "_id": str(h["_id"]),
            "status": h.get("status"),
            "ipAddress": h.get("ipAddress"),
            "userAgent": h.get("userAgent"),
            "deviceInfo": h.get("deviceInfo", {}),
            "failureReason": h.get("failureReason"),
            "createdAt": h.get("createdAt")
        })
    return {"success": True, "history": history}


@router.get("/audit-log")
async def get_audit_log(current_user: dict = Depends(get_current_user)):
    """Returns personal audit trail logs for the current user."""
    db = get_database()
    cursor = db.auditlogs.find({"userId": current_user["_id"]}).sort("createdAt", -1).limit(50)
    logs = []
    async for l in cursor:
        logs.append({
            "_id": str(l["_id"]),
            "action": l.get("action"),
            "details": l.get("details"),
            "ipAddress": l.get("ipAddress"),
            "userAgent": l.get("userAgent"),
            "createdAt": l.get("createdAt")
        })
    return {"success": True, "logs": logs}


@router.get("/security-alerts")
async def get_security_alerts(current_user: dict = Depends(get_current_user)):
    """Returns security notifications and warnings for this user."""
    db = get_database()
    cursor = db.securityalerts.find({"userId": current_user["_id"]}).sort("createdAt", -1).limit(20)
    alerts = []
    async for a in cursor:
        alerts.append({
            "_id": str(a["_id"]),
            "alertType": a.get("alertType"),
            "severity": a.get("severity"),
            "message": a.get("message"),
            "ipAddress": a.get("ipAddress"),
            "isResolved": a.get("isResolved"),
            "createdAt": a.get("createdAt")
        })
    return {"success": True, "alerts": alerts}
