import asyncio
from datetime import datetime, timedelta, timezone
import io
import re
from bson import ObjectId
import httpx
from pypdf import PdfReader
import pytest
from starlette.requests import Request

from main import app
from app.core.security import create_access_token, hash_password
from app.services import login_activity_service as svc


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction):
        def sort_key(d):
            val = d.get(field)
            if isinstance(val, datetime):
                if val.tzinfo is None:
                    return val.replace(tzinfo=timezone.utc)
                return val
            return str(val or "")

        self._docs.sort(key=sort_key, reverse=(direction == -1))
        return self

    def skip(self, n):
        self._docs = self._docs[n:]
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


def _match_query(doc, query):
    for k, v in query.items():
        if k == "$or":
            if not any(_match_query(doc, sub) for sub in v):
                return False
            continue
        val = doc.get(k)
        if isinstance(v, dict):
            if "$regex" in v:
                flags = re.IGNORECASE if "i" in v.get("$options", "") else 0
                if not re.search(v["$regex"], str(val or ""), flags):
                    return False
            if "$gte" in v:
                if val is None or val < v["$gte"]:
                    return False
            if "$lte" in v:
                if val is None or val > v["$lte"]:
                    return False
            if "$in" in v:
                if val not in v["$in"]:
                    return False
            if "$ne" in v:
                if val == v["$ne"]:
                    return False
        else:
            if val != v:
                return False
    return True


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    async def count_documents(self, query):
        return sum(1 for d in self.docs if _match_query(d, query))

    async def distinct(self, field, query=None):
        seen = []
        for d in self.docs:
            if query and not _match_query(d, query):
                continue
            val = d.get(field)
            if val not in seen:
                seen.append(val)
        return seen

    def find(self, query=None, projection=None):
        query = query or {}
        matched = [d for d in self.docs if _match_query(d, query)]
        return FakeCursor(matched)

    async def find_one(self, query=None, sort=None):
        query = query or {}
        matched = [d for d in self.docs if _match_query(d, query)]
        if sort and matched:
            field, direction = sort[0]
            matched.sort(
                key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc),
                reverse=(direction == -1),
            )
        return matched[0] if matched else None

    async def insert_one(self, doc):
        copy = dict(doc)
        copy.setdefault("_id", ObjectId())
        self.docs.append(copy)

        class Res:
            inserted_id = copy["_id"]

        return Res()

    async def insert_many(self, docs):
        for d in docs:
            await self.insert_one(d)

    async def update_many(self, query, update):
        matched = 0
        for d in self.docs:
            if _match_query(d, query):
                matched += 1
                for k, v in update.get("$set", {}).items():
                    d[k] = v

        class Res:
            matched_count = matched

        return Res()

    async def update_one(self, query, update):
        for d in self.docs:
            if _match_query(d, query):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                break


class FakeDB:
    def __init__(self):
        self.users = FakeCollection()
        self.sessions = FakeCollection()
        self.refreshtokens = FakeCollection()
        self.auditlogs = FakeCollection()
        self.securityalerts = FakeCollection()
        self.login_activity = FakeCollection()
        self.loginhistories = FakeCollection()


@pytest.fixture
def fake_db(monkeypatch):
    db = FakeDB()
    admin_id = ObjectId()
    user_id = ObjectId()
    sess_id = ObjectId()
    now = datetime.now(timezone.utc)

    db.users.docs = [
        {
            "_id": admin_id,
            "firstName": "Super",
            "lastName": "Admin",
            "email": "admin@secureauth.com",
            "password": hash_password("Admin@SecureAuth123"),
            "role": "Admin",
            "isVerified": True,
            "isBlocked": False,
        },
        {
            "_id": user_id,
            "firstName": "Alice",
            "lastName": "Cyber",
            "email": "alice@example.com",
            "password": hash_password("Alice@SecureAuth123"),
            "role": "User",
            "isVerified": True,
            "isBlocked": False,
        },
    ]
    db.sessions.docs = [
        {"_id": sess_id, "userId": user_id, "isActive": True, "createdAt": now},
    ]

    # Seed 55 real-shape activity records to verify multi-page PDF & pagination
    for i in range(55):
        is_ok = i % 4 != 0
        ts = now - timedelta(hours=i * 3)
        db.login_activity.docs.append({
            "_id": ObjectId(),
            "userId": user_id if is_ok or i % 2 == 0 else None,
            "userName": "Alice Cyber" if (is_ok or i % 2 == 0) else "Unknown User",
            "email": "alice@example.com" if (is_ok or i % 2 == 0) else "attacker@bad.test",
            "sessionId": sess_id if i == 1 else None,
            "ipAddress": f"10.0.0.{(i % 20) + 1}",
            "userAgent": "Mozilla/5.0 Chrome/124.0",
            "deviceInfo": {"browser": "Chrome", "os": "Windows", "device": "Desktop"},
            "status": "SUCCESS" if is_ok else "FAILED",
            "failureReason": None if is_ok else "Invalid credentials",
            "timestamp": ts,
            "createdAt": ts,
            "logoutAt": None if i == 1 else (ts + timedelta(minutes=25) if is_ok else None),
        })

    import app.api.deps as deps_mod
    import app.api.login_report as report_mod
    import app.api.auth as auth_mod

    monkeypatch.setattr(deps_mod, "get_database", lambda: db)
    monkeypatch.setattr(report_mod, "get_database", lambda: db)
    monkeypatch.setattr(auth_mod, "get_database", lambda: db)
    return db, admin_id, user_id


def test_filter_sanitization_and_validation():
    q = svc.build_login_activity_filter(search="alice+.*@example.com", status_filter="success")
    assert "$or" in q
    assert q["status"] == "SUCCESS"
    assert r"\+" in q["$or"][0]["userName"]["$regex"]

    with pytest.raises(Exception):
        svc.build_login_activity_filter(status_filter="HACKED")

    with pytest.raises(Exception):
        svc.build_login_activity_filter(user_id="not-an-objectid")

    with pytest.raises(Exception):
        svc.build_login_activity_filter(start_date="2026-12-10", end_date="2026-12-01")


def test_rbac_enforcement_on_report_endpoints(fake_db):
    _, admin_id, user_id = fake_db

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res_unauth = await client.get("/api/admin/login-report/summary")
            assert res_unauth.status_code == 401

            user_token = create_access_token(str(user_id), "User")
            res_user = await client.get(
                "/api/admin/login-report/summary",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            assert res_user.status_code == 403

            admin_token = create_access_token(str(admin_id), "Admin")
            res_admin = await client.get(
                "/api/admin/login-report/summary",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert res_admin.status_code == 200
            data = res_admin.json()["summary"]
            assert data["totalRegisteredUsers"] == 2
            assert data["currentlyActiveUsers"] == 1
            assert data["totalSuccessfulLogins"] + data["totalFailedLogins"] == 55

    asyncio.run(_run())


def test_records_analytics_csv_and_multipage_pdf(fake_db):
    _, admin_id, _ = fake_db

    async def _run():
        transport = httpx.ASGITransport(app=app)
        admin_token = create_access_token(str(admin_id), "Admin")
        headers = {"Authorization": f"Bearer {admin_token}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Records pagination & filter
            rec_res = await client.get(
                "/api/admin/login-report/records?page=2&limit=10&sort=latest",
                headers=headers,
            )
            assert rec_res.status_code == 200
            rec_json = rec_res.json()
            assert rec_json["total"] == 55
            assert rec_json["totalPages"] == 6
            assert len(rec_json["records"]) == 10
            assert rec_json["records"][0]["srNo"] == 11

            # Analytics
            ana_res = await client.get("/api/admin/login-report/analytics", headers=headers)
            assert ana_res.status_code == 200
            ana = ana_res.json()["analytics"]
            assert len(ana["dailyStats"]) >= 14
            assert len(ana["weeklyStats"]) == 8
            assert len(ana["monthlyStats"]) == 6
            assert len(ana["mostActiveUsers"]) >= 1

            # CSV Export
            csv_res = await client.get("/api/admin/login-report/export/csv", headers=headers)
            assert csv_res.status_code == 200
            assert "text/csv" in csv_res.headers["content-type"]
            assert "Sr. No.,User Name,Email Address" in csv_res.text

            # PDF Export (multi-page template verification with pypdf)
            pdf_res = await client.get("/api/admin/login-report/export/pdf", headers=headers)
            assert pdf_res.status_code == 200
            assert pdf_res.headers["content-type"] == "application/pdf"
            assert pdf_res.content.startswith(b"%PDF-")

            reader = PdfReader(io.BytesIO(pdf_res.content))
            assert len(reader.pages) >= 3  # 55 records > 12 => multi-page PDF
            page1_text = reader.pages[0].extract_text()
            page2_text = reader.pages[1].extract_text()
            last_text = reader.pages[-1].extract_text()
            assert "SECUREAUTH X" in page1_text
            assert "USER LOGIN RECORDS REPORT" in page1_text
            assert "1. Login Summary" in page1_text
            assert "2. Detailed User Login History" in page1_text
            # Table header repeated on page 2
            assert "Sr. No." in page2_text
            assert "Email Address" in page2_text
            assert "Failure Reason" in page2_text
            assert "3. Notes / Observations" in last_text
            assert "Page 1 of" in page1_text
            # Ensure no password hashes or tokens leaked
            full_text = "\n".join(p.extract_text() for p in reader.pages)
            assert "$2b$" not in full_text
            assert "Admin@SecureAuth123" not in full_text

    asyncio.run(_run())


def test_login_and_logout_recording_without_sensitive_fields(fake_db):
    db, _, user_id = fake_db

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_res = await client.get("/api/auth/csrf-token")
            csrf = csrf_res.json()["csrfToken"]

            # Failed login
            fail_res = await client.post(
                "/api/auth/login",
                json={"email": "alice@example.com", "password": "WrongPassword123"},
                headers={"x-csrf-token": csrf},
                cookies={"csrf-token": csrf},
            )
            assert fail_res.status_code == 401

            # Successful login
            ok_res = await client.post(
                "/api/auth/login",
                json={"email": "alice@example.com", "password": "Alice@SecureAuth123"},
                headers={"x-csrf-token": csrf},
                cookies={"csrf-token": csrf},
            )
            assert ok_res.status_code == 200
            access_token = ok_res.json()["accessToken"]

            latest_success = [d for d in db.login_activity.docs if d["status"] == "SUCCESS"][-1]
            assert latest_success["logoutAt"] is None
            for forbidden in ("password", "otp", "otpHash", "accessToken", "refreshToken", "sessionToken"):
                assert forbidden not in latest_success

            # Logout updates logoutAt
            out_res = await client.post(
                "/api/auth/logout",
                headers={"Authorization": f"Bearer {access_token}"},
                cookies=ok_res.cookies,
            )
            assert out_res.status_code == 200
            assert latest_success["logoutAt"] is not None

    asyncio.run(_run())
