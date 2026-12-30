import base64

import pytest
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from relay.signing import lock, new_secret, sign, unlock


def test_the_example_published_with_the_standard() -> None:
    # From standard-webhooks/libraries/python/tests/test_webhooks.py
    signature = sign(
        "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw",
        "msg_p5jXN8AQM9LWM0D4loKWxJek",
        1614265330,
        b'{"test": 2432232314}',
    )
    assert signature == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_secrets_are_long_and_different() -> None:
    first, second = new_secret(), new_secret()
    assert first != second
    assert len(base64.b64decode(first.removeprefix("whsec_"), validate=True)) == 32


def test_a_stored_secret_needs_the_right_key() -> None:
    right, wrong = (SecretStr(Fernet.generate_key().decode()) for _ in range(2))
    secret = new_secret()
    locked = lock(secret, right)
    assert secret.encode() not in locked
    assert unlock(locked, right) == secret
    with pytest.raises(InvalidToken):
        unlock(locked, wrong)
    with pytest.raises(InvalidToken):
        unlock(locked[:-2] + b"xx", right)
