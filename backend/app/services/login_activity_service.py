import csv
import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from bson import ObjectId
from fastapi import HTTPException, Request

from app.api.deps import get_client_ip, parse_user_agent


def sanitize_search_query(search: Optional[str]) -> Optional[str]:
    """Sanitizes user search input to prevent ReDoS and injection."""
    if not search:
        return None
    cleaned = search.strip()
    if not cleaned:
        return None
    cleaned = cleaned[:100]
    return re.escape(cleaned)


def validate_tz_offset(tz_offset: int) -> int:
    """Clamps client timezone offset in minutes (-840 to +840)."""
    return max(-840, min(840, int(tz_offset)))


def validate_object_id(value: Optional[str], field_name: str = "ID") -> Optional[ObjectId]:
    """Validates and converts a string to MongoDB ObjectId."""
    if not value or not value.strip():
        return None
    try:
        return ObjectId(value.strip())
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name} format.")


def parse_date_boundary(date_str: Optional[str], is_end: bool = False, tz_offset: int = 0) -> Optional[datetime]:
    """
    Parses a YYYY-MM-DD or ISO date string into a UTC datetime boundary.
    JS getTimezoneOffset() returns (UTC - Local) in minutes.
    So local midnight = UTC midnight + timedelta(minutes=tz_offset).
    """
    if not date_str or not date_str.strip():
        return None
    raw = date_str.strip()
    try:
        if len(raw) == 10:
            base = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if is_end:
                base = base + timedelta(days=1) - timedelta(microseconds=1)
            return base + timedelta(minutes=validate_tz_offset(tz_offset))
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid date format: '{raw}'. Use YYYY-MM-DD.")


def build_login_activity_filter(
    *,
    search: Optional[str] = None,
    status_filter: Optional[str] = None,
    user_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    tz_offset: int = 0,
) -> Dict[str, Any]:
    """Builds a sanitized MongoDB filter query for login_activity."""
    query: Dict[str, Any] = {}

    safe_search = sanitize_search_query(search)
    if safe_search:
        query["$or"] = [
            {"userName": {"$regex": safe_search, "$options": "i"}},
            {"email": {"$regex": safe_search, "$options": "i"}},
        ]

    if status_filter and status_filter.strip():
        normalized = status_filter.strip().upper()
        if normalized not in {"SUCCESS", "FAILED"}:
            raise HTTPException(status_code=400, detail="Status filter must be SUCCESS or FAILED.")
        query["status"] = normalized

    oid = validate_object_id(user_id, "userId")
    if oid is not None:
        query["userId"] = oid

    start_dt = parse_date_boundary(start_date, is_end=False, tz_offset=tz_offset)
    end_dt = parse_date_boundary(end_date, is_end=True, tz_offset=tz_offset)
    if start_dt and end_dt and start_dt > end_dt:
        raise HTTPException(status_code=400, detail="Start date cannot be after end date.")
    if start_dt or end_dt:
        date_q: Dict[str, Any] = {}
        if start_dt:
            date_q["$gte"] = start_dt
        if end_dt:
            date_q["$lte"] = end_dt
        query["createdAt"] = date_q

    return query


async def record_login_activity(
    db,
    *,
    user: Optional[Dict[str, Any]] = None,
    email: str = "",
    request: Optional[Request] = None,
    status: str = "SUCCESS",
    failure_reason: Optional[str] = None,
    session_id: Optional[ObjectId] = None,
) -> None:
    """
    Inserts an immutable login attempt record into the `login_activity` collection.
    Never stores passwords, OTPs, MFA secrets, or authentication tokens.
    """
    if db is None:
        return

    now = datetime.now(timezone.utc)
    ip_addr = get_client_ip(request) if request else "127.0.0.1"
    ua = (request.headers.get("user-agent", "") if request else "")[:512]
    device_info = parse_user_agent(ua)

    resolved_email = (email or (user.get("email") if user else "") or "").lower().strip()
    if user:
        full_name = f"{user.get('firstName', '')} {user.get('lastName', '')}".strip() or resolved_email or "User"
        uid = user.get("_id")
    else:
        full_name = "Unknown User"
        uid = None

    doc = {
        "userId": uid,
        "userName": full_name,
        "email": resolved_email,
        "sessionId": session_id,
        "ipAddress": ip_addr,
        "userAgent": ua,
        "deviceInfo": device_info,
        "status": status.upper(),
        "failureReason": failure_reason if status.upper() == "FAILED" else None,
        "timestamp": now,
        "createdAt": now,
        "logoutAt": None,
    }
    await db.login_activity.insert_one(doc)


async def mark_logout_activity(
    db,
    *,
    session_id: Optional[ObjectId] = None,
    user_id: Optional[ObjectId] = None,
) -> None:
    """
    Updates logoutAt timestamp on open login_activity session records.
    """
    if db is None:
        return

    now = datetime.now(timezone.utc)
    if session_id is not None:
        res = await db.login_activity.update_many(
            {"sessionId": session_id, "status": "SUCCESS", "logoutAt": None},
            {"$set": {"logoutAt": now}},
        )
        if res.matched_count > 0:
            return

    if user_id is not None:
        # If sessionId wasn't matched (e.g. legacy session or bulk logout), update active records
        if session_id is None:
            await db.login_activity.update_many(
                {"userId": user_id, "status": "SUCCESS", "logoutAt": None},
                {"$set": {"logoutAt": now}},
            )
        else:
            # Fallback: close the most recent open login_activity entry for this user
            latest = await db.login_activity.find_one(
                {"userId": user_id, "status": "SUCCESS", "logoutAt": None},
                sort=[("createdAt", -1)],
            )
            if latest:
                await db.login_activity.update_one(
                    {"_id": latest["_id"]},
                    {"$set": {"logoutAt": now}},
                )


async def sync_legacy_login_history_if_empty(db) -> None:
    """
    One-time migration of existing real `loginhistories` documents into `login_activity`
    if `login_activity` has not been populated yet. Does not create dummy data.
    """
    if db is None:
        return
    try:
        existing_count = await db.login_activity.count_documents({})
        if existing_count > 0:
            return

        legacy_cursor = db.loginhistories.find({}).sort("createdAt", 1)
        legacy_docs = [doc async for doc in legacy_cursor]
        if not legacy_docs:
            return

        user_ids = list({d["userId"] for d in legacy_docs if d.get("userId")})
        users_map: Dict[Any, Dict[str, Any]] = {}
        if user_ids:
            async for u in db.users.find({"_id": {"$in": user_ids}}, {"firstName": 1, "lastName": 1, "email": 1}):
                users_map[u["_id"]] = u

        migrated = []
        for h in legacy_docs:
            uid = h.get("userId")
            u = users_map.get(uid) if uid else None
            email = (h.get("emailAttempted") or (u.get("email") if u else "") or "").lower().strip()
            user_name = (
                f"{u.get('firstName', '')} {u.get('lastName', '')}".strip()
                if u
                else "Unknown User"
            )
            ts = h.get("createdAt") or datetime.now(timezone.utc)
            migrated.append({
                "userId": uid,
                "userName": user_name or email or "User",
                "email": email,
                "sessionId": None,
                "ipAddress": h.get("ipAddress") or "127.0.0.1",
                "userAgent": h.get("userAgent") or "",
                "deviceInfo": h.get("deviceInfo") or parse_user_agent(h.get("userAgent") or ""),
                "status": (h.get("status") or "SUCCESS").upper(),
                "failureReason": h.get("failureReason"),
                "timestamp": ts,
                "createdAt": ts,
                "logoutAt": None,
            })

        if migrated:
            await db.login_activity.insert_many(migrated)
    except Exception as exc:
        print(f"[LOGIN_ACTIVITY] Legacy sync notice: {exc}")


def _to_local_dt(dt: Optional[datetime], tz_offset: int) -> Optional[datetime]:
    """Converts a UTC datetime to client-local naive/offset datetime for formatting."""
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    # JS tz_offset = UTC - local -> local = UTC - tz_offset
    return dt - timedelta(minutes=validate_tz_offset(tz_offset))


def _format_iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


async def get_login_report_summary(
    db,
    *,
    tz_offset: int = 0,
    query: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes the 6 core Admin KPI metrics plus user dropdown options."""
    offset = validate_tz_offset(tz_offset)
    now_utc = datetime.now(timezone.utc)
    local_now = now_utc - timedelta(minutes=offset)
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = local_midnight + timedelta(minutes=offset)

    total_registered_users = await db.users.count_documents({})
    total_successful_logins = await db.login_activity.count_documents({"status": "SUCCESS"})
    total_failed_logins = await db.login_activity.count_documents({"status": "FAILED"})

    unique_user_ids = await db.login_activity.distinct(
        "userId",
        {"status": "SUCCESS", "userId": {"$ne": None}},
    )
    unique_users_logged_in = len(unique_user_ids)

    active_session_users = await db.sessions.distinct(
        "userId",
        {"isActive": True, "userId": {"$ne": None}},
    )
    currently_active_users = len(active_session_users)

    todays_login_count = await db.login_activity.count_documents(
        {"createdAt": {"$gte": today_start_utc}}
    )

    # Filtered totals when filters are applied
    active_query = query or {}
    filtered_total = await db.login_activity.count_documents(active_query)
    filtered_success = await db.login_activity.count_documents({**active_query, "status": "SUCCESS"})
    filtered_failed = await db.login_activity.count_documents({**active_query, "status": "FAILED"})

    # Safe user list for dropdown filter (no sensitive fields)
    users_cursor = db.users.find(
        {},
        {"firstName": 1, "lastName": 1, "email": 1, "role": 1},
    ).sort("firstName", 1)
    users_list = []
    async for u in users_cursor:
        name = f"{u.get('firstName', '')} {u.get('lastName', '')}".strip() or u.get("email", "")
        users_list.append({
            "_id": str(u["_id"]),
            "name": name,
            "email": u.get("email", ""),
            "role": u.get("role", "User"),
        })

    return {
        "totalRegisteredUsers": total_registered_users,
        "totalSuccessfulLogins": total_successful_logins,
        "totalFailedLogins": total_failed_logins,
        "uniqueUsersLoggedIn": unique_users_logged_in,
        "currentlyActiveUsers": currently_active_users,
        "todaysLoginCount": todays_login_count,
        "filteredTotal": filtered_total,
        "filteredSuccess": filtered_success,
        "filteredFailed": filtered_failed,
        "usersList": users_list,
    }


async def _enrich_records(
    db,
    docs: List[Dict[str, Any]],
    *,
    start_sr_no: int = 1,
    tz_offset: int = 0,
) -> List[Dict[str, Any]]:
    """Enriches login_activity records with up-to-date user names and active session flags."""
    user_ids = list({d["userId"] for d in docs if d.get("userId")})
    session_ids = list({d["sessionId"] for d in docs if d.get("sessionId")})

    users_map: Dict[Any, str] = {}
    if user_ids:
        async for u in db.users.find({"_id": {"$in": user_ids}}, {"firstName": 1, "lastName": 1, "email": 1}):
            users_map[u["_id"]] = f"{u.get('firstName', '')} {u.get('lastName', '')}".strip() or u.get("email", "")

    active_sessions_set = set()
    if session_ids:
        async for s in db.sessions.find({"_id": {"$in": session_ids}, "isActive": True}, {"_id": 1}):
            active_sessions_set.add(s["_id"])

    records: List[Dict[str, Any]] = []
    for idx, doc in enumerate(docs):
        uid = doc.get("userId")
        sid = doc.get("sessionId")
        ts = doc.get("createdAt") or doc.get("timestamp")
        logout_ts = doc.get("logoutAt")
        local_login = _to_local_dt(ts, tz_offset)
        local_logout = _to_local_dt(logout_ts, tz_offset)

        user_name = users_map.get(uid) if uid in users_map else (doc.get("userName") or "Unknown User")
        device_info = doc.get("deviceInfo") or {}
        browser = device_info.get("browser") or "Unknown"
        os_name = device_info.get("os") or "Unknown"
        device = device_info.get("device") or "Desktop"
        is_active_session = bool(sid and sid in active_sessions_set and logout_ts is None)

        records.append({
            "srNo": start_sr_no + idx,
            "_id": str(doc["_id"]),
            "userId": str(uid) if uid else None,
            "userName": user_name,
            "email": doc.get("email") or "",
            "loginDate": local_login.strftime("%Y-%m-%d") if local_login else "—",
            "loginTime": local_login.strftime("%I:%M:%S %p") if local_login else "—",
            "logoutTime": local_logout.strftime("%Y-%m-%d %I:%M:%S %p") if local_logout else None,
            "logoutTimeShort": local_logout.strftime("%I:%M:%S %p") if local_logout else None,
            "createdAt": _format_iso(ts),
            "logoutAt": _format_iso(logout_ts),
            "isSessionActive": is_active_session,
            "ipAddress": doc.get("ipAddress") or "—",
            "userAgent": doc.get("userAgent") or "",
            "deviceInfo": {
                "browser": browser,
                "os": os_name,
                "device": device,
            },
            "browserDevice": f"{browser} / {os_name} ({device})",
            "status": doc.get("status", "SUCCESS"),
            "failureReason": doc.get("failureReason") or None,
        })
    return records


async def get_login_activity_records(
    db,
    *,
    query: Dict[str, Any],
    sort_order: str = "latest",
    page: int = 1,
    limit: int = 15,
    tz_offset: int = 0,
) -> Dict[str, Any]:
    """Returns paginated, filtered, sorted login activity records."""
    sort_dir = -1 if sort_order != "oldest" else 1
    safe_page = max(1, page)
    safe_limit = max(1, min(100, limit))
    skip = (safe_page - 1) * safe_limit

    total = await db.login_activity.count_documents(query)
    total_pages = max(1, (total + safe_limit - 1) // safe_limit)
    if safe_page > total_pages:
        safe_page = total_pages
        skip = (safe_page - 1) * safe_limit

    cursor = (
        db.login_activity.find(query)
        .sort("createdAt", sort_dir)
        .skip(skip)
        .limit(safe_limit)
    )
    docs = [doc async for doc in cursor]
    records = await _enrich_records(db, docs, start_sr_no=skip + 1, tz_offset=tz_offset)

    return {
        "records": records,
        "total": total,
        "page": safe_page,
        "limit": safe_limit,
        "totalPages": total_pages,
    }


async def get_all_login_activity_records(
    db,
    *,
    query: Dict[str, Any],
    sort_order: str = "latest",
    tz_offset: int = 0,
    max_rows: int = 5000,
) -> List[Dict[str, Any]]:
    """Fetches full matching login activity records for CSV/PDF export."""
    sort_dir = -1 if sort_order != "oldest" else 1
    cursor = db.login_activity.find(query).sort("createdAt", sort_dir).limit(max_rows)
    docs = [doc async for doc in cursor]
    return await _enrich_records(db, docs, start_sr_no=1, tz_offset=tz_offset)


async def get_login_analytics(
    db,
    *,
    query: Dict[str, Any],
    tz_offset: int = 0,
) -> Dict[str, Any]:
    """
    Aggregates daily, weekly, monthly login stats, success vs failure breakdown,
    failure reasons, and most active users from real MongoDB records.
    """
    offset = validate_tz_offset(tz_offset)
    now_utc = datetime.now(timezone.utc)
    local_now = now_utc - timedelta(minutes=offset)

    # Fetch matching activity docs (only safe projection fields)
    cursor = db.login_activity.find(
        query,
        {"userId": 1, "userName": 1, "email": 1, "status": 1, "failureReason": 1, "createdAt": 1},
    ).sort("createdAt", 1)
    docs = [d async for d in cursor]

    # Build continuous date buckets for Daily (last 14 days), Weekly (last 8 weeks), Monthly (last 6 months)
    daily_buckets: Dict[str, Dict[str, Any]] = {}
    for i in range(13, -1, -1):
        day_dt = (local_now - timedelta(days=i)).date()
        key = day_dt.strftime("%Y-%m-%d")
        daily_buckets[key] = {
            "date": key,
            "label": day_dt.strftime("%b %d"),
            "total": 0,
            "success": 0,
            "failed": 0,
        }

    # Weekly buckets (8 weeks, Monday start)
    current_monday = local_now.date() - timedelta(days=local_now.date().weekday())
    weekly_buckets: Dict[str, Dict[str, Any]] = {}
    for i in range(7, -1, -1):
        wk_start = current_monday - timedelta(days=i * 7)
        key = wk_start.strftime("%Y-%m-%d")
        weekly_buckets[key] = {
            "week": key,
            "label": f"Wk {wk_start.strftime('%b %d')}",
            "total": 0,
            "success": 0,
            "failed": 0,
        }

    # Monthly buckets (last 6 months)
    monthly_buckets: Dict[str, Dict[str, Any]] = {}
    yr, mo = local_now.year, local_now.month
    month_keys: List[Tuple[int, int]] = []
    for _ in range(6):
        month_keys.append((yr, mo))
        mo -= 1
        if mo == 0:
            mo = 12
            yr -= 1
    for y, m in reversed(month_keys):
        key = f"{y:04d}-{m:02d}"
        lbl = datetime(y, m, 1).strftime("%b %Y")
        monthly_buckets[key] = {
            "month": key,
            "label": lbl,
            "total": 0,
            "success": 0,
            "failed": 0,
        }

    success_count = 0
    failed_count = 0
    failure_reasons_map: Dict[str, int] = {}
    user_stats_map: Dict[str, Dict[str, Any]] = {}

    for doc in docs:
        ts = doc.get("createdAt")
        if not ts:
            continue
        local_dt = _to_local_dt(ts, offset)
        status = (doc.get("status") or "SUCCESS").upper()
        is_success = status == "SUCCESS"

        if is_success:
            success_count += 1
        else:
            failed_count += 1
            reason = doc.get("failureReason") or "Unknown failure"
            failure_reasons_map[reason] = failure_reasons_map.get(reason, 0) + 1

        # Daily
        d_key = local_dt.strftime("%Y-%m-%d")
        if d_key not in daily_buckets and query.get("createdAt"):
            daily_buckets[d_key] = {
                "date": d_key,
                "label": local_dt.strftime("%b %d"),
                "total": 0,
                "success": 0,
                "failed": 0,
            }
        if d_key in daily_buckets:
            daily_buckets[d_key]["total"] += 1
            if is_success:
                daily_buckets[d_key]["success"] += 1
            else:
                daily_buckets[d_key]["failed"] += 1

        # Weekly
        wk_start = local_dt.date() - timedelta(days=local_dt.date().weekday())
        w_key = wk_start.strftime("%Y-%m-%d")
        if w_key in weekly_buckets:
            weekly_buckets[w_key]["total"] += 1
            if is_success:
                weekly_buckets[w_key]["success"] += 1
            else:
                weekly_buckets[w_key]["failed"] += 1

        # Monthly
        m_key = local_dt.strftime("%Y-%m")
        if m_key in monthly_buckets:
            monthly_buckets[m_key]["total"] += 1
            if is_success:
                monthly_buckets[m_key]["success"] += 1
            else:
                monthly_buckets[m_key]["failed"] += 1

        # Per-user activity aggregation
        uid = doc.get("userId")
        email = doc.get("email") or ""
        u_key = str(uid) if uid else f"email:{email}"
        if u_key not in user_stats_map:
            user_stats_map[u_key] = {
                "userId": str(uid) if uid else None,
                "userName": doc.get("userName") or "Unknown User",
                "email": email,
                "loginCount": 0,
                "failedCount": 0,
                "lastLoginAt": None,
            }
        if is_success:
            user_stats_map[u_key]["loginCount"] += 1
            user_stats_map[u_key]["lastLoginAt"] = ts
        else:
            user_stats_map[u_key]["failedCount"] += 1

    # Enrich most active users with latest names & active session state
    active_user_ids = set(
        str(uid)
        for uid in await db.sessions.distinct("userId", {"isActive": True, "userId": {"$ne": None}})
    )
    user_oids = [ObjectId(u["userId"]) for u in user_stats_map.values() if u.get("userId")]
    latest_names: Dict[str, str] = {}
    if user_oids:
        async for u in db.users.find({"_id": {"$in": user_oids}}, {"firstName": 1, "lastName": 1, "email": 1}):
            latest_names[str(u["_id"])] = f"{u.get('firstName', '')} {u.get('lastName', '')}".strip() or u.get("email", "")

    most_active_users = []
    for entry in user_stats_map.values():
        if entry["loginCount"] == 0:
            continue
        uid_str = entry["userId"]
        most_active_users.append({
            "userId": uid_str,
            "userName": latest_names.get(uid_str, entry["userName"]),
            "email": entry["email"],
            "loginCount": entry["loginCount"],
            "failedCount": entry["failedCount"],
            "lastLoginAt": _format_iso(entry["lastLoginAt"]),
            "lastLoginFormatted": (
                _to_local_dt(entry["lastLoginAt"], offset).strftime("%Y-%m-%d %I:%M %p")
                if entry["lastLoginAt"]
                else "—"
            ),
            "isCurrentlyActive": bool(uid_str and uid_str in active_user_ids),
        })

    most_active_users.sort(key=lambda x: (-x["loginCount"], x["userName"].lower()))
    most_active_users = most_active_users[:10]

    sorted_daily = [daily_buckets[k] for k in sorted(daily_buckets.keys())]
    sorted_weekly = [weekly_buckets[k] for k in sorted(weekly_buckets.keys())]
    sorted_monthly = [monthly_buckets[k] for k in sorted(monthly_buckets.keys())]

    failure_reasons = [
        {"reason": k, "count": v}
        for k, v in sorted(failure_reasons_map.items(), key=lambda item: -item[1])
    ]

    return {
        "dailyStats": sorted_daily,
        "weeklyStats": sorted_weekly,
        "monthlyStats": sorted_monthly,
        "statusDistribution": [
            {"name": "Successful", "status": "SUCCESS", "count": success_count},
            {"name": "Failed", "status": "FAILED", "count": failed_count},
        ],
        "mostActiveUsers": most_active_users,
        "failureReasons": failure_reasons,
    }


def _safe_csv_cell(val: Any) -> str:
    """Neutralizes spreadsheet formula injection in CSV cells."""
    text = "" if val is None else str(val)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def export_login_activity_csv(records: List[Dict[str, Any]]) -> str:
    """Serializes login activity records to CSV string."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Sr. No.",
        "User Name",
        "Email Address",
        "User ID",
        "Login Date",
        "Login Time",
        "Logout Time",
        "IP Address",
        "Browser / Device",
        "Login Status",
        "Failure Reason",
    ])
    for rec in records:
        logout_display = (
            rec["logoutTime"]
            if rec["logoutTime"]
            else ("Active Session" if rec["isSessionActive"] else "—")
        )
        writer.writerow([
            rec["srNo"],
            _safe_csv_cell(rec["userName"]),
            _safe_csv_cell(rec["email"]),
            _safe_csv_cell(rec["userId"] or "N/A"),
            _safe_csv_cell(rec["loginDate"]),
            _safe_csv_cell(rec["loginTime"]),
            _safe_csv_cell(logout_display),
            _safe_csv_cell(rec["ipAddress"]),
            _safe_csv_cell(rec["browserDevice"]),
            _safe_csv_cell(rec["status"]),
            _safe_csv_cell(rec["failureReason"] or "—"),
        ])
    return output.getvalue()
