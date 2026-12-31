"""Connector logins in Secrets Manager. A secret marked for deletion counts as missing."""
import time

from backend.settings import Settings

from .clients import platform_client


def read_secret(settings: Settings, name: str) -> str | None:
    client = platform_client("secretsmanager", settings)
    try:
        return client.get_secret_value(SecretId=name)["SecretString"]
    except (client.exceptions.ResourceNotFoundException, client.exceptions.InvalidRequestException):
        return None


def save_secret(settings: Settings, name: str, value: str) -> None:
    client = platform_client("secretsmanager", settings)
    errors = client.exceptions
    for attempt in range(5):
        try:
            client.create_secret(Name=name, SecretString=value)
            return
        except errors.ResourceExistsException:
            client.put_secret_value(SecretId=name, SecretString=value)
            return
        except errors.InvalidRequestException:  # marked for deletion, so the name is still taken
            try:
                client.restore_secret(SecretId=name)
            except errors.ResourceNotFoundException:  # the deletion finished in between
                time.sleep(attempt)
    raise RuntimeError(f"could not save the secret {name}: it is still being deleted")
