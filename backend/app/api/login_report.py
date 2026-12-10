from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import require_admin
from app.core.database import get_database
from app.services.login_activity_service import (
    build_login_activity_filter,
    export_login_activity_csv,
    get_all_login_activity_records,
    get_login_activity_records,
    get_login_analytics,
    get_login_report_summary,
)
from app.services.pdf_report_service import generate_login_activity_pdf

router = APIRouter(
    prefix="/api/admin/login-report",
    tags=["Admin Login Reports"],
    dependencies=[Depends(require_admin)],
)


@router.get("/summary")
async def login_report_summary(
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[str] = Query(None),
    userId: Optional[str] = Query(None),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    tzOffset: int = Query(0, ge=-840, le=840),
):
    """
    Returns Admin KPI cards:
    - Total Registered Users
    - Total Successful Logins
    - Total Failed Login Attempts
    - Unique Users Who Logged In
    - Currently Active Users
    - Today's Login Count
    Plus filtered totals and safe user list for dropdown filtering.
    """
    db = get_database()
    query = build_login_activity_filter(
        search=search,
        status_filter=status,
        user_id=userId,
        start_date=startDate,
        end_date=endDate,
        tz_offset=tzOffset,
    )
    summary = await get_login_report_summary(db, tz_offset=tzOffset, query=query)
    return {"success": True, "summary": summary}


@router.get("/records")
async def login_report_records(
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[str] = Query(None),
    userId: Optional[str] = Query(None),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    sort: str = Query("latest", pattern="^(latest|oldest)$"),
    page: int = Query(1, ge=1),
    limit: int = Query(15, ge=1, le=100),
    tzOffset: int = Query(0, ge=-840, le=840),
):
    """Returns paginated, searchable, filterable, sortable login activity records."""
    db = get_database()
    query = build_login_activity_filter(
        search=search,
        status_filter=status,
        user_id=userId,
        start_date=startDate,
        end_date=endDate,
        tz_offset=tzOffset,
    )
    data = await get_login_activity_records(
        db,
        query=query,
        sort_order=sort,
        page=page,
        limit=limit,
        tz_offset=tzOffset,
    )
    return {"success": True, **data}


@router.get("/analytics")
async def login_report_analytics(
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[str] = Query(None),
    userId: Optional[str] = Query(None),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    tzOffset: int = Query(0, ge=-840, le=840),
):
    """Returns daily, weekly, monthly statistics, success vs failure breakdown, and most active users."""
    db = get_database()
    query = build_login_activity_filter(
        search=search,
        status_filter=status,
        user_id=userId,
        start_date=startDate,
        end_date=endDate,
        tz_offset=tzOffset,
    )
    analytics = await get_login_analytics(db, query=query, tz_offset=tzOffset)
    return {"success": True, "analytics": analytics}


@router.get("/export/csv")
async def export_login_report_csv(
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[str] = Query(None),
    userId: Optional[str] = Query(None),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    sort: str = Query("latest", pattern="^(latest|oldest)$"),
    tzOffset: int = Query(0, ge=-840, le=840),
):
    """Exports filtered login activity records as a downloadable CSV file."""
    db = get_database()
    query = build_login_activity_filter(
        search=search,
        status_filter=status,
        user_id=userId,
        start_date=startDate,
        end_date=endDate,
        tz_offset=tzOffset,
    )
    records = await get_all_login_activity_records(
        db,
        query=query,
        sort_order=sort,
        tz_offset=tzOffset,
    )
    csv_content = export_login_activity_csv(records)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"SecureAuthX_Login_Activity_{stamp}.csv"

    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/export/pdf")
async def export_login_report_pdf(
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[str] = Query(None),
    userId: Optional[str] = Query(None),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    sort: str = Query("latest", pattern="^(latest|oldest)$"),
    tzOffset: int = Query(0, ge=-840, le=840),
    admin_user: dict = Depends(require_admin),
):
    """Generates and downloads a multi-page cybersecurity PDF report from real MongoDB data."""
    db = get_database()
    query = build_login_activity_filter(
        search=search,
        status_filter=status,
        user_id=userId,
        start_date=startDate,
        end_date=endDate,
        tz_offset=tzOffset,
    )
    summary = await get_login_report_summary(db, tz_offset=tzOffset, query=query)
    analytics = await get_login_analytics(db, query=query, tz_offset=tzOffset)
    records = await get_all_login_activity_records(
        db,
        query=query,
        sort_order=sort,
        tz_offset=tzOffset,
    )

    pdf_bytes = generate_login_activity_pdf(
        summary=summary,
        analytics=analytics,
        records=records,
        admin_user=admin_user,
        filters_meta={
            "startDate": startDate,
            "endDate": endDate,
            "status": status,
            "search": search,
        },
        tz_offset=tzOffset,
    )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"SecureAuthX_Login_Activity_Report_{stamp}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
