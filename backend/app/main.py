from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.threads import router as threads_router
from .settings import settings
from .store.repo import init_db, store


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield
    await store.close()


app = FastAPI(title="AI Chat", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(threads_router)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "model": settings.agent_model}
