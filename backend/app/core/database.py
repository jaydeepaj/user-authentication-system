from motor.motor_asyncio import AsyncIOMotorClient
from app.core.config import settings

# Global database client holder
class Database:
    client: AsyncIOMotorClient = None
    db = None

db_instance = Database()

async def connect_to_mongo():
    """Initializes async connection to MongoDB and creates needed indexes."""
    db_instance.client = AsyncIOMotorClient(settings.MONGODB_URI)
    db_name = settings.MONGODB_URI.split("/")[-1].split("?")[0] or "secureauth-x"
    db_instance.db = db_instance.client[db_name]
    print(f"Connected to MongoDB database: {db_name}")

    # Helper to create indexes safely without failing if they already exist
    async def create_index_safely(collection, keys, **kwargs):
        try:
            await collection.create_index(keys, **kwargs)
        except Exception:
            pass

    # Unique index on email so duplicate registrations are rejected at DB level
    await create_index_safely(db_instance.db.users, [("email", 1)], unique=True)
    # Session indexes for fast lookup by user and active status
    await create_index_safely(db_instance.db.sessions, [("userId", 1)])
    await create_index_safely(db_instance.db.sessions, [("isActive", 1)])
    # Refresh token hash index
    await create_index_safely(db_instance.db.refreshtokens, [("tokenHash", 1)], unique=True)
    # Automatic TTL index for OTP expiration
    await create_index_safely(db_instance.db.otps, [("expiresAt", 1)], expireAfterSeconds=0)
    # Alert and audit indexes
    await create_index_safely(db_instance.db.securityalerts, [("userId", 1), ("severity", 1), ("isResolved", 1)])
    await create_index_safely(db_instance.db.auditlogs, [("userId", 1), ("action", 1)])
    # Login activity indexes for fast filtering, sorting, and analytics
    await create_index_safely(db_instance.db.login_activity, [("createdAt", -1)])
    await create_index_safely(db_instance.db.login_activity, [("userId", 1), ("createdAt", -1)])
    await create_index_safely(db_instance.db.login_activity, [("email", 1), ("createdAt", -1)])
    await create_index_safely(db_instance.db.login_activity, [("status", 1), ("createdAt", -1)])
    await create_index_safely(db_instance.db.login_activity, [("sessionId", 1)])

    from app.services.login_activity_service import sync_legacy_login_history_if_empty
    await sync_legacy_login_history_if_empty(db_instance.db)

async def close_mongo_connection():
    """Closes MongoDB connection on server shutdown."""
    if db_instance.client:
        db_instance.client.close()
        print("Closed MongoDB connection.")

def get_database():
    """Provides active MongoDB database instance to route handlers."""
    return db_instance.db
