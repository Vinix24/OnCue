# OnCue: Doc Index

**Last update:** 2026-12-24 (brought in line with 1.1.0)

Documentation index for the OnCue project. Start here if you don't know the docs yet.
Docs are organized by **who you are**, not alphabetically: pick your tier below.

---

## Tier 1 — Prospect / evaluator

You're deciding whether OnCue fits your use case, team, or compliance posture.

| Document | What you'll find | Language |
|---|---|---|
| [FUNCTIONAL_SPEC.md](FUNCTIONAL_SPEC.md) | What OnCue does from a user's point of view, no technical detail | EN |
| [USE_CASES.md](USE_CASES.md) | Usage scenarios: sales, coaching, recruitment, training | EN |
| [FEATURES.md](FEATURES.md) | Canonical Free vs Pro tier matrix | EN |
| [PRIVACY.md](PRIVACY.md) | Privacy, GDPR and AI Act: data flows, processor agreement, architecture | EN |
| [SCOPE_STATEMENT.md](SCOPE_STATEMENT.md) | Canonical public scope statement: what the system does and does not do (for prospects/HR) | EN |

---

## Tier 2 — Operator

You're installing, configuring, running calls, or supporting a team that does.

| Document | What you'll find | Language |
|---|---|---|
| [BETA_TESTER_GUIDE.md](BETA_TESTER_GUIDE.md) | Onboarding for invited beta testers: install, first use, what to test | EN |
| [SETUP_EXPECTATIONS.md](SETUP_EXPECTATIONS.md) | Honest picture of what setup costs, including phone-call routing | EN |
| [FAQ.md](FAQ.md) | 60+ operator questions and answers | EN |
| [FAQ_SEARCH_INDEX.md](FAQ_SEARCH_INDEX.md) | Quick-scan list (Cmd+F) that jumps into the full FAQ.md entries | EN |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Canonical step-by-step fixes for setup and runtime problems | EN |
| [INSTALL_WITH_AI.md](INSTALL_WITH_AI.md) | Instructions for an AI coding assistant that installs OnCue on a Mac | EN |
| [WINDOWS_TESTPLAN.md](WINDOWS_TESTPLAN.md) | Protocol for testing the one-command Windows installer on real hardware | EN |
| [CONFIG.md](CONFIG.md) | Setup screen and `start_call` payload, transcription, detection, language and port keys, per-task LLM models, auto-stop, tap warnings, word lists | EN |
| [MODELS.md](MODELS.md) | Every model OnCue runs (transcription, VAD, embeddings, diarization, LLM per task): defaults, keys, what decides, known gaps | EN |
| [LICENSE_KEY.md](LICENSE_KEY.md) | License key formats, verification flow, revocation; entitlement table canonical in LICENSE_PRO_CONTRACT.md | EN |
| [PRESETS.md](PRESETS.md) | Domain presets: sales / coach / recruitment, configuration and extension | EN |
| [RECRUITMENT_PROFILE.md](RECRUITMENT_PROFILE.md) | Recruitment-preset detail: routes, PII filter, how to use it | EN |
| [DIARIZATION.md](DIARIZATION.md) | Multi-speaker diarization: live pyannote v3 (shadow mode) and the post-call sherpa-onnx / pyannote route with its `auto` choice | EN |
| [DPIA_RECRUITMENT.md](DPIA_RECRUITMENT.md) | Data Protection Impact Assessment template for recruitment-mode (AI Act Annex III) | EN |
| [AUDIT_LEDGER.md](AUDIT_LEDGER.md) | Audit ledger: NDJSON log + HMAC signing for AI Act Annex III compliance | EN |

---

## Tier 3 — Contributor

You're reading or changing the code, and need the architecture, contracts, and test surface.

| Document | What you'll find | Language |
|---|---|---|
| [decisions/](decisions/README.md) | Architecture decision records ADR-001 to ADR-013 | EN |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System overview: layers, mermaid diagram, dataflow, design decisions, security posture | EN |
| [ARCHITECTURE_BOUNDARIES.md](ARCHITECTURE_BOUNDARIES.md) | Hard architecture invariants, enforced by CI (`check_architecture_boundaries.py`) | EN |
| [INTEGRATIONS.md](INTEGRATIONS.md) | Audio routing (AudioTee/BlackHole/calltap/single-stream), LLM providers, extensions | EN |
| [MODULE1.md](MODULE1.md) / [MODULE1_CONTRACT.md](MODULE1_CONTRACT.md) | Module 1 (Talk Time Coaching): narrative reference / normative API contract | EN |
| [MODULE2.md](MODULE2.md) / [MODULE2_CONTRACT.md](MODULE2_CONTRACT.md) | Module 2 (Live Transcriber): narrative reference / normative API contract | EN |
| [MODULE3.md](MODULE3.md) | Module 3 (Pain Point Detection + Slide Injection) | EN |
| [MODULE4.md](MODULE4.md) | Module 4 (Post-Call Reports) | EN |
| [REPLAY_TESTING.md](REPLAY_TESTING.md) | Replay harness for audio-fixture tests without a live microphone | EN |
| [BENCHMARKS.md](BENCHMARKS.md) | Local-model shootout, cloud LLM latency (OpenRouter against Vertex) and live detection without a key | EN |
| [SESSION_PERSISTENCE.md](SESSION_PERSISTENCE.md) | SQLite-backed session state for crash recovery | EN |
| [SHARED_INFERENCE_QUEUE_DESIGN.md](SHARED_INFERENCE_QUEUE_DESIGN.md) | Design: shared inference queue for transcription (PR-102) | EN |
| [WHISPER_CPP_DESIGN.md](WHISPER_CPP_DESIGN.md) | Historical design of the whisper.cpp backend (superseded by the shipped code; see MODELS.md) | EN |
| [FINETUNING_GUIDE.md](FINETUNING_GUIDE.md) | Fine-tuning Whisper for Dutch sales vocabulary | EN |
| [DEPENDENCIES.md](DEPENDENCIES.md) | Vendored dependencies: `vendor/audiotee/` tracked MIT source, whisper.cpp submodule, pin rationale | EN |
| [LICENSING.md](LICENSING.md) | AGPL-3.0 + dual-license rationale, CLA structure (recommendation, not final) | EN |
| [assets/README.md](assets/README.md) | How to produce the README library pictures and demo GIFs | EN |
