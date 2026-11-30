# Qué significa cada regla, para el `message` de la respuesta. Las que también usa la app tienen el
# mismo texto que contract/validation-cases.json (una prueba lo compara); las otras dos son solo de
# la subida.
RULE_MESSAGES = {
    "required": "Falta el campo o viene null.",
    "unknown": "El campo no existe en esta entidad.",
    "not_allowed": "El campo existe, pero no en este tipo de movimiento.",
    "type": "El tipo de JSON no es el esperado (por ejemplo, un booleano o un decimal donde va un "
    "entero, o un número donde va texto).",
    "range": "El valor está fuera de lo permitido.",
    "blank": "El texto está vacío o solo tiene espacios.",
    "too_long": "El texto pasa del largo máximo.",
    "format": "El texto no se puede leer como fecha o número.",
    "precision": "La tasa tiene más de 6 decimales.",
    "missing_offset": "La fecha y hora no trae offset (por ejemplo, -06:00).",
    "future": "La fecha está a más de 24 horas después de `now`.",
    "at_least_one": "La tarjeta necesita al menos un límite, personal o bancario.",
    "not_found": "El registro al que apunta no existe en tu cuenta.",
    "too_many": "La subida trae demasiados cambios.",
}


class InvalidField(ValueError):
    """Un dato de la app que no cumple una regla.

    `field` y `rule` son los mismos que usan los casos compartidos con la app
    (contract/validation-cases.json): así los dos lados rechazan lo mismo y por la misma razón.
    `path` dice dónde está el dato dentro de una subida (`changes.movements[2]`); vacío, en la raíz.
    """

    def __init__(self, field: str, rule: str, path: str = "") -> None:
        super().__init__(f"{path}: {field}: {rule}" if path else f"{field}: {rule}")
        self.field = field
        self.rule = rule
        self.path = path

    def at(self, path: str) -> "InvalidField":
        return InvalidField(self.field, self.rule, path)

    @property
    def location(self) -> str:
        """El campo con su ruta en la subida (`changes.movements[2].card.key`)."""
        return f"{self.path}.{self.field}" if self.path else self.field

    @property
    def message(self) -> str:
        return RULE_MESSAGES[self.rule]
