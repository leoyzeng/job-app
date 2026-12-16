"""Learning from what you change: each change is reviewed, and what it teaches is kept in the right place.

When you fill in or change a field yourself, Job App works out what that change means before saving it:

* ``alternative``: the list did not offer your value as written, so you chose the option that stands for it
  ("Computer Engineering" for "Electrical and Computer Engineering"). Kept in ``data/alternates.json`` for
  that value, and used first next time a list lacks your exact value, at every autonomy setting.
* ``answer``: your answer to this question. Saved to your answers; a correction of a value taken from your
  profile beats the profile next time the same question comes up.
* ``entry_fact``: a detail of one of your positions or schools (a job title your profile was missing). Put
  into that entry of your profile when the profile had nothing there; otherwise noted for you.
* ``profile_fix``: you changed a value that came from your profile, and the new one looks like a correction
  of the profile itself. Saved as an answer for this question and noted, so you can fix the profile.
* ``this_job``: only for this application. Kept in this application's record, not reused.

Plain code classifies every change first. An agent (the change reviewer) looks only at the changes code
cannot settle: text you rewrote in a field the app had filled. Code then checks what the agent said: an
alternative must be one of the options shown, a sensitive question is only ever saved as your own answer,
and nothing ever changes your profile except to fill in a value it was missing.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from ..agents.runner import AgentError
from ..forms.fill import match_option, norm
from ..paths import Paths

log = logging.getLogger("jobapp.review")

KINDS = ("alternative", "answer", "entry_fact", "profile_fix", "this_job")
CHOICE_KINDS = {"select", "radio", "combobox", "choice", "multiselect", "checkbox_group", "search_select"}


@dataclass
class Change:
    key: str
    label: str
    section: str = ""
    kind: str = "text"
    options: list[str] = field(default_factory=list)
    app_value: Any = None            # what the app had put there, if anything
    wanted: Any = None               # the value the app meant to enter (your profile or saved answer)
    app_source: str = ""             # profile, resume, saved_answer, inferred...
    picked: str = ""                 # how the app chose its option when the list lacked your value
    user_value: Any = None
    sensitive: bool = False
    entry: Optional[dict] = None     # {"kind": "experience", "index": 1, "attr": "title", "profile": ""}


@dataclass
class Verdict:
    kind: str
    why: str = ""
    by: str = "code"                 # code or agent


def _offered(value: Any, options: list[str]) -> bool:
    return isinstance(value, str) and bool(value) and match_option(value, options) is not None


def single(value: Any) -> Any:
    """One chosen value: a list with one item (a search list's pill) counts as that item."""
    if isinstance(value, list) and len(value) == 1:
        return value[0]
    return value


def _stands_for(wanted: Any, chosen: Any, options: list[str]) -> bool:
    """You chose ``chosen`` from a list that did not offer ``wanted`` as written. A search list shows its options
    only while you search, so there an option different from your value is enough."""
    if not isinstance(wanted, str) or not wanted.strip() or not isinstance(chosen, str) or not chosen.strip():
        return False
    if norm(wanted) == norm(chosen):
        return False
    if not options:
        return True
    return chosen in options and not _offered(wanted, options)


def by_code(c: Change) -> Optional[Verdict]:
    """What plain code can tell about one change, or None when it needs the reviewer."""
    if c.entry is not None:
        if c.entry.get("kind") not in ("experience", "education") or not c.entry.get("attr"):
            return Verdict("this_job", "Part of one entry of a repeated section; kept for this application.")
        if not str(c.entry.get("profile") or "").strip():
            return Verdict("entry_fact", "Your profile had nothing here.")
        if c.kind in CHOICE_KINDS and _stands_for(c.entry.get("profile"), single(c.user_value), c.options):
            return Verdict("alternative", "The list did not offer your profile's value, and you chose this option.")
        return Verdict("this_job", "A detail of one entry that differs from your profile; kept for this application.")
    if c.sensitive:
        return Verdict("answer", "A sensitive question: saved exactly as you answered it.")
    if c.app_source == "ai_draft":
        return Verdict("answer", "Your version of a drafted answer: kept as a sample of your writing.")
    if c.app_value in (None, "", []) and c.wanted in (None, "", []):
        return Verdict("answer", "You answered a question the app left for you.")
    is_choice = c.kind in CHOICE_KINDS
    chosen = single(c.user_value)
    if is_choice and isinstance(c.wanted, str) and c.wanted and isinstance(chosen, str):
        if _stands_for(c.wanted, chosen, c.options) and (not c.options or not _offered(c.wanted, c.options)):
            if c.options or c.picked or c.app_value in (None, "", []):
                return Verdict("alternative", f"The list did not offer '{c.wanted}', and you chose '{chosen}' for it.")
        if c.picked and (chosen in c.options or not c.options):
            return Verdict("alternative", f"You chose a different option than the app's pick for '{c.wanted}'.")
        return Verdict("answer", "The list offered the app's value, and you chose another: your answer differs.")
    if is_choice:
        return Verdict("answer", "You chose another option.")
    return None


SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "kind": {"type": "string", "enum": ["answer", "profile_fix", "this_job"]},
                    "why": {"type": "string"},
                },
                "required": ["key", "kind", "why"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


class ChangeReviewer:
    def __init__(self, paths: Paths, ask):
        self.paths = paths
        self.ask = ask

    def _instructions(self) -> str:
        return ((self.paths.prompts / "shared_rules.md").read_text(encoding="utf-8") + "\n\n"
                + (self.paths.prompts / "change_reviewer.md").read_text(encoding="utf-8"))

    async def review(self, changes: list[Change], job: Optional[dict] = None) -> dict[str, Verdict]:
        """A verdict for every change: code first, the reviewer agent for the rest, "answer" if it cannot run."""
        out: dict[str, Verdict] = {}
        unclear: list[Change] = []
        for c in changes:
            verdict = by_code(c)
            if verdict is None:
                unclear.append(c)
            else:
                out[c.key] = verdict
        if unclear and self.ask is not None:
            request = {"job": job or {}, "changes": [
                {"key": c.key, "label": c.label, "section": c.section, "kind": c.kind, "app_value": c.app_value,
                 "app_value_came_from": c.app_source, "user_value": c.user_value} for c in unclear[:30]]}
            try:
                reply = await self.ask(name="change_reviewer", instructions=self._instructions(),
                                       prompt=json.dumps(request, ensure_ascii=False, indent=1, default=str),
                                       schema=SCHEMA)
                for item in (reply.data or {}).get("verdicts") or []:
                    key, kind = str(item.get("key") or ""), str(item.get("kind") or "")
                    if key in {c.key for c in unclear} and kind in ("answer", "profile_fix", "this_job"):
                        out[key] = Verdict(kind, " ".join(str(item.get("why") or "").split())[:200], by="agent")
            except AgentError as exc:
                log.warning("The change reviewer could not run (%s); saving the changes as answers.", exc.kind)
        for c in unclear:
            out.setdefault(c.key, Verdict("answer", "Saved as your answer to this question."))
        return out


def demo_review(request: dict) -> dict:
    """Sample-data mode's stand-in: a rewrite that keeps most of the app's words is a profile fix."""
    verdicts = []
    for c in request.get("changes") or []:
        before = set(norm(str(c.get("app_value") or "")).split())
        after = set(norm(str(c.get("user_value") or "")).split())
        overlap = len(before & after) / len(before | after) if before | after else 0
        kind = "profile_fix" if c.get("app_value_came_from") in ("profile", "resume") and overlap >= 0.5 else "answer"
        verdicts.append({"key": c.get("key", ""), "kind": kind, "why": "Sample-data mode."})
    return {"verdicts": verdicts}


def describe(change: Change) -> dict:
    return asdict(change)
