# Changelog

## 1.6.0 — Unreleased

- Check every integration module with strict mypy and pin Bluetooth test dependencies.
- Preserve legacy aliases, account identity and service response formats.

## 1.5.0 — 2026-12-14

### Security and correctness

- Isolate account cookies and API instances; pin the verified member identity.
- Reject API redirects, bound HTTP requests and operations, and limit authentication retries to reads.
- Treat failed or malformed required responses as failures. Preserve independently verified profile data when an optional skills GET returns HTTP 422 with the exact JSON message `Payment required`, without inventing skill values; report incomplete refreshes explicitly. Never invent successful logbook writes or replay an ambiguous submission.
- Require exact account selection for writes with multiple configured accounts.
- Enforce Home Assistant control permission for the selected account before writing to IBA.
- Remove raw provider logging, secure the optional PowerShell diagnostics and remove its generated log.
- Execute the PowerShell helper in offline CI; preserve JSON array counts and set explicit connection/read timeouts on current PowerShell.
- Preserve cookie-only authentication and supported token/header variants from the 1.4.1 fix.

### Home Assistant integration

- Store typed per-entry runtime data and separate the coordinator, entities and action registration.
- Register actions once and support response data, refresh results and translated errors.
- Use proper binary status entities and native date/numeric duration sensors.
- Preserve existing sensor-domain status and formatted-duration entity references through registry-based legacy aliases.
- Update skill-category entities from current snapshots and discover new categories without a reload.
- Validate UI setup, reject duplicate accounts and support identity-preserving reauthentication.
- Remove the deprecated config-flow connection-class declaration.
- Document the minimum supported Home Assistant version as 2026.10.4.
- Add English translations, a complete quality-scale self-assessment and consolidated documentation.
- Translate dynamic skill-category names and coordinator errors; use frontend icon translations for all custom icons.
- Add privacy-safe downloadable diagnostics with local health metadata only, including failed-entry support.
- Test minimum/current HA releases with matching harnesses; require more than 95% coverage per integration module and complete config-flow/diagnostics coverage in CI.
- Pin CI action revisions, limit workflow permissions and validate release tag/version consistency.

### Provider compatibility

The remaining provider compatibility checks are tracked in [issue #27](https://github.com/B-Hartley/tunnelflight/issues/27).

- The IBA website returned HTTP 422 with JSON message `Payment required` for a lapsed membership; offline tests cover this exact restriction and mixed accounts.
- Read-only verification of the new client on real accounts remains outstanding; see issue #27.
- During an intended real flight submission, compare a sanitised successful write response with the documented parser contract. Do not create a dummy logbook entry just for a test.

## 1.4.1 — Existing unreleased main-branch change

- Accept successful cookie-based IBA login responses that do not return a token (PR #8).

## 1.4.0

- Previous published release. See the [GitHub release history](https://github.com/B-Hartley/tunnelflight/releases).
