# AVUI governance and traceability audit — summary

Tool: `scripts/audit_governance.py` v1.0.0; ledger version 1.0.0; specification version `1.0.0-draft.1`.

Result: **PASS** — 65 finding(s), 65 accepted by explicit data exceptions, 0 uncovered, 0 stale exception(s).

## Corpus

Master set `docs/specs`: 17 files, 753 five-field requirement rows, 753 unique canonical IDs, 753 matrix rows. Chapter 03 is the language-neutral architecture and chapters 11/12 the exactly-two implementation realizations (AVUI-ARCH-001 structural evidence); file 16 allocates no requirement IDs.

| file | chapter | title |
|---|---|---|
| 00-governance.md | 1 | 1. Governance, Conventions, and Requirement Traceability |
| 01-vision-usecases.md | 2 | 2. Vision, Use Cases, and Product Scope |
| 02-concepts-model.md | 3 | 3. Terminology and Conceptual Model |
| 03-runtime-architecture.md | 4 | 4. Runtime Architecture, Lifecycle, and Concurrency |
| 04-rendering-layout-input.md | 5 | 5. Rendering, Text, Layout, Focus, and Input |
| 05-widget-catalog.md | 6 | 6. Widget and Container Catalog |
| 06-data-command-sources.md | 7 | 7. Data Sources, Command Integration, Models, and Bindings |
| 07-declarative-cli.md | 8 | 8. Declarative YAML/JSON Schema and CLI |
| 08-tags-selectors.md | 9 | 9. Tags, Selectors, and Group Operations |
| 09-agent-repl-profile.md | 10 | 10. Agent Harness and REPL Profile |
| 10-agent-control-protocols.md | 11 | 11. External Agent Control: MCP and AHP |
| 11-cpp-implementation.md | 12 | 12. C++17+ Implementation Specification |
| 12-python-implementation.md | 13 | 13. Python 3.11+ Implementation Specification |
| 13-persistence-plugins-observability.md | 14 | 14. Persistence, Plugins, Observability, and Developer Experience |
| 14-quality-security-portability.md | 15 | 15. Quality Attributes, Security, Accessibility, and Portability |
| 15-acceptance-roadmap-migration.md | 16 | 16. Acceptance, Roadmap, and Migration |
| 16-appendices.md | 17 | 17. Appendices |

## Check results

| code | severity | title | findings | accepted | uncovered |
|---|---|---|---|---|---|
| AUD-SET-001 | error | Master-set composition | 0 | 0 | 0 |
| AUD-SET-002 | error | Chapter numbering and titles | 0 | 0 | 0 |
| AUD-DOC-001 | error | Document-control line fields | 0 | 0 | 0 |
| AUD-DOC-002 | error | Shared specification version | 0 | 0 | 0 |
| AUD-DOC-003 | error | Version-history block | 0 | 0 | 0 |
| AUD-DOC-004 | error | Affected-IDs field validity | 0 | 0 | 0 |
| AUD-DOC-005 | error | Heading depth and chapter title | 0 | 0 | 0 |
| AUD-ID-001 | error | Requirement-ID grammar | 0 | 0 | 0 |
| AUD-ID-002 | error | Registered area code | 0 | 0 | 0 |
| AUD-ID-003 | error | Duplicate definition | 0 | 0 | 0 |
| AUD-ID-004 | error | Allocated sequence gap | 12 | 12 | 0 |
| AUD-ID-005 | error | Tombstone marker validity | 0 | 0 | 0 |
| AUD-FLD-001 | error | Row field count | 0 | 0 | 0 |
| AUD-FLD-002 | error | Release applicability domain | 0 | 0 | 0 |
| AUD-FLD-003 | error | Verification-phrase registry | 0 | 0 | 0 |
| AUD-FLD-004 | error | Provenance traceability | 42 | 42 | 0 |
| AUD-FLD-005 | error | Provenance token range | 0 | 0 | 0 |
| AUD-FLD-006 | error | Empty required field | 0 | 0 | 0 |
| AUD-STR-001 | error | Stray requirement-format row | 0 | 0 | 0 |
| AUD-KEY-001 | error | Unbound normative keyword | 7 | 7 | 0 |
| AUD-REF-001 | error | Unresolvable table/schema reference | 1 | 1 | 0 |
| AUD-MTX-001 | error | Matrix coverage | 0 | 0 | 0 |
| AUD-MTX-002 | error | Matrix field parity with owning row | 0 | 0 | 0 |
| AUD-MTX-003 | error | Matrix owning file/section anchor | 3 | 3 | 0 |
| AUD-MTX-004 | error | Matrix artifact column | 0 | 0 | 0 |
| AUD-EXC-001 | error | Stale accepted exception | 0 | 0 | 0 |

## Accepted exceptions (explicit data, never silent)

| # | check | location | disposition | owner | justification |
|---|---|---|---|---|---|
| 0 | AUD-KEY-001 | 00-governance.md | accepted-definitional | none | Section 1.1.1 imports and defines the RFC 2119/8174 keywords themselves; the keywords are the subject of the sentence, not binding usage (AVUI-DOC-001 binds usage, not definition). |
| 1 | AUD-KEY-001 | 00-governance.md | accepted-definitional | none | The §1.1.1 binding table's first column names the keyword 'MUST' as data; the keyword is the row's subject, not a normative use. |
| 2 | AUD-KEY-001 | 00-governance.md | accepted-definitional | none | The §1.1.1 binding table's first column names the keyword 'SHOULD' as data; the keyword is the row's subject, not a normative use. |
| 3 | AUD-KEY-001 | 00-governance.md | accepted-definitional | none | The §1.1.1 binding table's first column names the keyword 'MAY' as data; the keyword is the row's subject, not a normative use. |
| 4 | AUD-MTX-003 | AVUI-AGT-021 | open — normative fix owned by batch I00 | I00 | Requirement rows for sections 10.5.1-10.5.3 of file 09 physically sit in the last requirement table of the chapter (under §10.5.4 'Panic and safe-mode UI'); the matrix cites the intended sections. Row placement or matrix anchor needs an explicit normative fix. |
| 5 | AUD-MTX-003 | AVUI-AGT-022 | open — normative fix owned by batch I00 | I00 | Requirement rows for sections 10.5.1-10.5.3 of file 09 physically sit in the last requirement table of the chapter (under §10.5.4 'Panic and safe-mode UI'); the matrix cites the intended sections. Row placement or matrix anchor needs an explicit normative fix. |
| 6 | AUD-MTX-003 | AVUI-AGT-023 | open — normative fix owned by batch I00 | I00 | Requirement rows for sections 10.5.1-10.5.3 of file 09 physically sit in the last requirement table of the chapter (under §10.5.4 'Panic and safe-mode UI'); the matrix cites the intended sections. Row placement or matrix anchor needs an explicit normative fix. |
| 7 | AUD-FLD-004 | AVUI-BCK-001 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 8 | AUD-FLD-004 | AVUI-BCK-002 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 9 | AUD-FLD-004 | AVUI-BCK-003 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 10 | AUD-FLD-004 | AVUI-CFG-002 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 11 | AUD-FLD-004 | AVUI-CFG-005 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 12 | AUD-FLD-004 | AVUI-CFG-025 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 13 | AUD-FLD-004 | AVUI-CLI-009 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 14 | AUD-FLD-004 | AVUI-DAT-004 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 15 | AUD-FLD-004 | AVUI-DAT-005 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 16 | AUD-FLD-004 | AVUI-DAT-008 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 17 | AUD-FLD-004 | AVUI-DAT-013 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 18 | AUD-FLD-004 | AVUI-DAT-015 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 19 | AUD-FLD-004 | AVUI-DAT-018 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 20 | AUD-FLD-004 | AVUI-DOM-003 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 21 | AUD-FLD-004 | AVUI-DOM-004 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 22 | AUD-FLD-004 | AVUI-DOM-005 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 23 | AUD-FLD-004 | AVUI-FOC-007 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 24 | AUD-FLD-004 | AVUI-MAINT-016 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 25 | AUD-FLD-004 | AVUI-MAINT-017 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 26 | AUD-FLD-004 | AVUI-MAINT-019 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 27 | AUD-FLD-004 | AVUI-MAINT-027 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 28 | AUD-FLD-004 | AVUI-PY-003 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 29 | AUD-FLD-004 | AVUI-PY-007 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 30 | AUD-FLD-004 | AVUI-PY-008 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 31 | AUD-FLD-004 | AVUI-PY-014 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 32 | AUD-FLD-004 | AVUI-PY-016 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 33 | AUD-FLD-004 | AVUI-PY-018 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 34 | AUD-FLD-004 | AVUI-PY-019 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 35 | AUD-FLD-004 | AVUI-PY-020 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 36 | AUD-FLD-004 | AVUI-RUN-009 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 37 | AUD-FLD-004 | AVUI-RUN-011 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 38 | AUD-FLD-004 | AVUI-RUN-016 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 39 | AUD-FLD-004 | AVUI-RUN-017 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 40 | AUD-FLD-004 | AVUI-RUN-019 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 41 | AUD-FLD-004 | AVUI-RUN-020 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 42 | AUD-FLD-004 | AVUI-RUN-021 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 43 | AUD-FLD-004 | AVUI-RUN-022 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 44 | AUD-FLD-004 | AVUI-RUN-023 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 45 | AUD-FLD-004 | AVUI-STA-005 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 46 | AUD-FLD-004 | AVUI-STY-003 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 47 | AUD-FLD-004 | AVUI-STY-005 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 48 | AUD-FLD-004 | AVUI-STY-006 | open — normative fix owned by batch I00 | I00 | Provenance field cites only source-draft sections, legacy aliases (DS:*/D01:*), or correction qualifiers. Per file 00 §1.1.2 legacy markers and corrections never satisfy traceability by themselves, and §1.3.1/AVUI-DOC-005 forbid orphan requirements; an approved source (retained item 1-153, N-feature, D-decision, or [RAT §n]) must be added or the row's ID re-bound. |
| 49 | AUD-ID-004 | area MAINT seqs [4, 15] | accepted-documented-gap | none | The MAINT area intentionally leaves AVUI-MAINT-004..015 unused; the allocation gap is recorded in AGENTS_CONTEXT.md (R42) and docs/progress_matrix.md, and file 15's own version record confirms 631 requirements from files 00-14 plus 38 owned by file 15. |
| 50 | AUD-ID-004 | area AGT seqs [25, 25] | open — defining row lands in a later implementation wave | design-implementation waves | AVUI-AGT-025 is allocated to DESIGN 20 (participant and job controls); its defining row is ratified in a later implementation wave. The allocated ID is never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining row (stale-exception rule AUD-EXC-001). |
| 51 | AUD-ID-004 | area AGT seqs [27, 27] | open — defining row lands in a later implementation wave | design-implementation waves | AVUI-AGT-027 is allocated to DESIGN 20 (participant and job controls); its defining row is ratified in a later implementation wave. The allocated ID is never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining row (stale-exception rule AUD-EXC-001). |
| 52 | AUD-ID-004 | area AGT seqs [29, 32] | open — defining rows land in a later implementation wave | design-implementation waves | AVUI-AGT-029…032 are allocated to DESIGN 20 (participant and job controls); their defining rows are ratified in a later implementation wave. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining rows (stale-exception rule AUD-EXC-001). |
| 53 | AUD-ID-004 | area CMD seqs [5, 6] | open — defining rows land in a later implementation wave | design-implementation waves | AVUI-CMD-005/006 are allocated to the DESIGN input/app-framework parts (14/15); their defining rows are ratified in a later implementation wave. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining rows (stale-exception rule AUD-EXC-001). |
| 54 | AUD-ID-004 | area CMD seqs [8, 9] | open — defining rows land in a later implementation wave | design-implementation waves | AVUI-CMD-008/009 are allocated to the DESIGN agent-input parts (09/14) — the app.ask/app.confirm command surface and the emergency-chord guarantee under editing profiles — and land in a later implementation wave; their defining rows are ratified in that wave. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining rows (stale-exception rule AUD-EXC-001). |
| 55 | AUD-ID-004 | area RUN seqs [51, 52] | open — defining rows land in wave R6 | design-implementation waves | AVUI-RUN-051/052 (worker progress reporting, per-call deadline_ms) are allocated to DESIGN 17 §F3/F4 and land in implementation wave R6 (engineering); their defining rows are ratified in that wave. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining rows (stale-exception rule AUD-EXC-001). |
| 56 | AUD-ID-004 | area RUN seqs [54, 54] | open — defining row lands in R6's docs pass | design-implementation waves | AVUI-RUN-054 (landed self-submission writer-guard formalization) is a DESIGN 17 Phase A docs-only row (:248/:283) routed to R6's docs pass; its defining row is ratified there. The allocated ID is never reused (AVUI-DOC-002); this entry must be removed in the same change set that lands the defining row (stale-exception rule AUD-EXC-001). |
| 57 | AUD-ID-004 | area WID seqs [37, 59] | open — defining rows land in later implementation waves | design-implementation waves | AVUI-WID-037…059 are allocated to the DESIGN widget/input/app-framework parts (13/14/15); their defining rows are ratified in later implementation waves. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed or re-scoped in the same change set that lands defining rows (stale-exception rule AUD-EXC-001) — re-scoped from 037…068 when AVUI-WID-060/061 landed (agent-94, R1). |
| 58 | AUD-ID-004 | area WID seqs [62, 68] | open — defining rows land in later implementation waves | design-implementation waves | AVUI-WID-062…068 are allocated to the DESIGN widget/input/app-framework parts (13/14/15); their defining rows are ratified in later implementation waves. The allocated IDs are never reused (AVUI-DOC-002); this entry must be removed or re-scoped in the same change set that lands defining rows (stale-exception rule AUD-EXC-001) — re-scoped from 037…068 when AVUI-WID-060/061 landed (agent-94, R1). |
| 59 | AUD-REF-001 | 00-governance.md | accepted-convention-example | none | Section 1.1.4 uses 'Table 4.3, Schema 10.2' as illustrations of the numbering convention, not as citations to specific schemas. |
| 60 | AUD-KEY-001 | 05-widget-catalog.md | open — normative fix owned by batch I00 | I00 | The closing sentence of file 05 §5.2.7 (export-command local argument schema) carries 'MUST NOT' in prose outside any requirement row and without a canonical-ID cross-reference; per file 00 §1.1.1 rule 2 this is a traceability error that needs an explicit requirement ID or binding rewording. |
| 61 | AUD-KEY-001 | 06-data-command-sources.md | open — normative fix owned by batch I00 | I00 | Table 7.13 (merge semantics) 'upsert' row carries binding 'MUST' statements in a non-requirement table without a canonical-ID cross-reference; per file 00 §1.1.1 rule 2 this needs an explicit requirement ID or cross-reference (e.g. to a DAT/CFG row). |
| 62 | AUD-KEY-001 | 09-agent-repl-profile.md | open — normative fix owned by batch I00 | I00 | The §10.3.1 approval FSM table 'TIMED_OUT' cleanup cell carries a binding 'MUST' in a non-requirement table without a canonical-ID cross-reference; per file 00 §1.1.1 rule 2 this needs an explicit requirement ID or cross-reference. |

## Uncovered findings

None. The audit passes on the current corpus.

## Per-area sequence ledger

| area | count | min | max | contiguous | gaps |
|---|---|---|---|---|---|
| A11Y | 7 | 001 | 007 | true | — |
| ABI | 16 | 001 | 016 | true | — |
| AGT | 29 | 001 | 035 | false | 025..025; 027..027; 029..032 |
| AHP | 15 | 001 | 015 | true | — |
| API | 6 | 001 | 006 | true | — |
| ARCH | 8 | 001 | 008 | true | — |
| BCK | 14 | 001 | 014 | true | — |
| CFG | 32 | 001 | 032 | true | — |
| CLI | 15 | 001 | 015 | true | — |
| CMD | 8 | 001 | 012 | false | 005..006; 008..009 |
| CPP | 30 | 001 | 030 | true | — |
| CTL | 25 | 001 | 025 | true | — |
| DAT | 40 | 001 | 040 | true | — |
| DOC | 20 | 001 | 020 | true | — |
| DOM | 11 | 001 | 011 | true | — |
| EVT | 13 | 001 | 013 | true | — |
| FOC | 9 | 001 | 009 | true | — |
| I18N | 4 | 001 | 004 | true | — |
| LAY | 21 | 001 | 021 | true | — |
| MAINT | 16 | 001 | 028 | false | 004..015 |
| MCP | 15 | 001 | 015 | true | — |
| OBS | 40 | 001 | 040 | true | — |
| PERF | 8 | 001 | 008 | true | — |
| PLG | 28 | 001 | 028 | true | — |
| PORT | 9 | 001 | 009 | true | — |
| PY | 30 | 001 | 030 | true | — |
| REL | 15 | 001 | 015 | true | — |
| REN | 16 | 001 | 016 | true | — |
| RUN | 52 | 001 | 055 | false | 051..052; 054..054 |
| SEC | 25 | 001 | 025 | true | — |
| SER | 29 | 001 | 029 | true | — |
| STA | 6 | 001 | 006 | true | — |
| STY | 17 | 001 | 017 | true | — |
| TAG | 26 | 001 | 026 | true | — |
| TEST | 40 | 001 | 040 | true | — |
| TXT | 14 | 001 | 014 | true | — |
| WID | 44 | 001 | 069 | false | 037..043; 046..055; 057..057; 062..068 |

Deterministic output: byte-stable for a given corpus; no timestamps. Regenerate with `python3 scripts/audit_governance.py` after any requirement-row, decision, or correction change (AVUI-TEST-021).
