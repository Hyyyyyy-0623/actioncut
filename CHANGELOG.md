# Changelog

## v0.1.0-beta.2 — 2026-12-24

- Added a complete "all submitted editing requirements" view: `requirements` CLI command, `/api/requirements`, and a persistent review-page section that aggregates intake text, brief rules, applied rules, every revision request (including duration auto-recut, partial results and result notes), and rejected review opinions in chronological order without truncation or deduplication.
- `publish_jianying_review` now persists applied rules per version under `revisions/applied/`.
- Bumped package/project version to `0.1.0-beta.2`; `v0.1.0-beta.1` remains on the original beta commit.

## v0.1.0-beta.1 — 2026-12-24

First public developer preview.

- Local evidence-first workflow: scan, contact sheets, event schema validation, EDL planning, preview rendering, approval gate and final verification.
- Local review server with approval bound to preview/EDL fingerprints.
- Native Jianying draft bridge and a Jianying-export review path.
- Revision progress and version tracking (`unsubmitted` → `modifying` → `modified vN`), partial-result state and complete feedback history.
- Per-date multi-project review gallery with date filtering and four-up video overview.
- Bundled open-source Jianying draft tooling; see `THIRD_PARTY_NOTICES.md`.
