"""La cuenta de prueba: sus datos cumplen las reglas del dominio y el script nunca pisa lo que ya
existe. Se usa una API falsa (httpx.MockTransport): no hace falta levantar nada."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sembrar import DATOS, CuentaConOtraClave, sembrar, subida

from finance_service.domain.model import parse_card, parse_monthly_income, parse_movement

EMAIL = DATOS["account"]["email"]
CLAVE = "una clave de prueba larga"
AHORA = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def test_the_test_data_follows_the_domain_rules() -> None:
    changes = DATOS["changes"]
    for card in changes["cards"]:
        parse_card(card["data"])
    for movement in changes["movements"]:
        parse_movement(movement["data"], AHORA)
    for income in changes["monthly_income"]:
        parse_monthly_income(income["data"])


def test_keys_are_unique_and_each_movement_has_its_card() -> None:
    changes = DATOS["changes"]
    records = [r for kind in changes.values() for r in kind]
    keys = [r["key"] for r in records] + [r["change_id"] for r in records]
    assert len(keys) == len(set(keys))
    cards = {card["key"] for card in changes["cards"]}
    assert all(movement["card"]["key"] in cards for movement in changes["movements"])


def test_the_upload_is_the_fixed_data_with_the_time_it_is_sent() -> None:
    body = subida(AHORA)

    assert (body["cursor"], body["sent_at"]) == (0, "2026-11-30T12:00:00+00:00")
    card = body["changes"]["cards"][0]
    assert card["updated_at"] == "2026-11-30T12:00:00+00:00"
    assert card["key"] == DATOS["changes"]["cards"][0]["key"]


def envelope(data, code=200) -> dict:
    return {"success": code < 400, "code": code, "data": data, "message": None, "errors": []}


class FakeApi:
    """Lo mínimo de la API: una cuenta, su clave y los datos que tiene."""

    def __init__(self, *, exists: bool = False, password: str = CLAVE, has_data: bool = False):
        self.exists, self.password, self.has_data = exists, password, has_data
        self.calls: list[str] = []
        self.uploaded: dict | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/auth/sessions":
            if self.exists and body["password"] == self.password:
                return httpx.Response(201, json=envelope({"access_token": "t"}, 201))
            return httpx.Response(401, json=envelope(None, 401))
        if request.url.path == "/auth/register":
            if self.exists:
                return httpx.Response(409, json=envelope(None, 409))
            self.exists, self.password = True, body["password"]
            return httpx.Response(201, json=envelope({"email": body["email"]}, 201))
        assert request.headers["Authorization"] == "Bearer t"
        if "changes" in body:
            self.uploaded, self.has_data = body, True
        cards = [{"key": "x"}] if self.has_data else []
        changes = {"cards": cards, "movements": [], "monthly_income": []}
        return httpx.Response(200, json=envelope({"changes": changes}))


def run(api: FakeApi, **kwargs) -> str:
    with httpx.Client(transport=httpx.MockTransport(api), base_url="http://api") as client:
        return sembrar(client, CLAVE, now=lambda: AHORA, **kwargs)


def test_a_new_account_is_created_with_its_data() -> None:
    api = FakeApi()

    result = run(api)

    assert api.calls == [
        "POST /auth/sessions",
        "POST /auth/register",
        "POST /auth/sessions",
        "POST /finance/sync",
        "POST /finance/sync",
    ]
    assert api.uploaded == subida(AHORA)
    assert result == f"Cuenta {EMAIL} creada con sus datos de prueba."


def test_an_account_that_already_has_data_is_not_touched() -> None:
    api = FakeApi(exists=True, has_data=True)

    result = run(api)

    assert api.calls == ["POST /auth/sessions", "POST /finance/sync"]
    assert api.uploaded is None
    assert result == f"La cuenta {EMAIL} ya tenía datos: no se tocó nada."


def test_an_existing_empty_account_only_gets_the_data() -> None:
    api = FakeApi(exists=True)

    run(api)

    assert api.calls == ["POST /auth/sessions", "POST /finance/sync", "POST /finance/sync"]
    assert api.uploaded == subida(AHORA)


def test_an_account_with_another_password_is_left_alone() -> None:
    api = FakeApi(exists=True, password="la clave de otra persona")

    with pytest.raises(CuentaConOtraClave):
        run(api)
    assert api.calls == ["POST /auth/sessions", "POST /auth/register"]


def test_a_short_local_password_registers_with_a_temporary_one_and_then_sets_it() -> None:
    api = FakeApi()
    changed: list[str] = []

    def set_password(password: str) -> None:
        changed.append(password)
        api.password = password

    with httpx.Client(transport=httpx.MockTransport(api), base_url="http://api") as client:
        sembrar(client, "1234", now=lambda: AHORA, set_password=set_password)

    assert changed == ["1234"]
    assert len(api.uploaded["changes"]["cards"]) == 2


def test_a_short_password_without_a_way_to_set_it_is_refused() -> None:
    with (
        httpx.Client(transport=httpx.MockTransport(FakeApi()), base_url="http://api") as client,
        pytest.raises(ValueError, match="12"),
    ):
        sembrar(client, "1234", now=lambda: AHORA)


def test_the_data_file_is_next_to_the_script() -> None:
    assert Path(__file__).with_name("datos-de-prueba.json").exists()
