import datetime
import pathlib
import tomllib
from dataclasses import dataclass

from total_history.overrides import cites

ACTIONS = ("set", "remove", "picture", "unasked")
PICTURE_ACTIONS = ("picture", "unasked")
CLAIMS = ("made by", "made in the realm")


@dataclass(frozen=True)
class WorkOverride:
    work: str
    work_id: str
    action: str
    civilization: str = ""
    civilization_id: str = ""
    claim: str = ""
    image: str = ""
    source: str = ""
    quote: str = ""
    page: str = ""
    retrieved: datetime.date | None = None
    note: str = ""

    @property
    def who(self) -> str:
        return f"{self.civilization or self.action}, {self.work}"


def load_work_overrides(path: pathlib.Path) -> list[WorkOverride]:
    entries = tomllib.loads(path.read_text()).get("work", []) if path.exists() else []
    overrides = [WorkOverride(**entry) for entry in entries]
    seen = set()
    for override in overrides:
        who = override.who
        if override.action not in ACTIONS:
            raise ValueError(f"{who}: a work override sets or removes a civilization's claim, or changes the picture")
        if override.action in PICTURE_ACTIONS:
            if override.civilization_id or not override.note.strip():
                raise ValueError(f"{who}: a picture override names no civilization and gives its reason in the note")
        elif not override.civilization_id:
            raise ValueError(f"{who}: a claim override names the civilization")
        if override.action == "set":
            if override.claim not in CLAIMS:
                raise ValueError(f"{who}: a set claim is one of {', '.join(CLAIMS)}")
            if not cites(override.source, override.page) or not override.quote.strip():
                raise ValueError(f"{who}: an override cites an https page, or a book with its page, and quotes it")
            if not isinstance(override.retrieved, datetime.date):
                raise ValueError(f"{who}: an override gives the date its source was read")
        if override.action == "remove" and not override.note.strip():
            raise ValueError(f"{who}: removing a claim gives its reason in the note")
        key = (override.civilization_id or override.action, override.work_id)
        if key in seen:
            raise ValueError(f"{who}: one override per civilization and work")
        seen.add(key)
    return overrides
