import os

from sigverify import verify_signature


class InvalidSignature(Exception):
    """The delivery was not signed with a secret we accept."""


# Accept either secret during rotation so partners can migrate.
SECRETS = [os.environ["WEBHOOK_SECRET_CURRENT"], os.environ["WEBHOOK_SECRET_PREVIOUS"]]


def verify(payload: bytes, header: str) -> None:
    if not any(verify_signature(payload, header, s) for s in SECRETS):
        raise InvalidSignature("no configured secret matched")
