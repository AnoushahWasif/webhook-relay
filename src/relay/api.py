import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from relay.accounts import find_account
from relay.db import make_engine
from relay.events import MAX_DEPTH, KeyReused, accept, to_json, too_deep
from relay.limits import BodyLimit
from relay.settings import Settings
from relay.tables import Delivery, Endpoint, Event

log = logging.getLogger("relay.api")


def _session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


Db = Annotated[Session, Depends(_session)]
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def _account(session: Db, credentials: Bearer) -> UUID:
    account_id = find_account(session, credentials.credentials) if credentials else None
    if account_id is None:
        raise HTTPException(401, "Missing or unknown API key", {"WWW-Authenticate": "Bearer"})
    return account_id


AccountId = Annotated[UUID, Depends(_account)]


def _is_json(data: dict[str, Any]) -> dict[str, Any]:
    if too_deep(data):
        raise ValueError(f"must not be nested more than {MAX_DEPTH} deep")
    try:
        to_json(data)
    except ValueError:  # NaN and Infinity
        raise ValueError("must be plain JSON") from None
    return data


def _no_login(url: HttpUrl) -> HttpUrl:
    if url.username or url.password:
        raise ValueError("must not contain a username or password")
    return url


class NewEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern=r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$", max_length=128)
    data: Annotated[dict[str, Any], AfterValidator(_is_json)]


class NewEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Annotated[HttpUrl, AfterValidator(_no_login)]


class EventAccepted(BaseModel):
    id: UUID


class DeliveryOut(BaseModel):
    endpoint_id: UUID
    status: str
    attempts: int


class EventOut(BaseModel):
    id: UUID
    type: str
    created_at: datetime
    deliveries: list[DeliveryOut]


class EndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    active: bool


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = make_engine(settings.database_url.get_secret_value())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="webhook-relay", lifespan=lifespan)
    app.state.engine = engine
    app.add_middleware(BodyLimit, max_bytes=settings.max_event_bytes)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # The default answer repeats the input, which can be customer data, or NaN that JSON
        # can't hold.
        problems = [{"where": e["loc"], "problem": e["msg"]} for e in error.errors()]
        return JSONResponse({"detail": problems}, 422)

    @app.exception_handler(DBAPIError)
    @app.exception_handler(PoolTimeout)
    async def database_trouble(request: Request, error: SQLAlchemyError) -> JSONResponse:
        unreachable = isinstance(error, PoolTimeout) or (
            isinstance(error, DBAPIError)
            and (error.connection_invalidated or type(error).__name__ == "OperationalError")
        )
        if not unreachable:
            raise error
        # Not the message: it can hold the statement and its values.
        log.error("database unreachable: %s", type(error).__name__)
        return JSONResponse(
            {"detail": "The database can't be reached. Retry with the same Idempotency-Key."},
            503,
            {"Retry-After": "5"},
        )

    @app.get("/health")
    def health(session: Db) -> dict[str, str]:
        session.execute(select(1))
        return {"status": "ok"}

    @app.post("/v1/endpoints", status_code=201)
    def add_endpoint(session: Db, account_id: AccountId, new: NewEndpoint) -> EndpointOut:
        endpoint = Endpoint(account_id=account_id, url=str(new.url))
        session.add(endpoint)
        session.commit()
        return EndpointOut.model_validate(endpoint)

    @app.get("/v1/endpoints")
    def list_endpoints(session: Db, account_id: AccountId) -> list[EndpointOut]:
        rows = session.scalars(
            select(Endpoint)
            .where(Endpoint.account_id == account_id)
            .order_by(Endpoint.created_at, Endpoint.id)
        )
        return [EndpointOut.model_validate(row) for row in rows]

    @app.post("/v1/events", status_code=202)
    def send_event(
        session: Db,
        account_id: AccountId,
        new: NewEvent,
        response: Response,
        idempotency_key: Annotated[str, Header(pattern=r"^[\x21-\x7e]+$", max_length=255)],
    ) -> EventAccepted:
        try:
            accepted = accept(session, account_id, idempotency_key, new.type, new.data)
        except KeyReused:
            raise HTTPException(
                409, "This Idempotency-Key was already used for a different event"
            ) from None
        session.commit()  # nothing may say "accepted" before this line
        if accepted.replayed:
            response.headers["Idempotent-Replayed"] = "true"
        return EventAccepted(id=accepted.event_id)

    @app.get("/v1/events/{event_id}")
    def show_event(session: Db, account_id: AccountId, event_id: UUID) -> EventOut:
        event = session.scalar(
            select(Event).where(Event.id == event_id, Event.account_id == account_id)
        )
        if event is None:
            raise HTTPException(404, "No such event")
        deliveries = session.scalars(
            select(Delivery)
            .where(Delivery.event_id == event_id)
            .order_by(Delivery.created_at, Delivery.id)
        )
        return EventOut(
            id=event.id,
            type=event.type,
            created_at=event.created_at,
            deliveries=[
                DeliveryOut(endpoint_id=d.endpoint_id, status=d.status, attempts=d.attempts)
                for d in deliveries
            ],
        )

    return app
