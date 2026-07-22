"""Windows credential-manager boundary for cloud-model secrets."""

from __future__ import annotations


class CredentialStoreError(RuntimeError):
    """Raised when an operating-system credential cannot be safely accessed."""


class CredentialStore:
    """Keep secrets out of SQLite, diagnostics, and source-controlled files."""

    service_name = "wechat-autoreply-lab"

    def get(self, reference: str) -> str | None:
        reference = _require_reference(reference)
        try:
            import keyring

            return keyring.get_password(self.service_name, reference)
        except Exception as error:  # pragma: no cover - backend depends on Windows setup
            raise CredentialStoreError("Windows credential manager is unavailable") from error

    def set(self, reference: str, secret: str) -> None:
        reference = _require_reference(reference)
        if not isinstance(secret, str) or not secret.strip():
            raise ValueError("credential secret must be a non-blank string")
        try:
            import keyring

            keyring.set_password(self.service_name, reference, secret.strip())
        except Exception as error:  # pragma: no cover - backend depends on Windows setup
            raise CredentialStoreError("Windows credential manager is unavailable") from error

    def is_available(self, reference: str) -> bool:
        try:
            return bool(self.get(reference))
        except CredentialStoreError:
            return False


def _require_reference(reference: str) -> str:
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("credential reference must be a non-blank string")
    return reference.strip()


__all__ = ["CredentialStore", "CredentialStoreError"]
