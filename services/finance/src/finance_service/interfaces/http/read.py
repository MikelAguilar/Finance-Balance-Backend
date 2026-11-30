"""GET /cards y GET /movements: lectura de lo vivo de la cuenta, para probar a mano. El gateway
los publica en /finance/cards y /finance/movements, con la misma verificación de sesión que /sync.

Cada registro tiene la misma forma que en POST /sync (las mismas funciones lo arman).
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status

from finance_service.application.read import CardNotFound, Read
from finance_service.interfaces.http.sync import ERROR, card_json, current_user, movement_json
from service_common.envelope import ApiException, ApiResponse, ok

router = APIRouter(tags=["finance"])

Records = ApiResponse[list[dict[str, Any]]]


def get_read(request: Request) -> Read:
    return request.app.state.read


@router.get("/cards", response_model=Records, responses={401: ERROR})
def cards(
    user_id: Annotated[UUID, Depends(current_user)], read: Annotated[Read, Depends(get_read)]
) -> Records:
    return ok([card_json(card) for card in read.cards(user_id)])


@router.get("/movements", response_model=Records, responses={401: ERROR, 404: ERROR, 422: ERROR})
def movements(
    user_id: Annotated[UUID, Depends(current_user)],
    read: Annotated[Read, Depends(get_read)],
    card_id: UUID | None = None,
) -> Records:
    try:
        found = read.movements(user_id, card_id)
    except CardNotFound:
        raise ApiException(
            status.HTTP_404_NOT_FOUND, "card_not_found", "La tarjeta no existe.", field="card_id"
        ) from None
    return ok([movement_json(movement) for movement in found])
