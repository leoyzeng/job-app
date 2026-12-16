"""Filling fields, the way each kind of control needs, and checking that every value took.

Each fill starts from a fresh reading, so the fields are found where they
are now, not where they were. After filling, the page is read again and each
field's value is compared with what was meant. Fields the rules in
classify.py mark as never filled or left for you are refused here, whoever
asks.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Optional

from pydantic import BaseModel

from .model import Field, Reading, is_empty
from .read import read_page

log = logging.getLogger("jobapp.forms")

OPTION_WAIT = 5.0
SEARCH_WAIT = 10.0      # per search in a search list; slow sites are fine, guessing is not
CLICK_TIMEOUT = 5000

# Called when no option matches the wanted value: (field, wanted, options seen) -> the option to use, or None.
# The application agent's tools supply it (learned alternatives, then the closest match, as Settings allow).
Choose = Optional[Callable[[Field, str, list[str]], Awaitable[Optional[str]]]]


class FillResult(BaseModel):
    key: str
    label: str = ""
    kind: str = ""
    status: str                     # ok, mismatch, failed, refused, missing
    wanted: Any = None
    now: Any = None
    message: str = ""
    chosen: Any = None              # the option(s) actually picked, when it differs from what was wanted
    seen: list[str] = []            # options the list showed, when none could be picked


class FillError(Exception):
    def __init__(self, message: str = "", seen: Optional[list] = None, chosen: Any = None):
        super().__init__(message)
        self.seen = list(seen or [])[:200]     # the options a list showed, when none could be picked
        self.chosen = chosen                    # what did go in, when only part of a list of values did


# --- matching a wanted value to the options on offer -----------------------------------------------

_STATES = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california", "co": "colorado",
    "ct": "connecticut", "de": "delaware", "fl": "florida", "ga": "georgia", "hi": "hawaii", "id": "idaho",
    "il": "illinois", "in": "indiana", "ia": "iowa", "ks": "kansas", "ky": "kentucky", "la": "louisiana",
    "me": "maine", "md": "maryland", "ma": "massachusetts", "mi": "michigan", "mn": "minnesota", "ms": "mississippi",
    "mo": "missouri", "mt": "montana", "ne": "nebraska", "nv": "nevada", "nh": "new hampshire", "nj": "new jersey",
    "nm": "new mexico", "ny": "new york", "nc": "north carolina", "nd": "north dakota", "oh": "ohio", "ok": "oklahoma",
    "or": "oregon", "pa": "pennsylvania", "ri": "rhode island", "sc": "south carolina", "sd": "south dakota",
    "tn": "tennessee", "tx": "texas", "ut": "utah", "vt": "vermont", "va": "virginia", "wa": "washington",
    "wv": "west virginia", "wi": "wisconsin", "wy": "wyoming", "dc": "district of columbia",
    "us": "united states", "usa": "united states",
}


def norm(text: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", str(text or "").lower()).split())


def _tokens(text: str) -> set[str]:
    out = set()
    for word in norm(text).split():
        out.update(_STATES.get(word, word).split())
    return out


def match_option(wanted: Any, options: Iterable[str]) -> Optional[str]:
    """The one option that means the wanted value, or None if there is no single clear match."""
    options = [o for o in options if o]
    w = norm(wanted)
    if not w:
        return None
    bare = lambda o: norm(re.sub(r"\([^)]*\)", " ", str(o)))  # noqa: E731 - "C (Programming Language)" -> "c"
    for test in (
        lambda o: norm(o) == w,
        lambda o: bare(o) == w,
        lambda o: norm(o).startswith(w + " "),
        lambda o: f" {w} " in f" {norm(o)} ",
        lambda o: w.startswith(norm(o) + " ") and len(norm(o)) >= 3,
        lambda o: _tokens(wanted) <= _tokens(o),
    ):
        found = [o for o in options if test(o)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            exact = [o for o in found if norm(o) == w]
            if len(exact) == 1:
                return exact[0]
            return None
    return None


def search_text(wanted: str) -> str:
    """What to type into a searchable dropdown: enough to narrow it, not so much that nothing matches."""
    text = str(wanted).strip()
    head = text.split(",")[0].strip()
    return (head or text)[:40]


def _as_date(value: str) -> str:
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    for fmt in ("%m/%d/%Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    raise FillError(f"'{text}' is not a date this field accepts (it needs a full date).")


# --- the strategies --------------------------------------------------------------------------------


def _css(key: str) -> str:
    return f'[data-jobapp-key="{key}"]'


async def _click_js(locator) -> None:
    await locator.evaluate("e => e.click()")


async def _click(locator) -> None:
    """A normal click, or the click event itself for controls the browser will not click."""
    try:
        await locator.click(timeout=4000)
    except Exception:  # noqa: BLE001
        await _click_js(locator)


async def _fill_text(frame, field: Field, value: Any) -> None:
    loc = frame.locator(_css(field.key)).first
    text = "" if value is None else str(value)
    if field.kind == "date":
        text = _as_date(text)
    if field.kind == "textarea" and await loc.evaluate("e => e.isContentEditable && e.tagName !== 'TEXTAREA'"):
        await _click(loc)
        await loc.evaluate("e => { e.innerText = ''; }")
        await loc.press_sequentially(text)
    else:
        await loc.fill(text, timeout=8000)
    try:
        await loc.blur()
    except Exception:  # noqa: BLE001 - validation on blur is a nicety
        pass


DEGREE_WORDS = (("doctor", ("doctor", "ph.d", "phd")), ("master", ("master",)), ("bachelor", ("bachelor",)),
                ("associate", ("associate",)))


def degree_option(degree: str, options: list[str]) -> Optional[str]:
    """The option for the same level of degree ("Master of Science" -> "Master's Degree"), if exactly one fits."""
    lowered = degree.lower()
    for _name, words in DEGREE_WORDS:
        if any(w in lowered for w in words):
            fits = [o for o in options if any(w in o.lower() for w in words)]
            return fits[0] if len(fits) == 1 else None
    return None


DEGREE_LABEL = re.compile(r"\bdegree\b", re.I)


async def _resolve(field: Field, wanted: Any, options: list[str], choose: Choose) -> Optional[str]:
    """The option that means the wanted value: an exact match (for a degree, the option for the same level),
    else what ``choose`` decides (or None)."""
    option = match_option(wanted, options)
    if option is None and isinstance(wanted, str) and DEGREE_LABEL.search(field.label or ""):
        option = degree_option(wanted, options)
    if option is None and choose is not None and options and str(wanted or "").strip():
        picked = await choose(field, str(wanted), list(options))
        option = next((o for o in options if picked is not None and norm(o) == norm(picked)), None)
    return option


async def _fill_select(frame, field: Field, value: Any, choose: Choose = None):
    loc = frame.locator(_css(field.key)).first
    if field.kind == "multiselect":
        wanted = value if isinstance(value, list) else [value]
        chosen = []
        for item in wanted:
            option = await _resolve(field, item, field.options, choose)
            if option is None:
                raise FillError(f"None of the choices matches '{item}'.", field.options)
            chosen.append(option)
        await loc.select_option(label=chosen, timeout=8000)
        return chosen
    option = await _resolve(field, value, field.options, choose)
    if option is None:
        raise FillError(f"None of the choices matches '{value}'.", field.options)
    await loc.select_option(label=option, timeout=8000)
    return option


async def _check(frame, selector: str, state: bool) -> None:
    loc = frame.locator(selector).first
    try:
        await loc.set_checked(state, timeout=3000)
    except Exception:  # noqa: BLE001 - inputs hidden behind styled labels
        if await loc.evaluate("e => e.checked === undefined ? e.getAttribute('aria-checked') === 'true' : e.checked") != state:
            await _click_js(loc)


async def _fill_radio(frame, field: Field, value: Any, choose: Choose = None):
    option = await _resolve(field, value, field.options, choose)
    if option is None:
        raise FillError(f"None of the choices matches '{value}'.", field.options)
    index = field.options.index(option)
    selector = _css(f"{field.key}#{index}")
    loc = frame.locator(selector).first
    if await loc.evaluate("e => e.getAttribute('role') === 'radio'"):
        await _click(loc)
    else:
        await _check(frame, selector, True)
    return option


async def _fill_checkbox(frame, field: Field, value: Any) -> None:
    state = value is True or norm(value) in ("yes", "true", "1", "checked", "on")
    loc = frame.locator(_css(field.key)).first
    if await loc.evaluate("e => e.getAttribute('role') === 'checkbox'"):
        if (await loc.get_attribute("aria-checked") == "true") != state:
            await _click(loc)
        return
    await _check(frame, _css(field.key), state)


async def _fill_checkbox_group(frame, field: Field, value: Any, choose: Choose = None):
    wanted = value if isinstance(value, list) else [value]
    chosen = []
    for item in wanted:
        option = await _resolve(field, item, field.options, choose)
        if option is None:
            raise FillError(f"None of the choices matches '{item}'.", field.options)
        chosen.append(option)
    for index, option in enumerate(field.options):
        await _check(frame, _css(f"{field.key}#{index}"), option in chosen)
    return chosen


async def _fill_choice(frame, field: Field, value: Any, choose: Choose = None):
    option = await _resolve(field, value, field.options, choose)
    if option is None:
        raise FillError(f"None of the choices matches '{value}'.", field.options)
    if norm(field.value) == norm(option):
        return option  # already chosen; clicking again would undo it on toggle buttons
    await _click(frame.locator(_css(f"{field.key}#{field.options.index(option)}")).first)
    return option


# --- lists that open: dropdowns, comboboxes, search lists -------------------------------------------

# A list that is open floats over the page and catches clicks meant for what is underneath, so it is
# closed after every pick and before every click. Workday's lists close only on a click outside them.
POPUPS = ("[data-behavior-click-outside-close], [data-automation-id=activeListContainer], [role=listbox], "
          "[role=menu], .select__menu")

_OPEN_POPUPS = """(sel) => [...document.querySelectorAll(sel)].filter((e) => {
    const r = e.getClientRects(); const s = getComputedStyle(e);
    return r.length && r[0].width > 0 && r[0].height > 0 && s.visibility !== "hidden" && s.display !== "none";
}).length"""

# A click on the page's background, sent to the page itself: it reaches no button, link or field.
_OUTSIDE_CLICK = """() => {
    const target = document.body;
    if (!target) return;
    for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
        const Event = type.startsWith("pointer") && window.PointerEvent ? PointerEvent : MouseEvent;
        target.dispatchEvent(new Event(type, {bubbles: true, cancelable: true, view: window, clientX: 1, clientY: 1}));
    }
}"""


async def open_popups(page) -> int:
    count = 0
    for frame in page.frames:
        try:
            count += await frame.evaluate(_OPEN_POPUPS, POPUPS)
        except Exception:  # noqa: BLE001 - a frame that is gone
            continue
    return count


async def close_popups(page) -> bool:
    """Close any open list. Returns True when none is left open."""
    if not await open_popups(page):
        return True
    try:
        await page.keyboard.press("Escape")
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(0.15)
    if not await open_popups(page):
        return True
    for frame in page.frames:
        try:
            if await frame.evaluate(_OPEN_POPUPS, POPUPS):
                await frame.evaluate(_OUTSIDE_CLICK)
        except Exception:  # noqa: BLE001
            continue
    await asyncio.sleep(0.3)
    return not await open_popups(page)


# Each option once: lists often wrap an option in another element that matches too.
_OPTIONS = """(els) => els.map((e, i) => {
    const r = e.getClientRects(); const s = getComputedStyle(e);
    const shown = r.length && r[0].width > 0 && r[0].height > 0 && s.visibility !== "hidden" && s.display !== "none";
    const inner = !els.some((o) => o !== e && e.contains(o));
    const text = (e.getAttribute("data-automation-label") || e.innerText || "").replace(/\\s+/g, " ").trim();
    return {i, text, ok: Boolean(shown && inner && text)};
})"""


async def _options_in(locator) -> list[tuple[int, str]]:
    try:
        found = await locator.evaluate_all(_OPTIONS)
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for item in found:
        if item["ok"] and norm(item["text"]) not in seen:
            seen.add(norm(item["text"]))
            out.append((item["i"], item["text"]))
    return out


async def _visible_options(frame, control) -> tuple[Any, list[tuple[int, str]]]:
    listbox = await control.get_attribute("aria-controls") or await control.get_attribute("aria-owns")
    candidates = []
    if listbox:
        candidates.append(frame.locator(f'[id="{listbox}"] [role=option]'))
    candidates.append(frame.locator("[role=listbox] [role=option]"))
    candidates.append(frame.locator("[role=option]"))
    candidates.append(frame.locator('[class*="menu"] [class*="option"]'))
    for locator in candidates:
        items = await _options_in(locator)
        if items:
            return locator, items
    return None, []


async def _click_option(option) -> None:
    """Click a choice in an open list. Lists that move while the page scrolls get the click events directly."""
    try:
        await option.scroll_into_view_if_needed(timeout=2000)
        await option.click(timeout=2500)
    except Exception:  # noqa: BLE001
        await option.evaluate("""e => {
            for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
                e.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true, view: window}));
            }
        }""")


async def _fill_combobox(frame, field: Field, value: Any, choose: Choose = None) -> str:
    control = frame.locator(_css(field.key)).first
    tag = await control.evaluate("e => e.tagName")
    typable = tag == "INPUT" and not await control.evaluate("e => e.readOnly")
    seen: list[str] = []
    try:
        await control.click(timeout=CLICK_TIMEOUT)
        # First type a few words to narrow the list (needed for search-as-you-type lists);
        # if nothing fits, clear the box and look through the full list.
        for typed in ([search_text(value), ""] if typable else [None]):
            if typed is not None:
                await control.fill("")
                if typed:
                    await control.press_sequentially(typed, delay=20)
            deadline = asyncio.get_running_loop().time() + OPTION_WAIT / 2
            while True:
                locator, items = await _visible_options(frame, control)
                texts = [t for _, t in items]
                seen = list(dict.fromkeys(seen + texts))
                option = match_option(value, texts) if texts else None
                if option is not None:
                    await _click_option(locator.nth(items[texts.index(option)][0]))
                    return option
                if asyncio.get_running_loop().time() > deadline:
                    break
                await asyncio.sleep(0.2)
        option = await _resolve(field, value, seen, choose) if seen else None
        if option is not None:
            if typable:
                await control.fill("")
                await control.press_sequentially(search_text(option), delay=20)
                await asyncio.sleep(0.4)
            locator, items = await _visible_options(frame, control)
            texts = [t for _, t in items]
            if option in texts:
                await _click_option(locator.nth(items[texts.index(option)][0]))
                return option
    finally:
        await close_popups(frame.page)
    if seen:
        raise FillError(f"None of the choices matches '{value}'. Choices shown: {', '.join(seen[:8])}.", seen)
    raise FillError("The list of choices did not open.")


SEARCH_OPTIONS = ("[data-automation-id*=promptLeafNode i], [data-automation-id=promptOption], "
                  "[data-automation-id*=promptOption i], [role=option]")
NO_RESULTS = re.compile(r"\bno (items|results|matches|options)\b", re.I)
_STOP = {"and", "the", "of", "for", "in", "with", "at", "to", "a", "an"}


def search_queries(wanted: str) -> list[str]:
    """What to search for, in order: the value itself, then its longest words ("Electrical", "Computer")."""
    first = search_text(wanted)
    words = [w for w in re.findall(r"[A-Za-z0-9+#]+", str(wanted)) if len(w) >= 3 and w.lower() not in _STOP]
    more = sorted(dict.fromkeys(words), key=len, reverse=True)[:3]
    return list(dict.fromkeys([first] + [w for w in more if norm(w) != norm(first)]))


async def _search(frame, control, typed: str) -> tuple[Any, list[tuple[int, str]]]:
    """Type one search, press Enter, and wait for the results to settle."""
    try:
        await control.click(timeout=CLICK_TIMEOUT)
    except Exception:  # noqa: BLE001 - something lies over it: close it and focus the box directly
        await close_popups(frame.page)
        await control.focus()
    await control.fill("")
    await control.press_sequentially(typed, delay=30)
    await control.press("Enter")
    locator = frame.locator(SEARCH_OPTIONS)
    deadline = asyncio.get_running_loop().time() + SEARCH_WAIT
    last: list[tuple[int, str]] = []
    steady = 0
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.35)
        items = await _options_in(locator)
        if items:
            steady = steady + 1 if items == last else 0
            last = items
            if steady >= 2:
                return locator, items
            continue
        try:
            empty = await frame.evaluate(
                "(sel) => [...document.querySelectorAll(sel)].some((e) => /\\bno (items|results|matches|options)\\b/i.test(e.innerText || ''))",
                POPUPS + ", [data-automation-id*=noItems i], [data-automation-id*=promptNoItems i]")
        except Exception:  # noqa: BLE001
            empty = False
        if empty:
            return locator, []
    return locator, last


async def _pick_one(frame, control, field: Field, wanted: str, choose: Choose) -> str:
    """One value in a search list: search for it (more than once if needed), then click the result that means it."""
    seen: list[str] = []
    try:
        for typed in search_queries(wanted):
            locator, items = await _search(frame, control, typed)
            texts = [t for _, t in items]
            seen = list(dict.fromkeys(seen + texts))
            option = match_option(wanted, texts) if texts else None
            if option is not None:
                await _click_option(locator.nth(items[texts.index(option)][0]))
                await asyncio.sleep(0.3)
                return option
        option = await _resolve(field, wanted, seen, choose) if seen else None
        if option is not None:
            locator, items = await _search(frame, control, search_text(option))
            texts = [t for _, t in items]
            exact = next((t for t in texts if norm(t) == norm(option)), None)
            if exact is not None:
                await _click_option(locator.nth(items[texts.index(exact)][0]))
                await asyncio.sleep(0.3)
                return exact
    finally:
        try:
            await control.fill("")
        except Exception:  # noqa: BLE001
            pass
        await close_popups(frame.page)
    if seen:
        raise FillError(f"None of the results matches '{wanted}'. Results shown: {', '.join(seen[:8])}.", seen)
    raise FillError(f"No results appeared for '{wanted}'.")


async def _fill_search_select(frame, field: Field, value: Any, choose: Choose = None) -> list[str]:
    """Search lists (Workday's prompts): one value at a time - search, pick the result, close the list."""
    control = frame.locator(_css(field.key)).first
    wanted = value if isinstance(value, list) else [value]
    have = [str(h) for h in (field.value or [])]
    chosen = []
    problems = []
    for item in wanted:
        if not str(item or "").strip():
            continue
        already = next((h for h in have if norm(h) == norm(item) or match_option(item, [h])), None)
        if already is not None:
            chosen.append(already)
            continue
        try:
            picked = await _pick_one(frame, control, field, str(item), choose)
        except FillError as exc:
            problems.append(exc)
            continue
        chosen.append(picked)
        have.append(picked)
    if problems and not chosen:
        raise problems[0]
    if problems:
        # Some values went in; say which did not, and keep the rest.
        raise FillError("; ".join(str(p) for p in problems), [o for p in problems for o in p.seen], chosen=chosen)
    return chosen


async def _wait_for_upload(page, key: str, name: str, seconds: float = 20.0) -> None:
    """Sites upload a file after it is attached; wait until the field no longer says it is loading."""
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        reading = await read_page(page)
        field = reading.field(key)
        if field is None:
            return
        busy = re.search(r"\b(loading|uploading|processing|scanning)\b", f"{field.error} {field.value}", re.IGNORECASE)
        if not busy:
            return
        await asyncio.sleep(0.5)


async def _fill_file(frame, field: Field, value: Any, allowed: list[Path]) -> None:
    path = Path(str(value)).resolve()
    if not any(path == root or root in path.parents for root in allowed):
        raise FillError("Only files from your profile folder or this application's drafts are attached.")
    if not path.is_file():
        raise FillError(f"The file {path.name} was not found.")
    await frame.locator(_css(field.key)).first.set_input_files(str(path), timeout=8000)


# --- checking the result -------------------------------------------------------------------------


def _same(field: Field, wanted: Any, now: Any) -> bool:
    if field.kind == "file":
        return Path(str(wanted)).name in (now or [])
    if field.kind == "checkbox":
        return bool(now) == (wanted is True or norm(wanted) in ("yes", "true", "1", "checked", "on"))
    if field.kind == "search_select":
        have = [str(x) for x in (now or [])] if isinstance(now, list) else ([str(now)] if now else [])
        wanted_list = wanted if isinstance(wanted, list) else [wanted]
        return all(any(match_option(w, [h]) or norm(w) == norm(h) for h in have) for w in wanted_list if str(w).strip())
    if field.kind in ("multiselect", "checkbox_group"):
        wanted_list = wanted if isinstance(wanted, list) else [wanted]
        return sorted(norm(x) for x in (now or [])) == sorted(norm(match_option(w, field.options) or w) for w in wanted_list)
    if field.kind == "tel":
        a, b = re.sub(r"\D", "", str(wanted)), re.sub(r"\D", "", str(now))
        return bool(a) and (a.endswith(b[-10:]) or b.endswith(a[-10:])) and len(b) >= min(7, len(a))
    if field.kind == "date":
        try:
            return _as_date(str(wanted)) == str(now)
        except FillError:
            return False
    a, b = str(wanted).strip(), str(now).strip()
    if a.isdigit() and b.isdigit():
        return int(a) == int(b)           # Workday shows 9 for 09
    if field.kind in ("select", "radio", "choice", "combobox"):
        option = match_option(wanted, field.options) if field.options else None
        return norm(now) == norm(option or wanted) or (bool(norm(now)) and norm(now) == norm(match_option(wanted, [now]) or ""))
    return norm(now) == norm(wanted) and " ".join(str(now).split()) == " ".join(str(wanted).split())


# --- the whole fill ---------------------------------------------------------------------------------


async def fill(page, values: dict[str, Any], *, allowed_files: Optional[list[Path]] = None,
               choose: Choose = None) -> list[FillResult]:
    """Fill the given fields (field key -> value) and check each one. Returns one result per key.

    ``choose`` is asked when a list offers no option that matches the wanted value (see Choose).
    """
    allowed = [Path(p).resolve() for p in (allowed_files or [])]
    await close_popups(page)
    reading = await read_page(page)
    results: dict[str, FillResult] = {}
    chosen: dict[str, str] = {}
    for key, value in values.items():
        field = reading.field(key)
        if field is None:
            results[key] = FillResult(key=key, status="missing", wanted=value,
                                      message="That field is no longer on the page.")
            continue
        base = {"key": key, "label": field.label, "kind": field.kind, "wanted": value}
        if field.rule:
            results[key] = FillResult(**base, status="refused", message=field.rule_reason)
            continue
        if field.disabled or field.readonly:
            results[key] = FillResult(**base, status="failed", message="The field cannot be changed.")
            continue
        frame = reading._frames.get(field.frame)
        try:
            if field.kind in ("text", "email", "tel", "url", "number", "date", "month", "time", "textarea"):
                await _fill_text(frame, field, value)
            elif field.kind in ("select", "multiselect"):
                chosen[key] = await _fill_select(frame, field, value, choose)
            elif field.kind == "radio":
                chosen[key] = await _fill_radio(frame, field, value, choose)
            elif field.kind == "checkbox":
                await _fill_checkbox(frame, field, value)
            elif field.kind == "checkbox_group":
                chosen[key] = await _fill_checkbox_group(frame, field, value, choose)
            elif field.kind == "choice":
                chosen[key] = await _fill_choice(frame, field, value, choose)
            elif field.kind == "combobox":
                chosen[key] = await _fill_combobox(frame, field, value, choose)
            elif field.kind == "search_select":
                chosen[key] = await _fill_search_select(frame, field, value, choose)
            elif field.kind == "file":
                await _fill_file(frame, field, value, allowed)
            else:
                raise FillError(f"Fields of kind {field.kind} cannot be filled.")
        except FillError as exc:
            results[key] = FillResult(**base, status="failed", message=str(exc), seen=exc.seen, chosen=exc.chosen)
        except Exception as exc:  # noqa: BLE001 - one field's trouble must not stop the rest
            first = str(exc).strip().splitlines()[0][:200] if str(exc).strip() else type(exc).__name__
            log.info("Filling %s (%s) failed: %s", field.label, field.kind, first)
            results[key] = FillResult(**base, status="failed", message=f"The page did not accept it ({first}).")
    await asyncio.sleep(0.15)  # let the page finish redrawing
    for key, value in values.items():
        before = reading.field(key)
        if key not in results and before is not None and before.kind == "file":
            await _wait_for_upload(page, key, Path(str(value)).name)
    after = await read_page(page)
    for key, value in values.items():
        if key in results:
            continue
        before = reading.field(key)
        field = after.field(key)
        if field is None:
            results[key] = FillResult(key=key, label=before.label, kind=before.kind, status="mismatch", wanted=value,
                                      message="The field disappeared after it was filled.")
            continue
        if key in chosen:
            picked = chosen[key] if isinstance(chosen[key], list) else [chosen[key]]
            field.options = list(dict.fromkeys(field.options + picked))
        ok = _same(field, chosen.get(key, value), field.value)
        message = ""
        if not ok:
            message = "The page shows a different value."
            if field.maxlength and isinstance(value, str) and len(value) > field.maxlength:
                message = f"The field takes at most {field.maxlength} characters."
            if field.error:
                message += f" It says: {field.error}"
        picked = chosen.get(key)
        differs = picked is not None and norm(picked) != norm(value) and not (
            isinstance(value, list) and isinstance(picked, list) and sorted(map(norm, value)) == sorted(map(norm, picked)))
        results[key] = FillResult(key=key, label=field.label, kind=field.kind, status="ok" if ok else "mismatch",
                                  wanted=value, now=field.value, message=message, chosen=picked if differs else None)
    return [results[k] for k in values]


async def click(page, key: str, *, allow: tuple[str, ...] = ("next", "back", "add", "upload", "open_application")):
    """Click a button by key. Final-submit buttons, and buttons whose role is unclear, are refused."""
    reading = await read_page(page)
    button = reading.button(key)
    if button is None:
        raise FillError("That button is no longer on the page.")
    if button.role == "submit":
        raise FillError("Job App never submits an application. Review it and submit it yourself.")
    if button.role not in allow:
        raise FillError(f"It is not clear what '{button.text}' does, so Job App will not click it.")
    frame = reading._frames.get(button.frame)
    target = frame.locator(f'[data-jobapp-button="{key}"]').first
    # An open list can lie over the button and catch the click; Playwright would then retry (and scroll)
    # for half a minute. Close lists first, try briefly, and finally click the button itself.
    await close_popups(page)
    for _ in range(2):
        try:
            await target.click(timeout=CLICK_TIMEOUT)
            return button
        except Exception as exc:  # noqa: BLE001
            log.info("Click on '%s' did not go through (%s); closing lists and trying again.", button.text,
                     str(exc).splitlines()[0][:120])
            await close_popups(page)
    await _click_js(target)
    return button
