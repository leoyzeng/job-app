"""Closest match, the autonomy setting, and learning from what you change (app/apply/choose.py, review.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.apply.answers import AnswerStore
from app.apply.choose import AlternateStore, OptionChooser, clean_pick
from app.apply.review import Change, ChangeReviewer, by_code, demo_review
from app.agents.runner import AgentError
from app.core.models import Settings
from app.forms import read_page
from app.forms.certain import certain_values
from app.forms.model import Field, Reading
from app.paths import Paths
from app.profile.demo import SAMPLE_FACTS
from app.profile.models import Facts
from app.profile.service import fill_gaps

from test_apply import add_practice_job, on_page, press, service, wait_for
from test_apply import ready  # noqa: F401 - the fixture
from test_apply_parts import make_leg
from test_forms import env  # noqa: F401 - the module's shared browser

FACTS = Facts.model_validate(SAMPLE_FACTS)
ECE = "Electrical and Computer Engineering"
STUDY_OPTIONS = ["Computer Engineering", "Computer Science", "Electrical Engineering", "Engineering", "Biology"]


@pytest.fixture
def paths(tmp_path):
    return Paths(root=tmp_path, app_root=Path(__file__).resolve().parents[1])


class Reply:
    def __init__(self, data):
        self.data, self.cost_usd = data, 0.0


class FakeAsk:
    def __init__(self, data=None, fail=False):
        self.data, self.fail, self.calls = data, fail, []

    async def __call__(self, *, name, instructions, prompt, schema):
        self.calls.append({"name": name, "request": json.loads(prompt)})
        if self.fail:
            raise AgentError("failed", "no")
        return Reply(self.data(json.loads(prompt)) if callable(self.data) else self.data)


def field(label="Field of Study", kind="combobox", category="other", section="Education 1"):
    return Field(key="f_1", label=label, kind=kind, category=category, section=section)


def run(coro):
    """Run a coroutine on a loop of its own (another test may have left one running in this thread)."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result(60)


# --- alternatives and the option chooser ---------------------------------------------------------------


def test_alternatives_are_learned_used_first_and_removable(tmp_path, paths):
    store = AlternateStore(tmp_path / "alternates.json")
    assert store.learn(ECE, "Computer Engineering", topic="field of study", site="snc.wd1.myworkdayjobs.com") == "created"
    assert store.learn(ECE, "Computer Engineering", topic="field of study") == "used again"
    assert store.learn(ECE, ECE) == "same"
    assert store.for_value(ECE.lower(), "field of study") == ["Computer Engineering"]

    ask = FakeAsk({"option": "Engineering", "relation": "broader", "why": "x"})
    chooser = OptionChooser(paths, ask, alternates=store)
    pick = run(chooser.choose(field(), ECE, STUDY_OPTIONS, autonomy="exact", sensitive=False))
    # A choice you made before is used even at "Exact only", and no agent is asked.
    assert pick.option == "Computer Engineering" and pick.relation == "learned" and ask.calls == []
    assert store.remove(ECE, "Computer Engineering")
    assert store.for_value(ECE) == []
    assert run(chooser.choose(field(), ECE, STUDY_OPTIONS, autonomy="exact", sensitive=False)) is None


def test_the_chooser_obeys_the_setting_and_sensitivity(paths, tmp_path):
    store = AlternateStore(tmp_path / "alternates.json")
    ask = FakeAsk(lambda request: {"option": "Computer Engineering", "relation": "close", "why": "Nearest option."})
    chooser = OptionChooser(paths, ask, alternates=store)
    pick = run(chooser.choose(field(), ECE, STUDY_OPTIONS, autonomy="close", sensitive=False,
                              job={"company": "Acme", "title": "Intern"}))
    assert (pick.option, pick.relation) == ("Computer Engineering", "close")
    assert ask.calls[0]["name"] == "option_chooser" and ask.calls[0]["request"]["your_value"] == ECE
    # The same question again is not asked again.
    run(chooser.choose(field(), ECE, STUDY_OPTIONS, autonomy="close", sensitive=False))
    assert len(ask.calls) == 1
    # A sensitive question only takes an option that means the same.
    assert run(chooser.choose(field("Are you authorized to work in the US?"), "Yes", ["Yes, I am", "No"],
                              autonomy="high", sensitive=True)) is None
    # If the agent cannot run, the field is left for you.
    broken = OptionChooser(paths, FakeAsk(fail=True), alternates=store)
    assert run(broken.choose(field("Major"), ECE, STUDY_OPTIONS, autonomy="high", sensitive=False)) is None


def test_a_pick_must_be_one_of_the_options():
    assert clean_pick({"option": "computer engineering", "relation": "close", "why": "x"}, STUDY_OPTIONS,
                      allowed=("same", "close")).option == "Computer Engineering"
    assert clean_pick({"option": "Robotics", "relation": "close", "why": "x"}, STUDY_OPTIONS,
                      allowed=("same", "close")) is None
    assert clean_pick({"option": "Engineering", "relation": "broader", "why": "x"}, STUDY_OPTIONS,
                      allowed=("same", "close")) is None
    assert clean_pick("nonsense", STUDY_OPTIONS, allowed=("same",)) is None


# --- the autonomy setting, in the agent's tools --------------------------------------------------------


def test_closest_match_fills_the_list_and_tells_you_why(env, tmp_path, paths):
    async def go():
        page = await env.open("workday-experience")
        try:
            ask = FakeAsk({"option": "Computer Engineering", "relation": "close", "why": "The nearest option."})
            leg = make_leg(env, page, tmp_path, settings=Settings(autonomy="close"))
            leg.ctx.chooser = OptionChooser(paths, ask, alternates=AlternateStore(tmp_path / "alternates.json"))
            view = await leg.get_page()
            study = next(f for f in view["fields"] if f["label"] == "Field of Study")
            # The profile's own value is suggested, with a note: the fill tool picks the option.
            assert study["suggested"]["value"] == ECE and "Not offered as written" not in study["suggested"].get("note", "")
            result = await leg.fill_fields([{"id": study["id"], "value": ECE, "source": "resume", "reason": "Profile."}])
            assert result["results"][0]["status"] == "ok", result
            state = await page.evaluate("() => window.practiceState")
            assert state["study1"] == ["Computer Engineering"]
            notes = leg.ctx.record.state.review_notes
            assert any("Computer Engineering" in n and ECE in n and "closest option" in n for n in notes)
            record = leg.ctx.record.field(study["id"])
            assert record.wanted == ECE and record.pick["relation"] == "close"
            # The same value failing twice is refused at once, so the agent does not retry and scroll about.
            result = await leg.fill_fields([{"id": study["id"], "value": "Underwater Basket Weaving", "source": "resume",
                                             "reason": "x"}])
            assert result["results"][0]["status"] != "ok"
            again = await leg.fill_fields([{"id": study["id"], "value": "Underwater Basket Weaving",
                                            "source": "resume", "reason": "x"}])
            assert again["results"][0]["status"] == "refused" and "Do not try it again" in again["results"][0]["message"]
        finally:
            await page.close()
    env.run(go(), timeout=120)


def test_the_autonomy_setting_limits_what_the_agent_works_out(env, tmp_path):
    async def go():
        page = await env.open("greenhouse")
        try:
            for level, text_ok, choice_ok in (("exact", False, False), ("close", False, True), ("high", True, True)):
                leg = make_leg(env, page, tmp_path, settings=Settings(autonomy=level))
                await leg.get_page()
                reading = leg.reading
                text = next(f for f in reading.fields if f.kind == "text" and not f.rule)
                choice = next(f for f in reading.fields if f.kind in ("select", "combobox", "radio") and not f.rule
                              and not f.category.startswith("sensitive:"))
                assert (leg.autonomy_problem(text, "inferred") == "") is text_ok, level
                assert (leg.autonomy_problem(choice, "inferred") == "") is choice_ok, level
                assert leg.autonomy_problem(text, "profile") == ""
            # Drafting needs the highest level.
            leg = make_leg(env, page, tmp_path, settings=Settings(autonomy="close"))
            await leg.get_page()
            why = next(f for f in leg.reading.fields if f.kind == "textarea")
            drafted = await leg.draft_long_answer(why.key)
            assert not drafted["ok"] and "Higher autonomy" in drafted["message"]
        finally:
            await page.close()
    env.run(go())


def test_settings_level_flags():
    assert Settings().autonomy == "high" and Settings().drafts_answers and Settings().close_matches
    assert not Settings(autonomy="close").drafts_answers and Settings(autonomy="close").close_matches
    assert not Settings(autonomy="exact").close_matches
    assert not Settings(write_long_answers=False).drafts_answers


# --- reviewing what you changed ---------------------------------------------------------------------


def test_code_settles_the_clear_cases():
    # The list lacked your value, and you chose an option for it: an alternative.
    assert by_code(Change(key="a", label="Field of Study", kind="combobox", options=STUDY_OPTIONS, wanted=ECE,
                          app_value=None, user_value="Computer Engineering")).kind == "alternative"
    # The list had your value and you chose another: your answer differs.
    assert by_code(Change(key="a", label="Degree", kind="select", options=["Bachelors", "Masters"], wanted="Masters",
                          app_value="Masters", user_value="Bachelors")).kind == "answer"
    # A field the app left empty: your answer.
    assert by_code(Change(key="a", label="Pronouns", user_value="they/them")).kind == "answer"
    # Sensitive: your answer, exactly.
    assert by_code(Change(key="a", label="Sponsorship?", sensitive=True, app_value="x", wanted="x",
                          user_value="No")).kind == "answer"
    # A job title your profile is missing: goes to the profile. One it has: kept for this application.
    entry = {"kind": "experience", "index": 0, "attr": "title", "profile": "", "exists": True}
    assert by_code(Change(key="a", label="Job Title", entry=entry, user_value="ML Intern")).kind == "entry_fact"
    entry = dict(entry, profile="Robotics Software Intern")
    assert by_code(Change(key="a", label="Job Title", entry=entry, user_value="Intern")).kind == "this_job"
    # Text you rewrote in a field the app filled: for the reviewer.
    assert by_code(Change(key="a", label="City", app_value="Pittsburgh, PA", wanted="Pittsburgh, PA",
                          app_source="profile", user_value="Pittsburgh")) is None


def test_the_reviewer_decides_rewrites_and_falls_back_to_saving_an_answer(paths):
    rewrite = Change(key="c", label="City", app_value="Pittsburgh, PA", wanted="Pittsburgh, PA", app_source="profile",
                     user_value="Pittsburgh")
    clear = Change(key="p", label="Pronouns", user_value="they/them")
    ask = FakeAsk({"verdicts": [{"key": "c", "kind": "this_job", "why": "Only this site."},
                                {"key": "p", "kind": "this_job", "why": "not asked"}]})
    verdicts = run(ChangeReviewer(paths, ask).review([rewrite, clear], job={"company": "Acme"}))
    assert verdicts["c"].kind == "this_job" and verdicts["c"].by == "agent"
    assert verdicts["p"].kind == "answer" and verdicts["p"].by == "code"     # code's verdicts stand
    assert [c["key"] for c in ask.calls[0]["request"]["changes"]] == ["c"]
    verdicts = run(ChangeReviewer(paths, FakeAsk(fail=True)).review([rewrite]))
    assert verdicts["c"].kind == "answer"
    assert demo_review({"changes": [{"key": "c", "app_value": "Pittsburgh, PA", "app_value_came_from": "profile",
                                     "user_value": "Pittsburgh PA"}]})["verdicts"][0]["kind"] == "profile_fix"


def test_answers_under_a_heading_stay_under_it(tmp_path):
    store = AnswerStore(tmp_path / "answers.json")
    saved, _ = store.learn("First Name", "text", [], "Leo", source="user", job_id="j1", sensitive=False,
                           section="Preferred Name")
    assert saved.section == "preferred name"
    assert store.candidates("First Name", "text", section="Legal Name") == []
    assert store.candidates("First Name", "text", section="Preferred Name")[0].answer.answer == "Leo"
    # A question (not a short label) is the same question under any heading.
    store.learn("How did you hear about us?", "text", [], "A friend", source="user", job_id="j1", sensitive=False,
                section="Questions")
    assert store.candidates("How did you hear about us?", "text", section="Other")


def test_name_fields_under_another_heading_are_not_your_legal_name():
    fields = [Field(key="a", label="First Name", kind="text", category="first_name", section="Legal Name"),
              Field(key="b", label="First Name", kind="text", category="first_name", section="Preferred Name"),
              Field(key="c", label="Location", kind="text", category="city", section="Work Experience 1"),
              Field(key="d", label="City", kind="text", category="city", section="Address")]
    for f in fields:
        f.visible = True
    planned, _ = certain_values(Reading(url="", fields=fields), FACTS, None)
    assert [p.key for p in planned] == ["a", "d"]


def test_missing_job_titles_are_found_in_the_resume():
    facts = Facts.model_validate(SAMPLE_FACTS)
    facts.experience[0].title = ""
    facts.experience[1].title = ""
    text = "Halden Robotics - Robotics Software Intern   May 2025 - August 2025\nLakeshore Autonomy Lab\n- Trained"
    questions = fill_gaps(facts, text)
    assert facts.experience[0].title == "Robotics Software Intern" and facts.experience[1].title == ""
    assert "read as" in questions[0].question and "missing" in questions[1].question


# --- end to end: you choose once, Job App remembers -------------------------------------------------------


def test_an_option_you_choose_is_learned_and_used_next_time(ready):  # noqa: F811
    running = ready
    status, body, _ = running.call("PUT", "/api/settings", {"autonomy": "exact"})
    assert status == 200 and body["settings"]["autonomy"] == "exact"
    first = add_practice_job(running, "workday-experience")
    press(running, first, "prepare")
    wait_for(running, first, timeout=240)

    async def choose_study(page):
        state = await page.evaluate("() => window.practiceState")
        assert state["study1"] == []     # "Exact only": the list lacks your value, so it is yours to choose
        await page.click("#study1")
        await page.keyboard.type("Computer Eng")
        await page.keyboard.press("Enter")
        await page.click("[data-automation-id=promptOption] >> text=Computer Engineering")
        await page.mouse.click(5, 5)
        # And a job title, typed into an entry: kept for this application, not as a general answer.
        await page.fill("#work1-title", "Robotics Intern")
        await page.dispatch_event("#work1-title", "change")
        return await read_page(page)

    on_page(running, first, choose_study)
    press(running, first, "continue")
    wait_for(running, first, timeout=240)
    alternates = service(running).chooser_alternates().view()
    assert any(e["value"] == ECE and e["alternatives"][0]["option"] == "Computer Engineering" for e in alternates)
    answers = [a.question for a in service(running).answers.all()]
    assert "Job Title" not in answers and "Field of Study" not in answers
    status, body, _ = running.call("GET", "/api/answers")
    assert body["alternatives"]

    second = add_practice_job(running, "workday-experience", company="Second Robotics", n=2)
    press(running, second, "prepare")
    wait_for(running, second, timeout=240)
    state = on_page(running, second, lambda page: page.evaluate("() => window.practiceState"))
    assert state["study1"] == ["Computer Engineering"]
    state = json.loads((running.paths.applications / second / "state.json").read_text(encoding="utf-8"))
    assert any("an alternative you chose before" in n for n in state["review_notes"])
