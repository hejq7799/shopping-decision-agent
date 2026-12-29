"""Standalone shopping application; configuration is read from local environment."""
import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from shopping.router import router


def create_app() -> FastAPI:
    app = FastAPI(title="购物决策 Agent")
    origins = os.getenv("CORS_ALLOW_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    app.add_middleware(CORSMiddleware,
                       allow_origins=[x.strip() for x in origins.split(",") if x.strip()],
                       allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
    app.include_router(router)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "shopping-decision-agent"}

    return app


app = create_app()
