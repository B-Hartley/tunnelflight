# IBA Tunnelflight for Home Assistant

Connect your [International Bodyflight Association](https://www.tunnelflight.com/) account to Home Assistant to see membership status, flying currency, flight time and skills. You can also search the IBA tunnel catalogue and add a flight to your IBA logbook.

This is an independent custom integration, maintained by [B-Hartley](https://github.com/B-Hartley). It is not affiliated with IBA. Home Assistant **2026.10.4 or newer** is required. The development test matrix covers 2026.10.4 and 2026.12.2.

## Install and connect an account

You need an IBA account that can sign in through the IBA username/password API and an internet connection to `https://api.tunnelflight.com`. Interactive two-factor challenges are not supported by this integration.

### HACS

1. Open HACS. If IBA Tunnelflight is not listed, open **Custom repositories**, add `https://github.com/B-Hartley/tunnelflight`, and choose **Integration**.
2. Open IBA Tunnelflight and download the release.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → IBA Tunnelflight**.
5. Enter your IBA username and password.

For manual installation, download a release from [GitHub Releases](https://github.com/B-Hartley/tunnelflight/releases), copy the complete `custom_components/tunnelflight` directory into your Home Assistant configuration directory, restart, and follow steps 4–5. Copy the entire directory, including `translations`; individual file updates can leave incompatible code behind.

| Setup field | Meaning |
| --- | --- |
| Username | Your IBA website username. New entries ignore case and surrounding whitespace. |
| Password | Your IBA account password. It is stored in Home Assistant's configuration. |

The setup checks the account and retrieves a verified profile and validated snapshot before creating it. The verified IBA member ID prevents a second login alias from creating the same account twice. Repeat setup for another person's account. Use Home Assistant's entry/device naming controls to change its display name; there are no integration-specific options.

If the password changes or IBA rejects a saved login, use the **reauthentication prompt** shown by Home Assistant for the affected account. The reauthentication flow asks only for its password and preserves the existing entry, entity IDs and customisations. It refuses a different member identity. There is no separate reconfiguration flow for changing to a different account; add that account separately.

## Entities and updates

One device represents each IBA account. Actual entity IDs depend on Home Assistant's registry and your customisations; select them from the device page instead of assuming a fixed name.

| Entity | Value and useful attributes |
| --- | --- |
| Membership | Provider membership state; account, role, home tunnel and currency attributes where supplied. |
| Payment status | Binary active/inactive state; expiry date and days remaining when known. |
| Flyer currency | Binary current/not current state; expiry date and days remaining when known. |
| Total flight time | Numeric duration in minutes, with total minutes and decimal hours attributes. |
| Last flight | Native date, displayed using Home Assistant's date handling. |
| Static, dynamic and formation levels | Numeric level when known; provider level/pending details where supplied. |
| Skills in each category | Completed/total count and the current list of skills. These optional entities are disabled by default. |

The integration polls each account every **six hours** and refreshes after a confirmed logbook write. Use **Refresh data** when you need an earlier update. This is cloud polling, so it does not provide real-time changes made on the IBA website.

If IBA rate-limits requests, the client respects a valid `Retry-After` delay (or a one-minute fallback) before attempting further requests. It reports a temporary connection failure instead of waiting inside an action or retrying repeatedly.

A failed account refresh makes its entities unavailable. Missing individual values are unknown, not invented zeroes or inactive states. A failed profile, authentication, malformed response or other failed endpoint fails the refresh. As a narrow exception, HTTP 422 with the exact JSON message `Payment required` on either optional skills endpoint makes only that section unavailable: membership and flight time continue to update, and any independently successful skills section remains usable. Other HTTP 422 responses still fail the refresh. Lapsed membership is logged at information level only when the affected sections change; normal polling resumes skills updates automatically when payment restrictions are lifted. Missing values are unknown and unavailable skills are never represented as zero or an empty logbook. Newly discovered skill categories are added without reloading, and their values read the latest snapshot.

### Upgrading from 1.4.x

Existing account IDs, username spelling and registered entity IDs are preserved. Earlier versions registered payment and currency statuses in the sensor domain and represented duration as a formatted string.

On upgrade:

- Correct binary status entities and a numeric duration entity are created.
- The old sensor-domain status entities and formatted duration entity continue to work **when their existing registry records belong to that account**. Their entity IDs, custom names and enabled/disabled choices stay intact.
- New installations receive the corrected entities directly.
- A legacy account acquires its verified member ID on its first successful load. Until then, duplicate detection can compare its username but cannot detect a different login alias for that same member.
- You can move dashboards and automations to the corrected entities at your own pace, then disable the legacy aliases. Existing history is retained with the existing entities; it is not moved to a different domain or numeric unit automatically.

The formatted legacy duration remains, for example, `3:34 hours`. The new native duration is `214` minutes. Choose the numeric entity for calculations.

## Actions

All four actions support optional response data for scripts and automations. Use `response_variable` to request it. Without a response variable, catalogue and logbook actions show a persistent notification. Unexpected refresh failures raise an action error when response data is not requested; membership-restricted skills alone produce an informative notification.

### Account selection

Every action accepts these optional selectors:

| Field | Meaning |
| --- | --- |
| `config_entry_id` | The account selector in the action editor; identifies one configured IBA entry. |
| `username` | Exact username, ignoring case and surrounding whitespace. Existing automation calls remain supported. |

If both are supplied, they must identify the same account. Blank, unknown, conflicting or ambiguous selectors fail before any request. Matching never uses username substrings.

A logbook write can omit the selector only when exactly one IBA account is configured. With multiple configured accounts, select one even if only one currently connects. Catalogue reads may use the first loaded account because the catalogue is shared. Refresh without selectors attempts all configured accounts and reports failures as well as successes.

Writing a flight also requires Home Assistant control permission for an entity belonging to the selected account. Read-only users cannot write to IBA. Control permission for another IBA account does not grant access to this one. Administrator and system/automation calls remain supported.

### Log flight time

`tunnelflight.log_flight_time` submits one flight.

| Field | Required | Meaning |
| --- | --- | --- |
| `tunnel_id` | Yes | Positive numeric tunnel ID returned by Find tunnels. |
| `time` | Yes | Whole number of minutes, from 1 to 120. |
| `comment` | No | Optional logbook comment. |
| `entry_date` | No | Date and time of the flight; defaults to now. A time without an offset uses Home Assistant's configured time zone. |
| Account selectors | See above | Which account's logbook receives the entry. |

The response is `{success: true, refreshed: true/false, config_entry_id: "..."}` after a confirmed write. If the subsequent refresh fails or is incomplete, the write remains successful; do not submit it again just to refresh the sensors. An incomplete skills refresh also returns `unavailable_sections` with `skills_levels` and/or `logbook_skills`; `refreshed` is false.

A timeout, lost connection or unexpected response after submission can leave the outcome uncertain. The integration does **not** replay the write automatically. Check the IBA logbook before trying again to avoid a duplicate.

### Find tunnels

`tunnelflight.find_tunnels` accepts optional `search_term` (name or city), `country` (country filter) and account selectors. Text filtering ignores case. Without filters it lists the catalogue.

The response is `{tunnels: [{id, title, country, city}, ...], count: ...}`. Use the returned tunnel ID when recording a flight; do not rely on a hard-coded ID copied from an old example.

### List countries

`tunnelflight.list_countries` accepts optional account selectors and returns `{countries: [...], count: ...}`. It is a separate action; `list_countries: true` is not a supported field of Find tunnels.

### Refresh data

`tunnelflight.refresh_data` accepts optional account selectors. Its response contains:

```yaml
success: false
refreshed: 1
failed: 1
accounts:
  - config_entry_id: example_account_a
    success: true
  - config_entry_id: example_account_b
    success: false
```

A partial refresh is not reported as complete success. `failed` counts accounts that did not fully refresh (including accounts with partial data); those with usable profile data but unavailable skills have an additional `unavailable_sections` list in their account result. A loaded account that loses authentication will also prompt reauthentication.

## Examples

Find a tunnel and use the response in a script:

```yaml
sequence:
  - action: tunnelflight.find_tunnels
    data:
      search_term: manchester
      country: united kingdom
    response_variable: matches
  - action: persistent_notification.create
    data:
      title: Tunnel search
      message: "{{ matches.tunnels }}"
```

Record a flight after checking the returned tunnel ID. The numeric ID here is illustrative: replace it with your search result and change the username.

```yaml
sequence:
  - action: tunnelflight.log_flight_time
    data:
      username: your_iba_username
      tunnel_id: 248
      time: 10
      comment: Training session
    response_variable: flight
  - action: persistent_notification.create
    data:
      title: Flight recorded
      message: >-
        Flight saved. Sensor refresh succeeded: {{ flight.refreshed }}.
```

Notify yourself when payment expiry is near. Replace the illustrative entity ID with your payment status entity:

```yaml
alias: IBA payment expiry reminder
triggers:
  - trigger: numeric_state
    entity_id: binary_sensor.iba_tunnelflight_alice_payment_status
    attribute: days_remaining
    below: 30
actions:
  - action: persistent_notification.create
    data:
      title: IBA membership
      message: Your IBA membership payment expires in fewer than 30 days.
```

The integration has no custom trigger or condition platform. Standard Home Assistant state/numeric-state triggers and conditions can use its entities.

## Troubleshooting and limitations

| Symptom | What to check |
| --- | --- |
| Cannot connect | Confirm internet access and the IBA website's availability, then retry or use Refresh data. |
| Authentication prompt | Check the existing account's username and enter its current password. Interactive two-factor challenges require provider support that this integration does not implement. |
| Entities unavailable | A full refresh failed. Check integration status; the last successful data is not presented as a fresh success. |
| Unknown level or duration | IBA omitted the field or returned an unrecognised value. Compare it with your IBA account rather than assuming a zero. |
| Missing skill category | Check the account's disabled entities. A category appears when IBA supplies it. |
| Account selection error | Choose the account in the action editor. Remove a conflicting username or use its exact spelling. |
| Flight outcome uncertain | Check the IBA logbook before another submission. Refreshing data is safe; resubmitting may duplicate a flight. |

The integration uses IBA's web API. Provider changes can affect response formats. The automated tests use synthetic responses and local HTTP servers, not real accounts or live logbook writes. The stricter write parser still needs a sanitised successful provider response during release validation. It accepts explicit positive confirmations or a valid created-entry ID; unsupported shapes fail safely and tell you to check the logbook.

Calendar/date display uses Home Assistant's configured time zone where appropriate. The provider controls the meaning and freshness of membership, skills and currency information.

## Privacy and security

Credentials are stored in Home Assistant's config entry and included in Home Assistant backups. Protect access to those files and backups. Account sessions have separate cookie jars and verified member identities. HTTPS certificate checking remains enabled; API redirects are refused. Credentials, tokens, cookies and raw provider response bodies are not written to integration logs.

Some account attributes, including your name, email and member ID when provided, appear in Home Assistant state. They can therefore be visible to Home Assistant users and stored by Recorder. Consider which entities you expose to other applications.

### Download diagnostics

From **Settings → Devices & services → IBA Tunnelflight**, open the affected account's menu and choose **Download diagnostics**. The download includes Home Assistant's integration/version metadata and a small set of local health details: whether the entry is loaded, whether a snapshot is available, whether the last update succeeded, unavailable sections of the stored snapshot, the polling interval, and registered/disabled entity counts. It remains available when the account has failed to load.

The integration builds its JSON content from an explicit allowlist. That content excludes credentials, tokens, cookies, IBA account identifiers and names, provider responses, flight history and exception messages. Downloading it does not contact IBA. Tests check the complete Home Assistant JSON response, including its surrounding metadata, for private test values.

`Test-TunnelflightAPI.ps1` is an optional developer diagnostic script. It prompts securely for the password and writes only operation/status/shape/count summaries. It does not submit logbook entries or dump response bodies. It refuses redirects and an existing output file. Offline tests execute the real script with synthetic responses, including authentication variants, malformed data and sanitized failures.

## Remove the integration

1. Remove or update automations that call its actions.
2. Open **Settings → Devices & services → IBA Tunnelflight**, choose the account and delete its entry. Repeat for other accounts if required.
3. To remove the integration files, remove it in HACS (or remove `custom_components/tunnelflight` after stopping Home Assistant), then restart.

Removing the integration does not delete your IBA account or its logbook. History and backups follow your Home Assistant retention settings.

## Development and quality

The [quality scale file](custom_components/tunnelflight/quality_scale.yaml) records evidence and outstanding work against Home Assistant's current [integration quality rules](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules/). Every applicable Bronze and Silver rule has implementation and test evidence, with explicit reasons for exemptions. This is a self-assessment of a custom integration, not an official Home Assistant tier award. Provider validation before release is tracked in the [changelog](CHANGELOG.md#before-release).

Use Python 3.14 and an isolated virtual environment:

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pip install "$(.venv/bin/python scripts/bluetooth_requirement.py)"
.venv/bin/python -m pip check
.venv/bin/pytest --cov --cov-report=term-missing --cov-report=json:coverage.json
.venv/bin/python scripts/check_coverage.py
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/bandit -q -r custom_components/tunnelflight
```

For the minimum supported version, use a **separate** environment with `requirements-test-minimum.txt`. Current HA uses the official `pytest-homeassistant` package; the 2026.10.4 environment uses the earlier community harness. Run the Bluetooth installation step for each environment. It reads the exact pin from that Home Assistant release and stops for manual review on a major upgrade. Do not install both harnesses in one environment.

CI validates both Home Assistant versions, syntax, formatting, static security checks, HACS and hassfest. The coverage gate requires more than 95% combined statement and branch coverage in **each integration module**, and 100% for config flow and diagnostics; a new untested module fails the gate. Sockets are disabled by default; API tests allow loopback connections to local servers to reproduce credential and write-safety failures.

A separate CI job executes the optional diagnostic script in PowerShell, with all web requests replaced by offline fixtures. Run it locally with:

```sh
pwsh -NoLogo -NoProfile -NonInteractive -File tests/powershell/Test-TunnelflightAPI.Tests.ps1
```

See [CHANGELOG.md](CHANGELOG.md) for release changes and [audit tracker #24](https://github.com/B-Hartley/tunnelflight/issues/24) for the remediation plan.

## License

[MIT](LICENSE).

### Platinum self-assessment

See [the rule checklist](custom_components/tunnelflight/quality_scale.yaml) for evidence and exemptions. This is a maintainer assessment of a custom integration. For the strict typing check, install requirements-test.txt on Python 3.14 and run `python -m mypy` from the repository root. Legacy aliases remain supported. There is no pending migration requiring a repair.
