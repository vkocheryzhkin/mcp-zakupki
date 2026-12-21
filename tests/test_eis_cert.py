"""Диагностика клиентского сертификата ЕИС."""

from __future__ import annotations

import ssl
from datetime import UTC, datetime, timedelta

import pytest

from mcp_zakupki.providers.eis_official.cert import (
    CertReport,
    inspect_certificate,
    load_client_cert,
)


def _make_rsa_cert(tmp_path) -> tuple[str, str]:
    """Самоподписанный RSA-сертификат + ключ (через cryptography)."""
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "test")]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=True,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    key_path = tmp_path / "key.pem"
    cert_path = tmp_path / "cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_path), str(key_path)


class TestInspectCertificate:
    def test_missing_certificate_is_reported(self) -> None:
        report = inspect_certificate(None)
        assert not report.ok
        assert any("сертификат не задан" in p for p in report.problems)

    def test_absent_file_is_reported(self, tmp_path) -> None:
        report = inspect_certificate(str(tmp_path / "nope.cer"))
        assert not report.ok
        assert report.error == "файл не найден"

    def test_garbage_file_is_reported(self, tmp_path) -> None:
        path = tmp_path / "bad.cer"
        path.write_bytes(b"not a certificate at all")
        report = inspect_certificate(str(path))
        assert not report.ok
        assert report.error is not None

    def test_rsa_certificate_with_key_is_accepted(self, tmp_path) -> None:
        cert, key = _make_rsa_cert(tmp_path)
        report = inspect_certificate(cert, key_path=key)
        # Самоподписанный сертификат не от УЦ ФК — это ожидаемое замечание,
        # но загрузиться он должен.
        assert report.loaded
        assert report.fmt == "PEM"
        assert "RSA" in (report.algorithm or "")
        assert report.not_after is not None

    def test_der_certificate_is_recognized(self, tmp_path) -> None:
        cert, key = _make_rsa_cert(tmp_path)
        pem = tmp_path / "cert.pem"
        der = tmp_path / "cert.der"
        der.write_bytes(ssl.PEM_cert_to_DER_cert(pem.read_text()))
        report = inspect_certificate(str(der), key_path=key)
        assert report.fmt == "DER"
        assert report.loaded

    def test_certificate_without_key_is_reported(self, tmp_path) -> None:
        cert, _key = _make_rsa_cert(tmp_path)
        report = inspect_certificate(cert)
        assert not report.ok
        assert any("приватный ключ" in p for p in report.problems)

    def test_report_lines_are_human_readable(self, tmp_path) -> None:
        report = inspect_certificate(str(tmp_path / "nope.cer"))
        lines = report.as_lines()
        assert any("client_cert" in line for line in lines)


class TestLoadClientCert:
    def test_der_certificate_is_converted_and_loaded(self, tmp_path) -> None:
        cert, key = _make_rsa_cert(tmp_path)
        der = tmp_path / "cert.der"
        der.write_bytes(ssl.PEM_cert_to_DER_cert(open(cert, encoding="utf-8").read()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        load_client_cert(context, str(der), key, None)
        # PEM-копия создаётся рядом с исходником.
        assert (tmp_path / "cert.pem").exists()

    def test_report_defaults_are_empty(self) -> None:
        report = CertReport()
        assert not report.ok
        assert report.problems == []
