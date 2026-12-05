"""Strict, line-oriented ERP CSV and MES JSONL file adapters."""

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .validation import is_token


ERP_HEADER = (
    "schema_version", "source", "message_id", "site_id", "order_id", "line_id",
    "order_revision", "line_count", "period", "product_id", "material_id",
    "planned_good_value", "planned_good_unit", "planned_input_value",
    "planned_input_unit", "occurred_at",
)
IDENTIFIERS = ("site_id", "order_id", "line_id", "product_id", "material_id", "batch_id", "event_type")
REVISIONS = ("order_revision", "fact_revision")
REFERENCE_FIELDS = (*IDENTIFIERS, *REVISIONS, "message_id", "occurred_at")
CSV_FIELD = re.compile(r'(?:"(?:[^"\r\n]|"")*"|[^,"\r\n]*)(?=,|$)')
JSON_SPACE = re.compile(r"[ \t\r\n]*")


def source_identity(payload):
    if not isinstance(payload, dict):
        return {}
    return {
        **{field: payload[field] if is_token(payload[field]) else None
           for field in IDENTIFIERS if field in payload},
        **{field: payload[field] if type(payload[field]) is int and payload[field] > 0 else None
           for field in REVISIONS if field in payload},
    }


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


def _erp_integer(value):
    if re.fullmatch(r"[0-9]+", value):
        try:
            return int(value.lstrip("0") or "0")
        except ValueError:
            pass
    return value


def _reference_prefix(raw, header):
    """Recover complete CSV fields up to the first parser error."""
    text = raw.decode("utf-8", errors="surrogateescape").removesuffix("\n").removesuffix("\r")
    references = {}
    position = 0
    for field in header:
        match = CSV_FIELD.match(text, position)
        if not match:
            break
        try:
            value = next(csv.reader([match[0]], strict=True))[0] if match[0] else ""
        except csv.Error:
            break
        if field in REFERENCE_FIELDS:
            if header.count(field) != 1:
                references[field] = None
            elif field == "order_revision":
                references[field] = _erp_integer(value)
            else:
                references[field] = value
        position = match.end() + 1
        if position > len(text):
            break
    return references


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
            for field in ("schema_version", "order_revision", "line_count"):
                if field in row:
                    row[field] = _erp_integer(row[field])
            if len(values) != len(header):
                yield Record("ERP", name, number, line, None, "Wrong number of ERP columns.",
                             row)
                continue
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
    for field in REFERENCE_FIELDS:
        matches = [item for key, item in value.pairs if key == field]
        if matches:
            references[field] = matches[0] if len(matches) == 1 else None
    return source_identity(references) | {
        field: references[field] for field in ("message_id", "occurred_at")
        if isinstance(references.get(field), str)
    }


def _object_prefix(decoder, text):
    """Recover top-level fields, including duplicate keys with damaged values."""
    if not text.startswith("{"):
        return None
    pairs = []
    position = 1
    while position < len(text):
        try:
            position = JSON_SPACE.match(text, position).end()
            key, position = decoder.raw_decode(text, position)
            if not isinstance(key, str):
                break
            pairs.append((key, None))
            position = JSON_SPACE.match(text, position).end()
            if text[position:position + 1] != ":":
                break
            position = JSON_SPACE.match(text, position + 1).end()
            value, position = decoder.raw_decode(text, position)
        except (ValueError, RecursionError):
            break
        position = JSON_SPACE.match(text, position).end()
        delimiter = text[position:position + 1]
        if delimiter not in ("", ",", "}"):
            break
        pairs[-1] = (key, value)
        if delimiter != ",":
            break
        position += 1
    return _Object(pairs)


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant {value}.")


MES_DECODER = json.JSONDecoder(object_pairs_hook=_Object, parse_constant=_invalid_constant)


def recover_mes_references(raw):
    # Surrogates mark damaged bytes. Only unique, valid top-level identity fields
    # are eligible for linkage, and this result never becomes a source payload.
    text = raw.decode("utf-8", errors="surrogateescape").lstrip(" \t\r\n")
    return _json_references(_object_prefix(MES_DECODER, text))


def mes_records(path):
    name = str(Path(path))
    with open(path, "rb") as stream:
        for number, line in enumerate(stream, 1):
            value = None
            try:
                raw_text = line.decode("utf-8").lstrip(" \t\r\n")
                value, end = MES_DECODER.raw_decode(raw_text)
                if raw_text[end:].strip(" \t\r\n"):
                    raise ValueError("Unexpected content after the JSON object.")
                payload = _convert(value)
                # The canonical encoding must itself be valid UTF-8.
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (ValueError, UnicodeError, RecursionError) as error:
                references = (_json_references(value) if value is not None else
                              recover_mes_references(line))
                yield Record("MES", name, number, line, None, f"Malformed MES JSONL: {error}",
                             references)
                continue
            yield Record("MES", name, number, line, payload)
