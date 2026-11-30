"""Lectura de lo vivo de una cuenta (GET /cards y GET /movements), para probar a mano.

La app no lo usa: sincroniza con POST /sync y calcula los totales en el teléfono. Aquí solo se lee,
nunca se escribe.
"""

from uuid import UUID

from finance_service.application.ports import OpenReadStore
from finance_service.domain.download import CardMovement, Stored
from finance_service.domain.model import Card


class CardNotFound(Exception):
    """La tarjeta no es de la cuenta (o no existe): para quien pregunta, es lo mismo."""


class Read:
    def __init__(self, open_store: OpenReadStore) -> None:
        self._open_store = open_store

    def cards(self, user_id: UUID) -> list[Stored[Card]]:
        with self._open_store() as store:
            return store.live_cards(user_id)

    def movements(self, user_id: UUID, card_id: UUID | None = None) -> list[Stored[CardMovement]]:
        with self._open_store() as store:
            if card_id is not None and not store.has_card(user_id, card_id):
                raise CardNotFound
            return store.live_movements(user_id, card_id)
