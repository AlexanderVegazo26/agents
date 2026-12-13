# delegate-block-herdr

Adds `herdr` (the herdr plugin's tool) to `DELEGATE_BLOCKED_TOOLS` in `agent/subagents/toolsets.py`, so
delegated sub-agents never get it. Same pattern as `delegate-block-model-combo`: the plugin lists its `herdr`
toolset in the static TOOLSETS table (`create_custom_toolset`) so the stripping can see it, and this puts the
tool name on the block list.

    python3 ~/.hermes/patches/delegate-block-herdr/apply.py           # patch (idempotent)
    python3 ~/.hermes/patches/delegate-block-herdr/apply.py --check   # exit 1 if any copy is unpatched

`live-install/manifest.json` links this directory into `~/.hermes/patches/` (group `hermes-patches`). Rerun the
patch after every `hermes update`, then restart the gateway. The plugin refuses delegated children on its own
(`agent.delegation_context.is_delegated_child_context`), so the patch is defence in depth.
