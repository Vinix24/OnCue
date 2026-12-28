# Use cases

OnCue is a notetaker and coach for any conversation: sales calls, interviews, intake,
coaching and internal meetings. It transcribes on your own computer; live coaching is an extra.

This document describes six concrete scenarios (the notetaker first). Per scenario: what the tool does,
which legal context applies, which modules you use, and which
configuration differs from the default.

---

## 0. Notes for a meeting or interview (the default)

**Who:** anyone who wants a transcript of an internal meeting, an interview or an intake.

**What the tool does:** you open OnCue (the library), press **Record**, press **Stop**, and get
`transcript.md` with timestamps. No key and no LLM are needed, and no bot joins the call.
Pause and markers work from the recording bar, a recording stops by itself after 120 seconds
of silence, and without a headset the echo filter removes the other side's loudspeaker from
your microphone track. Per-person speaker labels come after the call:
`scripts/post_process_call.py <wav>` (sherpa-onnx, no token, for two speakers or fewer; pyannote
with a Hugging Face token for groups). A summary needs an AI service; add one in the settings window.

**Configuration changes:** none. Optional: a per-customer vocabulary for names and terms
(`scripts/render_vocabulary.py`), `NOTETAKER_KEEP_AUDIO=false` to delete the WAV files after transcription.

**Legal context:** the other participants must know the call is transcribed
([consent](PRIVACY.md#consent-for-recording)).

---

## 1. B2B sales calls

**Who:** sales professional, account manager, or director who runs demos and discovery calls
with potential customers via Teams, Zoom, or Google Meet.

**What the tool does:**

- Transcribes the conversation in real time, with your side and the other side separated
- Detects pain points from the default 12 English categories (quoting process, capacity,
  manual work, etc.) or your own configuration
- Shows the talk-time ratio per phase and warns on a monologue
- With an LLM provider configured (none is by default), generates follow-up question suggestions
- Produces a post-call report with transcript, pain points, and statistics; the summary needs an LLM

**Legal context:**

This is the lowest-risk scenario for the AI Act. The tool coaches the seller;
no automated decisions are made about the prospect. Use it
as an internal coaching instrument. Inform the prospect at the start of the
conversation if you are recording.

**Modules:**

Talk-time and detection are on without a key. Summary and suggestions need an LLM provider.

**Configuration changes vs. default:**

Use **Live coach** from the library (the default launch choice is Record and transcribe). Add an
LLM provider only if you want summaries and suggestions.

**Useful files:**

- `config/pain_points_en.yaml` (Dutch: `pain_points.yaml`): adjust the pain point categories
- `config/objections_en.yaml` (Dutch: `objections.yaml`): adjust the objection categories
- `scripts/seed_cases.py`: add your own case studies; they reach the deck only with Pro presentation automation

---

## 2. 1-on-1 coaching and mentoring

**Who:** coach, mentor, manager who runs development conversations with employees
or clients.

**What the tool does:**

- Transcribes and writes up the conversation for reflection and follow-up
- Detects recurring themes and blockers that the employee names
- Shows the talk ratio: good coaching is listening, not talking
- Generates follow-up questions based on what the employee says
- Post-call report with transcript and key moments for the coaching file

**Legal context:**

In an employment relationship (a manager coaching an employee), the purpose of
recording must be clear and proportionate. Inform the employee.
Discuss together what the transcript will be used for and who can view it.
This is an internal HR instrument; the report does not go to third parties.

In a coaching context without an employment relationship (external coach, ICF-certified
coach), the professional-ethical standards of the coaching association apply alongside the GDPR.
Coaching content is usually confidential; explicitly discuss whether and how
recording fits the coaching relationship.

**Modules:**

- Talk-time: on (talk ratio is extra relevant)
- Detection: on, but adjust `config/pain_points.yaml` for coaching themes
  instead of sales pain points
- Suggestions: on

**Configuration changes:**

```bash
# in .env
PRESET=coach
```

The `coach` preset (`config/presets/coach.yaml`) carries coaching-relevant categories such as
"stalled project", "working-relationship conflict", "uncertainty about direction",
"overload", "lack of feedback".

---

## 3. Recruitment intakes (high AI Act risk)

**Who:** recruiter, HR staff member, or headhunter who runs candidate intakes.

**What the tool does:**

- Transcribes the conversation for internal use and the candidate file
- Detects relevant themes (availability, salary indication, motivation)
- Generates a structured summary of the conversation afterwards

**Legal context (read this carefully):**

Recruitment and selection using AI systems falls under **Annex III
of the EU AI Act** as a high-risk category, as of 2 August 2026. Canonical
classification and scope rationale: [SCOPE_STATEMENT.md §4](SCOPE_STATEMENT.md#4-ai-act-positie).
Full risk analysis, obligations (DPIA, conformity assessment, human
oversight, transparency, consent, retention periods), and the consent script:
[DPIA_RECRUITMENT.md](DPIA_RECRUITMENT.md).

**Recommendation:** in this scenario set `LLM_PROVIDER=ollama` and keep the default local
transcription so that candidate data does not leave the machine. The AI Act imposes requirements on data minimization.

**Modules:**

- Talk-time: optional
- Detection: on, with recruitment-specific routes

**Configuration changes:**

```bash
# in .env
LLM_PROVIDER=ollama        # fully local for maximum privacy
PRESET=recruitment
RECORD_AUDIO=true          # for file-building (apply your retention policy)
ONLY_CLASSIFY_PROSPECT=true
```

The `recruitment` preset (`config/presets/recruitment.yaml`) carries recruitment categories such as:
"availability", "salary indication", "motivation", "no-show risk",
"fit indicator".

**PII:** a pattern-based redaction runs before text goes to an LLM (`PII_REDACTION`, by default
only before public providers), and `REPORT_REDACT_PII=true` applies it to the report on disk and
`_transcript.md`. It is a safety net, not a guarantee (BSN, IBAN and phone numbers are patterns,
names are not recognised): the transcript itself is stored as spoken unless you set it.

---

## 4. Customer support conversations

**Who:** customer support staff member who handles complex complaints or technical questions
by phone or video.

**What the tool does:**

- Transcribes in real time for quick reference during the conversation
- Detects categories of complaints or questions relevant for escalation
- Generates a summary for the ticket or CRM afterwards
- Shows the talk ratio (support staff sometimes talk too much)

**Legal context:**

Similar to B2B sales: low risk for the AI Act if no automated
decisions are made about customers. Inform customers at the start that the
conversation is being recorded in line with the organization's privacy policy.

Customer service recordings are common and customers are usually familiar with them.
Make sure the notice "this conversation is being recorded" is technically and legally sound.

**Modules:**

- Talk-time: on
- Detection: on, with support-specific categories (escalation indicators,
  complaint categories, urgency)
- Summary: on (for the ticket update after the conversation)

**Configuration changes:**

Replace `config/pain_points.yaml` with support categories such as:
"technical problem", "invoice dispute", "escalation signal", "churn risk",
"feature request".

---

## 5. Qualitative research

**Who:** researcher, UX designer, consultant, or journalist who conducts in-depth interviews.

**What the tool does:**

- Transcribes the interview for analysis
- Detects recurring themes that you have configured as pain point routes
- Produces a transcript with timestamps for qualitative coding tasks
- Post-call summary as a starting point for analysis

**Legal context:**

Scientific research and journalism sometimes have exceptions to GDPR rules,
but they do not apply automatically. Standard GDPR norms apply:

- Consent of the respondent for recording and processing
- Purpose limitation: the transcript may only be used for the stated purpose
- Retention period appropriate to the research design

If the research processes special categories of personal data (health,
political opinions, sexual orientation), stricter rules apply.

**Recommendation:** in the notetaker the WAV tracks are kept by default; set
`NOTETAKER_KEEP_AUDIO=false` to delete them once the transcript is written. On the live coach
route `RECORD_AUDIO=false` (the default) stores no audio. Either reduces the amount of stored data.

**Modules:**

- Talk-time: optional (can give insight into interview dynamics)
- Detection: on, with research-code-specific categories (themes from your
  research design)
- Summary: on

**Configuration changes:**

```bash
# in .env
NOTETAKER_KEEP_AUDIO=false  # notetaker: delete the WAV files after transcription
RECORD_AUDIO=false          # live coach: no audio is stored (the default)
```

Record with the notetaker and run `scripts/post_process_call.py` on the WAV before it is
removed, for one label per speaker. Replace the pain point routes with your research themes.

---

## Scenarios that fall outside scope (1.0)

The following scenarios need additional functionality that is not yet
available:

- **Review of recordings by third parties** (quality control, legal investigation):
  this requires access control on `data/sessions/` and an audit trail.
- **Multi-user teams** where multiple staff members share their own sessions:
  this requires the Pro team dashboard.
- **Name recognition in PII filtering:** the redaction is pattern based and does not recognise names.
- **CRM synchronization**: it is on the Pro roadmap (HubSpot first, then Pipedrive
  and Salesforce).

---

## Further reading

- [PRIVACY.md](PRIVACY.md): full privacy and GDPR explanation
- [FUNCTIONAL_SPEC.md](FUNCTIONAL_SPEC.md): which modules are available
- [INTEGRATIONS.md](INTEGRATIONS.md): LLM providers and audio routing
