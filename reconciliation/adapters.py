"""Strict, line-oriented ERP CSV and MES JSONL file adapters."""

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path


ERP_HEADER = (
    "schema_version", "source", "message_id", "site_id", "order_id", "line_id",
    "order_revision", "line_count", "period", "product_id", "material_id",
    "planned_good_value", "planned_good_unit", "planned_input_value",
    "planned_input_unit", "occurred_at",
)
LINK_FIELDS = ("message_id", "site_id", "order_id", "line_id", "occurred_at")


@dataclass(frozen=True)
class Record:
    source: str
    file_name: str
    line_number: int
    raw: bytes
    payload: object
    error: str | None = None
    references: dict | None = None


def _csv_row(raw):
    return next(csv.reader([raw.decode("utf-8").removesuffix("\n").removesuffix("\r")],
                           strict=True))


def _reference_prefix(raw, header):
    # Tolerate damage elsewhere while preserving the original bytes for review.
    row = next(csv.reader([raw.decode("utf-8", errors="replace").rstrip("\r\n")]))
    return {field: value for field, value in zip(header, row)
            if field in LINK_FIELDS and header.count(field) == 1}


def erp_records(path):
    name = str(Path(path))
    with open(path, "rb") as stream:
        raw = stream.readline()
        try:
            header = tuple(_csv_row(raw))
        except (UnicodeError, csv.Error):
            header = ()
        if header != ERP_HEADER:
            yield Record("ERP", name, 1, raw, None, "ERP CSV header must match the v1 contract.")
            for number, line in enumerate(stream, 2):
                yield Record("ERP", name, number, line, None, "Invalid ERP CSV header.",
                             _reference_prefix(line, header))
            return
        for number, line in enumerate(stream, 2):
            try:
                values = _csv_row(line)
            except (UnicodeError, csv.Error):
                yield Record("ERP", name, number, line, None, "Invalid UTF-8 or CSV row.",
                             _reference_prefix(line, header))
                continue
            row = dict(zip(header, values))
            if len(values) != len(header):
                yield Record("ERP", name, number, line, None, "Wrong number of ERP columns.",
                             row)
                continue
            for field in ("schema_version", "order_revision", "line_count"):
                value = row[field]
                if re.fullmatch(r"[0-9]+", value):
                    try:
                        row[field] = int(value.lstrip("0") or "0")
                    except ValueError:
                        pass
            yield Record("ERP", name, number, line, row)


class _Object:
    def __init__(self, pairs):
        self.pairs = pairs


def _convert(value):
    if isinstance(value, _Object):
        result = {}
        for key, item in value.pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field {key!r}.")
            result[key] = _convert(item)
        return result
    if isinstance(value, list):
        return [_convert(item) for item in value]
    return value


def _json_references(value):
    if not isinstance(value, _Object):
        return {}
    references = {}
    for field in LINK_FIELDS:
        matches = [item for key, item in value.pairs if key == field]
        if len(matches) == 1 and isinstance(matches[0], str):
            references[field] = matches[0]
    return references


def _object_prefix(decoder, text):
    """Recover complete top-level pairs before a syntax error."""
    if not text.startswith("{"):
        return None
    pairs = []
    position = 1
    while position < len(text):
        try:
            position += len(text[position:]) - len(text[position:].lstrip(" \t\r\n"))
            key, position = decoder.raw_decode(text, position)
            if not isinstance(key, str):
                break
            position += len(text[position:]) - len(text[position:].lstrip(" \t\r\n"))
            if text[position:position + 1] != ":":
                break
            position += 1
            position += len(text[position:]) - len(text[position:].lstrip(" \t\r\n"))
            value, position = decoder.raw_decode(text, position)
        except (ValueError, RecursionError):
            break
        pairs.append((key, value))
        position += len(text[position:]) - len(text[position:].lstrip(" \t\r\n"))
        if text[position:position + 1] != ",":
            break
        position += 1
    return _Object(pairs)


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant {value}.")


def mes_records(path):
    name = str(Path(path))
    decoder = json.JSONDecoder(object_pairs_hook=_Object, parse_constant=_invalid_constant)
    with open(path, "rb") as stream:
        for number, line in enumerate(stream, 1):
            value = None
            raw_text = None
            try:
                raw_text = line.decode("utf-8").lstrip(" \t\r\n")
                value, end = decoder.raw_decode(raw_text)
                if raw_text[end:].strip(" \t\r\n"):
                    raise ValueError("Unexpected content after the JSON object.")
                payload = _convert(value)
                # The canonical encoding must itself be valid UTF-8.
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (ValueError, UnicodeError, RecursionError) as error:
                if value is None and raw_text is not None:
                    value = _object_prefix(decoder, raw_text)
                yield Record("MES", name, number, line, None, f"Malformed MES JSONL: {error}",
                             _json_references(value))
                continue
            yield Record("MES", name, number, line, payload)
