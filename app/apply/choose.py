"""When a list does not offer your exact answer: learned alternatives, then the closest match.

Forms word the same thing differently ("Masters" for "Master of Science") and often lack your exact
answer ("Electrical and Computer Engineering" is not in a Field of Study list that has "Computer Engineering").
Job App decides in this order, and only as far as your autonomy setting allows:

1. an exact match (the form engine's own rules);
2. an alternative you accepted before for the same value, learned from your corrections
   (``data/alternates.json``; you can see and delete them on the Answers screen);
3. with "closest match" or more: the option chooser, an agent that reads the question, your value and every
   option offered, and picks the one that means the same, or the closest reasonable one, or none.
   Code then checks its pick is one of the options. A sensitive question only ever takes an option that
   means the same as your own saved answer, never a "close" one.

Every pick other than an exact match is put on your review list with its reason.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field as F

from ..agents.runner import AgentError
from ..core.jsonfile import read_json, write_json_atomic
from ..forms.fill import match_option, norm
from ..forms.model import Field
from ..paths import Paths

log = logging.getLogger("jobapp.choose")

AUTONOMY = ("exact", "close", "high")


def topic_of(field: Field) -> str:
    """What kind of value a field holds, for keeping alternatives apart ("degree", "field of study")."""
    if field.category and field.category != "other":
        return field.category.split(":", 1)[-1]
    return norm(field.label)[:60]


# --- alternatives you taught Job App -------------------------------------------------------------


class Alternative(BaseModel):
    option: str
    times: int = 1
    learned: str = ""                 # when
    source: str = "you"              # you: from your correction; accepted: an agent's pick you kept
    sites: list[str] = F(default_factory=list)


class AlternateEntry(BaseModel):
    value: str                        # your value, as in your profile or saved answer
    topic: str = ""
    alternatives: list[Alternative] = F(default_factory=list)


class AlternateFile(BaseModel):
    entries: list[AlternateEntry] = F(default_factory=list)


class AlternateStore:
    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> AlternateFile:
        try:
            return AlternateFile.model_validate(read_json(self.path))
        except Exception:  # noqa: BLE001 - missing or damaged: start empty
            return AlternateFile()

    def _save(self, data: AlternateFile) -> None:
        write_json_atomic(self.path, data.model_dump(mode="json"))

    def all(self) -> list[AlternateEntry]:
        return self._load().entries

    def for_value(self, value: str, topic: str = "") -> list[str]:
        """Alternatives for a value, most used first; the same topic before others."""
        found: list[tuple[int, int, str]] = []
        for entry in self._load().entries:
            if norm(entry.value) != norm(value):
                continue
            same = 0 if (not topic or not entry.topic or entry.topic == topic) else 1
            for alt in entry.alternatives:
                found.append((same, -alt.times, alt.option))
        return [option for _, _, option in sorted(found)]

    def learn(self, value: str, option: str, *, topic: str = "", source: str = "you", site: str = "") -> str:
        """Remember that ``option`` stands for ``value``. Returns 'created', 'used again' or 'same'."""
        value, option = " ".join(str(value).split()), " ".join(str(option).split())
        if not value or not option or norm(value) == norm(option):
            return "same"
        data = self._load()
        entry = next((e for e in data.entries if norm(e.value) == norm(value) and e.topic == topic), None)
        if entry is None:
            entry = AlternateEntry(value=value, topic=topic)
            data.entries.append(entry)
        alt = next((a for a in entry.alternatives if norm(a.option) == norm(option)), None)
        now = datetime.now().isoformat(timespec="seconds")
        if alt is None:
            entry.alternatives.append(Alternative(option=option, learned=now, source=source,
                                                  sites=[site] if site else []))
            what = "created"
        else:
            alt.times += 1
            alt.learned = now
            if source == "you":
                alt.source = "you"
            if site and site not in alt.sites:
                alt.sites = (alt.sites + [site])[-10:]
            what = "used again"
        self._save(data)
        return what

    def remove(self, value: str, option: str) -> bool:
        data = self._load()
        changed = False
        for entry in data.entries:
            if norm(entry.value) == norm(value):
                before = len(entry.alternatives)
                entry.alternatives = [a for a in entry.alternatives if norm(a.option) != norm(option)]
                changed = changed or len(entry.alternatives) != before
        data.entries = [e for e in data.entries if e.alternatives]
        if changed:
            self._save(data)
        return changed

    def view(self) -> list[dict]:
        return [{"value": e.value, "topic": e.topic,
                 "alternatives": [a.model_dump(mode="json") for a in e.alternatives]} for e in self.all()]


# --- the option chooser ------------------------------------------------------------------------------


@dataclass
class Pick:
    option: str
    relation: str          # exact, learned, same, close, broader
    why: str = ""


SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["option", "relation", "why"],
    "properties": {
        "option": {"type": "string"},
        "relation": {"type": "string", "enum": ["same", "close", "broader", "none"]},
        "why": {"type": "string"},
    },
}


def clean_pick(data, options: list[str], *, allowed: tuple[str, ...]) -> Optional[Pick]:
    data = data if isinstance(data, dict) else {}
    relation = str(data.get("relation") or "")
    if relation not in allowed:
        return None
    option = next((o for o in options if norm(o) == norm(data.get("option"))), None)
    if option is None:
        return None
    why = " ".join(str(data.get("why") or "").split())[:200]
    return Pick(option, relation, why)


class OptionChooser:
    def __init__(self, paths: Paths, ask, alternates: Optional[AlternateStore] = None):
        self.paths = paths
        self.ask = ask
        self.alternates = alternates or AlternateStore(paths.data / "alternates.json")
        # Answers already given, so a retry or the next application with the same list does not ask again.
        self._seen: dict[tuple, Optional[Pick]] = {}

    def _instructions(self) -> str:
        return ((self.paths.prompts / "shared_rules.md").read_text(encoding="utf-8") + "\n\n"
                + (self.paths.prompts / "option_chooser.md").read_text(encoding="utf-8"))

    def learned(self, field: Field, wanted: str, options: list[str]) -> Optional[Pick]:
        for alternative in self.alternates.for_value(wanted, topic_of(field)):
            option = match_option(alternative, options)
            if option is not None:
                return Pick(option, "learned", f"You chose '{option}' for '{wanted}' before.")
        return None

    async def choose(self, field: Field, wanted: str, options: list[str], *, autonomy: str, sensitive: bool,
                     job: Optional[dict] = None) -> Optional[Pick]:
        """The option to use for ``wanted`` when none matches it exactly, or None to leave it for you."""
        if not options or not str(wanted).strip():
            return None
        learned = self.learned(field, wanted, options)
        if learned is not None:
            return learned
        if autonomy == "exact" or self.ask is None:
            return None
        allowed = ("same",) if sensitive else ("same", "close", "broader")
        memo = (norm(field.label), norm(wanted), tuple(norm(o) for o in options[:200]), allowed)
        if memo in self._seen:
            return self._seen[memo]
        request = {
            "question": field.label, "section": field.section, "kind": field.kind,
            "your_value": wanted, "options": options[:200], "sensitive": sensitive, "job": job or {},
        }
        try:
            reply = await self.ask(name="option_chooser", instructions=self._instructions(),
                                   prompt=json.dumps(request, ensure_ascii=False, indent=1), schema=SCHEMA)
        except AgentError as exc:
            log.warning("The option chooser could not run (%s).", exc.kind)
            return None
        pick = clean_pick(reply.data, options, allowed=allowed)
        if len(self._seen) > 500:
            self._seen.clear()
        self._seen[memo] = pick
        return pick


def demo_choose(request: dict) -> dict:
    """Sample-data mode's stand-in: the option sharing the most words with the value."""
    wanted = set(re.findall(r"[a-z0-9+#]+", str(request.get("your_value", "")).lower())) - {"and", "of", "the", "in"}
    best, score = "", 0.0
    for option in request.get("options") or []:
        words = set(re.findall(r"[a-z0-9+#]+", option.lower())) - {"and", "of", "the", "in"}
        if not words:
            continue
        overlap = len(wanted & words) / len(wanted | words)
        if overlap > score:
            best, score = option, overlap
    if score >= 0.6:
        return {"option": best, "relation": "same", "why": "It says the same thing."}
    if score >= 0.3 and not request.get("sensitive"):
        return {"option": best, "relation": "close", "why": "The closest option offered."}
    return {"option": "", "relation": "none", "why": ""}
