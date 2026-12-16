"""Choosing which resume to send when the title does not settle it: one short agent call.

The agent only sees each resume's name and the user's "use for" words, never
the files. Its answer is checked by code: an unknown id counts as no answer.
See app/profile/send.py for the whole order of choosing.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from ..agents.runner import AgentError
from ..core.models import Job
from ..paths import Paths
from ..profile import send
from ..search.text import clip

log = logging.getLogger("jobapp.pick")

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["resume_id", "why"],
          "properties": {"resume_id": {"type": "string"}, "why": {"type": "string"}}}


def posting_text(paths: Paths, job: Job, limit: int = 6000) -> str:
    saved = paths.data / "postings" / f"{job.id}.md"
    try:
        text = saved.read_text(encoding="utf-8")
    except OSError:
        text = job.description_summary
    return clip(text, limit)


def clean_pick(data, resumes: list[send.SendResume]) -> Optional[tuple[send.SendResume, str]]:
    data = data if isinstance(data, dict) else {}
    chosen = next((r for r in resumes if r.id == str(data.get("resume_id") or "")), None)
    if chosen is None:
        return None
    why = clip(" ".join(str(data.get("why") or "").split()), 200)
    return chosen, why or f"It fits the {chosen.name} resume best."


class ResumePicker:
    def __init__(self, paths: Paths, ask):
        self.paths = paths
        self.ask = ask

    def _instructions(self) -> str:
        return ((self.paths.prompts / "shared_rules.md").read_text(encoding="utf-8") + "\n\n"
                + (self.paths.prompts / "resume_picker.md").read_text(encoding="utf-8"))

    async def pick(self, job: Job) -> Optional[send.Chosen]:
        """Ask the agent. None when it is not clear, or the agent could not run."""
        resumes = send.load(self.paths.profile)
        if len(resumes) < 2:
            return None
        request = {
            "job": {"company": job.company, "title": job.title, "location": job.location,
                    "posting": posting_text(self.paths, job)},
            "resumes": send.for_agent(resumes),
        }
        try:
            reply = await self.ask(name="resume_picker", instructions=self._instructions(),
                                   prompt=json.dumps(request, ensure_ascii=False, indent=1), schema=SCHEMA)
        except AgentError as exc:
            log.warning("The resume picker could not run (%s).", exc.kind)
            return None
        picked = clean_pick(reply.data, resumes)
        if picked is None:
            return None
        resume, why = picked
        return send.Chosen(send.path_of(self.paths.profile, resume), f"your {resume.name} resume", resume.id,
                           "agent", why)

    async def choose(self, job: Job, *, use_agent: bool = True) -> Optional[send.Chosen]:
        """The whole order: your choice, the judge's, the title, the agent, the fallback. None means ask the user."""
        chosen = send.choose_now(self.paths.profile, job)
        if chosen is None and use_agent:
            chosen = await self.pick(job)
        if chosen is None:
            chosen = send.fallback_choice(self.paths.profile)
        return chosen


def demo_pick(request: dict) -> dict:
    """Sample-data mode's stand-in: the resume sharing the most words with the job, if one clearly does."""
    import re

    job = request.get("job") or {}
    text = f"{job.get('title', '')} {job.get('posting', '')}".lower()
    scores = []
    for resume in request.get("resumes") or []:
        words = {w for w in re.findall(r"[a-z+#]{3,}", str(resume.get("use_for", "")).lower())}
        scores.append((sum(1 for w in words if w in text), resume.get("id", "")))
    scores.sort(reverse=True)
    if not scores or scores[0][0] == 0 or (len(scores) > 1 and scores[0][0] == scores[1][0]):
        return {"resume_id": "", "why": ""}
    return {"resume_id": scores[0][1], "why": "The posting is mostly about that kind of work."}
