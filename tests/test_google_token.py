"""The real token check, with locally made keys standing in for Google's."""
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt
from google.oauth2 import id_token

from app.main import verify_google_token

AUDIENCE = "https://tally.example"


def make_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption())
    return (crypt.RSASigner.from_string(pem, key_id="k1"),
            cert.public_bytes(serialization.Encoding.PEM).decode())


@pytest.fixture
def sign(monkeypatch):
    signer, cert = make_key()
    monkeypatch.setattr(id_token, "_fetch_certs", lambda request, url: {"k1": cert})

    def make(signer=signer, **changes):
        now = int(time.time())
        claims = {"iss": "https://accounts.google.com", "aud": AUDIENCE, "iat": now, "exp": now + 600,
                  "email": "scheduler@example.com", "email_verified": True}
        return jwt.encode(signer, claims | changes).decode()
    return make


def test_valid_token(sign):
    assert verify_google_token(sign(), AUDIENCE)["email"] == "scheduler@example.com"


def test_forged_expired_or_misdirected_tokens_are_refused(sign):
    stranger, _ = make_key()
    for token in (sign(signer=stranger), sign(aud="https://other.example"),
                  sign(iat=1000, exp=2000), sign(iss="https://evil.example"), "a.b.c"):
        with pytest.raises(Exception):
            verify_google_token(token, AUDIENCE)
