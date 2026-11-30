from fastapi import APIRouter
from pydantic import BaseModel

from service_common.envelope import ApiResponse, ok

router = APIRouter()


class HealthResponse(BaseModel):
    status: str


@router.get("/health", response_model=ApiResponse[HealthResponse])
def health() -> ApiResponse[HealthResponse]:
    return ok(HealthResponse(status="ok"))
