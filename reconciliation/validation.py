"""Draft 2020-12 contracts and exact normalization at the gateway."""

import ipaddress
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import best_match


TOKEN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
PERIOD = r"^[0-9]{4}-(0[1-9]|1[0-2])$"
TIMESTAMP = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$"
DECIMAL = r"^[0-9]+(\.[0-9]+)?$"
RULE_VERSION = "steel-demo-v1"
SCHEMA_DIR = Path(__file__).with_name("contracts")
STRICT = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int
    ),
)


class InvalidSource(ValueError):
    def __init__(self, rule, detail):
        super().__init__(detail)
        self.rule = rule


def _validator(name):
    schema = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return STRICT(schema)


def canonical(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":"))


def is_token(value):
    return isinstance(value, str) and re.fullmatch(TOKEN, value) is not None


def time_key(value):
    if not isinstance(value, str) or re.fullmatch(TIMESTAMP, value) is None:
        raise ValueError("Expected an explicit UTC timestamp ending in Z.")
    second, _, fraction = value[:-1].partition(".")
    datetime.fromisoformat(second)
    return second, fraction.rstrip("0")


def clock_utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def valid_period(value):
    return isinstance(value, str) and re.fullmatch(PERIOD, value) and value[:4] != "0000"


def grams(value, unit, *, positive=False):
    if unit not in ("kg", "tonne"):
        raise InvalidSource("UNSUPPORTED_UNIT", f"Unsupported unit {unit!r}.")
    if not isinstance(value, str) or re.fullmatch(DECIMAL, value) is None:
        raise InvalidSource("INVALID_QUANTITY", "Use an unsigned ordinary decimal string.")
    whole, _, fraction = value.partition(".")
    places = 3 if unit == "kg" else 6
    if len(fraction) > places:
        raise InvalidSource("INVALID_QUANTITY", f"{unit} permits at most {places} fractional digits.")
    whole = whole.lstrip("0") or "0"
    if len(whole) > 10:
        raise InvalidSource("INVALID_QUANTITY", "Measurement exceeds 1,000,000,000 kg.")
    total = int(Decimal(f"{whole}.{fraction or '0'}").scaleb(places))
    if total > 10**12 or (positive and total == 0):
        raise InvalidSource("INVALID_QUANTITY", "Measurement is outside the permitted range.")
    return total


def kg(value):
    sign = "-" if value < 0 else ""
    whole, fraction = divmod(abs(value), 1000)
    return f"{sign}{whole}.{fraction:03d}"


def validate(record):
    if record.error:
        raise InvalidSource("MALFORMED_RECORD", record.error)
    p = record.payload
    if not isinstance(p, dict):
        raise InvalidSource("INVALID_CONTRACT", "A source payload must be an object.")
    if type(p.get("schema_version")) is not int or p["schema_version"] != 1:
        raise InvalidSource("UNSUPPORTED_SCHEMA_VERSION", "Expected integer schema_version 1.")
    if record.source == "MES" and p.get("event_type") not in ("batch_actual", "line_complete"):
        raise InvalidSource("UNSUPPORTED_EVENT_TYPE", "Expected batch_actual or line_complete.")
    kind = "erp" if record.source == "ERP" else p["event_type"]
    required_ids = ("message_id", "site_id", "order_id", "line_id", "product_id")
    if kind in ("erp", "batch_actual"):
        required_ids += ("material_id",)
    if kind == "batch_actual":
        required_ids += ("batch_id",)
    if any(not is_token(p.get(field)) for field in required_ids):
        bad = next(field for field in required_ids if not is_token(p.get(field)))
        raise InvalidSource("INVALID_CONTRACT", f"{bad} must be a case-sensitive ID token.")
    if kind == "batch_actual" and type(p.get("fact_revision")) is int:
        if p["fact_revision"] == 1 and (
            p.get("supersedes_message_id") is not None or "correction_reason" in p
        ):
            raise InvalidSource("INVALID_FACT_REVISION", "The first fact must have a null predecessor and no correction reason.")
        if p["fact_revision"] > 1 and (
            not is_token(p.get("supersedes_message_id"))
            or not isinstance(p.get("correction_reason"), str)
            or not p["correction_reason"].strip()
        ):
            raise InvalidSource("INVALID_FACT_REVISION", "A correction requires its immediate predecessor and a reason.")
    failure = best_match(VALIDATORS[kind].iter_errors(p))
    if failure:
        field = ".".join(map(str, failure.absolute_path))
        rule = "INVALID_CONTRACT"
        if field == "occurred_at":
            rule = "INVALID_TIMESTAMP"
        elif field.endswith("unit"):
            rule = "UNSUPPORTED_UNIT"
        elif field.endswith("value"):
            rule = "INVALID_QUANTITY"
        raise InvalidSource(rule, f"{field}: {failure.message}" if field else failure.message)
    try:
        time_key(p["occurred_at"])
    except ValueError as error:
        raise InvalidSource("INVALID_TIMESTAMP", str(error)) from error
    if kind == "erp":
        if not valid_period(p["period"]):
            raise InvalidSource("INVALID_PERIOD", "Use a real YYYY-MM period.")
        return {
            "good": grams(p["planned_good_value"], p["planned_good_unit"], positive=True),
            "input": grams(p["planned_input_value"], p["planned_input_unit"], positive=True),
        }
    if kind == "batch_actual":
        return {field: grams(**p[field]) for field in ("good", "scrap", "consumed")}
    return {}


VALIDATORS = {
    "erp": _validator("erp_order_line.v1.schema.json"),
    "batch_actual": _validator("mes_batch_actual.v1.schema.json"),
    "line_complete": _validator("mes_line_complete.v1.schema.json"),
    "export": _validator("accepted_actual.v1.schema.json"),
}
