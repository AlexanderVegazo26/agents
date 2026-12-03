---
name: repo-gotchas
description: Known errors in this repo and their fixes. Use when a command fails with an error seen before.
metadata:
  generated_by: ai-ops
  pattern_ids: []
  known_errors: [KE-006, KE-001, KE-004, KE-002, KE-003, KE-005]
  version: 1
  last_verified: 2026-12-03
---
# Repo gotchas

## Use when
A command fails in this repo with one of these errors.

## Known errors

| Symptom (error signature) | Cause | Fix (recovery seen in history) |
|---|---|---|
| KE-006 `no such file or directory` (5×) | AUTHOR | `PYTHONPATH=<V> python3 - <<<HEREDOC> && bash -n <P` |
| KE-001 `error: no such tool available: bash. tool names are case-sensitive: ca` (3×) | AUTHOR | `python3 -I - <<<HEREDOC> && gitleaks dir --config ` → `Monitor` → `ToolSearch` |
| KE-004 `modulenotfounderror: no module named <str>` (3×) | AUTHOR | `S=<V> grep -o <STR> <PATH.jsonl> && tail <N> && wh` |
| KE-002 `cannot be combined with command.<str>type<str>object<str>properties<st` (2×) | AUTHOR | `ToolSearch` |
| KE-003 `fatal: needed a single revision` (2×) | AUTHOR | `git fetch -q origin && git rev-parse --short HEAD ` |
| KE-005 `command not found` (2×) | AUTHOR | `S=<V> python3 - <<<HEREDOC> && grep -c <STR> <PATH` |

## Verify
- Re-run the failing command; `.ai-ops/bin/ai-ops errors find "<message>"` for details.
