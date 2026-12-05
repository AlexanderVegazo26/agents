---
name: task-stack
description: "Load the local models and on-demand containers a task needs, and give them back when the task is done. Use before any task that needs more than the always-on 9B: a live meeting (Vexa bot, whisper, VoiceStudio, the 35B), video or screenshots (vision model), code writing and review (Coder + Qwen3.8), the local chat UI, n8n workflows, or the Sancai pipeline. Also use when asked what is loaded, or to release resources after a task."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [resources, llamastash, docker, on-demand, gpu, lifecycle]
    related_skills: [load-model-combo, meeting-bot-ops, local-offload]
---

# Task stack

This box has one always-on model (Ornith-9B) and everything else loads when a task
needs it. Two kinds of resource load on demand and both cost real money — VRAM and
RAM:

- **Models** (GPU): LlamaStash serves them; they unload themselves ~2 min after
  their last request.
- **Containers**: on-demand Docker groups (`svc`); nothing unloads them by itself.

`res` loads both together behind a named profile and takes a **lease** on what it
starts. The lease expires on its own, so a crashed agent does not leave the machine
loaded.

## 1. Pick the profile

```bash
res profiles              # the list, with the models and containers each one needs
llm-combo list            # the model combos and whether they fit right now
```

| Profile | Models | Containers | For |
|---|---|---|---|
| `meeting` | 35B + whisper + VoiceStudio | vexa | Bot joins a call, transcribes, speaks, answers |
| `meeting-live` | 27B + VL-8B + whisper + VoiceStudio | vexa | Full participation: hears, **sees the shared screen**, thinks, speaks |
| `meeting-notes` | 35B + VL-8B + whisper + embedder | vexa | A call that already happened: transcribe, read frames, write notes |
| `voice` | 35B + whisper + VoiceStudio | — | Speech in, speech out with no meeting running |
| `media` | 35B + VL-8B + whisper + embedder | — | Transcribe audio, caption frames, read screenshots |
| `code` | Coder-30B + Qwen3.8-27B | — | Write code, then review it carefully |
| `code-ui` | Coder-30B + VL-8B | — | Frontend work checked against screenshots |
| `review` | Qwen3.8-27B + VL-8B + embedder | — | Slow careful second reading of a diff or a design |
| `chat` | 35B + embedder | open-webui | The local chat UI |
| `workflows` | 35B + embedder | n8n | n8n automation with a model in the loop |
| `pipeline` | 35B + embedder | sancai | The Sancai publishing pipeline (heavy) |
| `grammar` | — | languagetool | Grammar checks on the prototypes repo |

**Cloud models count for nothing local.** A combo may name a cloud model as `cloud:<id>`
(served by the commandcode gateway, `llm-combo list` shows it in its own column). It costs no
VRAM, so it never blocks a local model from loading — but it costs money, so it belongs to the
one judgment a local model is too weak for, not to bulk reading. Call it with
`llm-ask --tier cloud`.

Load the **smallest** profile that does the job. `llm-combo` refuses a combo that
does not fit next to the always-on 9B and says what is in the way — free models
first (`llm-combo list` prints the measured footprints).

## 2. Load it, right before the work

```bash
res load meeting                 # models + containers, with a lease
res load media --lease 60        # a longer lease for a long task
res load code --json             # machine-readable, for scripted work
```

`load` starts the model combo, starts the container group, waits for the services
to answer, and writes the lease. A long task that may idle: `res renew meeting`
extends the lease. If `llm-combo` refuses the combo (it does not fit), fix that
first — do not start the containers and leave them half-used.

## 3. Release it when the task is done

```bash
res release meeting              # stop the containers, release the model hold
res release all                  # everything leased
```

Do this **as the last step of the task**, including when the task failed or the
user changed their mind. The model then unloads ~2 min after its last request; the
containers stop immediately. Leaving a lease running is the one mistake this skill
exists to prevent.

## 4. Check

```bash
res status                       # leases, loaded models, free VRAM, container groups
svc ps                           # every container with a plain-language description
```

## Rules

- **Load late, release early.** Load immediately before the work that needs it, not
  at the start of the conversation "in case". Release the moment the work is over.
- **One profile per task.** Two overlapping profiles both lease the same group;
  `res` handles that (the group stays up until the last lease ends), but it is
  simpler to load the one that covers everything.
- **Never stop the always-on 9B** and never stop a model that has a request in
  flight. `llm-combo` and `llamastash` refuse to do that on their own; do not
  work around them with a raw `llamastash stop`.
- **The lease is the safety net, not the plan.** A lease expiring under a long
  task is a signal to renew it, not to shrug. If the reaper stopped something you
  still need, `res load` again.
- **Do not load a container group by hand** (`docker start`, `svc up`) when a
  profile covers it — a hand-started container has no lease and will not come back
  on its own.
- **Heavy profiles need the RAM.** `pipeline` (Supabase plus workers) and
  `frontier`-size model sets do not coexist with a lot of other work. Check
  `res status` for free VRAM before loading a second big thing.
- **If `res` is missing**, the halves still work on their own: `llm-combo load
  <combo>` / `llm-combo release <combo>` for models, `svc up <group>` / `svc down
  <group>` for containers. Use them only as a fallback, and say what you did.
