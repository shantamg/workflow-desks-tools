'meeting speakers'

import re
from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FIELDS = ("name", "status", "evidence")


def speaker_key(name):
    return " ".join(str(name).casefold().split())


def _is_label(value):
    return isinstance(value, str) and bool(speaker_key(value))


def speaker_records(speakers):

    if speakers is None:
        return []
    if isinstance(speakers, dict):
        records = []
        for n, (label, name) in enumerate(speakers.items(), 1):
            if not (_is_label(label) and _is_label(name)):
                raise ValueError(f"speakers entry {n} is not one label to one name")
            records.append({"label": label, "name": name})
        return records
    if isinstance(speakers, list):
        if all(_is_label(label) for label in speakers):
            return [{"label": label} for label in speakers]
        if all(isinstance(row, dict) for row in speakers):
            for i, row in enumerate(speakers):
                if not _is_label(row.get("label")):
                    raise ValueError(f"speakers[{i}].label must be a nonblank string")
                for field in FIELDS:
                    if field not in row:
                        continue
                    if field == "name" and not _is_label(row[field]):
                        raise ValueError(f"speakers[{i}].name must be a nonblank string")
                    if not isinstance(row[field], str):
                        raise ValueError(f"speakers[{i}].{field} must be a string")
            return speakers
    raise ValueError("speakers must be a list of speaker records, a list of labels, or {label: name}")


REVIEW_SCHEDULE_FIELDS = ("due_date", "event_date", "time", "timezone", "certainty", "owner_attention")
SCHEDULE_DATE = "{} must be a valid YYYY-MM-DD"
SCHEDULE_BOTH = "use either due_date or event_date so time refers to one date"
SCHEDULE_TIME = "time must be HH:MM in 24-hour time"
SCHEDULE_ZONE = "timezone must be an IANA timezone or a UTC offset such as +05:30"
SCHEDULE_CERTAINTY = "certainty must be firm or tentative"
SCHEDULE_ATTENTION = "owner_attention must be true or false"
SCHEDULE_ATTENTION_DATE = "owner_attention requires an action with a due_date or event_date"

SCHEDULE_PROBLEMS = frozenset((SCHEDULE_DATE.format("due_date"), SCHEDULE_DATE.format("event_date"), SCHEDULE_BOTH,
                               SCHEDULE_TIME, SCHEDULE_ZONE, SCHEDULE_CERTAINTY, SCHEDULE_ATTENTION,
                               SCHEDULE_ATTENTION_DATE))

SPEAKER_PROBLEM = re.compile(r"speakers entry \d+ is not one label to one name|speakers\[\d+\]\.(label|name) must be a "
                             r"nonblank string|speakers\[\d+\]\.(name|status|evidence) must be a string|speakers must "
                             r"be a list of speaker records, a list of labels, or \{label: name\}")


def review_schedule_problems(item):

    problems = []
    for field in ("due_date", "event_date"):
        value = item.get(field)
        if value is None:
            continue
        try:
            if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError:
            problems.append(SCHEDULE_DATE.format(field))
    if item.get("due_date") is not None and item.get("event_date") is not None:
        problems.append(SCHEDULE_BOTH)
    clock = item.get("time")
    if clock is not None and (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)):
        problems.append(SCHEDULE_TIME)
    zone = item.get("timezone")
    if zone is not None and not (isinstance(zone, str) and re.fullmatch(r"[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]", zone)):
        try:
            if not isinstance(zone, str):
                raise ValueError
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            problems.append(SCHEDULE_ZONE)
    if item.get("certainty") not in (None, "firm", "tentative"):
        problems.append(SCHEDULE_CERTAINTY)
    attention = item.get("owner_attention")
    if attention is not None and not isinstance(attention, bool):
        problems.append(SCHEDULE_ATTENTION)
    if attention is True and (item.get("kind") != "action" or not (item.get("due_date") or item.get("event_date"))):
        problems.append(SCHEDULE_ATTENTION_DATE)
    return problems
