import time

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth.google import GoogleIdentity, InvalidIdTokenError, verify_id_token
from tests.auth.conftest import CLIENT_ID, make_id_token

NONCE = "n-123"


def verify(token: str, key: rsa.RSAPrivateKey) -> GoogleIdentity:
    return verify_id_token(token, key.public_key(), client_id=CLIENT_ID, nonce=NONCE)


def test_valid_token_returns_identity(signing_key: rsa.RSAPrivateKey) -> None:
    token = make_id_token(signing_key, nonce=NONCE, sub="abc", email="a@example.com", name="A")

    identity = verify(token, signing_key)

    assert identity == GoogleIdentity(
        sub="abc",
        email="a@example.com",
        name="A",
        picture="https://lh3.googleusercontent.com/a/priya",
    )


def test_short_issuer_form_is_accepted(signing_key: rsa.RSAPrivateKey) -> None:
    token = make_id_token(signing_key, nonce=NONCE, iss="accounts.google.com")

    assert verify(token, signing_key).email == "priya@example.com"


def test_missing_name_falls_back_to_email(signing_key: rsa.RSAPrivateKey) -> None:
    token = make_id_token(signing_key, nonce=NONCE, name=None, picture=None)

    identity = verify(token, signing_key)

    assert identity.name == "priya@example.com"
    assert identity.picture is None


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"aud": "someone-else"}, "audience"),
        ({"iss": "https://evil.example.com"}, "issuer"),
        ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, "expired"),
        ({"nonce": "wrong"}, "nonce"),
        ({"nonce": None}, "nonce"),
        ({"email_verified": False}, "email"),
        ({"email": None}, "email"),
        ({"sub": None}, "sub"),
    ],
)
def test_invalid_claims_are_rejected(
    signing_key: rsa.RSAPrivateKey, claims: dict[str, object], reason: str
) -> None:
    token = make_id_token(signing_key, **{"nonce": NONCE, **claims})

    with pytest.raises(InvalidIdTokenError):
        verify(token, signing_key)


def test_token_signed_by_another_key_is_rejected(
    signing_key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey
) -> None:
    token = make_id_token(other_key, nonce=NONCE)

    with pytest.raises(InvalidIdTokenError):
        verify(token, signing_key)


def test_unsigned_token_is_rejected(signing_key: rsa.RSAPrivateKey) -> None:
    import jwt

    token = jwt.encode(
        {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "x", "nonce": NONCE},
        key="",
        algorithm="none",
    )

    with pytest.raises(InvalidIdTokenError):
        verify(token, signing_key)
