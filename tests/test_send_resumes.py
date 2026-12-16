"""Resumes to send: a master resume for your details, and curated resumes attached to applications."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request

import pytest

from app.agents.runner import AgentError
from app.apply.pick import ResumePicker, clean_pick
from app.core.models import Job, ResumeChoice
from app.paths import Paths
from app.profile import send
from app.profile.resume import BadResume
from app.profile.models import SearchReading
from app.search.agents import clean_verdict, resume_choice_from
from conftest import COOKIE, RESUME_LINES, make_pdf

SOFTWARE = make_pdf(RESUME_LINES + ["Software resume: Python, Go, distributed systems"])
HARDWARE = make_pdf(RESUME_LINES + ["Hardware resume: PCB design, firmware, bring-up"])


def job(title: str, **extra) -> Job:
    return Job(id="j_" + title.lower().replace(" ", "_")[:20], company="Acme", title=title,
               url="https://jobs.example.com/1", **extra)


@pytest.fixture
def two(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    soft = send.add(profile, "Sam_Rivera_Software.pdf", SOFTWARE, use_for="software engineering, backend, ML infrastructure")
    hard = send.add(profile, "Sam_Rivera_Hardware.pdf", HARDWARE, use_for="hardware, PCB design, embedded firmware")
    return profile, soft, hard


# --- keeping them --------------------------------------------------------------------------------


def test_resumes_keep_their_own_file_names_and_details(two):
    profile, soft, hard = two
    assert soft.file == "Sam_Rivera_Software.pdf" and soft.name == "Software"
    assert (profile / "resumes" / "Sam_Rivera_Software.pdf").read_bytes() == SOFTWARE
    again = send.add(profile, "Sam_Rivera_Software.pdf", SOFTWARE, name="Software 2")
    assert again.file == "Sam_Rivera_Software (2).pdf"
    assert [r.name for r in send.load(profile)] == ["Software", "Hardware", "Software 2"]

    send.update(profile, hard.id, fallback=True)
    send.update(profile, soft.id, fallback=True)
    assert [r.fallback for r in send.load(profile)] == [True, False, False]  # only one fallback
    send.update(profile, soft.id, name="  Software  engineering ", use_for="backend")
    assert send.get(profile, soft.id).name == "Software engineering"
    with pytest.raises(ValueError):
        send.update(profile, soft.id, name="   ")

    send.replace_file(profile, hard.id, "Hardware_v2.pdf", HARDWARE)
    assert send.get(profile, hard.id).file == "Hardware_v2.pdf"
    assert not (profile / "resumes" / "Sam_Rivera_Hardware.pdf").exists()

    send.remove(profile, again.id)
    assert not (profile / "resumes" / again.file).exists() and len(send.load(profile)) == 2
    with pytest.raises(KeyError):
        send.remove(profile, "r_nothere")


def test_only_readable_pdf_and_word_files_are_kept(tmp_path):
    with pytest.raises(BadResume):
        send.add(tmp_path, "resume.txt", b"plain text")
    with pytest.raises(BadResume):
        send.add(tmp_path, "resume.pdf", b"")
    with pytest.raises(BadResume):
        send.add(tmp_path, "resume.pdf", b"%PDF-1.4 this is not really a pdf")
    assert send.load(tmp_path) == []
    # A file name cannot climb out of the folder.
    kept = send.add(tmp_path, "../../evil/../Resume.pdf", SOFTWARE)
    assert kept.file == "Resume.pdf" and (tmp_path / "resumes" / "Resume.pdf").exists()


# --- choosing -----------------------------------------------------------------------------------


def test_the_job_title_chooses_only_when_it_is_clear(two):
    profile, soft, hard = two
    resumes = send.load(profile)
    assert send.by_title("Backend Software Engineer Intern", resumes)[0].id == soft.id
    assert send.by_title("Embedded Firmware Intern", resumes)[0].id == hard.id
    assert send.by_title("PCB Design Engineer", resumes)[0].id == hard.id
    assert send.by_title("Product Manager Intern", resumes) is None
    # "hardware" and "backend" both fit, equally: not clear.
    assert send.by_title("Backend Hardware Engineer", resumes) is None
    # A longer phrase fits better than a single word.
    assert send.by_title("Embedded Firmware and Backend Developer", resumes)[0].id == hard.id


def test_the_order_of_choosing(two):
    profile, soft, hard = two
    # No choice yet and a title that says nothing: not clear, and no fallback.
    unclear = job("Robotics Intern")
    assert send.choose_now(profile, unclear) is None
    assert send.fallback_choice(profile) is None
    # The title.
    chosen = send.choose_now(profile, job("Software Engineer"))
    assert chosen.resume_id == soft.id and chosen.by == "title" and chosen.path.name == soft.file
    # The search judge's choice beats the title.
    judged = job("Software Engineer", resume_choice=ResumeChoice(resume_id=hard.id, by="search", reason="Firmware."))
    assert send.choose_now(profile, judged).resume_id == hard.id
    # Your choice beats everything.
    yours = job("Embedded Firmware Intern", resume_choice=ResumeChoice(resume_id=soft.id, by="you"))
    assert send.choose_now(profile, yours).by == "you"
    # A choice of a resume you have since removed is ignored.
    gone = job("Robotics Intern", resume_choice=ResumeChoice(resume_id="r_gone", by="you"))
    assert send.choose_now(profile, gone) is None
    # The fallback.
    send.update(profile, hard.id, fallback=True)
    assert send.fallback_choice(profile).resume_id == hard.id


def test_one_resume_to_send_is_always_the_one_and_none_means_the_master(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    assert send.choose_now(profile, job("Anything")) is None  # no resume at all
    (profile / "resume.pdf").write_bytes(SOFTWARE)
    master = send.choose_now(profile, job("Anything"))
    assert master.by == "master" and master.path.name == "resume.pdf" and master.resume_id == ""
    only = send.add(profile, "Mine.pdf", HARDWARE)
    chosen = send.choose_now(profile, job("Anything"))
    assert chosen.resume_id == only.id and chosen.by == "only"


def test_the_picker_agent_is_checked_by_code(two, tmp_path):
    profile, soft, hard = two
    resumes = send.load(profile)
    assert clean_pick({"resume_id": hard.id, "why": "Board bring-up."}, resumes)[0].id == hard.id
    assert clean_pick({"resume_id": "r_made_up", "why": "x"}, resumes) is None
    assert clean_pick({"resume_id": "", "why": ""}, resumes) is None
    assert clean_pick("nonsense", resumes) is None


def test_the_picker_asks_only_when_needed_and_falls_back(two, tmp_path, monkeypatch):
    profile, soft, hard = two
    paths = Paths(tmp_path)
    asked = []

    async def ask(*, name, instructions, prompt, schema):
        asked.append(json.loads(prompt))

        class Reply:
            data = {"resume_id": hard.id, "why": "Mostly PCB layout."}
        return Reply()

    from app.paths import APP_ROOT
    monkeypatch.setattr(Paths, "prompts", property(lambda self: APP_ROOT / "prompts"))
    picker = ResumePicker(paths, ask)
    # The title settles it: no agent call.

    def run(coroutine):
        # In a thread of its own: a browser test earlier in the run may have left an event loop on this one.
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(1) as pool:
            return pool.submit(asyncio.run, coroutine).result()

    assert run(picker.choose(job("Software Engineer"))).resume_id == soft.id and not asked
    # It does not: the agent picks, from names and "use for" only.
    chosen = run(picker.choose(job("Robotics Intern", description_summary="Design the motor-driver boards.")))
    assert chosen.resume_id == hard.id and chosen.by == "agent" and chosen.reason == "Mostly PCB layout."
    assert {r["id"] for r in asked[0]["resumes"]} == {soft.id, hard.id}
    assert "file" not in json.dumps(asked[0]["resumes"])
    assert "motor-driver" in asked[0]["job"]["posting"]

    async def broken(**_):
        raise AgentError("timeout", "slow")
    picker = ResumePicker(paths, broken)
    assert run(picker.choose(job("Robotics Intern"))) is None  # nothing clear, no fallback: ask you
    send.update(profile, soft.id, fallback=True)
    assert run(picker.choose(job("Robotics Intern"))).by == "fallback"


def test_the_search_judge_can_only_pick_a_resume_that_exists():
    reading = SearchReading()
    verdict = clean_verdict({"send_resume": {"id": "r_1", "why": "Backend work."}}, reading, resume_ids=["r_1", "r_2"])
    assert verdict.send_resume_id == "r_1" and resume_choice_from(verdict).by == "search"
    assert clean_verdict({"send_resume": {"id": "r_9", "why": "?"}}, reading, resume_ids=["r_1"]).send_resume_id == ""
    assert clean_verdict({"send_resume": {"id": "r_1"}}, reading, resume_ids=[]).send_resume_id == ""
    assert resume_choice_from(clean_verdict({}, reading)) is None


# --- through the dashboard ------------------------------------------------------------------------


def upload(running, path, name, data, method="POST"):
    request = urllib.request.Request(running.base + path + "?" + urllib.parse.urlencode({"name": name}),
                                     data=data, method=method)
    request.add_header("Cookie", f"{COOKIE}={running.token}")
    request.add_header("Content-Type", "application/octet-stream")
    try:
        response = urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as err:
        response = err
    return response.status, json.loads(response.read().decode("utf-8"))


def test_resumes_to_send_through_the_api(running):
    status, body = upload(running, "/api/profile/resumes", "Sam_Rivera_Software.pdf", SOFTWARE)
    assert status == 200 and body["profile"]["send_resumes"][0]["name"] == "Software"
    soft = body["profile"]["send_resumes"][0]["id"]
    status, body = upload(running, "/api/profile/resumes", "notes.txt", b"hello")
    assert status == 422 and "PDF or Word" in body["message"]
    upload(running, "/api/profile/resumes", "Sam_Rivera_Hardware.pdf", HARDWARE)
    hard = running.state()["profile"]["send_resumes"][1]["id"]
    status, _, _ = running.call("PATCH", f"/api/profile/resumes/{hard}",
                                {"use_for": "hardware, PCB design, embedded firmware"})
    assert status == 200
    running.call("PATCH", f"/api/profile/resumes/{soft}", {"use_for": "software engineering, backend"})

    _, added, _ = running.add(url="https://jobs.example.com/a/1", title="Backend Software Engineer Intern")
    job_id = added["job"]["id"]
    will = next(j for j in running.state()["jobs"] if j["id"] == job_id)["will_send"]
    assert will["resume_id"] == soft and will["by"] == "title"

    _, other, _ = running.add(url="https://jobs.example.com/a/2", title="Robotics Intern")
    other_id = other["job"]["id"]
    will = next(j for j in running.state()["jobs"] if j["id"] == other_id)["will_send"]
    assert will["choosing"] and will["resume_id"] == ""

    status, body, _ = running.call("PUT", f"/api/jobs/{other_id}/resume", {"resume_id": hard})
    assert status == 200 and body["job"]["will_send"]["by"] == "you" and body["job"]["will_send"]["resume_id"] == hard
    assert running.call("PUT", f"/api/jobs/{other_id}/resume", {"resume_id": "r_nope"})[0] == 422
    status, body, _ = running.call("PUT", f"/api/jobs/{other_id}/resume", {"resume_id": ""})
    assert body["job"]["will_send"]["resume_id"] == ""

    assert running.call("DELETE", f"/api/profile/resumes/{hard}")[0] == 200
    assert running.call("DELETE", f"/api/profile/resumes/{hard}")[0] == 404
    # One resume left: it goes with everything.
    will = next(j for j in running.state()["jobs"] if j["id"] == other_id)["will_send"]
    assert will["resume_id"] == soft and will["by"] == "only"
