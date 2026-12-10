import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings
from app.core.database import connect_to_mongo, close_mongo_connection
from app.api import auth, users, admin, login_report

# Lifespan handles database connection at startup and shutdown
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Connect to MongoDB when server starts
    print(f"Connecting to MongoDB for {settings.PROJECT_NAME}...")
    await connect_to_mongo()
    yield
    # Disconnect from MongoDB when server stops
    print("Shutting down and disconnecting database...")
    await close_mongo_connection()

# Initialize FastAPI application
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Authentication and Identity Management Backend API",
    lifespan=lifespan
)

# Allow React frontend to communicate with this backend
origins = [
    settings.CLIENT_URL,
    "http://localhost:5173",
    "http://127.0.0.1:5173"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Basic security headers middleware
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

app.add_middleware(SecurityHeadersMiddleware)

# Register route modules
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(admin.router)
app.include_router(login_report.router)

# Basic health check endpoints
@app.get("/")
async def root():
    return {
        "status": "online",
        "app": settings.PROJECT_NAME,
        "version": settings.VERSION
    }

@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "service": "Backend API"}

if __name__ == "__main__":
    import uvicorn
    # Run development server on configured port
    uvicorn.run("main:app", host="0.0.0.0", port=settings.PORT, reload=True)
