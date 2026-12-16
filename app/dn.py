"""Reading and comparing LDAP distinguished names (DNs), such as
CN=taskforge-users,CN=Users,DC=ADlab,DC=local (SPEC.md 7.2, requirement 7).

AD may hand back a group's DN with different upper/lower case or spacing than the configured
value, so two DNs are compared after parsing, ignoring case. The whole DN must match: a group
with the same short name somewhere else is a different group.

Pure Python (RFC 4514 rules), so the same code runs in the app, the tests and on Windows.
"""
from __future__ import annotations

HEX = "0123456789abcdefABCDEF"
# Characters that may follow a backslash as themselves (RFC 4514 section 3, plus '=' and space).
ESCAPABLE = ' "#+,;<=>\\'
MAX_DN_LENGTH = 1024

DN = tuple[tuple[tuple[str, str], ...], ...]


class DNError(ValueError):
    """Text that is not a valid DN."""


def _unescape(raw: str) -> str:
    """One attribute value with its backslash escapes turned back into characters."""
    out = bytearray()
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch != "\\":
            out += ch.encode("utf-8")
            i += 1
            continue
        if i + 1 >= len(raw):
            raise DNError("a DN ends with a lone backslash")
        nxt = raw[i + 1]
        if nxt in HEX and i + 2 < len(raw) and raw[i + 2] in HEX:
            out.append(int(raw[i + 1 : i + 3], 16))
            i += 3
        elif nxt in ESCAPABLE:
            out += nxt.encode("utf-8")
            i += 2
        else:
            raise DNError("a DN has a backslash before a character that needs none")
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        raise DNError("a DN holds bytes that are not UTF-8") from None


def _split(text: str, sep: str) -> list[str]:
    """Split on sep where it is not escaped by a backslash."""
    parts, current, i = [], [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            current.append(text[i : i + 2])
            i += 2
            continue
        if ch == sep:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _strip_unescaped(value: str) -> str:
    """Drop spaces around a value, but keep a space that is escaped ("\\ ")."""
    value = value.lstrip(" ")
    while value.endswith(" ") and not value.endswith("\\ "):
        value = value[:-1]
    return value


def parse(text: str) -> DN:
    """A DN as a comparable value: attribute types lower-cased, values case-folded, the parts of
    a multi-valued piece ("a=1+b=2") sorted. Raises DNError for anything malformed."""
    if not isinstance(text, str) or not text.strip():
        raise DNError("a DN is empty")
    if len(text) > MAX_DN_LENGTH:
        raise DNError(f"a DN is longer than {MAX_DN_LENGTH} characters")
    if "\x00" in text:
        raise DNError("a DN contains the NUL character")
    rdns = []
    for rdn_text in _split(text, ","):
        avas = []
        for ava_text in _split(rdn_text, "+"):
            pieces = _split(ava_text, "=")
            if len(pieces) < 2:
                raise DNError("a DN piece has no '='")
            attr = pieces[0].strip()
            value = _strip_unescaped("=".join(pieces[1:]))
            if not attr or not (attr.replace("-", "").isalnum() and attr.isascii()) or not attr[0].isalpha():
                raise DNError("a DN piece has a bad attribute name")
            if not value:
                raise DNError("a DN piece has an empty value")
            if value.startswith("#"):
                raise DNError("hex-encoded DN values are not accepted")
            avas.append((attr.lower(), _unescape(value).casefold()))
        rdns.append(tuple(sorted(avas)))
    return tuple(rdns)


def same(a: str, b: str) -> bool:
    """True if a and b name the same object. Anything that is not a valid DN never matches."""
    try:
        return parse(a) == parse(b)
    except DNError:
        return False


def domain_components(dn: DN) -> tuple[str, ...]:
    """The trailing DC= parts of a parsed DN, e.g. ("adlab", "local")."""
    out = []
    for rdn in reversed(dn):
        if len(rdn) == 1 and rdn[0][0] == "dc":
            out.append(rdn[0][1])
        else:
            break
    return tuple(reversed(out))
