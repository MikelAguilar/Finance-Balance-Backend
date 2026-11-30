"""El formato común de respuesta: {success, code, data, message, errors} en todo lo que responde un
servicio, también en los errores que no escribimos nosotros (404, 405, validación, fallos)."""

from uuid import UUID

from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, field_validator

from service_common.app import create_service_app
from service_common.envelope import ApiException, ApiResponse, ok


class Item(BaseModel):
    name: str
    quantity: int

    @field_validator("name")
    @classmethod
    def _no_x(cls, value: str) -> str:
        if value == "x":
            raise ValueError("El nombre no puede ser x.")
        return value


def make_client() -> TestClient:
    app = create_service_app(title="Prueba", production=True)

    @app.post("/items", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[Item])
    def create(item: Item) -> ApiResponse[Item]:
        return ok(item, code=status.HTTP_201_CREATED, message="Creado.")

    @app.get("/limited")
    def limited() -> None:
        raise ApiException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too_many_attempts",
            "Espera un momento.",
            headers={"Retry-After": "30"},
        )

    @app.get("/field-error")
    def field_error() -> None:
        raise ApiException(422, "positive", "Debe ser positivo.", field="cards[0].limit_cents")

    @app.get("/plain")
    def plain() -> None:
        raise ApiException(404, "session_not_found", "La sesión no existe.")

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("detalle interno que no debe salir")

    return TestClient(app, raise_server_exceptions=False)


def failure(code: int, message: str, errors: list[dict]) -> dict:
    return {"success": False, "code": code, "data": None, "message": message, "errors": errors}


def test_health_uses_the_envelope() -> None:
    response = make_client().get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "code": 200,
        "data": {"status": "ok"},
        "message": None,
        "errors": [],
    }


def test_success_carries_data_message_and_the_http_code() -> None:
    response = make_client().post("/items", json={"name": "café", "quantity": 2})

    assert response.status_code == 201
    assert response.json() == {
        "success": True,
        "code": 201,
        "data": {"name": "café", "quantity": 2},
        "message": "Creado.",
        "errors": [],
    }


def test_api_exception_keeps_status_headers_and_code() -> None:
    response = make_client().get("/limited")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "30"
    error = {"code": "too_many_attempts", "field": None, "message": "Espera un momento."}
    assert response.json() == failure(429, "Espera un momento.", [error])


def test_api_exception_can_point_to_a_field() -> None:
    response = make_client().get("/field-error")

    error = {"code": "positive", "field": "cards[0].limit_cents", "message": "Debe ser positivo."}
    assert response.json() == failure(422, "Debe ser positivo.", [error])


def test_not_found_message_is_the_one_we_wrote() -> None:
    response = make_client().get("/plain")

    error = {"code": "session_not_found", "field": None, "message": "La sesión no existe."}
    assert response.json() == failure(404, "La sesión no existe.", [error])


def test_unknown_route_is_a_not_found_envelope() -> None:
    response = make_client().get("/no-existe")

    assert response.status_code == 404
    error = {"code": "not_found", "field": None, "message": "La ruta no existe."}
    assert response.json() == failure(404, "La ruta no existe.", [error])


def test_wrong_method_is_a_method_not_allowed_envelope() -> None:
    response = make_client().delete("/health")

    assert response.status_code == 405
    message = "El método no está permitido en esta ruta."
    error = {"code": "method_not_allowed", "field": None, "message": message}
    assert response.json() == failure(405, message, [error])


def test_validation_lists_every_field_with_its_code() -> None:
    response = make_client().post("/items", json={"name": "x", "quantity": "muchos"})

    assert response.status_code == 422
    assert response.json() == failure(
        422,
        "Hay campos con errores.",
        [
            {"code": "value_error", "field": "name", "message": "El nombre no puede ser x."},
            {"code": "int_parsing", "field": "quantity", "message": "El valor no es válido."},
        ],
    )


def test_missing_field_says_it_is_required() -> None:
    response = make_client().post("/items", json={"name": "café"})

    error = {"code": "missing", "field": "quantity", "message": "El campo es obligatorio."}
    assert response.json() == failure(422, "Hay campos con errores.", [error])


def test_broken_json_has_no_field() -> None:
    response = make_client().post(
        "/items", content=b"{no es json", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert errors == [{"code": "json_invalid", "field": None, "message": "El valor no es válido."}]


def test_unexpected_failure_hides_the_details() -> None:
    response = make_client().get("/boom")

    assert response.status_code == 500
    message = "Ocurrió un error inesperado."
    assert response.json() == failure(
        500, message, [{"code": "internal_error", "field": None, "message": message}]
    )
    assert "detalle interno" not in response.text


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=2, max_length=3)


class Basket(BaseModel):
    items: list[Item]


def make_strict_client() -> TestClient:
    app = create_service_app(title="Prueba", production=True)

    @app.post("/limits")
    def limits(body: Limits) -> None: ...

    @app.post("/baskets")
    def baskets(body: Basket) -> None: ...

    @app.get("/things/{thing_id}")
    def thing(thing_id: UUID) -> None: ...

    @app.get("/bad-request")
    def bad_request() -> None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "texto que no se muestra")

    return TestClient(app)


def errors_of(response) -> list[dict]:
    assert response.status_code == 422
    return response.json()["errors"]


def test_short_text_and_unknown_fields_are_explained() -> None:
    errors = errors_of(make_strict_client().post("/limits", json={"code": "a", "extra": 1}))

    assert errors == [
        {"code": "string_too_short", "field": "code", "message": "El valor es demasiado corto."},
        {"code": "extra_forbidden", "field": "extra", "message": "Este campo no se acepta."},
    ]


def test_long_text_is_explained() -> None:
    errors = errors_of(make_strict_client().post("/limits", json={"code": "abcd"}))

    message = "El valor es demasiado largo."
    assert errors == [{"code": "string_too_long", "field": "code", "message": message}]


def test_a_field_inside_a_list_names_its_position() -> None:
    body = {"items": [{"name": "café", "quantity": 1}, {"name": "x", "quantity": 1}]}
    errors = errors_of(make_strict_client().post("/baskets", json=body))

    message = "El nombre no puede ser x."
    assert errors == [{"code": "value_error", "field": "items[1].name", "message": message}]


def test_a_bad_path_parameter_names_the_parameter() -> None:
    errors = errors_of(make_strict_client().get("/things/no-es-un-uuid"))

    message = "El valor no es válido."
    assert errors == [{"code": "uuid_parsing", "field": "thing_id", "message": message}]


def test_any_other_http_error_keeps_its_status_with_a_generic_code() -> None:
    response = make_strict_client().get("/bad-request")

    assert response.status_code == 400
    message = "El valor no es válido."
    assert response.json() == failure(
        400, message, [{"code": "http_error", "field": None, "message": message}]
    )
