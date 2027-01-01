import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError

from app import config
from app.modules import audit, auth

from app.modules.batch import recover_lost, requeue_stranded
from app.modules.batch import router as batch_router
from app.modules.client_api import router as client_api_router
from app.modules.export import router as export_router
from app.modules.housekeeping import router as housekeeping_router
from app.modules.ingestion import router as ingestion_router
from app.modules.output_compiler import router as output_router
from app.modules.pipeline import router as pipeline_router
from app.modules.review_groups import router as review_groups_router
from app.modules.review_queue import router as review_router
from app.modules.template_store import router as template_router
from app.runtime import configure_logging, configure_tesseract

configure_tesseract()
configure_logging()

if config.INTEGRATION_API_ENABLED and not config.AUTH_ENABLED:
    logging.getLogger(__name__).warning("INTEGRATION_API_ENABLED=1 with AUTH_DISABLED=1: /api/v1 is open to anyone who can reach this server")
if not config.AUTH_ENABLED:
    logging.getLogger(__name__).warning("AUTH_DISABLED=1: every endpoint is open to anyone who can reach this server")

# Every route passes auth.authorise; the generated API pages describe the whole surface, so they exist only with authentication off.
_docs = {} if not config.AUTH_ENABLED else {"docs_url": None, "redoc_url": None, "openapi_url": None}


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # A previous API process may have died between committing a document and queueing it; queue those now.
    # Never blocks start-up: with Redis down they stay "queued" and the next start (or a keyed retry) queues them.
    try:
        requeue_stranded()
        recover_lost()  # documents whose worker died on their last attempt
    except RedisError as exc:
        logging.getLogger(__name__).warning("could not check for stranded documents at start-up: %s", exc)
    yield


app = FastAPI(title="IDP Pipeline", dependencies=[Depends(auth.authorise)], lifespan=_lifespan, **_docs)


@app.middleware("http")
async def refuse_anonymous_writes(request: Request, call_next):
    """An upload with no credentials at all is refused before its body is read."""
    if config.AUTH_ENABLED and request.method in auth.UNSAFE_METHODS and request.url.path != "/auth/login" and not auth.has_credentials(request):
        return JSONResponse({"detail": "Sign in, or send a valid API key."}, status_code=401)
    return await call_next(request)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(audit.router)

app.include_router(ingestion_router)
app.include_router(template_router)
app.include_router(output_router)
app.include_router(housekeeping_router)
app.include_router(review_groups_router)  # /review/groups must be registered before anything reads it as /review/{id}
app.include_router(review_router)
app.include_router(pipeline_router)
app.include_router(batch_router)
app.include_router(export_router)
app.include_router(client_api_router)
