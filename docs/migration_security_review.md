# AVUI2 migration capability review

[![Consent belongs to a specific action](assets/diagrams/control.svg)](assets/diagrams/control.png)

**Reviewed:** 2026-09-02
**Scope:** checked-in AC-21 AVUI2 fixtures and the archived AVUI2 component/data-source behavior used to qualify AVUI/Python migration.

This is the required manual shell/process-capability review for the checked-in migration fixtures. It records decisions that are intentionally not delegated to automatic shell-token detection.

| Source behavior | Capabilities and side effects | Decision |
|---|---|---|
| `bash -c` CPU sample containing an `mpstat`/`awk` pipeline | Starts a shell and two host-inspection processes; reads system CPU statistics; inherits the process environment | Quarantined. Do not enable automatically. Rebuild as an explicit argv provider or a native system provider after local review. |
| `ps aux | head -20` process-table sample | Starts a shell pipeline; enumerates host processes, including process command lines | Quarantined. Do not enable automatically. Prefer a bounded system/process provider with an explicit disclosure policy. |
| `printf 42` scalar fixture | Starts one fixed argv process; no shell, network, filesystem write, or secret lookup | Accepted only as deterministic migration-test input. The migrated provider contains argv and no `shell` field. |
| `printf '1 worker'` table fixture | Starts one fixed argv process; no shell, network, filesystem write, or secret lookup | Accepted only as deterministic migration-test input. Output is parsed into the declared table columns. |
| Python `print(73)` provider-output fixture | Starts the current test interpreter with fixed argv; writes one numeric stdout record | Accepted only for the AC-21 end-to-end provider/binding test. It does not authorize an application command. |
| Serialized `ButtonComponent` action | The original callable is deliberately absent from AVUI2 state files, so its capabilities cannot be established | Migrated Button is disabled and the report requires a registered command to be selected manually. No callback or guessed command is emitted. |

Outcome: no reviewed shell command or unresolved interactive action is executable in a migrated document. Safe process fixtures remain subject to the normal executable-artifact trust and capability checks. Any additional legacy command requires a new review of its exact argv, input sources, filesystem/network access, inherited environment, output bounds, and cancellation behavior; this record does not grant it by resemblance.
