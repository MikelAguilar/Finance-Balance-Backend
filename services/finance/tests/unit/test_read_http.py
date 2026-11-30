"""GET /cards y GET /movements: lectura de lo vivo de la cuenta, para probar a mano. La app sigue
sincronizando con POST /sync; aquí solo se lee, con la misma forma de cada registro."""

from contextlib import contextmanager
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from finance_service.application.read import CardNotFound, Read
from finance_service.domain.download import CardMovement, Stored
from finance_service.domain.model import (
    Card,
    Movement,
    Normal,
    OccurredAt,
    ReviewStatus,
)
from finance_service.interfaces.http.sync import card_json, movement_json

USER = uuid4()
CARD = Card(
    name="Oro",
    cut_day=5,
    personal_limit_cents=1_000_000,
    bank_limit_cents=None,
    used_at_creation_cents=0,
    installments_count_against_limit=False,
)
MOVEMENT = Movement(
    amount_cents=45_050,
    occurred=OccurredAt(at=datetime(2026, 11, 26, 2, tzinfo=UTC), offset_minutes=-360),
    kind=Normal(),
    review_status=ReviewStatus.CONFIRMED,
    owner_cut=date(2026, 12, 5),
)


def stored[T](value: T) -> Stored[T]:
    return Stored(id=uuid4(), key=uuid4(), version=1, seq=1, value=value)


class FakeRead:
    def __init__(self) -> None:
        self.card = stored(CARD)
        self.movement = stored(CardMovement(card_id=self.card.id, movement=MOVEMENT))
        self.calls: list[tuple] = []

    def cards(self, user_id: UUID) -> list[Stored[Card]]:
        self.calls.append(("cards", user_id))
        return [self.card]

    def movements(self, user_id: UUID, card_id: UUID | None = None) -> list:
        self.calls.append(("movements", user_id, card_id))
        if card_id is not None and card_id != self.card.id:
            raise CardNotFound
        return [self.movement]


@pytest.fixture
def client(make_client) -> tuple[TestClient, FakeRead]:
    client = make_client("development")
    fake = FakeRead()
    client.app.state.read = fake
    return client, fake


def ok(data: object) -> dict:
    return {"success": True, "code": 200, "data": data, "message": None, "errors": []}


HEADERS = {"X-User-Id": str(USER)}


def test_cards_are_the_live_cards_of_the_verified_user(client) -> None:
    client, fake = client

    response = client.get("/cards", headers=HEADERS)

    assert response.status_code == 200
    assert response.json() == ok([card_json(fake.card)])
    assert fake.calls == [("cards", USER)]


def test_movements_are_the_live_movements_of_the_verified_user(client) -> None:
    client, fake = client

    response = client.get("/movements", headers=HEADERS)

    assert response.json() == ok([movement_json(fake.movement)])
    assert fake.calls == [("movements", USER, None)]


def test_movements_can_be_filtered_by_card(client) -> None:
    client, fake = client

    response = client.get("/movements", params={"card_id": str(fake.card.id)}, headers=HEADERS)

    assert response.json() == ok([movement_json(fake.movement)])
    assert fake.calls == [("movements", USER, fake.card.id)]


def test_a_card_that_is_not_of_the_account_is_a_404(client) -> None:
    client, _ = client

    response = client.get("/movements", params={"card_id": str(uuid4())}, headers=HEADERS)

    assert response.status_code == 404
    message = "La tarjeta no existe."
    assert response.json() == {
        "success": False,
        "code": 404,
        "data": None,
        "message": message,
        "errors": [{"code": "card_not_found", "field": "card_id", "message": message}],
    }


def test_a_card_id_that_is_not_a_uuid_is_a_422(client) -> None:
    client, fake = client

    response = client.get("/movements", params={"card_id": "no-es-uuid"}, headers=HEADERS)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "card_id"
    assert fake.calls == []


@pytest.mark.parametrize("path", ["/cards", "/movements"])
def test_without_a_verified_user_it_is_a_401(client, path: str) -> None:
    client, fake = client

    response = client.get(path)

    assert response.status_code == 401
    assert response.json()["errors"][0]["code"] == "unauthorized"
    assert fake.calls == []


# --- El caso de uso ------------------------------------------------------------------------------


class FakeStore:
    def __init__(self, cards: list, movements: list, owned: set[UUID]) -> None:
        self._cards, self._movements, self._owned = cards, movements, owned
        self.asked: list[tuple] = []

    def live_cards(self, user_id: UUID) -> list:
        self.asked.append(("live_cards", user_id))
        return self._cards

    def live_movements(self, user_id: UUID, card_id: UUID | None) -> list:
        self.asked.append(("live_movements", user_id, card_id))
        return self._movements

    def has_card(self, user_id: UUID, card_id: UUID) -> bool:
        self.asked.append(("has_card", user_id, card_id))
        return card_id in self._owned


def read_with(store: FakeStore) -> Read:
    @contextmanager
    def open_store():
        yield store

    return Read(open_store)


def test_read_cards_asks_the_store_for_the_users_live_cards() -> None:
    store = FakeStore(cards=["oro"], movements=[], owned=set())

    assert read_with(store).cards(USER) == ["oro"]
    assert store.asked == [("live_cards", USER)]


def test_read_movements_without_a_card_does_not_check_cards() -> None:
    store = FakeStore(cards=[], movements=["compra"], owned=set())

    assert read_with(store).movements(USER) == ["compra"]
    assert store.asked == [("live_movements", USER, None)]


def test_read_movements_of_an_owned_card() -> None:
    card = uuid4()
    store = FakeStore(cards=[], movements=["compra"], owned={card})

    assert read_with(store).movements(USER, card) == ["compra"]
    assert store.asked == [("has_card", USER, card), ("live_movements", USER, card)]


def test_read_movements_of_a_card_that_is_not_owned_fails() -> None:
    store = FakeStore(cards=[], movements=["compra"], owned=set())

    with pytest.raises(CardNotFound):
        read_with(store).movements(USER, uuid4())
