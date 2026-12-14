---
description: Turn ReqogniLoom's listen mode on, off or report its status
---

# /reqogniloom-listen

Run the packaged relay CLI in the directory that holds your global npm install
(`npm root -g`). By default it reads and writes the machine-wide state
directory `~/.reqogniloom/listen`, shared with every other ReqogniLoom client.

Repo scope: if a `.reqogniloom/listen/listen.json` exists anywhere above the
current directory (e.g. in the project root), that one wins over the global
state, so capture and its queue are scoped per repository. `--repo` creates or
removes that override in the git root; add `.reqogniloom/` to the project's
`.gitignore`.

```bash
node "$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs" status
```

For `on`, the workspace must be explicit — capture never guesses a target:

```bash
node "$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs" on <workspace_id>
node "$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs" off
# scope to this repository instead of the machine-wide state:
node "$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs" on <workspace_id> --repo
node "$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs" off --repo
```

`off` stops capture and deletes anything still queued. Both switches must be
on: the local one and the server-side workspace preference `capture.enabled`.

The relay reads the server URL from `REQOGNILOOM_MCP_URL` (or
`REQOGNILOOM_BASE_URL`) and the key from `REQOGNILOOM_API_KEY` (the variable the
installer documents; the legacy `REQOGNILOOM_QS_PROVIDER_TOKEN` is still
accepted). Until the package is published (@popoboxxo/reqogniloom-opencode,
#2442), the path above only exists in a repository checkout.
