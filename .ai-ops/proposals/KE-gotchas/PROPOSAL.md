# Proposal KE-gotchas: gotchas skill `repo-gotchas`

Consolidates 6 repeated errors (seen in >= 2 sessions) into one skill instead of one per error.

## Evidence

- KE-006: `no such file or directory`, 5× in 5 sessions, recovery 20%, example command `sed -n 1,200p ~/.hermes/scripts/gateway_restart.sh | head -60; echo ------; sed -n 1,60p ~/.hermes/p`
- KE-001: `error: no such tool available: bash. tool names are case-sensitive: call bash instead.<<pa`, 3× in 3 sessions, recovery 67%, example command `tool:bash`
- KE-004: `modulenotfounderror: no module named <str>`, 3× in 3 sessions, recovery 100%, example command `for u in file://localhost/v1 ftp://127.0.0.1/v1 http://evil.example/v1; do LLM_ASK_BASE_URL=$u llm-a`
- KE-002: `cannot be combined with command.<str>type<str>object<str>properties<str>url<str>type<str>s`, 2× in 2 sessions, recovery 100%, example command `tool:Monitor`
- KE-003: `fatal: needed a single revision`, 2× in 2 sessions, recovery 50%, example command `git log --oneline -3 --first-parent; git merge-base --is-ancestor b4d56cc HEAD && echo "PR #8 merge `
- KE-005: `command not found`, 2× in 2 sessions, recovery 50%, example command `tail -3 /tmp/ci5.log; which python python3`

Rows marked AUTHOR need a cause/fix written from the evidence; per the prevention ladder (4.3),
prefer fixing the root cause in the repo when one row has a clear one.

## On approval

- creates `.claude/skills/repo-gotchas/SKILL.md`
- marks these errors `documented` in `known_errors.json`

