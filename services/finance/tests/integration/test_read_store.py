"""Las lecturas de SqlSyncStore: solo lo de la cuenta, solo lo vivo y en un orden estable. Y la app
real responde GET /cards y GET /movements con esos datos."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from finance_service.config import Settings
from finance_service.infrastructure.repositories import SqlSyncStore
from finance_service.main import create_app

DELETED = datetime(2026, 11, 20, tzinfo=UTC)
BASE = datetime(2026, 11, 25, 12, tzinfo=UTC)


@pytest.fixture
def store(engine) -> Iterator[SqlSyncStore]:
    # Sin índices, el orden de la respuesta no puede salir del plan de la consulta.
    with sessionmaker(engine)() as db, db.begin():
        db.execute(text("SET LOCAL enable_indexscan = off"))
        db.execute(text("SET LOCAL enable_bitmapscan = off"))
        yield SqlSyncStore(db)


@pytest.fixture
def account(insert, make_card, make_movement) -> dict:
    """Una cuenta con dos tarjetas vivas y una borrada, y otra cuenta ajena."""
    user = uuid4()
    # Insertadas al revés del orden esperado (por nombre), y con ids fijos en el orden contrario al
    # nombre: así ordenar solo por id (o por orden de inserción) también falla.
    zafiro = make_card(user_id=user, name="Zafiro", id=FIRST)
    azul = make_card(user_id=user, name="Azul", id=SECOND)
    borrada = make_card(user_id=user, name="Borrada", deleted_at=DELETED)
    ajena = make_card(name="Ajena")
    for card in (zafiro, azul, borrada, ajena):
        insert("cards", card)
    # Movimientos insertados del más viejo al más nuevo; se esperan del más nuevo al más viejo.
    viejo = make_movement(azul, occurred_at=BASE - timedelta(days=2))
    nuevo = make_movement(zafiro, occurred_at=BASE)
    medio = make_movement(azul, occurred_at=BASE - timedelta(days=1))
    quitado = make_movement(azul, occurred_at=BASE, deleted_at=DELETED)
    de_borrada = make_movement(borrada, occurred_at=BASE - timedelta(hours=1))
    otro = make_movement(ajena)
    for movement in (viejo, nuevo, medio, quitado, de_borrada, otro):
        insert("movements", movement)
    return {
        "user": user,
        "cards": {"zafiro": zafiro, "azul": azul, "borrada": borrada, "ajena": ajena},
        "movements": {"viejo": viejo, "nuevo": nuevo, "medio": medio, "de_borrada": de_borrada},
    }


def test_live_cards_are_the_accounts_not_deleted_cards_by_name(store, account) -> None:
    cards = store.live_cards(account["user"])

    assert [card.value.name for card in cards] == ["Azul", "Zafiro"]


def test_live_movements_are_the_accounts_newest_first(store, account) -> None:
    movements = store.live_movements(account["user"], None)

    names = ("nuevo", "de_borrada", "medio", "viejo")
    expected = [account["movements"][name]["id"] for name in names]
    assert [movement.id for movement in movements] == expected


def test_live_movements_of_one_card(store, account) -> None:
    movements = store.live_movements(account["user"], account["cards"]["azul"]["id"])

    assert [movement.id for movement in movements] == [
        account["movements"]["medio"]["id"],
        account["movements"]["viejo"]["id"],
    ]


def test_has_card_is_true_only_for_the_accounts_cards_even_deleted(store, account) -> None:
    user, cards = account["user"], account["cards"]

    assert store.has_card(user, cards["azul"]["id"])
    assert store.has_card(user, cards["borrada"]["id"])
    assert not store.has_card(user, cards["ajena"]["id"])
    assert not store.has_card(user, uuid4())


def test_the_real_app_answers_with_the_stored_data(account, database_url) -> None:
    headers = {"X-User-Id": str(account["user"])}
    with TestClient(create_app(Settings(database_url=database_url))) as client:
        cards = client.get("/cards", headers=headers).json()["data"]
        azul = str(account["cards"]["azul"]["id"])
        movements = client.get("/movements", params={"card_id": azul}, headers=headers)

    assert [card["data"]["name"] for card in cards] == ["Azul", "Zafiro"]
    assert [m["card"]["id"] for m in movements.json()["data"]] == [azul, azul]


FIRST = UUID("00000000-0000-4000-8000-000000000001")
SECOND = UUID("00000000-0000-4000-8000-000000000002")


def test_cards_with_the_same_name_keep_a_stable_order(store, insert, make_card) -> None:
    user = uuid4()
    # Se insertan al revés: sin índices, la base las devolvería en este orden si no desempatara.
    insert("cards", make_card(user_id=user, id=SECOND, name="Oro"))
    insert("cards", make_card(user_id=user, id=FIRST, name="Oro"))

    assert [card.id for card in store.live_cards(user)] == [FIRST, SECOND]


def test_movements_at_the_same_time_keep_a_stable_order(
    store, insert, make_card, make_movement
) -> None:
    card = make_card()
    insert("cards", card)
    insert("movements", make_movement(card, id=SECOND, occurred_at=BASE))
    insert("movements", make_movement(card, id=FIRST, occurred_at=BASE))

    movements = store.live_movements(card["user_id"], None)

    assert [movement.id for movement in movements] == [FIRST, SECOND]
