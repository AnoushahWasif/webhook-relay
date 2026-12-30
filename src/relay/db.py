from sqlalchemy import Engine, create_engine


def make_engine(url: str) -> Engine:
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 5,
            # A server or role can have this off, and then a commit can be lost in a crash after
            # the caller was told the event was accepted.
            "options": "-c synchronous_commit=on",
        },
    )
