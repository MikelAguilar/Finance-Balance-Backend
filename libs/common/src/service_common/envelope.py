"""Formato común de todas las respuestas de la API:

    {"success": bool, "code": int, "data": ..., "message": str | None, "errors": [...]}

`code` repite el código HTTP. Cada error lleva `code` (texto estable en inglés: la app decide con
él, nunca con el mensaje), `field` (qué dato falló, o null) y `message` (en español, para mostrar).
Este es el único lugar donde se decide la forma: los servicios usan `ok` y `ApiException`, y los
manejadores de abajo dan la misma forma a los errores que no escribimos nosotros.
"""

from collections.abc import Mapping

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorItem(BaseModel):
    code: str
    field: str | None = None
    message: str


class ApiResponse[T](BaseModel):
    success: bool
    code: int
    data: T | None = None
    message: str | None = None
    errors: list[ErrorItem] = Field(default_factory=list)


def ok[T](data: T, *, code: int = status.HTTP_200_OK, message: str | None = None) -> ApiResponse[T]:
    return ApiResponse[T](success=True, code=code, data=data, message=message)


class ApiException(StarletteHTTPException):
    """Un error que decidimos nosotros: su código HTTP, su `code` y su mensaje."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        field: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(status_code, message, headers=dict(headers) if headers else None)
        self.code = code
        self.field = field
        self.message = message


VALIDATION_MESSAGE = "Hay campos con errores."
INVALID_VALUE = "El valor no es válido."
UNEXPECTED = "Ocurrió un error inesperado."

# Errores HTTP que no lanzamos con ApiException (rutas inexistentes, método equivocado…).
GENERIC: dict[int, tuple[str, str]] = {
    status.HTTP_401_UNAUTHORIZED: (
        "unauthorized",
        "Falta iniciar sesión o la sesión no es válida.",
    ),
    status.HTTP_403_FORBIDDEN: ("forbidden", "No tienes permiso para esto."),
    status.HTTP_404_NOT_FOUND: ("not_found", "La ruta no existe."),
    status.HTTP_405_METHOD_NOT_ALLOWED: (
        "method_not_allowed",
        "El método no está permitido en esta ruta.",
    ),
}

# Mensajes de validación que vale la pena decir en español; el resto usa INVALID_VALUE.
VALIDATION_MESSAGES = {
    "missing": "El campo es obligatorio.",
    "extra_forbidden": "Este campo no se acepta.",
    "string_too_short": "El valor es demasiado corto.",
    "string_too_long": "El valor es demasiado largo.",
    "value_error": INVALID_VALUE,
}
# Pydantic antepone esto al mensaje de un ValueError nuestro (que ya está en español).
VALUE_ERROR_PREFIX = "Value error, "
# Dónde viene el dato: no forma parte del nombre del campo.
LOCATIONS = {"body", "query", "path", "header", "cookie"}


def failure(
    status_code: int,
    message: str,
    errors: list[ErrorItem],
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = ApiResponse[None](success=False, code=status_code, message=message, errors=errors)
    return JSONResponse(jsonable_encoder(body), status_code=status_code, headers=headers)


def field_name(location: tuple[object, ...]) -> str | None:
    parts = list(location[1:] if location and location[0] in LOCATIONS else location)
    name = ""
    for part in parts:
        name += f"[{part}]" if isinstance(part, int) else f".{part}" if name else str(part)
    return name or None


def validation_item(error: Mapping[str, object]) -> ErrorItem:
    code = str(error["type"])
    message = str(error.get("msg", ""))
    if code == "value_error" and message.startswith(VALUE_ERROR_PREFIX):
        message = message.removeprefix(VALUE_ERROR_PREFIX)
    else:
        message = VALIDATION_MESSAGES.get(code, INVALID_VALUE)
    # En un JSON roto, la «ubicación» es la posición del carácter que falló, no un campo.
    field = None if code == "json_invalid" else field_name(tuple(error.get("loc", ())))
    return ErrorItem(code=code, field=field, message=message)


async def on_http_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, StarletteHTTPException)
    if isinstance(error, ApiException):
        item = ErrorItem(code=error.code, field=error.field, message=error.message)
    else:
        code, message = GENERIC.get(error.status_code, ("http_error", INVALID_VALUE))
        item = ErrorItem(code=code, message=message)
    return failure(error.status_code, item.message, [item], error.headers)


async def on_validation_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    items = [validation_item(item) for item in error.errors()]
    return failure(status.HTTP_422_UNPROCESSABLE_CONTENT, VALIDATION_MESSAGE, items)


async def on_unexpected_error(_: Request, __: Exception) -> JSONResponse:
    # Sin detalles: el mensaje real puede revelar rutas, consultas o datos internos.
    item = ErrorItem(code="internal_error", message=UNEXPECTED)
    return failure(status.HTTP_500_INTERNAL_SERVER_ERROR, UNEXPECTED, [item])


def add_envelope_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, on_http_error)
    app.add_exception_handler(RequestValidationError, on_validation_error)
    app.add_exception_handler(Exception, on_unexpected_error)
