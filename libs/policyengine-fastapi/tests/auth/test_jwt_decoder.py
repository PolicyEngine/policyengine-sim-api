"""Exercise the shared bearer dependency with offline signing keys."""

from time import time
from typing import Annotated
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from policyengine_fastapi.auth import JWTDecoder

ISSUER = "https://issuer.example/"
AUDIENCE = "test-audience"
KEY_ID = "test-key"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def jwks(signing_key):
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": KEY_ID}]}


@pytest.fixture
def claims():
    return {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "test-subject",
        "exp": int(time()) + 300,
    }


@pytest.fixture(params=[True, False], ids=["required", "optional"])
def decoder(request, monkeypatch, jwks):
    decoder = JWTDecoder(ISSUER, AUDIENCE, auto_error=request.param)
    monkeypatch.setattr(decoder.jwks_client, "fetch_data", lambda: jwks)
    return decoder


@pytest.fixture
def client(decoder):
    app = FastAPI()

    @app.get("/")
    def read_claims(claims: Annotated[dict | None, Depends(decoder)]):
        return claims

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def encode_rs256(claims, signing_key):
    def encode(*, key=signing_key, kid=KEY_ID):
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})

    return encode


def _get(client, token):
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return client.get("/", headers=headers)


@pytest.fixture
def assert_rejected(client, decoder):
    def check(token):
        response = _get(client, token)
        assert response.status_code == (403 if decoder.auto_error else 200)
        if not decoder.auto_error:
            assert response.json() is None

    return check


def test_valid_token_returns_claims(client, claims, encode_rs256):
    response = _get(client, encode_rs256())
    assert response.status_code == 200
    assert response.json() == claims


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        pytest.param("aud", "other-audience", id="wrong-audience"),
        pytest.param("iss", "https://other.example/", id="wrong-issuer"),
        pytest.param("aud", None, id="missing-audience"),
        pytest.param("iss", None, id="missing-issuer"),
        pytest.param("exp", -60, id="expired"),
        pytest.param("nbf", 60, id="future-nbf"),
    ],
)
def test_invalid_claim_is_rejected(assert_rejected, claims, encode_rs256, claim, value):
    if value is None:
        del claims[claim]
    elif isinstance(value, int):
        claims[claim] = int(time()) + value
    else:
        claims[claim] = value
    assert_rejected(encode_rs256())


@pytest.mark.parametrize("token", [None, "not-a-jwt"], ids=["missing", "not-a-jwt"])
def test_missing_or_malformed_token_is_rejected(assert_rejected, token):
    assert_rejected(token)


def test_truncated_token_is_rejected(assert_rejected, encode_rs256):
    assert_rejected(encode_rs256().rsplit(".", 1)[0])


def test_signature_from_another_key_is_rejected(assert_rejected, encode_rs256):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert_rejected(encode_rs256(key=other_key))


@pytest.mark.parametrize(
    ("algorithm", "key"),
    [
        pytest.param("HS256", b"x" * 32, id="hs256"),
        pytest.param("none", None, id="none"),
    ],
)
def test_unsupported_algorithm_is_rejected(assert_rejected, claims, algorithm, key):
    token = jwt.encode(claims, key, algorithm=algorithm, headers={"kid": KEY_ID})
    assert_rejected(token)


def test_pyjwt_rejects_rsa_pem_as_hs256_key(claims, signing_key):
    public_pem = signing_key.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )
    with pytest.raises(jwt.exceptions.InvalidKeyError, match="HMAC secret"):
        jwt.encode(claims, public_pem, algorithm="HS256")


def test_unknown_kid_is_rejected(assert_rejected, encode_rs256):
    assert_rejected(encode_rs256(kid="unknown"))


def test_unreachable_jwks_is_rejected(
    assert_rejected, decoder, encode_rs256, monkeypatch
):
    fetch = Mock(side_effect=jwt.exceptions.PyJWKClientConnectionError("unreachable"))
    monkeypatch.setattr(decoder.jwks_client, "fetch_data", fetch)
    assert_rejected(encode_rs256())
    fetch.assert_called_once_with()


@pytest.mark.parametrize(
    "make_keys",
    [
        pytest.param(lambda _: [], id="empty"),
        pytest.param(
            lambda _: [{"kty": "oct", "k": "AA", "kid": KEY_ID}], id="non-rsa"
        ),
        pytest.param(
            lambda _: [{"kty": "RSA", "kid": KEY_ID}], id="missing-rsa-fields"
        ),
        pytest.param(lambda jwk: [{**jwk, "n": "AA"}], id="invalid-rsa-modulus"),
        pytest.param(lambda _: [None], id="null-key"),
        pytest.param(
            lambda jwk: [{k: v for k, v in jwk.items() if k != "kid"}], id="missing-kid"
        ),
    ],
)
def test_unusable_jwks_is_rejected(assert_rejected, encode_rs256, jwks, make_keys):
    jwks["keys"] = make_keys(jwks["keys"][0])
    assert_rejected(encode_rs256())


def test_jwks_url_for_issuer_without_trailing_slash():
    decoder = JWTDecoder("https://issuer.example", AUDIENCE)
    assert decoder.jwks_client.uri == "https://issuer.example.well-known/jwks.json"
