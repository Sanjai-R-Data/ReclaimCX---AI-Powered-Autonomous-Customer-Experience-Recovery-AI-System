import logging

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.auth import router as auth_router
from backend.app.api.customer import router as customer_router
from backend.app.api.staff import router as staff_router
from backend.app.config import settings
from backend.app.db import check_db_connection

logger = logging.getLogger(__name__)

ALLOWED_CORS_ORIGINS = ["http://localhost:5173"]

app = FastAPI(title="Autonomous Customer Experience Recovery", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_CORS_ORIGINS,
    allow_credentials=False,  # Bearer JWT in Authorization header (no cookies)
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(auth_router)
app.include_router(customer_router)
app.include_router(staff_router)


@app.get("/health")
async def health() -> dict:
    db_ok, db_detail = check_db_connection()

    ollama_ok = False
    ollama_detail = ""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{settings.ollama_base_url}/api/tags")
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            ollama_ok = settings.ollama_model in models
            ollama_detail = (
                f"model {settings.ollama_model} available"
                if ollama_ok
                else f"model {settings.ollama_model} missing (found: {models})"
            )
    except Exception as exc:
        logger.warning("Ollama health check failed (error_type=%s)", type(exc).__name__)
        ollama_detail = "Ollama connection failed."

    return {
        "status": "ok" if (db_ok and ollama_ok) else "degraded",
        "database": {"ok": db_ok, "detail": db_detail},
        "ollama": {
            "ok": ollama_ok,
            "model": settings.ollama_model,
            "think": settings.ollama_think,
            "num_ctx": settings.ollama_num_ctx,
            "detail": ollama_detail,
        },
    }
