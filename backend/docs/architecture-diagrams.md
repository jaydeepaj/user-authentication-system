# SecureAuth X — Architecture Diagrams

The following diagrams illustrate the core architectural and structural components of the SecureAuth X platform.

---

## 1. System Architecture Diagram
High-level overview of the stack: React frontend, FastAPI backend, MongoDB database.

```mermaid
graph TD
    Client[Web Browser Client] -->|HTTPS| Nginx[Nginx Reverse Proxy]
    Nginx -->|Proxy /api| API[Python FastAPI Backend :5000]
    Nginx -->|Serve Static| React[React + Vite Frontend :3000]
    API -->|Motor async driver| DB[(MongoDB :27017)]
    API -->|SMTP via smtplib| Email[Email Server / SMTP]

    subgraph Frontend
    React
    end

    subgraph Backend Services
    API
    DB
    end
```

---

## 2. Authentication Flow (Sequence Diagram)
Demonstrates the secure login process with MFA and JWT issuance.

```mermaid
sequenceDiagram
    actor User
    participant Frontend as React Client
    participant Backend as FastAPI Backend
    participant DB as MongoDB

    User->>Frontend: Submit Email & Password
    Frontend->>Backend: POST /api/auth/login + CSRF Header
    Backend->>DB: Find user by email (Motor async)
    DB-->>Backend: Return user document
    Backend->>Backend: Verify bcrypt hash

    alt Invalid Credentials
        Backend-->>Frontend: 401 Unauthorized
        Frontend-->>User: Show error message
    else 5 Failed Attempts
        Backend->>DB: Set lockUntil = now + 30 min
        Backend-->>Frontend: 423 Account Locked
    else Valid Credentials
        alt MFA Enabled
            Backend-->>Frontend: 200 { requiresMfa: true, userId }
            Frontend-->>User: Prompt for TOTP code
            User->>Frontend: Enter TOTP
            Frontend->>Backend: POST /api/auth/mfa/verify-login
            Backend->>DB: Validate TOTP against stored secret
        end

        Backend->>Backend: Sign Access JWT (15min) + Refresh Token (7d)
        Backend->>DB: Save session + refresh token hash
        Backend-->>Frontend: 200 Access JWT in body | Refresh JWT in HttpOnly Cookie
        Frontend-->>User: Redirect to Dashboard
    end
```

---

## 3. Entity-Relationship (ER) Diagram
MongoDB collections and their conceptual relationships.

```mermaid
erDiagram
    USER ||--o{ SESSION : has
    USER ||--o{ OTP : generates
    USER ||--o{ SECURITY_ALERT : triggers
    USER ||--o{ AUDIT_LOG : performs
    USER ||--o{ LOGIN_HISTORY : records
    SESSION ||--o{ REFRESH_TOKEN : owns

    USER {
        ObjectId _id PK
        String email UK
        String passwordHash
        String firstName
        String lastName
        String role
        Boolean isVerified
        Boolean isBlocked
        Boolean mfaEnabled
        String mfaSecret
        int loginAttempts
        DateTime lockUntil
        DateTime createdAt
    }

    SESSION {
        ObjectId _id PK
        ObjectId userId FK
        String ipAddress
        String userAgent
        Object deviceInfo
        Boolean isActive
        DateTime createdAt
        DateTime lastActiveAt
    }

    REFRESH_TOKEN {
        ObjectId _id PK
        ObjectId sessionId FK
        String tokenHash
        Boolean isUsed
        Boolean isRevoked
        DateTime expiresAt
    }

    OTP {
        ObjectId _id PK
        ObjectId userId FK
        String code
        String type
        DateTime expiresAt
    }

    SECURITY_ALERT {
        ObjectId _id PK
        ObjectId userId FK
        String type
        String severity
        String message
        Boolean isResolved
        DateTime createdAt
    }

    AUDIT_LOG {
        ObjectId _id PK
        ObjectId userId FK
        String action
        String ipAddress
        DateTime timestamp
    }
```

---

## 4. Use Case Diagram
Core interactions available to Users and Admins.

```mermaid
graph LR
    User((User))
    Admin((Admin))

    User --> UC1[Register & Verify Email]
    User --> UC2[Login with MFA]
    User --> UC3[Manage 2FA Setup]
    User --> UC4[Update Profile]
    User --> UC5[View Login History]
    User --> UC6[Terminate Sessions]
    User --> UC7[Change Password]
    User --> UC8[View Security Alerts]

    Admin --> UC9[View Platform Stats Dashboard]
    Admin --> UC10[Manage Users Block/Delete/Role]
    Admin --> UC11[Resolve Security Alerts]
    Admin --> UC12[View Global Audit Logs]
    Admin --> UC13[Terminate Any Session]

    Admin -.extends.-> User
```

---

## 5. Deployment Diagram
Docker Compose orchestration for local and production environments.

```mermaid
graph TD
    subgraph DockerHost["Docker Host (Ubuntu / Cloud VM)"]
        subgraph Network["secureauth-network (bridge)"]
            Frontend[secureauth-frontend\nNginx serves React build\nPort 80]
            Backend[secureauth-backend\nFastAPI via Uvicorn\nPort 5000]
            Mongo[(secureauth-mongodb\nMongoDB\nPort 27017)]
            Volume[mongodb_data\npersistent volume]
        end
    end

    Internet((Internet)) -->|HTTP :80| Frontend
    Frontend -->|Proxy /api| Backend
    Backend -->|Motor async| Mongo
    Mongo --- Volume
```

---

## 6. Backend Module Structure
How the FastAPI backend is organized.

```mermaid
graph TD
    main.py --> App[FastAPI app instance]
    App --> APIRouter

    APIRouter --> auth[app/api/auth.py\nRegister, Login, MFA, Refresh, Logout\nPassword Reset, Email Verify]
    APIRouter --> users[app/api/users.py\nProfile, Password, MFA Setup\nSessions, History, Alerts]
    APIRouter --> admin[app/api/admin.py\nStats, User Mgmt\nAlerts, Audit Logs]

    auth --> deps[app/api/deps.py\nget_current_user\nrequire_admin\nget_db]
    users --> deps
    admin --> deps

    deps --> core[app/core/]
    core --> database[database.py\nMotor MongoDB client\nasync connection]
    core --> security[security.py\nPyJWT sign/verify\nbcrypt hash/verify\nCSRF token gen]
```
