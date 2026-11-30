"""Endpoints de cuentas y sesiones. El gateway los publica bajo /auth."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)

from auth_service.application.use_cases import (
    AuthContext,
    Authenticate,
    ChangePassword,
    DeleteAccount,
    GetProfile,
    ListSessions,
    LogIn,
    LoginResult,
    LogOut,
    RefreshSession,
    RegisterUser,
    RevokeSession,
    UpdateProfile,
)
from auth_service.domain.errors import (
    EmailAlreadyRegistered,
    InvalidCredentials,
    InvalidToken,
    SessionNotFound,
    TooManyAttempts,
    WeakPassword,
    WrongCurrentPassword,
)
from auth_service.domain.model import MAX_PASSWORD_LENGTH, Session, User
from service_common.envelope import ApiException, ApiResponse, ok

router = APIRouter(tags=["auth"])

# auto_error=False: si falta el token, respondemos 401 nosotros (FastAPI daría 403).
bearer = HTTPBearer(auto_error=False)


def _without_control_characters(value: str) -> str:
    # Caracteres de control (nulo, tabulador, \x1f…): no se ven en pantalla y PostgreSQL no
    # admite el nulo (sería un error 500). Se rechazan aquí con 422.
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ValueError("El texto no puede contener caracteres de control.")
    return value


def _email_limits(value: str) -> str:
    # RFC 5321: parte local de hasta 64 caracteres y correo completo de hasta 254.
    local, _, _ = value.rpartition("@")
    if len(local) > 64 or len(value) > 254:
        raise ValueError("El correo es demasiado largo.")
    return value


Email = Annotated[EmailStr, AfterValidator(_email_limits)]
# Se recortan los espacios de los extremos: «   » queda vacío y se rechaza. Sirve para nombres,
# apellidos y dispositivos: se aceptan acentos, ñ, guiones, apóstrofos y espacios en medio.
ShortText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_without_control_characters),
]


class StrictRequest(BaseModel):
    """Base de los cuerpos de entrada: un campo desconocido es un error de quien llama."""

    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictRequest):
    email: Email
    # El mínimo lo valida el dominio; el máximo aquí evita procesar textos enormes.
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    first_name: ShortText
    # Todos los apellidos en un solo campo: «Aguilar García», o uno solo si la persona tiene uno.
    last_name: ShortText


class UserResponse(BaseModel):
    id: UUID
    email: str
    first_name: str
    last_name: str
    created_at: datetime

    @classmethod
    def from_user(cls, user: User) -> "UserResponse":
        return cls(
            id=user.id,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            created_at=user.created_at,
        )


class LoginRequest(StrictRequest):
    email: Email
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    device_id: ShortText
    device_name: ShortText


class RefreshRequest(StrictRequest):
    refresh_token: str = Field(max_length=200)


class ChangePasswordRequest(StrictRequest):
    current_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class DeleteAccountRequest(StrictRequest):
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class TokenResponse(BaseModel):
    token_type: Literal["bearer"] = "bearer"
    access_token: str
    access_token_expires_at: datetime
    refresh_token: str
    refresh_token_expires_at: datetime
    session_id: UUID

    @classmethod
    def from_result(cls, result: LoginResult) -> "TokenResponse":
        return cls(
            access_token=result.access_token,
            access_token_expires_at=result.access_token_expires_at,
            refresh_token=result.refresh_token,
            refresh_token_expires_at=result.refresh_token_expires_at,
            session_id=result.session_id,
        )


class UpdateProfileRequest(StrictRequest):
    """Solo cambia lo que se envía; un campo ausente queda como está."""

    first_name: ShortText | None = None
    last_name: ShortText | None = None

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _cannot_be_cleared(cls, value: object) -> object:
        # Solo corre si el campo viene en el cuerpo: el valor por defecto no se valida.
        if value is None:
            raise ValueError("El nombre y el apellido son obligatorios: no se pueden borrar.")
        return value


class SessionResponse(BaseModel):
    id: UUID
    device_name: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    # Para que la app marque «Este dispositivo» y no ofrezca cerrarlo desde la lista.
    current: bool

    @classmethod
    def from_session(cls, session: Session, current_session_id: UUID) -> "SessionResponse":
        return cls(
            id=session.id,
            device_name=session.device_name,
            created_at=session.created_at,
            last_used_at=session.last_used_at,
            expires_at=session.expires_at,
            current=session.id == current_session_id,
        )


def unauthorized(code: str, message: str) -> ApiException:
    # Los nombres de cabecera HTTP no distinguen mayúsculas: cambiarlas no cambia nada.
    headers = {"WWW-Authenticate": "Bearer"}  # pragma: no mutate
    return ApiException(status.HTTP_401_UNAUTHORIZED, code, message, headers=headers)


def weak_password(error: WeakPassword, field: str) -> ApiException:
    return ApiException(
        status.HTTP_422_UNPROCESSABLE_CONTENT, "weak_password", str(error), field=field
    )


def current_session(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AuthContext:
    """Exige un token de acceso válido cuya sesión siga activa."""
    if credentials is None:
        raise unauthorized("missing_token", "Falta el token de acceso.")
    authenticate: Authenticate = request.app.state.authenticate
    try:
        return authenticate.execute(credentials.credentials)
    except InvalidToken as error:
        raise unauthorized(
            "invalid_token", "Token inválido, vencido o de una sesión cerrada."
        ) from error


CurrentSession = Annotated[AuthContext, Depends(current_session)]


def get_register_user(request: Request) -> RegisterUser:
    return request.app.state.register_user


def get_log_in(request: Request) -> LogIn:
    return request.app.state.log_in


def get_refresh_session(request: Request) -> RefreshSession:
    return request.app.state.refresh_session


def get_change_password(request: Request) -> ChangePassword:
    return request.app.state.change_password


def get_log_out(request: Request) -> LogOut:
    return request.app.state.log_out


def get_get_profile(request: Request) -> GetProfile:
    return request.app.state.get_profile


def get_update_profile(request: Request) -> UpdateProfile:
    return request.app.state.update_profile


def get_list_sessions(request: Request) -> ListSessions:
    return request.app.state.list_sessions


def get_revoke_session(request: Request) -> RevokeSession:
    return request.app.state.revoke_session


def get_delete_account(request: Request) -> DeleteAccount:
    return request.app.state.delete_account


# Todas las respuestas de error tienen el formato común, con data en null.
ERROR = {"model": ApiResponse[None]}
UNAUTHORIZED = {401: ERROR}
INVALID = {422: ERROR}


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[UserResponse],
    responses={409: ERROR, **INVALID},
)
def register(
    body: RegisterRequest, register_user: Annotated[RegisterUser, Depends(get_register_user)]
) -> ApiResponse[UserResponse]:
    try:
        user = register_user.execute(body.email, body.password, body.first_name, body.last_name)
    except EmailAlreadyRegistered as error:
        raise ApiException(
            status.HTTP_409_CONFLICT, "email_taken", "El correo ya está registrado.", field="email"
        ) from error
    except WeakPassword as error:
        raise weak_password(error, "password") from error
    return ok(UserResponse.from_user(user), code=status.HTTP_201_CREATED)


@router.post(
    "/sessions",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[TokenResponse],
    responses={**UNAUTHORIZED, **INVALID, 429: ERROR},
)
def log_in(
    body: LoginRequest, use_case: Annotated[LogIn, Depends(get_log_in)]
) -> ApiResponse[TokenResponse]:
    try:
        result = use_case.execute(body.email, body.password, body.device_id, body.device_name)
    except InvalidCredentials as error:
        raise unauthorized("invalid_credentials", "Correo o contraseña incorrectos.") from error
    except TooManyAttempts as error:
        raise ApiException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too_many_attempts",
            str(error),
            headers={"Retry-After": str(error.retry_after_seconds)},
        ) from error
    return ok(TokenResponse.from_result(result), code=status.HTTP_201_CREATED)


@router.post(
    "/sessions/refresh",
    response_model=ApiResponse[TokenResponse],
    responses={**UNAUTHORIZED, **INVALID},
)
def refresh(
    body: RefreshRequest, use_case: Annotated[RefreshSession, Depends(get_refresh_session)]
) -> ApiResponse[TokenResponse]:
    try:
        return ok(TokenResponse.from_result(use_case.execute(body.refresh_token)))
    except InvalidToken as error:
        raise unauthorized(
            "invalid_refresh_token", "Refresh token inválido, vencido o ya usado."
        ) from error


@router.get("/sessions", response_model=ApiResponse[list[SessionResponse]], responses=UNAUTHORIZED)
def list_sessions(
    session: CurrentSession, use_case: Annotated[ListSessions, Depends(get_list_sessions)]
) -> ApiResponse[list[SessionResponse]]:
    return ok(
        [
            SessionResponse.from_session(item, session.session_id)
            for item in use_case.execute(session.user_id)
        ]
    )


# Va antes de /sessions/{session_id}: FastAPI prueba las rutas en orden.
@router.delete("/sessions/current", response_model=ApiResponse[None], responses=UNAUTHORIZED)
def log_out(
    session: CurrentSession, use_case: Annotated[LogOut, Depends(get_log_out)]
) -> ApiResponse[None]:
    use_case.execute(session.session_id)
    return ok(None, message="Sesión cerrada.")


@router.delete(
    "/sessions/{session_id}",
    response_model=ApiResponse[None],
    responses={**UNAUTHORIZED, 404: ERROR, **INVALID},
)
def revoke_session(
    session_id: UUID,
    session: CurrentSession,
    use_case: Annotated[RevokeSession, Depends(get_revoke_session)],
) -> ApiResponse[None]:
    try:
        use_case.execute(session.user_id, session_id)
    except SessionNotFound as error:
        raise ApiException(
            status.HTTP_404_NOT_FOUND, "session_not_found", "La sesión no existe."
        ) from error
    return ok(None, message="Dispositivo cerrado.")


# Solo para el gateway: lo consulta antes de pasar cada petición a /finance/* y le entrega el
# usuario a ese servicio en X-User-Id. Desde fuera el gateway responde 404, y no sale en Swagger.
# Es la única respuesta sin el formato común: forward_auth de Caddy deja pasar con un 2xx sin
# cuerpo.
@router.get("/verify", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
def verify_session(session: CurrentSession) -> Response:
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"X-User-Id": str(session.user_id)}
    )


@router.get("/me", response_model=ApiResponse[UserResponse], responses=UNAUTHORIZED)
def get_profile(
    session: CurrentSession, use_case: Annotated[GetProfile, Depends(get_get_profile)]
) -> ApiResponse[UserResponse]:
    try:
        return ok(UserResponse.from_user(use_case.execute(session.user_id)))
    except InvalidToken as error:
        raise unauthorized("account_not_found", "La cuenta ya no existe.") from error


@router.patch(
    "/me", response_model=ApiResponse[UserResponse], responses={**UNAUTHORIZED, **INVALID}
)
def update_profile(
    body: UpdateProfileRequest,
    session: CurrentSession,
    get_use_case: Annotated[GetProfile, Depends(get_get_profile)],
    update_use_case: Annotated[UpdateProfile, Depends(get_update_profile)],
) -> ApiResponse[UserResponse]:
    try:
        # Un cuerpo vacío ({}) no cambia nada: se devuelve el perfil tal como está.
        if body.model_fields_set:
            user = update_use_case.execute(
                session.user_id, first_name=body.first_name, last_name=body.last_name
            )
        else:
            user = get_use_case.execute(session.user_id)
    except InvalidToken as error:
        raise unauthorized("account_not_found", "La cuenta ya no existe.") from error
    return ok(UserResponse.from_user(user))


@router.delete(
    "/me",
    response_model=ApiResponse[None],
    responses={
        **UNAUTHORIZED,
        # 403 y no 401, igual que en /password: un 401 haría que la app cerrara la sesión.
        403: ERROR,
        **INVALID,
    },
)
def delete_account(
    body: DeleteAccountRequest,
    session: CurrentSession,
    use_case: Annotated[DeleteAccount, Depends(get_delete_account)],
) -> ApiResponse[None]:
    # Borrado lógico: la cuenta se conserva en la base, se cierran todas las sesiones y el correo
    # queda libre para un registro nuevo.
    try:
        use_case.execute(session.user_id, body.password)
    except WrongCurrentPassword as error:
        raise ApiException(
            status.HTTP_403_FORBIDDEN, "wrong_password", "La contraseña no es correcta."
        ) from error
    return ok(None, message="Cuenta eliminada.")


@router.put(
    "/password",
    response_model=ApiResponse[None],
    responses={
        **UNAUTHORIZED,
        # 403 y no 401: la app trata un 401 como «sesión cerrada» y borraría el token.
        403: ERROR,
        **INVALID,
    },
)
def change_password(
    body: ChangePasswordRequest,
    session: CurrentSession,
    use_case: Annotated[ChangePassword, Depends(get_change_password)],
) -> ApiResponse[None]:
    try:
        use_case.execute(
            session.user_id, session.session_id, body.current_password, body.new_password
        )
    except WrongCurrentPassword as error:
        raise ApiException(
            status.HTTP_403_FORBIDDEN, "wrong_password", "La contraseña actual no es correcta."
        ) from error
    except WeakPassword as error:
        raise weak_password(error, "new_password") from error
    return ok(None, message="Contraseña cambiada.")
