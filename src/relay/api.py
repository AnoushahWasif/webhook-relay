import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from ipaddress import ip_address
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl
from sqlalchemy import Row, Select, func, literal, select, tuple_
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from relay.accounts import find_account
from relay.addresses import Network, may_reach
from relay.db import make_engine
from relay.deliveries import resend
from relay.events import MAX_DEPTH, KeyReused, accept, to_json, too_deep
from relay.limits import BodyLimit, RequestLimit
from relay.page import FOLDER, NotStored, Page
from relay.settings import Settings
from relay.signing import lock, new_secret
from relay.tables import Account, Attempt, Delivery, Endpoint, Event

log = logging.getLogger("relay.api")


def _session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


Db = Annotated[Session, Depends(_session)]
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def _account(request: Request, session: Db, credentials: Bearer) -> UUID:
    account_id = find_account(session, credentials.credentials) if credentials else None
    if account_id is None:
        raise HTTPException(401, "Missing or unknown API key", {"WWW-Authenticate": "Bearer"})
    if seconds := request.app.state.requests.wait(account_id):
        raise HTTPException(429, "Too many requests", {"Retry-After": str(seconds)})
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


def _refuse_internal(url: HttpUrl, allowed: Sequence[Network]) -> None:
    """Only a quick answer for an address typed as numbers. Names are checked at every send, because
    what they point to can change."""
    try:
        address = ip_address((url.host or "").strip("[]"))
    except ValueError:
        return
    if not may_reach(address, allowed):
        problem = {"where": ["body", "url"], "problem": "must be a public address"}
        raise HTTPException(422, [problem])


def _own_endpoint(session: Session, account_id: UUID, endpoint_id: UUID) -> Endpoint:
    endpoint = session.scalar(
        select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.account_id == account_id)
    )
    if endpoint is None:
        raise HTTPException(404, "No such endpoint")
    return endpoint


def _room_for_an_endpoint(session: Session, account_id: UUID, most: int) -> None:
    # The lock makes two requests at once count one after the other. Events still get in: saving
    # one only needs the account to stay.
    session.scalar(
        select(Account.id).where(Account.id == account_id).with_for_update(key_share=True)
    )
    active = session.scalar(
        select(func.count()).where(Endpoint.account_id == account_id, Endpoint.active)
    )
    if active is None or active >= most:
        raise HTTPException(409, f"No more than {most} endpoints can be on. Turn one off first")


def _own_delivery(session: Session, account_id: UUID, delivery_id: UUID) -> Delivery:
    delivery = session.scalar(
        select(Delivery)
        .join(Event)
        .where(Delivery.id == delivery_id, Event.account_id == account_id)
    )
    if delivery is None:
        raise HTTPException(404, "No such delivery")
    return delivery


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
    id: UUID
    event_id: UUID
    event_type: str
    created_at: datetime
    endpoint_id: UUID
    url: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_error: str | None


def _deliveries(account_id: UUID) -> Select[Delivery, Event, str]:
    return (
        select(Delivery, Event, Endpoint.url)
        .join(Event, Event.id == Delivery.event_id)
        .join(Endpoint, Endpoint.id == Delivery.endpoint_id)
        # Both always belong to the same account. Saying so lets PostgreSQL start from either.
        .where(Event.account_id == account_id, Endpoint.account_id == account_id)
    )


def _shown(row: Row[Delivery, Event, str]) -> DeliveryOut:
    delivery, event, url = row
    return DeliveryOut(
        id=delivery.id,
        event_id=event.id,
        event_type=event.type,
        created_at=event.created_at,
        endpoint_id=delivery.endpoint_id,
        url=url,
        status=delivery.status,
        attempts=delivery.attempts,
        next_attempt_at=delivery.next_attempt_at,
        last_error=delivery.last_error,
    )


class AttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    started_at: datetime
    duration_ms: int
    status_code: int | None
    error: str | None


class DeliveryWithAttempts(DeliveryOut):
    history: list[AttemptOut]


class EventOut(BaseModel):
    id: UUID
    type: str
    created_at: datetime
    deliveries: list[DeliveryOut]


class EndpointChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: bool


class EndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    active: bool
    failing_since: datetime | None


class Secret(BaseModel):
    secret: str


class NewEndpointOut(EndpointOut, Secret):
    pass


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = make_engine(settings.database_url.get_secret_value())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="webhook-relay", lifespan=lifespan)
    app.state.engine = engine
    app.state.requests = RequestLimit(settings.request_rate, settings.request_burst)
    app.add_middleware(BodyLimit, max_bytes=settings.max_event_bytes)
    app.add_middleware(NotStored)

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
    def add_endpoint(session: Db, account_id: AccountId, new: NewEndpoint) -> NewEndpointOut:
        _refuse_internal(new.url, settings.allowed_networks)
        _room_for_an_endpoint(session, account_id, settings.max_endpoints)
        secret = new_secret()
        endpoint = Endpoint(
            account_id=account_id, url=str(new.url), secret=lock(secret, settings.secret_key)
        )
        session.add(endpoint)
        session.commit()
        shown = EndpointOut.model_validate(endpoint)
        return NewEndpointOut(**shown.model_dump(), secret=secret)

    @app.post("/v1/endpoints/{endpoint_id}/secret")
    def replace_secret(session: Db, account_id: AccountId, endpoint_id: UUID) -> Secret:
        """The old one stops at once. What the receiver refuses until it has the new one is tried
        again, and every try is signed afresh."""
        secret = new_secret()
        endpoint = _own_endpoint(session, account_id, endpoint_id)
        endpoint.secret = lock(secret, settings.secret_key)
        session.commit()
        return Secret(secret=secret)

    @app.get("/v1/endpoints")
    def list_endpoints(session: Db, account_id: AccountId) -> list[EndpointOut]:
        rows = session.scalars(
            select(Endpoint)
            .where(Endpoint.account_id == account_id)
            .order_by(Endpoint.created_at, Endpoint.id)
        )
        return [EndpointOut.model_validate(row) for row in rows]

    @app.patch("/v1/endpoints/{endpoint_id}")
    def change_endpoint(
        session: Db, account_id: AccountId, endpoint_id: UUID, change: EndpointChange
    ) -> EndpointOut:
        endpoint = _own_endpoint(session, account_id, endpoint_id)
        if change.active and not endpoint.active:
            _room_for_an_endpoint(session, account_id, settings.max_endpoints)
            endpoint.failing_since = None
        endpoint.active = change.active
        session.commit()
        return EndpointOut.model_validate(endpoint)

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
        deliveries = session.execute(
            _deliveries(account_id)
            .where(Delivery.event_id == event_id)
            .order_by(Delivery.created_at, Delivery.id)
        )
        return EventOut(
            id=event.id,
            type=event.type,
            created_at=event.created_at,
            deliveries=[_shown(row) for row in deliveries],
        )

    @app.get("/v1/deliveries")
    def list_deliveries(
        session: Db,
        account_id: AccountId,
        status: Literal["pending", "delivered", "failed"] | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        before: UUID | None = None,
    ) -> list[DeliveryOut]:
        """Newest first. For the next page, ask for what comes ``before`` the last one you have."""
        wanted = (
            _deliveries(account_id)
            .order_by(Event.created_at.desc(), Event.id.desc(), Delivery.id.desc())
            .limit(limit)
        )
        if status is not None:
            wanted = wanted.where(Delivery.status == status)
        if before is not None:
            last = _own_delivery(session, account_id, before)
            created_at = session.get_one(Event, last.event_id).created_at
            wanted = wanted.where(
                tuple_(Event.created_at, Event.id, Delivery.id)
                < tuple_(literal(created_at), literal(last.event_id), literal(last.id))
            )
        return [_shown(row) for row in session.execute(wanted)]

    @app.get("/v1/deliveries/{delivery_id}")
    def show_delivery(
        session: Db, account_id: AccountId, delivery_id: UUID
    ) -> DeliveryWithAttempts:
        _own_delivery(session, account_id, delivery_id)
        row = session.execute(_deliveries(account_id).where(Delivery.id == delivery_id)).one()
        history = session.scalars(
            select(Attempt).where(Attempt.delivery_id == delivery_id).order_by(Attempt.started_at)
        )
        return DeliveryWithAttempts(
            **_shown(row).model_dump(),
            history=[AttemptOut.model_validate(a) for a in history],
        )

    @app.post("/v1/deliveries/{delivery_id}/resend", status_code=202)
    def resend_delivery(session: Db, account_id: AccountId, delivery_id: UUID) -> DeliveryOut:
        delivery = _own_delivery(session, account_id, delivery_id)
        if not session.get_one(Endpoint, delivery.endpoint_id).active:
            raise HTTPException(409, "Its endpoint is off. Turn it on first")
        if not resend(session, delivery_id):
            raise HTTPException(409, "Only a failed delivery can be sent again")
        session.commit()
        return _shown(
            session.execute(_deliveries(account_id).where(Delivery.id == delivery_id)).one()
        )

    if FOLDER.is_dir():
        app.mount("/", Page(directory=FOLDER, html=True))
    return app
