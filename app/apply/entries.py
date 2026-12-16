"""Repeated sections of a form (work experience, education): how many entries are on the form, how many are
in your profile, and which profile value goes in each field of each entry.

Forms number their entries ("Work Experience 1", "Education 2"), and the form reader records that heading
as each field's section. So a field in "Work Experience 2" belongs to your second most recent position.
Everything suggested here comes from your confirmed profile; the agent still decides and the fill tool
still checks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from ..forms.fill import degree_option, match_option, norm
from ..forms.model import Field, Reading
from ..profile.models import Facts

KINDS = {
    "experience": re.compile(r"^(work experience|experience|employment( history)?|work history|professional experience)$",
                             re.I),
    "education": re.compile(r"^(education|education history|academic history)$", re.I),
    "websites": re.compile(r"^(websites?|web sites?|links|social (network |media )?(urls?|links)|online profiles?)$",
                           re.I),
}
LINKEDIN = re.compile(r"linked ?in", re.I)
NUMBERED = re.compile(r"^(?P<base>.*?)\s*(?P<n>\d{1,2})$")

# Said when your value is not among a list's options: fill it as it is, and the form engine picks the option
# your autonomy setting allows (a learned alternative, or the closest match), or reports the options shown.
NOT_OFFERED = (" Not offered as written: fill this value as it is. The fill tool picks a learned alternative or the "
               "closest option your autonomy setting allows, or tells you the options so you can call need_user.")

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


@dataclass
class Place:
    kind: str       # experience or education
    index: int      # 0 for the first entry


def kind_of(heading: str) -> Optional[str]:
    text = " ".join(str(heading or "").split())
    for kind, pattern in KINDS.items():
        if pattern.match(text):
            return kind
    return None


def place_of(section: str) -> Optional[Place]:
    """'Work Experience 2' -> experience, index 1."""
    match = NUMBERED.match(" ".join(str(section or "").split()))
    if not match:
        return None
    kind = kind_of(match.group("base"))
    return Place(kind, int(match.group("n")) - 1) if kind else None


def base_of(section: str) -> str:
    match = NUMBERED.match(" ".join(str(section or "").split()))
    return match.group("base") if match else " ".join(str(section or "").split())


def websites(facts: Facts, reading: Optional[Reading] = None) -> list[str]:
    """Your links for a Websites section: personal site, GitHub, then LinkedIn, unless the form asks for
    LinkedIn in a field of its own."""
    links = facts.links
    found = [links.website, links.github]
    own_field = reading is not None and any(
        f.visible and LINKEDIN.search(f.label) and not place_of(f.section) for f in reading.fields)
    if not own_field:
        found.append(links.linkedin)
    out = []
    for link in found:
        link = (link or "").strip()
        if link and not link.lower().startswith(("http://", "https://")):
            link = "https://" + link
        if link and link not in out:
            out.append(link)
    return out


def in_profile(facts: Facts, kind: str, reading: Optional[Reading] = None) -> int:
    if kind == "websites":
        return len(websites(facts, reading))
    return len(facts.experience) if kind == "experience" else len(facts.education)


# "Cerebras Systems – Machine Learning Engineering Intern   May 2025 – Aug 2025"
_DATES = re.compile(r"\b((jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*)?(19|20)\d{2}\b"
                    r"|\b(present|current|now)\b|\b\d{1,2}/(19|20)?\d{2}\b", re.I)
_SEPARATORS = " \t-–—|,:;·•*()"


_PLACE = re.compile(r"^[A-Za-z .'-]+,\s*([A-Z]{2}|[A-Z][a-z]+( [A-Z][a-z]+)*)$|^(remote|hybrid|on-?site)$", re.I)


def title_from_resume(text: str, employer: str, location: str = "") -> str:
    """The job title on the resume line (or the line after it) that names the employer, or ""."""
    if not text or not employer.strip():
        return ""
    lines = [line.strip() for line in text.splitlines()]
    wanted = norm(employer)
    for i, line in enumerate(lines):
        if wanted not in norm(line):
            continue
        for candidate in (line, lines[i + 1] if i + 1 < len(lines) else ""):
            if candidate is not line and re.match(r"^\s*([-•·▪]|\*\s)", candidate):
                break                          # a bullet point: the role's description, not its title
            rest = re.sub(re.escape(employer.strip()), " ", candidate, flags=re.I) if candidate is line else candidate
            rest = _DATES.sub(" ", rest)
            rest = re.sub(r"^[#>\s]+", "", rest)
            rest = re.sub(r"\s{2,}", " ", rest).strip(_SEPARATORS + "–—")
            rest = rest.strip(_SEPARATORS)
            for part in (location, ):
                if part and norm(part) in norm(rest):
                    rest = re.sub(re.escape(part), " ", rest, flags=re.I).strip(_SEPARATORS)
            words = rest.split()
            if _PLACE.match(rest):
                continue
            if 1 <= len(words) <= 10 and re.search(r"[A-Za-z]", rest):
                return rest
        break
    return ""


def sections(reading: Reading, facts: Facts) -> list[dict]:  # noqa: C901
    """Each repeated section on the page with its add button, entries on the form, and entries in the profile."""
    out: dict[str, dict] = {}
    for button in reading.buttons:
        if button.role != "add":
            continue
        heading = base_of(button.section)
        kind = kind_of(heading)
        if kind is None or heading in out:
            continue
        out[heading] = {"section": heading, "kind": kind, "add_button": button.key, "on_form": 0,
                        "in_profile": in_profile(facts, kind, reading)}
    for heading, info in out.items():
        numbers = {place_of(f.section).index for f in reading.fields
                   if f.visible and place_of(f.section) and base_of(f.section).lower() == heading.lower()}
        info["on_form"] = len(numbers)
    return list(out.values())


def section_of_button(reading: Reading, facts: Facts, key: str) -> Optional[dict]:
    button = reading.button(key)
    if button is None:
        return None
    heading = base_of(button.section)
    return next((s for s in sections(reading, facts) if s["section"] == heading), None)


# --- values for one entry's fields -----------------------------------------------------------------


def month_year(text: str) -> tuple[str, str]:
    """('05', '2024') from 'May 2024', '2024-05', '05/2024'; ('', '2024') from '2024'."""
    text = str(text or "").strip().lower()
    year = re.search(r"(19|20)\d\d", text)
    month = ""
    for i, name in enumerate(MONTHS, start=1):
        if name[:3] in text:
            month = f"{i:02d}"
            break
    if not month:
        numeric = re.search(r"(?:^|[-/.\s])(\d{1,2})(?:[-/.\s]|$)", text.replace(year.group(0), " ") if year else text)
        if numeric and 1 <= int(numeric.group(1)) <= 12:
            month = f"{int(numeric.group(1)):02d}"
    return month, year.group(0) if year else ""


def _date_part(label: str) -> tuple[str, str]:
    """('start' | 'end' | '', 'month' | 'year' | 'date' | '') from a date field's label."""
    text = label.lower()
    when = "end" if re.search(r"\b(to|end|until|through)\b", text) else (
        "start" if re.search(r"\b(from|start|begin)\b", text) else "")
    part = "month" if "month" in text else "year" if "year" in text else "date"
    return when, part


def _date_value(raw: str, part: str, kind: str) -> str:
    month, year = month_year(raw)
    if part == "month":
        return month
    if part == "year":
        return year
    if kind in ("date", "month"):
        return f"{year}-{month}" if year and month else ""
    return f"{month}/{year}" if month and year else year


def suggest(f: Field, facts: Facts, date_order: dict[str, int], *, resume_text: str = "",
            reading: Optional[Reading] = None) -> Optional[dict]:
    """A value from the profile for one field of a numbered entry, or None.

    ``date_order`` counts the date fields seen so far in each entry, so that two fields both labelled
    "Month" are told apart: the first pair is the start, the second the end. ``resume_text`` is your
    resume as text, for a job title your profile is missing.
    """
    place = place_of(f.section)
    if place is None:
        return None
    label = f.label.lower()
    if place.kind == "websites":
        links = websites(facts, reading)
        if place.index >= len(links) or f.kind not in ("text", "url") or not re.search(r"url|link|web|site|address",
                                                                                         label):
            return None
        return {"value": links[place.index], "source": "profile",
                "note": f"Link {place.index + 1} of the links in your profile."}
    if place.kind == "experience":
        if place.index >= len(facts.experience):
            return None
        entry = facts.experience[place.index]
        value: Any = None
        if f.kind == "checkbox" and re.search(r"current|presently|still work", label):
            value = bool(entry.current)
        elif re.search(r"job title|position|role title|^title", label):
            value = entry.title
            if not value:
                value = title_from_resume(resume_text, entry.employer, entry.location)
                if value:
                    return {"value": value, "source": "resume",
                            "note": f"Your profile has no job title for position {place.index + 1} ({entry.employer}); "
                                    "this is the title on that line of your resume. Add it in Profile to fix this "
                                    "for every application."}
        elif re.search(r"company|employer|organi[sz]ation", label):
            value = entry.employer
        elif re.search(r"location|city", label):
            value = entry.location
        elif f.kind == "textarea" or re.search(r"description|responsibilit|duties|summary|achievements", label):
            value = "\n".join(f"- {h}" for h in entry.highlights) if entry.highlights else ""
        elif f.kind in ("text", "date", "month", "number") and re.search(r"month|year|date|from|to\b|start|end", label):
            value = _date_for(f, entry.start, entry.end, entry.current, place, date_order)
        if value in (None, ""):
            return None
        return {"value": value, "source": "resume",
                "note": f"From position {place.index + 1} in your profile ({entry.title} at {entry.employer})."}
    if place.index >= len(facts.education):
        return None
    entry = facts.education[place.index]
    value = None
    if re.search(r"school|university|college|institution", label):
        value = entry.school
    elif re.search(r"degree", label):
        value = entry.degree
    elif re.search(r"field of study|major|discipline|area of study|program", label):
        value = entry.field
    elif re.search(r"gpa|grade|overall result", label):
        value = entry.gpa
    elif f.kind in ("text", "date", "month", "number") and re.search(r"month|year|date|from|to\b|start|end", label):
        value = _date_for(f, entry.start, entry.end, False, place, date_order)
    if value in (None, ""):
        return None
    note = f"From education entry {place.index + 1} in your profile ({entry.school})."
    if f.options and isinstance(value, str):
        offered = (match_option(value, f.options) or next((o for o in f.options if norm(o) == norm(value)), None)
                   or (degree_option(value, f.options) if re.search(r"degree", label) else None))
        if offered is None:
            note += NOT_OFFERED
        else:
            value = offered
    return {"value": value, "source": "resume", "note": note}


ENTRY_ATTRS = {
    "experience": [("title", r"job title|position|role title|^title"), ("employer", r"company|employer|organi[sz]ation"),
                   ("location", r"location|city")],
    "education": [("school", r"school|university|college|institution"), ("degree", r"degree"),
                  ("field", r"field of study|major|discipline|area of study|program"), ("gpa", r"gpa|grade|overall result")],
}


def entry_of(f: Field, facts: Facts) -> Optional[dict]:
    """For a field of a numbered entry that holds one profile detail: which entry and detail, and the profile's
    value. {"kind": "experience", "index": 1, "attr": "title", "profile": "..."}, or None."""
    place = place_of(f.section)
    if place is None or place.kind not in ENTRY_ATTRS:
        return None
    label = f.label.lower()
    attr = next((name for name, pattern in ENTRY_ATTRS[place.kind] if re.search(pattern, label)), None)
    if attr is None:
        return None
    items = facts.experience if place.kind == "experience" else facts.education
    current = getattr(items[place.index], attr, "") if place.index < len(items) else ""
    return {"kind": place.kind, "index": place.index, "attr": attr, "profile": current or "",
            "exists": place.index < len(items)}


def _date_for(f: Field, start: str, end: str, current: bool, place: Place, date_order: dict[str, int]) -> Any:
    when, part = _date_part(f.label)
    slot = f"{place.kind}{place.index}|{part}"
    if not when:
        seen = date_order.get(slot, 0)
        date_order[slot] = seen + 1
        when = "start" if seen == 0 else "end"
    if when == "end" and current:
        return None
    return _date_value(start if when == "start" else end, part, f.kind) or None
