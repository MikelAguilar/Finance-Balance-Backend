"""Crea la cuenta de prueba tester@mail.com con sus tarjetas, movimientos e ingreso (ver
tools/datos-de-prueba.json), usando la API igual que la app. Una sola vez: si la cuenta ya tiene
datos, no los toca, así lo que el tester cambie se queda.

En tu PC (contraseña 1234; necesita el backend corriendo y el .env de la carpeta backend):
    .venv\\Scripts\\python.exe tools\\sembrar.py
En producción (te pide la contraseña, mínimo 12 caracteres; no se ve al escribirla):
    .venv\\Scripts\\python.exe tools\\sembrar.py --api https://api.risteyra.com

La API exige 12 caracteres. Para 1234, el script registra la cuenta con una contraseña temporal y
luego la cambia directo en la base, solo si es la de tu PC (localhost) y no es producción.
"""

import argparse
import getpass
import json
import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

DATOS = json.loads(Path(__file__).with_name("datos-de-prueba.json").read_text(encoding="utf-8"))
# La misma política que la API (auth_service.domain.model): la de 1234 solo existe en local.
MIN_PASSWORD_LENGTH = 12
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class CuentaConOtraClave(Exception):
    """La cuenta existe con otra contraseña: no es nuestra para tocarla."""


def subida(now: datetime) -> dict:
    """La subida de los datos fijos, con la hora en que se manda."""
    sent = now.isoformat()
    changes = {
        kind: [{**record, "updated_at": sent} for record in records]
        for kind, records in DATOS["changes"].items()
    }
    return {"cursor": 0, "sent_at": sent, "changes": changes}


def _log_in(client: httpx.Client, password: str) -> str | None:
    session = {"device_id": "sembrar", "device_name": "Script de la cuenta de prueba"}
    body = {"email": DATOS["account"]["email"], "password": password, **session}
    response = client.post("/auth/sessions", json=body)
    if response.status_code == httpx.codes.UNAUTHORIZED:
        return None
    response.raise_for_status()
    return response.json()["data"]["access_token"]


def _register(
    client: httpx.Client, password: str, set_password: Callable[[str], None] | None
) -> None:
    short = len(password) < MIN_PASSWORD_LENGTH
    if short and set_password is None:
        raise ValueError(f"La contraseña debe tener al menos {MIN_PASSWORD_LENGTH} caracteres.")
    temporary = secrets.token_urlsafe(24) if short else password
    response = client.post("/auth/register", json={**DATOS["account"], "password": temporary})
    if response.status_code == httpx.codes.CONFLICT:
        raise CuentaConOtraClave(
            f"{DATOS['account']['email']} ya existe con otra contraseña: no se tocó."
        )
    response.raise_for_status()
    if short:
        set_password(password)


def sembrar(
    client: httpx.Client,
    password: str,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    set_password: Callable[[str], None] | None = None,
) -> str:
    email = DATOS["account"]["email"]
    token = _log_in(client, password)
    created = token is None
    if created:
        _register(client, password, set_password)
        token = _log_in(client, password)
    headers = {"Authorization": f"Bearer {token}"}
    download = client.post("/finance/sync", json={"cursor": 0}, headers=headers)
    download.raise_for_status()
    if any(download.json()["data"]["changes"].values()):
        return f"La cuenta {email} ya tenía datos: no se tocó nada."
    client.post("/finance/sync", json=subida(now()), headers=headers).raise_for_status()
    if created:
        return f"Cuenta {email} creada con sus datos de prueba."
    return f"La cuenta {email} existía vacía: se le cargaron los datos de prueba."


def _local_password_setter() -> Callable[[str], None]:
    """Cambia la contraseña directo en la base de tu PC, con el mismo Argon2 de la app."""
    from sqlalchemy import URL, create_engine, text  # noqa: PLC0415 (solo en local)

    from auth_service.infrastructure.security import Argon2PasswordHasher  # noqa: PLC0415

    env = {}
    for line in (Path(__file__).parents[1] / ".env").read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and not name.lstrip().startswith("#"):
            env[name.strip()] = value.strip()
    if env.get("APP_ENV") == "production":
        raise SystemExit("El .env dice APP_ENV=production: aquí no se cambian contraseñas.")
    url = URL.create(
        "postgresql+psycopg",
        username=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        host="localhost",
        port=5432,
        database=env["POSTGRES_DB"],
    )

    def set_password(password: str) -> None:
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE auth.users SET password_hash = :hash WHERE email = :email"),
                {"hash": Argon2PasswordHasher().hash(password), "email": DATOS["account"]["email"]},
            )
        engine.dispose()

    return set_password


def _ask_password() -> str:
    password = getpass.getpass("Contraseña de la cuenta de prueba (no se ve al escribir): ")
    if password != getpass.getpass("Repítela: "):
        raise SystemExit("Las contraseñas no coinciden.")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crea la cuenta de prueba tester@mail.com.")
    parser.add_argument("--api", default="http://localhost:8000", help="Dirección del gateway.")
    parser.add_argument("--clave", help="Contraseña (solo para el CI; si no, se pide o es 1234).")
    args = parser.parse_args(argv)
    local = urlparse(args.api).hostname in LOCAL_HOSTS
    password = args.clave or ("1234" if local else _ask_password())
    setter = _local_password_setter() if local else None
    try:
        with httpx.Client(base_url=args.api, timeout=30) as client:
            print(sembrar(client, password, set_password=setter))
    except (CuentaConOtraClave, ValueError, httpx.HTTPError) as error:
        print(f"No se pudo: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
