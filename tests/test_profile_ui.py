"""The Profile and requirements screen, driven in a real (headless) browser with stand-in agents."""

from __future__ import annotations

from app.commands import cmd  # noqa: E402

import json

from conftest import make_pdf, RESUME_LINES


def test_first_visit_opens_the_profile_screen(open_dashboard):
    page = open_dashboard()
    page.wait_for_selector("#profile .step")
    assert page.get_attribute(".view-link[data-view=profile]", "aria-current") == "true"
    assert "to do" in page.inner_text(".view-link[data-view=profile]")
    assert [el.inner_text().split("\n")[-1] for el in page.locator(".step-title").all()] == [
        "Your master resume", "About you", "What you are looking for", "Resumes to send",
    ]
    assert "No resume yet" in page.inner_text(".step[data-step='1']")
    assert page.locator("#btn-search").is_hidden() and page.locator("#btn-add").is_hidden()
    # Once on the jobs screen, the choice is remembered.
    page.click(".view-link[data-view=jobs]")
    page.wait_for_selector("#list .empty h2")
    page.reload()
    page.wait_for_selector("#list .empty h2")


def test_upload_review_and_confirm(open_dashboard, running, tmp_path):
    page = open_dashboard()
    resume = tmp_path / "Sam Rivera.pdf"
    resume.write_bytes(make_pdf(RESUME_LINES))
    page.set_input_files("#resume-file", str(resume))

    # The details arrive unconfirmed, with the things to check marked.
    page.wait_for_selector("[data-bind='name.first']")
    assert page.input_value("[data-bind='name.first']") == "Sam"
    assert page.input_value("[data-bind='education.0.school']") == "Three Rivers University"
    assert page.is_checked("[data-bind='education.0.end_is_expected']")
    assert page.input_value("[data-bind='skills']") == "Python, C++, ROS 2, PyTorch, Linux, Git, STM32, MATLAB"
    about = page.inner_text(".step[data-step='2']")
    assert "Waiting for you to confirm" in about and "Is 555-0142 still the best number" in about
    assert "resume.pdf" in page.inner_text(".step[data-step='1']")

    # Fix a field, remove a job, add a project, then confirm.
    page.fill("[data-bind='contact.phone']", "555-0199")
    page.locator("[data-entry='experience-1'] .entry-remove").click()
    page.click("[data-add=projects]")
    page.fill("[data-bind='projects.1.name']", "Balancing robot")
    page.fill("[data-bind='projects.1.tools']", "STM32, C")
    assert page.input_value("[data-bind='contact.phone']") == "555-0199"   # typing survived the redraws
    page.click("#btn-save-facts")
    page.wait_for_function("document.querySelector(\".step[data-step='2']\").innerText.includes('Confirmed')")

    saved = json.loads((running.paths.profile / "profile.json").read_text(encoding="utf-8"))
    assert saved["confirmed"] is True and saved["to_confirm"] == []
    assert saved["facts"]["contact"]["phone"] == "555-0199"
    assert [e["employer"] for e in saved["facts"]["experience"]] == ["Halden Robotics"]
    assert saved["facts"]["projects"][1] == {"name": "Balancing robot", "summary": "", "tools": ["STM32", "C"]}


def test_typing_is_not_lost_when_the_page_updates_itself(open_dashboard, running):
    page = open_dashboard()
    page.click("#btn-manual")
    page.fill("[data-bind='name.first']", "Sam")
    page.fill("[data-bind='req.hard']", "Must be an intern")
    page.focus("[data-bind='req.hard']")
    # Something else changes in the app while you are typing.
    running.add(company="Outside Change Co")
    running.call("PUT", "/api/settings", {"pause_after_each_page": True})
    page.wait_for_timeout(400)
    assert page.input_value("[data-bind='name.first']") == "Sam"
    assert page.input_value("[data-bind='req.hard']") == "Must be an intern"
    assert page.evaluate("document.activeElement.dataset.bind") == "req.hard"


def test_requirements_questions_and_confirmation(open_dashboard, running):
    page = open_dashboard()
    page.fill("[data-bind='req.hard']", "Must be an internship or entry level\nPrefer to be near Boston")
    page.fill("[data-bind='req.soft']", "Prefer the job to be related to robotics\nPrefer pay of at least $35 an hour")
    page.click("#btn-save-req")

    page.wait_for_selector(".reading")
    reading = page.inner_text(".reading")
    assert "Here is how I read that" in reading and "Waiting for you to confirm" in reading
    assert "A job is listed only if" in reading and "Checked by:" in reading
    text = (running.paths.profile / "requirements.md").read_text(encoding="utf-8")
    assert "- Prefer to be near Boston\n\n## Soft preferences" in text

    # One line is in the hard box but reads like a wish. Answer: only rank lower.
    question = page.locator(".question")
    assert "Prefer to be near Boston" in question.inner_text()
    question.locator("[data-box=soft]").click()
    # The line moves at once; the reading is hidden while it is read again, then comes back.
    page.wait_for_function("document.querySelector(\"[data-bind='req.soft']\").value.includes('Boston')")
    assert page.input_value("[data-bind='req.hard']") == "Must be an internship or entry level"
    page.wait_for_function(
        "document.querySelector('.reading') && !document.querySelector(\".step[data-step='3'] .live\")")
    assert page.locator(".question").count() == 0
    assert "Prefer to be near Boston" in page.inner_text(".reading")

    # Correct the search terms and a weight, then confirm.
    page.fill("[data-bind='reading.titles']", "Robotics Intern, Controls Intern")
    page.select_option("[data-bind='weight.0']", "3")
    page.click("#btn-confirm-reading")
    page.wait_for_function("document.querySelector('.reading').innerText.includes('Confirmed')")
    saved = json.loads((running.paths.profile / "search_profile.json").read_text(encoding="utf-8"))
    assert saved["confirmed"] is True
    assert saved["reading"]["titles"] == ["Robotics Intern", "Controls Intern"]
    assert saved["reading"]["soft"][0] == {"text": "Prefer the job to be related to robotics", "weight": 3}
    assert [h["text"] for h in saved["reading"]["hard"]] == ["Must be an internship or entry level"]


def test_not_signed_in_is_explained_with_the_fix(open_dashboard, running, tmp_path):
    from app.agents.runner import AgentError

    running.agents.signed_in = False
    running.agents.fail_with = AgentError("not_signed_in")
    running.call("POST", "/api/agents/recheck")
    page = open_dashboard()
    page.wait_for_selector("#signin-notice")
    assert f"Run '{cmd('signin')}'" in page.inner_text("#signin-notice")

    resume = tmp_path / "r.pdf"
    resume.write_bytes(make_pdf(RESUME_LINES))
    page.set_input_files("#resume-file", str(resume))
    page.wait_for_function("document.querySelector(\".step[data-step='1']\").innerText.includes('Problem')")
    assert "not signed in to Claude" in page.inner_text(".step[data-step='1']")

    # After signing in, "Check again" clears the notice and reading works.
    running.agents.signed_in = True
    running.agents.fail_with = None
    page.click("#btn-recheck")
    page.wait_for_function("!document.querySelector('#signin-notice')")
    page.click("#btn-read-resume")
    page.wait_for_selector("[data-bind='name.first']")


def test_everything_confirmed_shows_all_set(open_dashboard, running):
    from app.profile.demo import seed_demo_profile

    seed_demo_profile(running.paths)
    page = open_dashboard()
    # With nothing left to do, the first screen is the job list.
    page.wait_for_selector("#list .empty h2")
    assert page.locator(".view-link .todo").count() == 0
    page.click(".view-link[data-view=profile]")
    page.wait_for_selector("#profile .step")
    assert "All set" in page.inner_text("#profile")
    assert page.input_value("[data-bind='name.full']") == "Sam Rivera"
    assert "Confirmed" in page.inner_text(".reading")


def test_resumes_to_send_on_the_profile_screen_and_on_each_job(open_dashboard, running, tmp_path):
    page = open_dashboard()
    page.wait_for_selector(".step[data-step='4']")
    step = page.locator(".step[data-step='4']")
    assert "your master resume is attached" in step.inner_text()

    software = tmp_path / "Sam_Rivera_Software.pdf"
    software.write_bytes(make_pdf(RESUME_LINES + ["Software"]))
    hardware = tmp_path / "Sam_Rivera_Hardware.pdf"
    hardware.write_bytes(make_pdf(RESUME_LINES + ["Hardware"]))
    step.locator("input[type=file]").set_input_files(str(software))
    page.wait_for_selector(".send-resume")
    step.locator("input[type=file]").first.set_input_files(str(hardware))
    page.wait_for_function("document.querySelectorAll('.send-resume').length === 2")
    rows = page.locator(".send-resume")
    assert "Sam_Rivera_Software.pdf" in rows.nth(0).inner_text()
    assert rows.nth(0).locator("[data-bind$='.name']").input_value() == "Software"
    assert "No fallback" in step.inner_text()

    # "Use for" is saved when you leave the box.
    use = rows.nth(0).locator("[data-bind$='.use_for']")
    use.fill("software engineering, backend")
    use.press("Tab")
    page.wait_for_function("""() => fetch('/api/state').then(r => r.json()).then(s =>
        s.profile.send_resumes[0].use_for === 'software engineering, backend')""")
    rows.nth(1).locator("[data-bind$='.use_for']").fill("hardware, PCB design")
    rows.nth(1).locator("[data-bind$='.use_for']").press("Tab")
    rows.nth(1).locator("input[type=radio]").check()
    page.wait_for_function("() => !document.querySelector('.step[data-step=\\'4\\']').innerText.includes('No fallback')")

    # A job shows which one it will send, with a menu to change it.
    running.add(url="https://jobs.example.com/x/1", title="Backend Software Engineer Intern")
    running.add(url="https://jobs.example.com/x/2", title="Robotics Intern")
    page.click(".view-link[data-view=jobs]")
    page.wait_for_selector(".job .job-send")
    backend = page.locator(".job", has_text="Backend Software Engineer Intern").locator(".job-send")
    assert backend.locator("select").evaluate("s => s.selectedOptions[0].textContent") == "Software"
    assert "The job title matches" in backend.inner_text()
    robots = page.locator(".job", has_text="Robotics Intern").locator(".job-send")
    assert robots.locator("select").evaluate("s => s.selectedOptions[0].textContent") == "Hardware"
    assert "fallback" in robots.inner_text()
    robots.locator("select").select_option(label="Software")
    page.wait_for_function("""() => [...document.querySelectorAll('.job')].some(j =>
        j.innerText.includes('Robotics Intern') && j.innerText.includes('You chose it.'))""")
    page.locator(".job", has_text="Robotics Intern").get_by_role("button", name="Let Job App choose").click()
    page.wait_for_function("""() => [...document.querySelectorAll('.job')].some(j =>
        j.innerText.includes('Robotics Intern') && j.innerText.includes('fallback'))""")
