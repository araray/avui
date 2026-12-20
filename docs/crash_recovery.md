# Crash recovery and safe mode

[![Reduce a failure to one boundary](assets/diagrams/trouble.svg)](assets/diagrams/trouble.png)

AVUI's standalone runners restore and finish runtime cleanup before reporting
an unexpected interactive failure. A successful fatal report ends with one
line on stderr:

```text
avui: fatal error; crash report: /path/to/application.crash.json
```

Configuration, validation, and other expected failures detected before
terminal acquisition remain ordinary CLI diagnostics and do not create crash
reports.

## Restoring a terminal left in a bad state

On an ordinary failure the native runner tears down the host and restores
the terminal before printing diagnostics. Its watchdog bounds that teardown.
The runner disarms it before writing the report, so a slow filesystem or
a blocked stderr pipe cannot turn a completed restoration into a watchdog
exit.

On POSIX the runner duplicates the terminal output descriptor before
capture redirects stdout. The emergency signal handler writes the display
reset sequence to that saved descriptor even when an application has
`--strict-stdio` enabled. A `SIGTERM` during a live screen returns status
143. This path performs a best-effort screen reset. It cannot promise
orderly cleanup, restored input settings or a crash report.

If the terminal remains in raw mode, in the alternate screen or without
echo after an abrupt exit, run the reset command in the affected terminal.

```console
avui-run reset-terminal
```

The command takes no other options. It puts sane termios back on the
terminal descriptors and emits the same fixed restoration sequence the
backend uses (leave the alternate screen, disable bracketed paste/focus/mouse
and the kitty keyboard enhancement, end synchronized output, restore autowrap
and SGR state, show the cursor) followed by a newline. It exits 0 on success
and 2 when neither descriptor is a terminal, reporting that instead of
touching anything. It is safe to run when in doubt: it is idempotent and
never makes a working terminal worse. The equivalent runner flag
`avui-run run --reset-terminal` exists for hosts that invoke the runner entry
directly.

## Report location and contents

The stable report name is `<application-id>.crash.json` in the application's
platform state directory. An explicit `--state FILE` places it beside that
snapshot file. Each fatal report atomically replaces the prior report for that
application.

The `avui.crash/v1` JSON document is capped at 256 KiB and contains:

- application and AVUI versions;
- platform and terminal profile metadata;
- the lifecycle state observed when the failure escaped;
- at most 64 recent diagnostic-event summaries;
- at most 16 structured exception records; and
- an explicit `metadata-only` retention policy.

Report text is control/OSC-sanitized and redacted before persistence. Recent
events are projected to type, timestamp, and bounded summary; full widget text
and provider payloads are not copied into the report. Files and state
directories use private modes on POSIX. Crash reports can still contain
application-sensitive operational metadata and should be handled accordingly.

## Safe mode

Safe mode validates the configuration under inspect-only authority but starts
no providers, plugins, control transports, commands, runtime host, or terminal
backend:

```console
avui run app.yaml --safe-mode
avui-run app.yaml --safe-mode
```

It summarizes the application's latest stable crash report when present. To
inspect a specific report and export a portable redacted diagnostics bundle:

```console
avui run app.yaml --safe-mode \
  --crash-report ./saved-crash.json \
  --export-diagnostics ./diagnostics.json

avui-run app.yaml --safe-mode \
  --crash-report ./saved-crash.json \
  --export-diagnostics ./diagnostics.json
```

The exported `avui.diagnostics/v1` JSON includes the validated configuration
summary and selected crash report while all runtime services remain disabled.
The crash and export flags are deliberately rejected outside `--safe-mode`.

## Library APIs

Python exposes the report builder, bounded loader, summary, path resolver, and
atomic writers from `avui.persistence`. Native applications use
`<avui/persistence/crash_report.hpp>`. Embedders should preserve the runner's
ordering rule: destroy or close the runtime/session first, then build/write the
report, and only then notify the terminal user.
