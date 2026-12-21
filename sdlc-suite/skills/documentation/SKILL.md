---
name: documentation
version: 1.1.0
description: Structure technical documentation as task-oriented pages and usable runbooks that stay accurate. Load when writing or restructuring a doc. Do NOT use to decide whether its claims are true; that is the `sdlc-suite:technical-writer` agent's job.
---

# Documentation

## Accuracy over completeness

A shorter doc that's entirely true beats a longer one with a stale section — a wrong doc actively misleads because it's trusted. Verify every behavioral claim against the actual current system before writing it down.

## Structure for the reader's task

Organize around what the reader is trying to accomplish ("how do I authenticate," "how do I roll back a deploy"), not around the internal structure of the code. A reference doc (exhaustive, structured by API/module) and a guide (task-oriented, narrative) serve different needs — know which one you're writing.

## Runbook conventions

Numbered steps, explicit preconditions, expected output at each step so the operator can tell if something's already gone wrong, and a clear escalation path if the steps don't resolve it. Written for someone unfamiliar with the system's internals under time pressure — not for the author who already knows how it works.

## Keeping docs current

Update documentation in the same change that alters the behavior it describes, not as a deferred follow-up that quietly never happens. Flag stale docs found incidentally rather than either silently fixing unrelated staleness (scope creep) or ignoring it (letting it rot further) — note it and let the owner decide priority.

## Release notes

State what changed, why it matters to the reader (not just what changed internally), and any action required of them — breaking changes and required migrations go first and prominent, not buried at the bottom of a long list.
