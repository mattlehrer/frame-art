"""Recognizing the same artist across museums that write names differently."""
import re
import unicodedata
from functools import lru_cache

# Spellings that the general rules below don't bring together.
ALIASES = {
    "rembrandt": "rembrandt van rijn",
    "francisco jose de goya y lucientes": "francisco de goya",
    "francisco de goya y lucientes": "francisco de goya",
}
NOBODY = re.compile(r"\b(unknown|anonymous|unidentified|artist|maker)\b|^anoniem$")


def _fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", plain.casefold()))


@lru_cache(maxsize=65536)
def key(name: str | None) -> str:
    """Equal keys mean the same artist. Empty means there is no particular artist.

    "After Rembrandt" or "Workshop of Rembrandt" keep their own keys on purpose.
    """
    name = name or ""
    match = re.fullmatch(r"\s*(.*?)\s*\((.*)\)\s*", name)
    if match:
        outer, inner = match.groups()
        # The Met writes "Goya (Francisco de Goya y Lucientes)": the full name is inside.
        # Otherwise the brackets hold a nationality or dates, which we drop.
        name = inner if set(_fold(outer).split()) & set(_fold(inner).split()) else outer
    folded = _fold(name)
    if NOBODY.search(folded):
        return ""
    return ALIASES.get(folded, folded)
