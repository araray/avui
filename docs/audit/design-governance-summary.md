# AVUI DESIGN-set governance audit — summary

Tool: `scripts/audit_governance.py` v1.0.0; ledger version 1.0.0; DESIGN corpus `/av/data/repos/docs/avui/DESIGN`; registries read in-process from `docs/specs/00-governance.md` (specification version `1.0.0-draft.1`).

Result: **PASS** — 427 finding(s), 259 accepted by explicit data exceptions, 0 uncovered, 168 routed to authors (AVUI-TEST-055 review gate; routed findings never fail the run), 0 stale exception(s).

## Corpus

DESIGN set: 17 files — 16 numbered parts (00, 01, 02, 10-22; parts 03-09 reserved-absent per the README) plus README.md — 179 proposed IDs (179 unique) across 22 area codes. Part 22's ledger total row claims 23 area codes; the difference is recorded here as data, not checked.

| file | part | proposed IDs |
|---|---|---|
| 00-avui-baseline.md | 00 | 0 |
| 01-design-principles.md | 01 | 6 |
| 02-gap-matrix.md | 02 | 0 |
| 10-rendering-text.md | 10 | 9 |
| 11-styling-theming.md | 11 | 10 |
| 12-layout-containers.md | 12 | 10 |
| 13-widgets-data-display.md | 13 | 21 |
| 14-input-editing-completion.md | 14 | 23 |
| 15-app-framework.md | 15 | 12 |
| 16-progress-live-output.md | 16 | 19 |
| 17-async-workers.md | 17 | 11 |
| 18-testing-devtools.md | 18 | 19 |
| 19-platform-backends.md | 19 | 13 |
| 20-next-extensions.md | 20 | 12 |
| 21-quality-invariants.md | 21 | 14 |
| 22-roadmap.md | 22 | 0 |
| README.md | — | 0 |

## Check results

| code | severity | title | findings | accepted | routed | uncovered |
|---|---|---|---|---|---|---|
| D-SET-001 | error | DESIGN-set composition | 0 | 0 | 0 | 0 |
| D-ID-001 | error | Proposed-ID grammar | 0 | 0 | 0 | 0 |
| D-ID-002 | error | Registered area code | 0 | 0 | 0 | 0 |
| D-ID-003 | error | Duplicate proposed ID | 0 | 0 | 0 | 0 |
| D-ID-004 | error | Proposed sequence gap | 0 | 0 | 0 | 0 |
| D-FLD-001 | error | Row field shape | 1 | 1 | 0 | 0 |
| D-FLD-002 | error | Release applicability domain | 0 | 0 | 0 | 0 |
| D-FLD-003 | error | Verification-phrase registry | 219 | 219 | 0 | 0 |
| D-FLD-004 | error | Provenance traceability | 12 | 12 | 0 | 0 |
| D-KEY-001 | error | Unbound normative keyword | 27 | 27 | 0 | 0 |
| D-LED-001 | error | Global requirement-ID ledger parity | 0 | 0 | 0 | 0 |
| D-T055 | routed | TEST-055 acceptance-routing audit | 168 | 0 | 168 | 0 |
| D-EXC-001 | error | Stale accepted exception | 0 | 0 | 0 | 0 |

## Routed to authors (AVUI-TEST-055 review gate)

Routed findings never fail the audit. TEST-055(a) is enforced mechanically by D-FLD-003 above; the findings below are the (b) gates naming 'CI' (ADR-0012: gates are local, reproducible commands) and (c) rows whose acceptance notes name neither an AC family nor a minted pack. DESIGN 22 amendment 24: flagged rows return to their authors, never waved through.

| file:line | id | message |
|---|---|---|
| 01-design-principles.md:648 | AVUI-DOC-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 01-design-principles.md:649 | AVUI-DOC-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 01-design-principles.md:650 | AVUI-DOC-018 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 01-design-principles.md:651 | AVUI-DOC-019 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 01-design-principles.md:652 | AVUI-DOC-020 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 01-design-principles.md:653 | AVUI-API-006 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:636 | AVUI-REN-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:637 | AVUI-REN-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:638 | AVUI-TXT-008 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:639 | AVUI-TXT-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:640 | AVUI-TXT-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:641 | AVUI-TXT-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:642 | AVUI-TXT-012 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:643 | AVUI-TXT-013 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 10-rendering-text.md:644 | AVUI-TXT-014 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:788 | AVUI-STY-008 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:789 | AVUI-STY-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:790 | AVUI-STY-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:791 | AVUI-STY-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:792 | AVUI-STY-012 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:793 | AVUI-STY-013 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:794 | AVUI-STY-014 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:795 | AVUI-STY-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:796 | AVUI-STY-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 11-styling-theming.md:797 | AVUI-STY-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:670 | AVUI-LAY-012 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:671 | AVUI-LAY-013 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:672 | AVUI-LAY-014 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:673 | AVUI-LAY-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:674 | AVUI-LAY-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:675 | AVUI-LAY-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:676 | AVUI-LAY-018 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:677 | AVUI-LAY-019 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:678 | AVUI-LAY-020 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 12-layout-containers.md:679 | AVUI-LAY-021 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:653 | AVUI-WID-037 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:654 | AVUI-WID-038 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:655 | AVUI-WID-039 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:656 | AVUI-WID-040 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:657 | AVUI-WID-041 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:658 | AVUI-WID-042 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:659 | AVUI-WID-043 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:660 | AVUI-WID-044 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:661 | AVUI-WID-045 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:662 | AVUI-WID-046 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:663 | AVUI-WID-047 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:664 | AVUI-WID-048 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:665 | AVUI-WID-049 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:666 | AVUI-WID-050 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:667 | AVUI-WID-051 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:668 | AVUI-WID-052 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:669 | AVUI-WID-053 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:670 | AVUI-WID-054 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:671 | AVUI-WID-055 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:672 | AVUI-WID-056 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 13-widgets-data-display.md:673 | AVUI-WID-057 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:577 | AVUI-CMD-005 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:578 | AVUI-CMD-006 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:579 | AVUI-CMD-007 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:580 | AVUI-CMD-008 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:581 | AVUI-CMD-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:582 | AVUI-EVT-014 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:583 | AVUI-EVT-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:584 | AVUI-TXT-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:585 | AVUI-TXT-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:586 | AVUI-TXT-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:587 | AVUI-TXT-018 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:588 | AVUI-TXT-019 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:589 | AVUI-WID-060 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:590 | AVUI-WID-061 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:591 | AVUI-WID-062 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:592 | AVUI-WID-063 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:593 | AVUI-WID-064 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:594 | AVUI-WID-065 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:595 | AVUI-WID-066 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:596 | AVUI-WID-067 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:597 | AVUI-WID-068 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:598 | AVUI-WID-069 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 14-input-editing-completion.md:599 | AVUI-AGT-025 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:401 | AVUI-DOM-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:402 | AVUI-DOM-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:403 | AVUI-RUN-047 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:404 | AVUI-RUN-044 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:405 | AVUI-RUN-045 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:406 | AVUI-RUN-046 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:407 | AVUI-CMD-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:408 | AVUI-CMD-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:409 | AVUI-CMD-012 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:410 | AVUI-FOC-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:411 | AVUI-WID-058 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 15-app-framework.md:412 | AVUI-WID-059 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:739 | AVUI-OBS-022 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:740 | AVUI-OBS-023 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:741 | AVUI-OBS-024 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:742 | AVUI-OBS-025 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:743 | AVUI-OBS-026 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:744 | AVUI-OBS-027 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:745 | AVUI-OBS-028 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:746 | AVUI-OBS-029 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:747 | AVUI-OBS-030 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:748 | AVUI-OBS-031 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:749 | AVUI-OBS-032 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:750 | AVUI-OBS-033 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:751 | AVUI-OBS-034 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:752 | AVUI-OBS-035 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:753 | AVUI-OBS-036 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:754 | AVUI-OBS-037 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:755 | AVUI-OBS-038 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:756 | AVUI-OBS-039 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 16-progress-live-output.md:757 | AVUI-OBS-040 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:277 | AVUI-RUN-048 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:278 | AVUI-RUN-049 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:279 | AVUI-RUN-050 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:280 | AVUI-RUN-051 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:281 | AVUI-RUN-052 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:282 | AVUI-RUN-053 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:283 | AVUI-RUN-054 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:284 | AVUI-RUN-055 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:285 | AVUI-RUN-056 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:286 | AVUI-RUN-057 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 17-async-workers.md:287 | AVUI-RUN-058 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:826 | AVUI-TEST-041 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:827 | AVUI-TEST-042 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:828 | AVUI-TEST-043 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:829 | AVUI-TEST-044 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:830 | AVUI-TEST-045 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:831 | AVUI-TEST-046 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:832 | AVUI-TEST-047 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:838 | AVUI-TEST-053 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:839 | AVUI-TEST-054 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:843 | AVUI-TEST-058 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 18-testing-devtools.md:844 | AVUI-TEST-059 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:665 | AVUI-BCK-015 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:666 | AVUI-BCK-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:667 | AVUI-BCK-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:668 | AVUI-BCK-018 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:669 | AVUI-BCK-019 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:670 | AVUI-BCK-020 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:671 | AVUI-BCK-021 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:672 | AVUI-BCK-022 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:673 | AVUI-PORT-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:674 | AVUI-PORT-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:675 | AVUI-PORT-012 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:676 | AVUI-PORT-013 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 19-platform-backends.md:677 | AVUI-PORT-014 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:754 | AVUI-AGT-026 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:755 | AVUI-AGT-027 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:756 | AVUI-AGT-028 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:757 | AVUI-AGT-029 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:758 | AVUI-AGT-030 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:759 | AVUI-AGT-031 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:760 | AVUI-AGT-032 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:762 | AVUI-AGT-034 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:764 | AVUI-AGT-036 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 20-next-extensions.md:765 | AVUI-AGT-037 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:872 | AVUI-REL-016 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:873 | AVUI-REL-017 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:874 | AVUI-REL-018 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:875 | AVUI-REL-019 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:876 | AVUI-REL-020 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:877 | AVUI-SEC-026 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:878 | AVUI-SEC-027 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:880 | AVUI-A11Y-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:881 | AVUI-I18N-005 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:882 | AVUI-I18N-006 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:883 | AVUI-PERF-009 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:884 | AVUI-PERF-010 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |
| 21-quality-invariants.md:885 | AVUI-PERF-011 | TEST-055(c): acceptance notes name no AC family or minted pack for this row (join/extend an AC family or mint a pack; routed to author) |

## Accepted exceptions (explicit data, never silent)

| # | check | location | disposition | owner | justification |
|---|---|---|---|---|---|
| 0 | D-FLD-001 | 19-platform-backends.md | accepted — normalization at ratification | DESIGN set consolidator | Part 19's requirement table records a five-column shape (ID, normative statement, rationale, acceptance criteria / verification, phase) with no release or provenance role columns; the part's section prose states all rows are PROPOSED targeting core-1.0 unless stated otherwise. Rows are still parsed and their IDs checked; only the canonical-header field check is waived pending normalization at ratification. |
| 1 | D-FLD-003 | 12-layout-containers.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 2 | D-FLD-003 | 13-widgets-data-display.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 3 | D-FLD-003 | 14-input-editing-completion.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 4 | D-FLD-003 | 15-app-framework.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 5 | D-FLD-003 | 16-progress-live-output.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 6 | D-FLD-003 | 20-next-extensions.md | accepted — normalization at ratification | DESIGN set consolidator | Free-form verification-lane descriptions in this part's proposed requirement rows (unregistered spellings also observed in landed sibling specs); normalization at ratification via the TEST-055 (a)–(d) audit per DESIGN 22 amendment 24. Flagged rows return to their authors, never waved through. |
| 7 | D-FLD-003 | AVUI-STY-012 | accepted — normalization at ratification | DESIGN set consolidator | Unregistered verification phrase 'Failure-injection run (scope overflow; destruction inertness)' — the base 'Failure-injection run' is not in the §1.3.1 registry (the sibling STY-013 passes via the registered 'Unit or property test'); normalization at ratification. |
| 8 | D-FLD-003 | AVUI-I18N-006 | accepted — normalization at ratification | DESIGN set consolidator | 'CI-equivalent local matrix entry (LC_ALL=C)' is this part's recorded local-gate spelling — the part's own acceptance prose names it as the accepted local form; the §1.3.1 registry carries only 'CI matrix entry'. |
| 9 | D-FLD-004 | AVUI-LAY-017 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 10 | D-FLD-004 | AVUI-WID-045 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 11 | D-FLD-004 | AVUI-CMD-006 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 12 | D-FLD-004 | AVUI-WID-064 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 13 | D-FLD-004 | AVUI-WID-068 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 14 | D-FLD-004 | AVUI-WID-069 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 15 | D-FLD-004 | AVUI-AGT-025 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 16 | D-FLD-004 | AVUI-OBS-024 | accepted — normalization at ratification | DESIGN set consolidator | Internal-only candidate provenance; assignment at ratification per AVUI-DOC-020. |
| 17 | D-FLD-004 | AVUI-AGT-027 | accepted — normalization at ratification | DESIGN set consolidator | Provenance candidate cites the NEXT demand file (recorded demand source; assignment at ratification per AVUI-DOC-020). |
| 18 | D-FLD-004 | AVUI-AGT-028 | accepted — normalization at ratification | DESIGN set consolidator | Provenance candidate cites the NEXT demand file (recorded demand source; assignment at ratification per AVUI-DOC-020). |
| 19 | D-FLD-004 | AVUI-AGT-030 | accepted — normalization at ratification | DESIGN set consolidator | Provenance candidate cites the NEXT demand file (recorded demand source; assignment at ratification per AVUI-DOC-020). |
| 20 | D-FLD-004 | AVUI-AGT-031 | accepted — normalization at ratification | DESIGN set consolidator | Provenance candidate cites the NEXT demand file (recorded demand source; assignment at ratification per AVUI-DOC-020). |
| 21 | D-KEY-001 | 12-layout-containers.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 22 | D-KEY-001 | 13-widgets-data-display.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 23 | D-KEY-001 | 17-async-workers.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 24 | D-KEY-001 | 18-testing-devtools.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 25 | D-KEY-001 | 19-platform-backends.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 26 | D-KEY-001 | 21-quality-invariants.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 27 | D-KEY-001 | 22-roadmap.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in this part's narrative (the requirement rows themselves remain in scope and follow the prose); recorded deviation pending normalization at ratification. |
| 28 | D-KEY-001 | README.md | accepted — normalization at ratification | DESIGN set consolidator | Keyword-bearing mechanism/behavior-contract prose in the set's README orientation (the requirement rows live in the numbered parts and remain in scope); recorded deviation pending normalization at ratification. |

## Uncovered findings

None. The audit passes on the current corpus.

## Per-part proposed-ID counts vs the part 22 global ledger

| part | corpus rows | ledger count | match |
|---|---|---|---|
| 01 | 6 | 6 | true |
| 10 | 9 | 9 | true |
| 11 | 10 | 10 | true |
| 12 | 10 | 10 | true |
| 13 | 21 | 21 | true |
| 14 | 23 | 23 | true |
| 15 | 12 | 12 | true |
| 16 | 19 | 19 | true |
| 17 | 11 | 11 | true |
| 18 | 19 | 19 | true |
| 19 | 13 | 13 | true |
| 20 | 12 | 12 | true |
| 21 | 14 | 14 | true |
| **Total** | 179 | 179 | true |

## Per-area sequence ledger

| area | count | min | max | contiguous | gaps |
|---|---|---|---|---|---|
| A11Y | 2 | 008 | 009 | true | — |
| AGT | 13 | 025 | 037 | true | — |
| API | 1 | 006 | 006 | true | — |
| BCK | 8 | 015 | 022 | true | — |
| CMD | 8 | 005 | 012 | true | — |
| DOC | 5 | 016 | 020 | true | — |
| DOM | 2 | 010 | 011 | true | — |
| EVT | 2 | 014 | 015 | true | — |
| FOC | 1 | 009 | 009 | true | — |
| I18N | 2 | 005 | 006 | true | — |
| LAY | 10 | 012 | 021 | true | — |
| OBS | 19 | 022 | 040 | true | — |
| PERF | 3 | 009 | 011 | true | — |
| PORT | 5 | 010 | 014 | true | — |
| REL | 5 | 016 | 020 | true | — |
| REN | 2 | 015 | 016 | true | — |
| RUN | 15 | 044 | 058 | true | — |
| SEC | 2 | 026 | 027 | true | — |
| STY | 10 | 008 | 017 | true | — |
| TEST | 19 | 041 | 059 | true | — |
| TXT | 12 | 008 | 019 | true | — |
| WID | 33 | 037 | 069 | true | — |

Deterministic output: byte-stable for a given corpus and docs/specs registry state; no timestamps. Regenerate with `python3 scripts/audit_governance.py --design <DIR>` after any DESIGN requirement-row change (AVUI-D-21.10; AGT-032).
