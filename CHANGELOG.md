# Changelog

## 0.9.0: first public version

- Closest match and autonomy:
  - New setting, "How much the agents decide for you": Exact only, Closest match, or Higher autonomy (replaces "Write cover letters and long answers", which is now part of Higher autonomy).
  - When a list lacks your value, Job App uses an alternative you chose before, then (Closest match and up) an option chooser agent that picks the same, the closest or a broader option, or none. Code checks the pick is one of the options; sensitive questions only take an option that means the same as your saved answer. Every pick is on your review list with its reason.
  - Degree levels are matched by code ("Master of Science" is "Masters").
- Learning from your changes: each change is reviewed (by code, and by a change reviewer agent for rewritten text) and kept as an alternative, a saved answer, a profile detail your profile was missing, or for that application only. A correction of a profile value beats the profile next time. Short labels such as "First Name" are remembered with their heading, so a preferred name never fills your legal one. Alternatives are listed on the Answers screen, where you can remove them.
- Workday fixes:
  - Search lists (Skills, Field of Study) are searched and picked one value at a time, with up to 10 seconds for results, and the list is always closed again afterwards.
  - A click is no longer blocked by an open list: lists are closed first, clicks time out after 5 seconds, and a blocked click falls back to a script click. This was what kept the page scrolling.
  - The same value failing twice in one field is refused at once, so the agent moves on instead of retrying.
  - Websites is a repeated section filled from your profile's links; Skills is filled from your profile's skills.
  - Fields inside a numbered entry ("Work Experience 1") are never filled with your contact details, and name fields under "Preferred Name" are not filled with your legal name.
  - A job title missing from your profile is taken from your resume's line for that employer, and the profile asks you to add it.
  - Months written without a leading zero (9 for 09) are no longer reported as mismatches.

- Workday and similar forms:
  - Buttons know which section they sit in, so "Add" under Work Experience is told apart from "Add" under Websites.
  - The agent adds one entry per position and degree in your profile, with each field suggested from it (title, company, dates, description; school, degree, field, GPA), and never adds empty ones.
  - Search lists (type, Enter, pick a result) are their own kind and are filled properly.
  - Dropdowns that label themselves with their own value keep a stable label.
  - Uploads are checked after the site finishes them.
  - The site's header, navigation and account menu are ignored.
- Screen tools as a fallback: when the normal tools cannot operate a control, the agent can use screenshots, clicks, typing and keys in Job App's browser tab only. Code checks every action first: no submit, Back, upload dialogs or links away; no passwords, payment or ID fields, consent, signatures or sensitive questions; Enter only in search lists. Known fields only after the normal tool failed on them. At most 30 per leg.
- `steps.log` in each application folder records what the agent did and said, without the values typed.

- Resumes to send: keep a master resume with everything for autofill, and add curated resumes (Software, Hardware, ...) that are attached to applications. Each job gets the one that fits, chosen from the job title, by the search judge, or by a short agent call, and you can change it on the job. When nothing clearly fits and no fallback is set, Prepare asks you. The file sent is remembered with the application.

- Runs on macOS and Linux as well as Windows. One launcher per system replaces the Windows-only `.bat` files: `jobapp.cmd` and `jobapp.sh`. Double-click launchers for Windows (`.bat`) and Mac (`.command`) are in `scripts/`.
- Each person signs in with their own Claude account or their own Anthropic API key (`jobapp signin`). API keys are kept in the system's password store.
- Your data now lives in a per-user folder outside the program folder, so `git pull` never touches it. `jobapp import` brings data over from an older copy, and `jobapp forget` deletes all of it.
- Job App no longer fills, or clicks past, any page that asks for a password.
- The Claude runtime's transcripts of Job App's agent runs are deleted unless you choose to keep them.
- Settings has new buttons: "Open my data folder", "Copy diagnostics" for bug reports, and an optional notice when a new version is published.
- Lower default usage caps: $5 a day, $1 per application, $1.50 per search.
- "Claude's browser window" is now "Job App's browser window".

## 0.8.0 and earlier

Built for one Windows PC. See `docs/history/`.
