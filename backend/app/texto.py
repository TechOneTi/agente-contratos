import re
import unicodedata


def normalizar_busca(valor) -> str | None:
    if valor is None:
        return None
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.casefold()


def so_digitos(valor) -> str | None:
    if valor is None:
        return None
    return re.sub(r"\D", "", str(valor))


def escapar_like(termo: str) -> str:
    return termo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def plural(n: int, singular: str, plural_: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural_ or singular + 's')}"
