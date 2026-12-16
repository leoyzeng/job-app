"""Workday's My Experience page (ui/practice/workday-experience.html): buttons tied to their sections, search
lists, uploads that take a while, repeated entries from the profile, and the screen tools as a fallback."""

from __future__ import annotations

import json

from app.apply import entries
from app.apply.agent import result_note, rule_based_agent, step_note
from app.forms import fill, read_page
from app.profile.demo import SAMPLE_FACTS
from app.profile.models import Facts

from test_apply_parts import make_leg
from test_forms import Env, env  # noqa: F401 - the module's shared browser

FACTS = Facts.model_validate(SAMPLE_FACTS)


def by_label(reading, label, section=None):
    return next(f for f in reading.fields if f.label == label and (section is None or f.section == section))


# --- reading ------------------------------------------------------------------------------------


def test_the_page_is_read_as_a_person_sees_it(env):
    async def go():
        page = await env.open("workday-experience")
        try:
            reading = await read_page(page)
            # The site's header, navigation and account menu are not part of the form.
            assert all(f.label != "Settings" for f in reading.fields)
            assert not any(b.text in ("Search for Jobs", "Candidate Home", "Settings") for b in reading.buttons)
            # Each button knows its section, so the two "Add" buttons can be told apart.
            adds = [(b.text, b.section) for b in reading.buttons if b.role == "add"]
            assert adds == [("Add", "Work Experience"), ("Add Another", "Education 1"), ("Add", "Websites")]
            # The search-list help text is not a button.
            assert not any("alphabetically" in b.text for b in reading.buttons)
            # Workday's search lists are their own kind.
            study = by_label(reading, "Field of Study")
            assert study.kind == "search_select" and study.value == [] and study.section == "Education 1"
            assert by_label(reading, "Type to Add Skills").kind == "search_select"
            # A dropdown labelled partly by its own value keeps one label, and one key, whatever is chosen.
            degree = by_label(reading, "Degree")
            assert degree.kind == "combobox" and degree.required
            # Controls the engine cannot operate are listed for the agent.
            assert reading.others == [{"role": "switch", "text": "Willing to relocate", "section": "Preferences",
                                       "visible": True}]

            await page.click("#add-work")
            reading = await read_page(page)
            labels = [f.label for f in reading.fields if f.section == "Work Experience 1"]
            assert labels == ["Job Title", "Company", "Location", "I currently work here", "From Month", "From Year",
                              "To Month", "To Year", "Role Description"]

            results = await fill(page, {degree.key: "Masters"})
            assert results[0].status == "ok"
            after = await read_page(page)
            assert by_label(after, "Degree").key == degree.key and by_label(after, "Degree").value == "Masters"
        finally:
            await page.close()
    env.run(go())


# --- filling ----------------------------------------------------------------------------------------


def test_search_lists_are_typed_searched_and_picked(env):
    async def go():
        page = await env.open("workday-experience")
        try:
            reading = await read_page(page)
            study, skills = by_label(reading, "Field of Study"), by_label(reading, "Type to Add Skills")
            # Skills are searched and picked one at a time; "C" is "C (Programming Language)", not "C NMR".
            results = await fill(page, {skills.key: ["C", "Python", "C++"]})
            assert results[0].status == "ok", results[0].message
            state = await page.evaluate("() => window.practiceState")
            assert state["skills"] == ["C (Programming Language)", "Python (Programming Language)",
                                       "C++ Programming Language"]
            # A skill already chosen is not added twice.
            results = await fill(page, {skills.key: ["Python", "ROS 2"]})
            state = await page.evaluate("() => window.practiceState")
            assert state["skills"][-1] == "ROS 2" and state["skills"].count("Python (Programming Language)") == 1

            # The list has no "Electrical and Computer Engineering". With nobody to choose, it fails and reports
            # what the list showed, and the list is closed again.
            results = await fill(page, {study.key: "Electrical and Computer Engineering"})
            assert results[0].status == "failed" and "Computer Engineering" in results[0].seen
            assert not await page.locator("[data-automation-id=promptOption]").count()
            # With a chooser (the closest-match setting), its pick is entered and reported.
            asked = []

            async def choose(field, wanted, options):
                asked.append((field.label, wanted, list(options)))
                return "Computer Engineering"

            results = await fill(page, {study.key: "Electrical and Computer Engineering"}, choose=choose)
            assert results[0].status == "ok", results[0].message
            assert results[0].chosen == ["Computer Engineering"]
            assert asked and asked[0][:2] == ("Field of Study", "Electrical and Computer Engineering")
            state = await page.evaluate("() => window.practiceState")
            assert state["study1"] == ["Computer Engineering"]

            # A value with no result is reported, with what was shown, and nothing typed is left behind.
            results = await fill(page, {study.key: "Underwater Basket Weaving"})
            assert results[0].status == "failed"
        finally:
            await page.close()
    env.run(go(), timeout=180)


def test_a_click_under_an_open_list_closes_the_list_first(env):
    async def go():
        page = await env.open("workday-experience")
        try:
            await page.click("#study1")
            await page.keyboard.type("Comp")
            await page.keyboard.press("Enter")
            await page.wait_for_selector("[data-automation-id=promptOption]")
            reading = await read_page(page)
            add = next(b for b in reading.buttons if b.text == "Add Another")
            from app.forms import click
            import time
            started = time.monotonic()
            await click(page, add.key, allow=("add",))
            assert time.monotonic() - started < 10
            assert await page.locator("#school2").count() == 1
            assert not await page.locator("[data-automation-id=promptOption]").count()
        finally:
            await page.close()
    env.run(go())


def test_an_upload_is_checked_after_the_site_finishes_it(env):
    async def go():
        page = await env.open("workday-experience")
        try:
            reading = await read_page(page)
            upload = next(f for f in reading.fields if f.kind == "file")
            results = await fill(page, {upload.key: str(env.resume)}, allowed_files=[env.resume.parent])
            assert results[0].status == "ok", results[0].message
        finally:
            await page.close()
    env.run(go())


# --- repeated entries --------------------------------------------------------------------------------


def test_repeated_entries_are_counted_and_suggested_from_the_profile(env, tmp_path):
    async def go():
        page = await env.open("workday-experience")
        try:
            leg = make_leg(env, page, tmp_path)
            view = await leg.get_page()
            sections = {s["section"]: s for s in view["repeating_sections"]}
            assert sections["Work Experience"]["on_form"] == 0 and sections["Work Experience"]["in_profile"] == 2
            assert sections["Education"]["on_form"] == 1 and sections["Education"]["in_profile"] == 2
            assert any("Work Experience: 0 of the 2 entries" in n for n in view["notices"])
            assert any("Willing to relocate" in n and "screen tools" in n for n in view["notices"])
            add_work = sections["Work Experience"]["add_button"]
            assert next(b for b in view["buttons"] if b["id"] == add_work)["section"] == "Work Experience"

            assert (await leg.click(add_work, "add_entry"))["ok"]
            view = await leg.get_page()
            suggested = {f["label"]: (f.get("suggested") or {}).get("value") for f in view["fields"]
                         if f.get("section") == "Work Experience 1"}
            assert suggested["Job Title"] == "Robotics Software Intern" and suggested["Company"] == "Halden Robotics"
            assert suggested["From Month"] == "05" and suggested["From Year"] == "2025"
            assert suggested["To Month"] == "08" and suggested["To Year"] == "2025"
            assert suggested["I currently work here"] is False
            assert suggested["Role Description"].startswith("- Wrote a ROS 2 node")
            # The profile's own bullet points may go in, although they are long.
            role = next(f for f in view["fields"] if f["label"] == "Role Description")
            result = await leg.fill_fields([{"id": role["id"], "value": role["suggested"]["value"], "source": "resume",
                                             "reason": "This position's highlights."}])
            assert result["results"][0]["status"] == "ok"
            # The education entry already on the form gets the first school.
            school = next(f for f in view["fields"] if f["label"] == "School or University")
            assert school["suggested"]["value"] == "Three Rivers University"

            assert (await leg.click(add_work, "add_entry"))["ok"]
            # Two positions in the profile: a third entry is refused.
            refused = await leg.click(add_work, "add_entry")
            assert not refused["ok"] and "already on the form" in refused["message"]
        finally:
            await page.close()
    env.run(go())


def test_the_stand_in_agent_adds_and_fills_every_entry(env, tmp_path):
    async def go():
        page = await env.open("workday-experience")
        try:
            leg = make_leg(env, page, tmp_path)
            await rule_based_agent(leg, {})
            state = await page.evaluate("() => window.practiceState")
            assert state["work1-title"] == "Robotics Software Intern" and state["work2-company"] == "Lakeshore Autonomy Lab"
            # The entry's own location, not the city from your contact details.
            assert state["work1-location"] == "Boston, MA"
            # The page writes 09 as 9; that is the same month.
            assert state["work2-from-Month"] == "9" and state["work2-to-Year"] == "2025"
            assert state["school2"] == "Lakeshore Institute of Technology"
            # A degree level the list words differently: the option for the same level.
            assert state["degree1"] == "Masters" and state["degree2"] == "Bachelors"
            # The second school's field is offered as written; the first one's is not, and nobody chose for it.
            assert state["study2"] == ["Computer Engineering"] and state["study1"] == []
            assert "work3-title" not in state
            # Skills from the profile, each searched and picked; links in the Websites section.
            assert "Python (Programming Language)" in state["skills"] and "ROS 2" in state["skills"]
            assert [state.get(f"url{i}") for i in (1, 2, 3)] == [
                "https://samrivera.example.com", "https://github.com/samrivera-example",
                "https://linkedin.com/in/sam-rivera-example"]
        finally:
            await page.close()
    env.run(go(), timeout=240)


def test_entry_helpers():
    assert entries.place_of("Work Experience 2").index == 1 and entries.place_of("Education 1").kind == "education"
    assert entries.place_of("Websites 1").kind == "websites" and entries.place_of("Work Experience") is None
    assert entries.websites(FACTS) == ["https://samrivera.example.com", "https://github.com/samrivera-example",
                                       "https://linkedin.com/in/sam-rivera-example"]
    # A job title the profile is missing, from the employer's line of the resume (or the line under it).
    resume = ("**Cerebras Systems – Machine Learning Engineering Intern**   May 2025 – Aug 2025\n- Built things\n"
              "Acme Robotics | Sunnyvale, CA\nSoftware Engineer Intern, Jun 2024 - Aug 2024\n"
              "Foo Inc, Remote\n- Built x\n")
    assert entries.title_from_resume(resume, "Cerebras Systems") == "Machine Learning Engineering Intern"
    assert entries.title_from_resume(resume, "Acme Robotics", "Sunnyvale, CA") == "Software Engineer Intern"
    assert entries.title_from_resume(resume, "Foo Inc") == ""
    assert entries.month_year("May 2024") == ("05", "2024")
    assert entries.month_year("2023-11") == ("11", "2023")
    assert entries.month_year("09/2022") == ("09", "2022")
    assert entries.month_year("2021") == ("", "2021")
    assert entries.month_year("Present") == ("", "")


# --- the screen tools ------------------------------------------------------------------------------------


async def centre(page, selector):
    """The middle of an element in the page's visible area, as it would show on a screenshot."""
    await page.locator(selector).first.scroll_into_view_if_needed()
    box = await page.locator(selector).first.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def test_screen_tools_are_a_fallback_held_to_the_same_rules(env, tmp_path):
    async def go():
        page = await env.open("workday-experience")
        try:
            leg = make_leg(env, page, tmp_path)
            await leg.get_page()
            shot = await leg.screenshot()
            assert shot[:2] == b"\xff\xd8"  # a picture of the page itself

            # A point outside the visible page is refused: scroll first.
            assert "scroll" in (await leg.screen_click(50, 5000, "far down"))["message"]
            # A control the engine cannot operate: allowed straight away.
            x, y = await centre(page, "#relocate")
            done = await leg.screen_click(x, y, "Not used in tests: the switch is the unknown control.")
            assert done["ok"] and await page.get_attribute("#relocate", "aria-checked") == "true"

            # A known field that has not failed with fill_fields: refused.
            x, y = await centre(page, "#school1")
            refused = await leg.screen_click(x, y, "School")
            assert not refused["ok"] and "fill_fields" in refused["message"]
            # A known button: refused too, use click.
            x, y = await centre(page, "#add-work")
            assert "Use click" in (await leg.screen_click(x, y, "Add"))["message"]
            # The site's header, links away from the form, and Back are never clicked.
            x, y = await centre(page, "[data-automation-id=utilityMenuButton]")
            assert "header or menu" in (await leg.screen_click(x, y, "menu"))["message"]
            x, y = await centre(page, "[data-automation-id=backToJobPosting]")
            assert not (await leg.screen_click(x, y, "back"))["ok"]

            # After fill_fields failed on a field, the screen tools may work on it.
            study = next(f for f in (await leg.get_page())["fields"] if f["label"] == "Field of Study")
            failed = await leg.fill_fields([{"id": study["id"], "value": "Underwater Basket Weaving", "source": "resume",
                                             "reason": "test"}])
            assert failed["results"][0]["status"] != "ok"
            x, y = await centre(page, "#study1")
            assert (await leg.screen_click(x, y, "Field of Study"))["ok"]
            assert (await leg.screen_type("Computer Eng", "resume", "start of the field"))["ok"]
            assert (await leg.screen_key("Enter", "search"))["ok"]
            await page.wait_for_selector("[data-automation-id=promptOption]")
            x, y = await centre(page, "[data-automation-id=promptOption] >> text=Computer Engineering")
            assert (await leg.screen_click(x, y, "the result"))["ok"]
            state = await page.evaluate("() => window.practiceState")
            assert state["study1"] == ["Computer Engineering"]
            # Enter in an ordinary text box could submit a form: refused.
            gpa = next(f for f in (await leg.get_page())["fields"] if f["label"] == "Overall Result (GPA)")
            await leg.fill_fields([{"id": gpa["id"], "value": "", "source": "resume", "reason": "x"}])
            leg.failed_keys.add(gpa["id"])
            await page.focus("#gpa1")
            assert "could submit" in (await leg.screen_key("Enter", "x"))["message"]
            # Other keys and modifiers are refused.
            assert not (await leg.screen_key("Control+A", "x"))["ok"]
            # Long text and unknown sources are refused.
            assert not (await leg.screen_type("x" * 300, "resume", "x"))["ok"]
            assert not (await leg.screen_type("3.8", "made_up", "x"))["ok"]

            # Everything is written down: events, review notes and the step notes.
            events = "\n".join(leg.ctx.record.events(40))
            assert "Screen: clicked 'Willing to relocate'" in events and "Screen: refused to click" in events
            assert any("Filled with screen actions" in n for n in leg.ctx.record.state.review_notes)
        finally:
            await page.close()
    env.run(go())


def test_screen_tools_never_type_into_passwords_or_sensitive_questions(env, tmp_path):
    async def go():
        page = await env.open("workday-experience")
        try:
            await page.evaluate("""() => {
                const main = document.querySelector('main');
                const add = (html) => { const d = document.createElement('div'); d.innerHTML = html; main.prepend(d); };
                add('<div contenteditable=\"true\" aria-label=\"Are you legally authorized to work in the United States?\" '
                    + 'id=\"auth\" style=\"border:1px solid;min-height:20px\"></div>');
                add('<div contenteditable=\"true\" aria-label=\"Account password\" id=\"pw\" '
                    + 'style=\"border:1px solid;min-height:20px\"></div>');
            }""")
            leg = make_leg(env, page, tmp_path)
            await leg.get_page()
            for selector in ("#auth", "#pw"):
                x, y = await centre(page, selector)
                refused = await leg.screen_click(x, y, "x")
                assert not refused["ok"], selector
                await page.focus(selector)
                assert not (await leg.screen_type("Yes", "saved_answer", "x"))["ok"]
            assert await page.inner_text("#auth") == "" and await page.inner_text("#pw") == ""
        finally:
            await page.close()
    env.run(go())


def test_screen_actions_are_capped_per_leg(env, tmp_path):
    async def go():
        page = await env.open("workday-experience")
        try:
            leg = make_leg(env, page, tmp_path)
            await leg.get_page()
            x, y = await centre(page, "#relocate")
            leg.screen_actions = 30
            capped = await leg.screen_click(x, y, "x")
            assert not capped["ok"] and "used up" in capped["message"]
        finally:
            await page.close()
    env.run(go())


def test_step_notes_say_what_was_done_but_not_the_values():
    note = step_note("fill_fields", {"items": [{"id": "f_1", "value": "555-0142", "source": "profile", "reason": "Phone"}]})
    assert "f_1" in note and "Phone" in note and "555-0142" not in note
    assert "555" not in step_note("screen_type", {"text": "555-0142", "source": "profile", "why": "phone"})
    page = {"fields": [{"id": "f_1"}], "buttons": [{"text": "Add", "section": "Work Experience", "you_may_click": True}],
            "notices": ["Work Experience: 0 of the 2 entries"]}
    assert "Add[Work Experience]" in result_note("get_page", page)
    filled = {"results": [{"id": "f_1", "status": "mismatch", "message": "The page shows a different value.",
                           "wanted": "secret", "now": "other"}]}
    text = result_note("fill_fields", filled)
    assert "mismatch" in text and "secret" not in text
    assert json.loads(result_note("click", {"ok": True, "message": "Clicked"}))["ok"] is True
