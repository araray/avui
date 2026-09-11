# B06 S2 — hostile-input / security corpus

Evidence-only corpus for the final cross-domain security review
(AVUI-SEC-001…025 minus the B04/B05/S1 owners, plus TEST security evidence).
Nothing here modifies production code; defects are recorded, not patched.

- `hostile_corpus.json` — the case index: each entry names the requirement, the
  untrusted surface, the attack, the expected safe outcome, and where the
  evidence lives. Executable probes are driven by
  `python/tests/test_security_corpus.py`; `existing-test` entries point at the
  already-owned suites so this corpus stays an index rather than a duplicate.
- `fixtures/` — committed hostile documents:
  - `config_python_object_tag.yaml` — PyYAML unsafe tags (AVUI-SEC-001)
  - `config_alias_bomb.yaml` — YAML anchor/alias amplification (AVUI-SEC-004)
  - `config_deep_nesting.yaml` — nesting past the depth ceiling (AVUI-SEC-004)
  - `config_shell_and_inline_secret.yaml` — shell metacharacters + inline
    credential, used for artifact classification (AVUI-SEC-002/012)

Run the driver:

```sh
cd python && PYTHONPATH=. python -m pytest tests/test_security_corpus.py -q
```

The posture review, threat coverage, non-protections, and residual risks are in
`docs/audit/b06-security-posture.md`. Three current defects are pinned as strict
`xfail` tests: they are expected to fail today and will turn into hard failures
once repaired, so the corpus cannot silently drift.
