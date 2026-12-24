from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from threadcast import ThreadHub, threads_router

from .agent import agent
from .settings import settings
from .store.sqlite_store import SqliteConversationStore

store = SqliteConversationStore(settings.database_url)
hub = ThreadHub(agent, store, max_queue=settings.subscriber_max_queue)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await store.init()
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
app.include_router(threads_router(hub, ping_seconds=settings.sse_ping_seconds), prefix="/api/threads")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "model": settings.agent_model}
