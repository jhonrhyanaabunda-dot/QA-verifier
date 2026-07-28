"""API v1 router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.routes import admin, auth, clients, reports, verification

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(clients.router)
api_router.include_router(verification.router)
api_router.include_router(reports.router)
api_router.include_router(admin.router)
