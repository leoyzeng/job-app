"""Screen tools: the application agent's fallback for controls the form engine cannot operate.

The agent can look at the page, click a point, type, press a key and scroll, the way you would. All of it
happens inside the one browser tab Job App opened for this application, through that tab's own page
(Playwright). Nothing else on the computer is seen or touched: a screenshot is a picture of the page's
contents, not of the screen, and the mouse and keyboard events go to that page only.

These tools are a fallback, and code holds them to that:

* a known field or button may only be operated with them after the normal tool failed on it in this leg;
  controls the form engine cannot read at all may be operated straight away;
* before a click, code finds the element under that point and applies the same rules as the normal tools:
  never a submit or unclear button, never Back or an upload dialog, Next only when allowed, never a link
  that leaves the form, never a password, payment or ID field, consent or signature, or a sensitive question;
* before typing, code checks the field that has the focus with the same rules, and the text must come from
  the user's profile, resume or saved answers, in a short piece;
* Enter is only pressed in search lists and dropdowns, where it searches or picks; elsewhere it could submit;
* at most MAX_ACTIONS screen actions per leg, and every one is written to the application's records.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Optional

from ..forms.classify import classify_button, classify_field
from ..forms.model import Button, Field

MAX_ACTIONS = 30
MAX_TYPED = 200
KEYS = {"Tab", "Shift+Tab", "Enter", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Backspace",
        "Delete", "Space", "Home", "End", "PageUp", "PageDown"}

CHROME = ("header, nav, [role=banner], [role=navigation], [data-automation-id=utilityMenuButton], "
          "[data-automation-id^=navigationItem], [data-automation-id=header], [data-automation-id=globalHeader]")

# What is at a point, or what has the focus, in one frame. Returns enough for the rules in this module.
DESCRIBE = """
(args) => {
  const CHROME = args.chrome;
  let el = args.focus ? document.activeElement : document.elementFromPoint(args.x, args.y);
  if (!el || (args.focus && (el === document.body || el === document.documentElement))) return null;
  if (el.tagName === "IFRAME") {
    const r = el.getBoundingClientRect();
    return { iframe: true, left: r.left, top: r.top, name: el.name || "", src: el.src || "" };
  }
  const clean = (s) => String(s || "").replace(/\\s+/g, " ").trim();
  const field = el.closest("[data-jobapp-key]");
  const button = el.closest("[data-jobapp-button]");
  const clickable = el.closest("button, a, [role=button], [role=option], [role=menuitem], [role=tab], [role=checkbox], " +
                               "[role=radio], [role=switch], [role=link], input, select, textarea, label, summary") || el;
  const editable = el.matches("input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), " +
                              "textarea, [contenteditable=true], [contenteditable=''], [role=textbox], [role=searchbox], " +
                              "[role=combobox], [role=spinbutton]");
  let label = clean(el.getAttribute("aria-label")) || (el.labels && el.labels[0] ? clean(el.labels[0].innerText) : "")
    || clean(el.getAttribute("placeholder"));
  if (!label) {
    const box = el.closest("fieldset, [role=group], [data-automation-id^=formField], .field, li") || el.parentElement;
    const legend = box && box.querySelector("legend, label");
    label = legend ? clean(legend.innerText) : clean(box ? box.innerText : "").slice(0, 160);
  }
  const popup = Boolean(el.closest("[role=listbox], [role=menu], [role=option], [data-automation-id*=promptOption], " +
                                   "[data-automation-id*=promptLeafNode], [data-automation-id=activeListContainer]"));
  const searchy = el.getAttribute("role") === "combobox" || el.hasAttribute("aria-autocomplete") ||
    el.hasAttribute("aria-haspopup") || el.hasAttribute("aria-expanded") ||
    ["selectinput", "multiselect"].includes((el.getAttribute("data-uxi-widget-type") || "").toLowerCase()) ||
    Boolean(el.closest("[data-automation-id*=multiSelect i], [data-automation-id*=multiselect]"));
  return {
    tag: el.tagName.toLowerCase(), role: el.getAttribute("role") || "", type: (el.getAttribute("type") || "").toLowerCase(),
    autocomplete: (el.getAttribute("autocomplete") || "").toLowerCase(),
    field: field ? field.getAttribute("data-jobapp-key").split("#")[0] : "",
    button: button ? button.getAttribute("data-jobapp-button") : "",
    text: clean(clickable.innerText || clickable.getAttribute("aria-label") || clickable.value || "").slice(0, 120),
    clickTag: clickable.tagName.toLowerCase(), clickType: (clickable.getAttribute("type") || "").toLowerCase(),
    href: clickable.tagName === "A" ? (clickable.getAttribute("href") || "") : "",
    target: clickable.getAttribute("target") || "",
    label: label.slice(0, 200), editable, popup, searchy,
    chrome: Boolean(el.closest(CHROME)), inForm: Boolean(el.closest("form")),
  };
}
"""


@dataclass
class Target:
    info: dict
    frame: Any

    @property
    def field_key(self) -> str:
        return self.info.get("field") or ""

    @property
    def button_key(self) -> str:
        return self.info.get("button") or ""

    def name(self) -> str:
        return self.info.get("text") or self.info.get("label") or self.info.get("role") or self.info.get("tag") or "?"


async def at_point(page, x: float, y: float) -> Optional[Target]:
    """What is under a point of the screenshot, looking inside frames."""
    frame, fx, fy = page.main_frame, float(x), float(y)
    for _ in range(4):
        info = await frame.evaluate(DESCRIBE, {"x": fx, "y": fy, "focus": False, "chrome": CHROME})
        if not info:
            return None
        if not info.get("iframe"):
            return Target(info, frame)
        child = next((f for f in frame.child_frames if (info.get("name") and f.name == info["name"])
                      or (info.get("src") and f.url == info["src"])), None)
        if child is None:
            return None
        frame, fx, fy = child, fx - info["left"], fy - info["top"]
    return None


async def focused(page) -> Optional[Target]:
    """The element that has the keyboard focus, in whichever frame has it."""
    for frame in [page.main_frame] + [f for f in page.frames if f is not page.main_frame]:
        try:
            has = await frame.evaluate("() => document.hasFocus()")
            if not has:
                continue
            info = await frame.evaluate(DESCRIBE, {"x": 0, "y": 0, "focus": True, "chrome": CHROME})
        except Exception:  # noqa: BLE001 - a frame that is gone
            continue
        if info and not info.get("iframe"):
            return Target(info, frame)
    return None


def _label_rules(label: str, kind: str = "text") -> Field:
    """The form engine's own rules (never filled, left for you, sensitive) applied to a label."""
    return classify_field(Field(key="screen", kind=kind, label=label or ""))


def field_problem(leg, target: Target, *, typing: bool) -> str:
    """Why a field (known or not) may not be changed with the screen tools, or ''."""
    info = target.info
    if info.get("type") == "password" or info.get("autocomplete", "").startswith("cc-"):
        return "That is a password or card field. Job App never fills those; the user does."
    field = leg.reading.field(target.field_key) if leg.reading and target.field_key else None
    checked = field if field is not None else _label_rules(info.get("label", ""))
    if checked.rule == "never":
        return f"{checked.rule_reason} The user fills it."
    if checked.rule == "user":
        return f"{checked.rule_reason} Call need_user for it."
    if checked.category.startswith("sensitive:"):
        return ("This is a sensitive question. It is only answered with the user's saved answer, through fill_fields; "
                "if that fails, call need_user.")
    if field is not None and target.field_key not in leg.failed_keys:
        return (f"'{field.label}' is a field the form engine knows. Use fill_fields for it; the screen tools are "
                "only for when that fails.")
    if typing and field is not None:
        record = leg.ctx.record.field(field.key)
        if record is not None and record.user_changed:
            return "The user entered this value. Leave it as it is."
    return ""


def click_problem(leg, target: Target) -> str:
    """Why this click is refused, or ''."""
    info = target.info
    if info.get("chrome"):
        return "That is the site's own header or menu, not the application form."
    if info.get("href") and not info["href"].startswith(("#", "javascript:")) and info.get("role") != "button":
        return "That link leads away from the form. Job App stays on the application."
    if info.get("target") == "_blank":
        return "That opens another window. Job App stays on the application."
    if info.get("clickType") == "file" or info.get("type") == "file":
        return "That opens a file dialog. Attach files with upload_document."
    button = leg.reading.button(target.button_key) if leg.reading and target.button_key else None
    if button is None and (info.get("clickTag") in ("button", "a") or info.get("role") == "button"
                           or info.get("clickType") in ("submit", "button")):
        button = classify_button(Button(key="screen", text=info.get("text", ""), type=info.get("clickType", "")),
                                 has_fields=True)
    if button is not None:
        if button.role == "submit":
            return "That button may submit the application. Job App never submits."
        if button.role == "back":
            return "Job App does not go back a page. Ask the user if that is needed."
        if button.role == "upload":
            return "That opens a file dialog. Attach files with upload_document."
        if button.role == "next":
            return leg._next_allowed() or ""
        if button.role == "open_application" and leg.ctx.settings.never_click_next:
            return "Your settings say Job App never clicks Apply or Next."
        if target.button_key and target.button_key not in leg.failed_keys:
            return (f"'{button.text}' is a button the form engine knows. Use click for it; the screen tools are only "
                    "for when that fails.")
        return ""
    if info.get("popup"):
        # Picking from a list that is open: only while finishing something the normal tools could not do.
        if not leg.failed_keys and not leg.screen_actions:
            return "Choose options with fill_fields; the screen tools are only for when that fails."
        return _popup_problem(leg)
    return field_problem(leg, target, typing=False)


def _popup_problem(leg) -> str:
    """An open list belongs to the last field the agent worked on with the screen; that field's rules apply."""
    if leg.screen_field is None:
        return ""
    return field_problem(leg, leg.screen_field, typing=False)


def key_problem(leg, key: str, target: Optional[Target]) -> str:
    if key not in KEYS:
        return f"key must be one of: {', '.join(sorted(KEYS))}."
    if target is None:
        return "" if key in ("Escape", "Tab", "Shift+Tab", "PageUp", "PageDown", "Home", "End") else \
            "Nothing on the page has the focus. Click the control first."
    info = target.info
    if info.get("chrome") and key in ("Enter", "Space"):
        return "The focus is on the site's own header or menu, not the application form."
    if key in ("Enter", "Space") and not info.get("editable"):
        # On a button or link, these keys click it.
        return click_problem(leg, target)
    if key == "Enter" and info.get("editable"):
        if info.get("tag") == "textarea" or info.get("searchy") or info.get("popup"):
            return field_problem(leg, target, typing=True) if not info.get("popup") else ""
        return "Enter in this field could submit the form. Use Tab to move on."
    if key in ("Backspace", "Delete") and info.get("editable"):
        return field_problem(leg, target, typing=True)
    return ""


def type_problem(leg, text: str, source: str, target: Optional[Target]) -> str:
    if source not in ("profile", "resume", "saved_answer", "inferred"):
        return "source must be profile, resume, saved_answer or inferred."
    if not text:
        return "Nothing to type."
    if len(text) > MAX_TYPED:
        return f"Type at most {MAX_TYPED} characters with the screen. Long answers go through draft_long_answer."
    if target is None or not target.info.get("editable"):
        return "No text box has the focus. Click into the field first."
    if target.info.get("chrome"):
        return "The focus is on the site's own header or menu, not the application form."
    field = leg.reading.field(target.field_key) if target.field_key and getattr(leg, "reading", None) else None
    problem = leg.autonomy_problem(field, source) if hasattr(leg, "autonomy_problem") else ""
    return problem or field_problem(leg, target, typing=True)


async def settle(page) -> None:
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=3000)
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(0.4)
