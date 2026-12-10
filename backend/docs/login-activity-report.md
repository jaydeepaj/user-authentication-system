# SecureAuth X — User Login Activity & Analytics Report Documentation

## 1. MongoDB Schema (`login_activity` Collection)

Every successful and failed login attempt is recorded in the `login_activity` collection without storing any passwords, OTPs, MFA secrets, or authentication tokens.

```json
{
  "_id": "ObjectId",
  "userId": "ObjectId | null",
  "userName": "String",
  "email": "String",
  "sessionId": "ObjectId | null",
  "ipAddress": "String",
  "userAgent": "String",
  "deviceInfo": {
    "browser": "String",
    "os": "String",
    "device": "String"
  },
  "status": "SUCCESS | FAILED",
  "failureReason": "String | null",
  "timestamp": "ISODate (UTC)",
  "createdAt": "ISODate (UTC)",
  "logoutAt": "ISODate (UTC) | null"
}
```

### Indexes Created at Startup
- `{ "createdAt": -1 }`
- `{ "userId": 1, "createdAt": -1 }`
- `{ "email": 1, "createdAt": -1 }`
- `{ "status": 1, "createdAt": -1 }`
- `{ "sessionId": 1 }`

---

## 2. Admin Report API Endpoints

All endpoints below require `Authorization: Bearer <admin_jwt>` and enforce `Admin` role authorization via `require_admin`.

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/admin/login-report/summary` | Returns the 6 KPI metrics (`totalRegisteredUsers`, `totalSuccessfulLogins`, `totalFailedLogins`, `uniqueUsersLoggedIn`, `currentlyActiveUsers`, `todaysLoginCount`), filtered counts, and user dropdown options. |
| `GET` | `/api/admin/login-report/records` | Returns paginated login history (`search`, `status`, `userId`, `startDate`, `endDate`, `sort=latest\|oldest`, `page`, `limit`, `tzOffset`). |
| `GET` | `/api/admin/login-report/analytics` | Returns `dailyStats`, `weeklyStats`, `monthlyStats`, `statusDistribution`, `mostActiveUsers`, and `failureReasons`. |
| `GET` | `/api/admin/login-report/export/csv` | Downloads filtered login activity records as a CSV file. |
| `GET` | `/api/admin/login-report/export/pdf` | Generates and downloads a multi-page cybersecurity PDF report with KPIs, ReportLab vector charts, statistics, and full login table. |

---

## 3. Setup & Run Instructions

### Backend
```bash
cd backend
pip install -r requirements.txt
python server.py
```

### Frontend
```bash
cd frontend
npm install
npm run dev
```

Sign in as an Admin user (e.g., seeded via `python seed.py` inside `backend/`) and open **Login Activity Report** in the Administration sidebar (`/admin/login-report`).
