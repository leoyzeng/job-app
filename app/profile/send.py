"""Resumes to send: the curated resumes attached to applications.

Your *master resume* (``profile/resume.pdf`` or ``.docx``) holds everything.
Job App reads your details from it, and autofill, the writer's fact checks and
the resume match all use it. Once you add resumes to send, the master resume
is no longer attached to applications.

Resumes to send live in ``profile/resumes/`` under the file names you gave
them, since employers see those names. ``profile/resumes.json`` lists each
one with your name for it, what it is for in your words ("software
engineering, backend, ML infrastructure") and whether it is the fallback,
used when nothing else fits.

Which one goes with a job is chosen in this order (``choose_now``):

1. your own choice for that job;
2. the choice the search judge made when it read the posting;
3. the job title against your "use for" words, when exactly one resume fits
   (with only one resume to send, that one is always used);
4. (``app/apply/pick.py``) one short agent call that reads the posting;
5. the fallback resume.

If none of these gives an answer, Prepare asks you to choose. It never guesses.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from ..core.jsonfile import read_json, write_json_atomic
from ..core.models import Job, ResumeChoice
from .resume import ALLOWED, MAX_BYTES, BadResume, current_resume, extract_text

FOLDER = "resumes"
LIST_FILE = "resumes.json"
MAX_RESUMES = 12


class SendResume(BaseModel):
    id: str
    name: str
    file: str
    use_for: str = ""
    fallback: bool = False
    added: str = ""
    bytes: int = 0


class SendList(BaseModel):
    resumes: list[SendResume] = Field(default_factory=list)


@dataclass
class Chosen:
    """What will be attached to one application."""
    path: Path
    label: str          # what to call it in messages: "your Software resume" or "your master resume"
    resume_id: str      # "" for the master resume
    by: str             # you, search, title, agent, fallback, master
    reason: str = ""


def folder(profile_dir: Path) -> Path:
    return profile_dir / FOLDER


def load(profile_dir: Path) -> list[SendResume]:
    target = profile_dir / LIST_FILE
    if not target.exists():
        return []
    try:
        data = SendList.model_validate(read_json(target))
    except Exception:  # noqa: BLE001 - damaged: show none rather than stop the app
        return []
    return [r for r in data.resumes if (folder(profile_dir) / r.file).is_file()]


def _save(profile_dir: Path, resumes: list[SendResume]) -> None:
    write_json_atomic(profile_dir / LIST_FILE, SendList(resumes=resumes).model_dump(mode="json"))


def get(profile_dir: Path, resume_id: str) -> Optional[SendResume]:
    return next((r for r in load(profile_dir) if r.id == resume_id), None)


def path_of(profile_dir: Path, resume: SendResume) -> Path:
    return folder(profile_dir) / resume.file


def _safe_name(filename: str) -> tuple[str, str]:
    """(stem, extension) of an uploaded file name, safe to keep on disk."""
    base = Path(str(filename or "").replace("\\", "/")).name
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    if ext not in ALLOWED:
        raise BadResume("Upload a PDF or Word (.docx) file.")
    stem = re.sub(r"[^\w .()+-]", "", stem, flags=re.UNICODE).strip(" .") or "Resume"
    return stem[:80], ext


def _unique_file(where: Path, stem: str, ext: str, keep: str = "") -> str:
    name, n = f"{stem}{ext}", 2
    while (where / name).exists() and name != keep:
        name = f"{stem} ({n}){ext}"
        n += 1
    return name


def _check_file(data: bytes, ext: str) -> None:
    if not data:
        raise BadResume("That file is empty.")
    if len(data) > MAX_BYTES:
        raise BadResume(f"That file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    import tempfile

    # Make sure it can be read, so a broken file is caught now rather than on an employer's form.
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / f"probe{ext}"
        probe.write_bytes(data)
        extract_text(probe)


def _guess_name(stem: str) -> str:
    """'Sam_Rivera_Software_Resume' -> 'Software'."""
    words = [w for w in re.split(r"[\s_\-.()]+", stem) if w]
    drop = {"resume", "cv", "final", "v1", "v2", "v3", "new", "updated"}
    kept = [w for w in words if w.lower() not in drop]
    if len(kept) > 2:
        kept = kept[2:]  # usually a first and last name lead the file name
    return " ".join(kept)[:40] or "Resume"


def add(profile_dir: Path, filename: str, data: bytes, *, name: str = "", use_for: str = "") -> SendResume:
    resumes = load(profile_dir)
    if len(resumes) >= MAX_RESUMES:
        raise BadResume(f"You can keep up to {MAX_RESUMES} resumes to send. Remove one first.")
    stem, ext = _safe_name(filename)
    _check_file(data, ext)
    where = folder(profile_dir)
    where.mkdir(parents=True, exist_ok=True)
    file = _unique_file(where, stem, ext)
    (where / file).write_bytes(data)
    item = SendResume(
        id="r_" + secrets.token_hex(4), name=(" ".join(name.split())[:40] or _guess_name(stem)), file=file,
        use_for=" ".join(use_for.split())[:300], added=datetime.now().isoformat(timespec="seconds"),
        bytes=len(data),
    )
    _save(profile_dir, resumes + [item])
    return item


def replace_file(profile_dir: Path, resume_id: str, filename: str, data: bytes) -> SendResume:
    resumes = load(profile_dir)
    item = next((r for r in resumes if r.id == resume_id), None)
    if item is None:
        raise KeyError(resume_id)
    stem, ext = _safe_name(filename)
    _check_file(data, ext)
    where = folder(profile_dir)
    old = where / item.file
    file = _unique_file(where, stem, ext, keep=item.file)
    (where / file).write_bytes(data)
    if file != item.file:
        old.unlink(missing_ok=True)
    item.file, item.bytes = file, len(data)
    item.added = datetime.now().isoformat(timespec="seconds")
    _save(profile_dir, resumes)
    return item


def update(profile_dir: Path, resume_id: str, *, name: Optional[str] = None, use_for: Optional[str] = None,
           fallback: Optional[bool] = None) -> SendResume:
    resumes = load(profile_dir)
    item = next((r for r in resumes if r.id == resume_id), None)
    if item is None:
        raise KeyError(resume_id)
    if name is not None:
        cleaned = " ".join(str(name).split())[:40]
        if not cleaned:
            raise ValueError("Give the resume a name, such as Software or Hardware.")
        item.name = cleaned
    if use_for is not None:
        item.use_for = " ".join(str(use_for).split())[:300]
    if fallback is not None:
        for other in resumes:
            other.fallback = False
        item.fallback = bool(fallback)
    _save(profile_dir, resumes)
    return item


def remove(profile_dir: Path, resume_id: str) -> None:
    resumes = load(profile_dir)
    item = next((r for r in resumes if r.id == resume_id), None)
    if item is None:
        raise KeyError(resume_id)
    (folder(profile_dir) / item.file).unlink(missing_ok=True)
    _save(profile_dir, [r for r in resumes if r.id != resume_id])


def view(profile_dir: Path) -> list[dict]:
    return [r.model_dump(mode="json") for r in load(profile_dir)]


def for_agent(resumes: list[SendResume]) -> list[dict]:
    """What the agents see about each resume to send: never the file itself."""
    return [{"id": r.id, "name": r.name, "use_for": r.use_for or r.name} for r in resumes]


# --- choosing ----------------------------------------------------------------------------------

_SMALL = {"and", "or", "the", "a", "an", "of", "for", "in", "to", "with", "roles", "role", "jobs", "job",
          "positions", "position", "etc"}


def _stem(word: str) -> str:
    """A rough word root, so "engineer", "engineers" and "engineering" compare equal."""
    word = word.lower()
    for _ in range(2):
        for ending in ("ing", "ers", "er", "s"):
            if len(word) > len(ending) + 3 and word.endswith(ending):
                word = word[: -len(ending)]
                break
    return word


def _words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[A-Za-z0-9+#]+", text) if w.lower() not in _SMALL]


def _phrases(use_for: str) -> list[tuple[list[str], str]]:
    """Each phrase of "use for" as (word roots, the words as you wrote them)."""
    parts = re.split(r"[,;/\n]|\band\b|\bor\b", use_for, flags=re.IGNORECASE)
    return [(words, " ".join(part.split())) for part in parts if (words := _words(part))]


def by_title(title: str, resumes: list[SendResume]) -> Optional[tuple[SendResume, str]]:
    """The one resume whose "use for" words clearly fit the job title, or None.

    A phrase fits when all of its words are in the title ("machine learning"
    fits "Machine Learning Intern"). Only an answer that points at exactly one
    resume is returned; anything less clear is left to the agent or to you.
    """
    title_words = set(_words(title))
    if not title_words:
        return None
    hits: dict[str, tuple[int, str]] = {}
    for resume in resumes:
        best = 0, ""
        for phrase, written in _phrases(resume.use_for or resume.name):
            if set(phrase) <= title_words and len(phrase) > best[0]:
                best = len(phrase), written
        if best[0]:
            hits[resume.id] = best
    if not hits:
        return None
    ranked = sorted(hits.items(), key=lambda kv: -kv[1][0])
    if len(ranked) > 1 and ranked[0][1][0] == ranked[1][1][0]:
        return None  # two resumes fit equally well: not clear
    winner = next(r for r in resumes if r.id == ranked[0][0])
    return winner, f"The job title matches \"{ranked[0][1][1]}\"."


def fallback_of(resumes: list[SendResume]) -> Optional[SendResume]:
    return next((r for r in resumes if r.fallback), None)


def choose_now(profile_dir: Path, job: Job, resumes: Optional[list[SendResume]] = None) -> Optional[Chosen]:
    """The resume to attach for this job without asking an agent, or None if it is not clear.

    With no resumes to send, the master resume is attached, as before.
    """
    resumes = load(profile_dir) if resumes is None else resumes
    if not resumes:
        master = current_resume(profile_dir)
        return Chosen(master, "your resume", "", "master") if master else None
    if len(resumes) == 1:
        only = resumes[0]
        return Chosen(path_of(profile_dir, only), f"your {only.name} resume", only.id, "only",
                      "It is your only resume to send.")
    choice = job.resume_choice
    if choice is not None and choice.by in ("you", "search", "title", "agent", "fallback"):
        picked = next((r for r in resumes if r.id == choice.resume_id), None)
        if picked is not None:
            return Chosen(path_of(profile_dir, picked), f"your {picked.name} resume", picked.id, choice.by,
                          choice.reason)
    titled = by_title(job.title, resumes)
    if titled is not None:
        return Chosen(path_of(profile_dir, titled[0]), f"your {titled[0].name} resume", titled[0].id, "title",
                      titled[1])
    return None


def fallback_choice(profile_dir: Path, resumes: Optional[list[SendResume]] = None) -> Optional[Chosen]:
    picked = fallback_of(load(profile_dir) if resumes is None else resumes)
    if picked is None:
        return None
    return Chosen(path_of(profile_dir, picked), f"your {picked.name} resume", picked.id, "fallback",
                  "Nothing else fitted, so the resume you chose for that is used.")


def remember(job: Job, chosen: Chosen) -> bool:
    """Keep the choice on the job. Returns True if it changed. The master resume is not stored."""
    if not chosen.resume_id:
        return False
    if job.resume_choice is not None and job.resume_choice.resume_id == chosen.resume_id \
            and job.resume_choice.by == chosen.by:
        return False
    job.resume_choice = ResumeChoice(resume_id=chosen.resume_id, by=chosen.by, reason=chosen.reason[:200])
    return True


def will_send(profile_dir: Path, job: Job, resumes: list[SendResume]) -> dict:
    """For the job's details: what will be attached, and why, without asking any agent."""
    if not resumes:
        return {"choosing": False}
    chosen = choose_now(profile_dir, job, resumes) or fallback_choice(profile_dir, resumes)
    if chosen is None:
        return {"choosing": True, "resume_id": "", "by": "", "reason": "",
                "note": "Not chosen yet: an agent picks one when you press Prepare, or choose it here."}
    return {"choosing": True, "resume_id": chosen.resume_id, "by": chosen.by, "reason": chosen.reason}
