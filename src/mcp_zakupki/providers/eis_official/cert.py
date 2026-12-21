"""Диагностика клиентского сертификата для машинного обмена ЕИС.

ЕИС (п. 2.19 Альбома ТФФ) принимает только КЭП, выданную УЦ Федерального
казначейства (или иным аккредитованным УЦ), с ключом RSA: в `Key Usage`
обязательны `keyEncipherment` и `dataEncipherment`. Сертификаты на ГОСТ
не принимаются, а OpenSSL их ещё и не грузит.

Модуль отвечает на вопрос «подойдёт ли мой сертификат» до сетевого вызова:
формат файла (PEM/DER), наличие приватного ключа, алгоритм, издатель,
сроки и вердикт по требованиям ЕИС.
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

#: Какие шифры и расширения ЕИС требует от клиентского сертификата.
EIS_REQUIRED_KEY_USAGE = ("keyEncipherment", "dataEncipherment")
#: Кого ЕИС принимает в качестве УЦ.
EIS_ACCEPTED_ISSUER_HINTS = ("Федерального казначейства", "Казначейств", "ФК")


@dataclass
class CertReport:
    """Вердикт по клиентскому сертификату."""

    path: str | None = None
    fmt: str | None = None
    loaded: bool = False
    parsed: bool = False
    error: str | None = None
    subject: str | None = None
    issuer: str | None = None
    algorithm: str | None = None
    not_before: datetime | None = None
    not_after: datetime | None = None
    key_usage: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.loaded and not self.problems

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для `--check-config`."""
        if self.path is None:
            return ["  client_cert:          не задан"]
        out = [f"  client_cert:          {self.path} ({self.fmt or '?'})"]
        if self.subject:
            out.append(f"    subject:            {self.subject}")
        if self.issuer:
            out.append(f"    issuer:             {self.issuer}")
        if self.algorithm:
            out.append(f"    algorithm:          {self.algorithm}")
        if self.not_before and self.not_after:
            out.append(
                f"    valid:              {self.not_before:%Y-%m-%d} .. {self.not_after:%Y-%m-%d}"
            )
        if self.key_usage:
            out.append(f"    key_usage:          {', '.join(self.key_usage)}")
        if self.error:
            out.append(f"    ОШИБКА:             {self.error}")
        for problem in self.problems:
            out.append(f"    ! {problem}")
        if self.ok:
            out.append("    вердикт:            сертификат пригоден для ЕИС")
        return out


def _read_cert_bytes(path: Path) -> tuple[bytes, str]:
    """Прочитать сертификат; вернуть (байты, формат)."""
    raw = path.read_bytes()
    if raw.lstrip().startswith(b"-----BEGIN"):
        return raw, "PEM"
    return raw, "DER"


def _as_pem(raw: bytes, fmt: str) -> str:
    """Привести сертификат к PEM (DER → PEM через stdlib)."""
    if fmt == "PEM":
        return raw.decode("ascii", "replace")
    return ssl.DER_cert_to_PEM_cert(raw)


def _describe(raw: bytes, fmt: str, report: CertReport) -> None:
    """Заполнить метаданные сертификата (если доступна библиотека cryptography)."""
    try:
        from cryptography import x509
    except ImportError:  # pragma: no cover - опциональная зависимость
        report.problems.append(
            "метаданные сертификата не проверены: не установлена библиотека cryptography"
        )
        return
    try:
        cert = (
            x509.load_der_x509_certificate(raw)
            if fmt == "DER"
            else x509.load_pem_x509_certificate(raw)
        )
    except Exception as exc:  # noqa: BLE001
        report.problems.append(f"не удалось разобрать сертификат: {exc}")
        return
    report.parsed = True

    report.subject = cert.subject.rfc4514_string()
    report.issuer = cert.issuer.rfc4514_string()
    try:
        report.not_before = cert.not_valid_before_utc.replace(tzinfo=UTC)
        report.not_after = cert.not_valid_after_utc.replace(tzinfo=UTC)
    except AttributeError:  # pragma: no cover - старые версии cryptography
        report.not_before = cert.not_valid_before.replace(tzinfo=UTC)
        report.not_after = cert.not_valid_after.replace(tzinfo=UTC)

    try:
        public_key = cert.public_key()
        report.algorithm = type(public_key).__name__.replace("PublicKey", "")
    except Exception:  # noqa: BLE001 — GOST и другие неподдерживаемые ключи
        report.algorithm = "неизвестный (возможно ГОСТ)"

    try:
        usage = cert.extensions.get_extension_for_class(
            __import__("cryptography.x509", fromlist=["KeyUsage"]).KeyUsage
        ).value
        names = [n for n in EIS_REQUIRED_KEY_USAGE if getattr(usage, n, False)]
        missing = [n for n in EIS_REQUIRED_KEY_USAGE if n not in names]
        report.key_usage = names
        if missing:
            report.problems.append(
                "в Key Usage нет обязательных для ЕИС: " + ", ".join(missing)
            )
    except Exception:  # noqa: BLE001 — расширения может не быть
        report.problems.append("в сертификате нет расширения Key Usage")


def inspect_certificate(
    cert_path: str | None,
    *,
    key_path: str | None = None,
    password: str | None = None,
) -> CertReport:
    """Проверить сертификат и вернуть вердикт по требованиям ЕИС."""
    report = CertReport(path=cert_path)
    if not cert_path:
        report.problems.append(
            "сертификат не задан — ЕИС требует двусторонний TLS (mTLS)"
        )
        return report

    path = Path(cert_path)
    if not path.is_file():
        report.error = "файл не найден"
        report.problems.append("файл сертификата не найден")
        return report

    try:
        raw, fmt = _read_cert_bytes(path)
    except OSError as exc:
        report.error = str(exc)
        report.problems.append(f"не удалось прочитать сертификат: {exc}")
        return report
    report.fmt = fmt

    _describe(raw, fmt, report)

    # Практическая проверка: грузится ли сертификат с ключом в TLS-контекст.
    pem = _as_pem(raw, fmt)
    tmp: Path | None = None
    try:
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".pem", delete=False, encoding="ascii"
        ) as handle:
            handle.write(pem)
            tmp = Path(handle.name)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        if key_path:
            context.load_cert_chain(certfile=str(tmp), keyfile=key_path, password=password)
        else:
            context.load_cert_chain(certfile=str(tmp), password=password)
        report.loaded = True
    except Exception as exc:  # noqa: BLE001
        report.error = str(exc)
        message = str(exc)
        if "EE_KEY_TOO_SMALL" in message or "too small" in message:
            report.problems.append(
                "OpenSSL отклоняет ключ сертификата: ЕИС принимает только RSA, "
                "ГОСТ Р 34.10-2012/2001 не поддерживается"
            )
        elif "key values mismatch" in message or "no private key" in message.lower():
            report.problems.append(
                "приватный ключ не соответствует сертификату: "
                "укажите MCP_ZAKUPKI_EIS_CERT_KEY или PKCS#12 (.pfx/.p12)"
            )
        elif "PEM lib" in message:
            # Сертификат разбирается, но ключа нет — OpenSSL для этого случая
            # даёт то же сообщение, что и для битого файла.
            if report.parsed or raw.lstrip().startswith(b"-----BEGIN CERTIFICATE"):
                report.problems.append(
                    "приватный ключ не задан: укажите MCP_ZAKUPKI_EIS_CERT_KEY "
                    "или контейнер PKCS#12 (.pfx/.p12) с ключом"
                )
            else:
                report.problems.append("файл не в формате PEM/DER X.509")
        else:
            report.problems.append(
                "сертификат не загружается в TLS-контекст: " + message
            )
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)

    if report.algorithm and "RSA" not in report.algorithm.upper():
        report.problems.append(
            f"алгоритм ключа — {report.algorithm}; ЕИС требует RSA "
            "(Key Usage: keyEncipherment + dataEncipherment)"
        )
    if report.issuer and not any(
        hint.lower() in report.issuer.lower() for hint in EIS_ACCEPTED_ISSUER_HINTS
    ):
        report.problems.append(
            "издатель сертификата — не УЦ Федерального казначейства; "
            "ЕИС требует аккредитованный УЦ (63-ФЗ)"
        )
    if report.not_after and report.not_after < datetime.now(UTC):
        report.problems.append("срок действия сертификата истёк")
    return report


def load_client_cert(context: ssl.SSLContext, cert_path: str, key_path: str | None,
                     password: str | None) -> None:
    """Загрузить клиентский сертификат в TLS-контекст (PEM или DER)."""
    path = Path(cert_path)
    raw, fmt = _read_cert_bytes(path)
    if fmt == "DER":
        # OpenSSL грузит только PEM — конвертируем на лету.
        pem_path = path.with_suffix(".pem")
        if not pem_path.exists():
            pem_path.write_text(_as_pem(raw, fmt), encoding="ascii")
        path = pem_path
    if key_path:
        context.load_cert_chain(certfile=str(path), keyfile=key_path, password=password)
    else:
        context.load_cert_chain(certfile=str(path), password=password)


__all__ = [
    "CertReport",
    "EIS_REQUIRED_KEY_USAGE",
    "inspect_certificate",
    "load_client_cert",
]
