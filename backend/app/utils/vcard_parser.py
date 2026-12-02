"""
Utilities for importing contacts from vCard files.

The iOS Contacts app exports vCards with a few details that simple line-based
parsers often miss: folded lines, item-prefixed fields, escaped separators, and
occasionally quoted-printable values.  Keep the parser dependency-free so the
bulk import endpoint works in the existing backend image.
"""

from __future__ import annotations

import quopri
import re
from dataclasses import dataclass
from typing import Iterable, Optional


VCardContact = dict[str, str]


@dataclass
class VCardProperty:
    name: str
    params: dict[str, list[str]]
    value: str


def parse_vcard_file(text: str) -> list[VCardContact]:
    """Parse a vCard file into normalized contact dictionaries."""
    contacts: list[VCardContact] = []

    for card_lines in _iter_cards(_unfold_lines(text)):
        contact = _parse_card(card_lines)
        if _has_importable_value(contact):
            contacts.append(contact)

    return contacts


def vcard_to_dataframe_format(parsed_contacts: list[VCardContact]) -> tuple[list[str], list[VCardContact]]:
    """Return stable DataFrame columns plus rows for the political importer."""
    columns = ["first_name", "last_name", "full_name", "phone", "email", "address", "notes"]
    rows: list[VCardContact] = []

    for contact in parsed_contacts:
        rows.append({column: contact.get(column, "") for column in columns})

    return columns, rows


def _unfold_lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []

    for line in lines:
        if not line:
            unfolded.append("")
            continue
        if line[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)

    return unfolded


def _iter_cards(lines: Iterable[str]) -> Iterable[list[str]]:
    current: list[str] = []
    in_card = False

    for raw_line in lines:
        line = raw_line.strip()
        upper = line.upper()

        if upper == "BEGIN:VCARD":
            current = []
            in_card = True
            continue
        if upper == "END:VCARD":
            if in_card:
                yield current
            current = []
            in_card = False
            continue
        if in_card:
            current.append(raw_line)


def _parse_card(lines: list[str]) -> VCardContact:
    contact: VCardContact = {}
    phones: list[str] = []
    emails: list[str] = []
    addresses: list[str] = []
    notes: list[str] = []

    for line in lines:
        prop = _parse_property(line)
        if prop is None:
            continue

        value = _clean_value(prop.value, prop.params)
        if not value:
            continue

        if prop.name == "N":
            parts = _split_escaped(value, ";")
            last_name = _join_name_parts(parts[0:1])
            first_name = _join_name_parts(parts[1:3])
            prefix = _join_name_parts(parts[3:4])
            suffix = _join_name_parts(parts[4:5])
            contact["first_name"] = _join_non_empty([prefix, first_name]) or contact.get("first_name", "")
            contact["last_name"] = _join_non_empty([last_name, suffix]) or contact.get("last_name", "")
        elif prop.name == "FN":
            contact["full_name"] = value
        elif prop.name == "TEL":
            phones.append(value)
        elif prop.name == "EMAIL":
            emails.append(value)
        elif prop.name == "ADR":
            address = _format_address(value)
            if address:
                addresses.append(address)
        elif prop.name in {"ORG", "TITLE", "NOTE"}:
            notes.append(value)

    if not contact.get("first_name") and contact.get("full_name"):
        first_name, last_name = _split_full_name(contact["full_name"])
        contact["first_name"] = first_name
        if last_name:
            contact["last_name"] = last_name
    elif not contact.get("full_name"):
        contact["full_name"] = _join_non_empty([contact.get("first_name"), contact.get("last_name")])

    if phones:
        contact["phone"] = _dedupe_preserve_order(phones)[0]
    if emails:
        contact["email"] = _dedupe_preserve_order(emails)[0]
    if addresses:
        contact["address"] = _dedupe_preserve_order(addresses)[0]
    if notes:
        contact["notes"] = "\n".join(_dedupe_preserve_order(notes))

    return {key: value for key, value in contact.items() if value}


def _parse_property(line: str) -> Optional[VCardProperty]:
    if ":" not in line:
        return None

    raw_name, raw_value = line.split(":", 1)
    parts = raw_name.split(";")
    name = parts[0].split(".")[-1].upper()
    params: dict[str, list[str]] = {}

    for raw_param in parts[1:]:
        if "=" in raw_param:
            key, value = raw_param.split("=", 1)
            params.setdefault(key.upper(), []).extend(value.strip('"').split(","))
        else:
            params.setdefault("TYPE", []).append(raw_param)

    return VCardProperty(name=name, params=params, value=raw_value)


def _clean_value(value: str, params: dict[str, list[str]]) -> str:
    value = value.strip()
    encodings = {item.upper() for item in params.get("ENCODING", [])}

    if "QUOTED-PRINTABLE" in encodings:
        charset = (params.get("CHARSET") or ["utf-8"])[0] or "utf-8"
        try:
            value = quopri.decodestring(value).decode(charset, errors="replace")
        except LookupError:
            value = quopri.decodestring(value).decode("utf-8", errors="replace")

    return _unescape_value(value).strip()


def _unescape_value(value: str) -> str:
    value = value.replace("\\n", "\n").replace("\\N", "\n")
    value = value.replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
    return re.sub(r"[ \t]+", " ", value)


def _format_address(value: str) -> str:
    parts = [_clean_address_part(part) for part in _split_escaped(value, ";")]
    return _join_non_empty(parts)


def _clean_address_part(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" ,")


def _split_full_name(full_name: str) -> tuple[str, str]:
    parts = full_name.split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _split_escaped(value: str, separator: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    escaped = False

    for char in value:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            current.append(char)
            continue
        if char == separator:
            parts.append(_unescape_value("".join(current)).strip())
            current = []
            continue
        current.append(char)

    parts.append(_unescape_value("".join(current)).strip())
    return parts


def _join_name_parts(parts: list[str]) -> str:
    expanded: list[str] = []
    for part in parts:
        expanded.extend(_split_escaped(part, ","))
    return _join_non_empty(expanded)


def _join_non_empty(parts: Iterable[Optional[str]]) -> str:
    return " ".join(str(part).strip() for part in parts if part and str(part).strip())


def _dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []

    for value in values:
        normalized = value.strip()
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            result.append(normalized)

    return result


def _has_importable_value(contact: VCardContact) -> bool:
    return any(contact.get(field) for field in ("first_name", "last_name", "full_name", "phone", "email"))
