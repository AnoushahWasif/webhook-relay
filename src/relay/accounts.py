"""Accounts and their API keys. The key is shown once; only its hash is stored."""

import hashlib
import secrets
import sys
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.db import make_engine
from relay.settings import Settings
from relay.tables import Account

PREFIX = "relay_"


def hash_key(key: str) -> bytes:
    # A plain hash is enough: the key is 256 random bits, so there's nothing to guess from it.
    return hashlib.sha256(key.encode()).digest()


def create_account(session: Session, name: str) -> tuple[UUID, str]:
    key = PREFIX + secrets.token_urlsafe(32)
    account = Account(name=name, api_key_hash=hash_key(key))
    session.add(account)
    session.flush()
    return account.id, key


def find_account(session: Session, key: str) -> UUID | None:
    return session.scalar(select(Account.id).where(Account.api_key_hash == hash_key(key)))


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0].strip():
        print("usage: python -m relay.accounts NAME", file=sys.stderr)
        return 2
    engine = make_engine(Settings().database_url.get_secret_value())
    try:
        with Session(engine) as session, session.begin():
            account_id, key = create_account(session, argv[0].strip())
    finally:
        engine.dispose()
    print(f"account {account_id}\nkey     {key}\nThe key isn't stored. Save it now.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
