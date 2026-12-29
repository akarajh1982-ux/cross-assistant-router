# Route Assistant

Choose one destination for a task across ChatGPT, Claude and Copilot. The skill explains its recommendation, respects user overrides and pauses when a required feature or permitted destination is missing.

**Offline by default. No accounts connected.** Plan a route, prepare a manual handoff or opt into a single text request through the separate local runner. The runner requires an authorized credential and per-task approval at a private terminal. Only mock transports have been tested.

[Routing rules and evidence](.agents/skills/route-assistant/references/routing.md) · [Connection plan and costs](.agents/skills/route-assistant/references/connections.md) · [Skill instructions](.agents/skills/route-assistant/SKILL.md)

## Try it offline

Run these synthetic examples from the project root with Python 3.9+ and the standard library. No sign-in or package installation is needed.

```sh
router=.agents/skills/route-assistant/scripts/route.py
python3 -I -B -S "$router" status
echo '{"kind":"analysis","data":"synthetic"}' | python3 -I -B -S "$router" plan
echo '{"kind":"work","allow":["claude"],"data":"synthetic"}' | python3 -I -B -S "$router" plan
echo '{"kind":"general","target":"claude","allow":["claude"],"data":"synthetic","prompt":"Write a two-line invitation for a fictional moon picnic."}' | python3 -I -B -S "$router" draft
```

The first command reports the router's capabilities without checking any logins. The other three illustrate how a decision works.

| Request | Expected result |
|---|---|
| Analyze synthetic data | ChatGPT recommendation based on file analysis and charting, subject to feature access |
| Use work context with only Claude allowed | Hold with no destination |
| Explicitly choose Claude for a fictional invitation | Unsent preview for Claude |

The host or user supplies a task category. The helper accepts structured JSON and trusts the supplied data classification. Use `target` to override a preference and `allow` to restrict destinations. The single `copilot` destination is always manual. No Copilot edition or account is selected, linked or queried. `work` and `github` describe tasks that may need native context. They never authorize an export.

## Send and receive one response

[Review adapter requirements, consent and billing first](.agents/skills/route-assistant/references/connections.md#authorization-checklist-by-route). The source checkout supports three text adapters. `chatgpt-plan` consumes eligible plan usage or credits. `openai-api` and `anthropic-api` use separate API billing. There is no Copilot adapter, login, grant or executable path.

Try a **preview** with a fictional model and no credentials. The planner must agree with the adapter.

```sh
runner=.agents/skills/route-assistant/scripts/dispatch.py
echo '{"adapter":"chatgpt-plan","account":"demo","model":"fictional-model","task":{"kind":"general","allow":["chatgpt"],"data":"synthetic","prompt":"Name a fictional moon."}}' | python3 -I -B -S "$runner" preview
```

### Optional ChatGPT plan setup

Read the [consent gates, limitations and rollback](.agents/skills/route-assistant/references/connections.md#chatgpt-local-bootstrap) before use. The local [bootstrap](.agents/skills/route-assistant/scripts/chatgpt.mjs) supports the documented public-client preview. The command below prints a summary only. It does not inspect profiles, create a host ID, listen for a callback, open a browser or make a request.

```sh
node .agents/skills/route-assistant/scripts/chatgpt.mjs preview
```

The bootstrap needs Node 22+ on macOS or Linux and uses built-in modules. It is optional for the Python planner. Registration, scopes and plaintext credential storage each require separate approval. No automatic refresh, remote revocation, inference or billing fallback is bundled with sign-in. The remaining adapters require external provisioning. Identity-only sign-in does not authorize inference.

Live mode requires a private POSIX terminal and the main Python thread. It displays the actual request, waits for one-time confirmation and asks for a credential via hidden input by default. Only the explicit `--saved-chatgpt` option with additional approval can read one local registration. It prints the answer locally. A 60-second attempt deadline and 2 MiB response limit bound the local wait. Neither controls provider charges. It does not register accounts, save secrets or automatically forward the response. A provider may charge for an attempt. No automatic retry or fallback is performed.

## Use the skill in an assistant

Open the project in a supported host or build the Desktop bundle below. Review the [host setup and rollback instructions](.agents/skills/route-assistant/references/connections.md#host-setup-and-rollback) before granting access or uploading anything.

| Host | Project entry | Example |
|---|---|---|
| Codex CLI or IDE | `.agents/skills/route-assistant/` | `$route-assistant Choose one destination for an editable Claude Artifact. Plan only.` |
| Claude Code | `.claude/skills/route-assistant` links to the same source | `/route-assistant Choose where to test a local change. Plan only.` |
| Claude Desktop | Build `route-assistant.zip` locally for optional upload | `Use route-assistant to choose where to research a public topic. Plan only.` |

Direct observation in Claude Desktop confirmed that the original upload passed its security scan and that `/route-assistant:route-assistant` returned an unsent recommendation for a fictional plan-only prompt. This verified the uploaded planner only. The revised bundle has not been uploaded or scanned by Desktop.

The instructions also work without running Python. Feature matches come from vendor documentation. They do not predict model quality or verify a subscription.

### Optional use across projects

For a future user-level installation, first check for collisions, including synced skills, commands, plugins and broken links. Use a reviewed copy of the four ZIP files under a new name such as `route-assistant-local`. Match the folder and frontmatter name. After approval, link that pinned copy from `~/.agents/skills/route-assistant-local` and `~/.claude/skills/route-assistant-local` without replacing any entry. Review updates separately. For rollback, unlink only verified links created by that installation and remove only its unchanged copy. No host settings or account grants are needed for the copy. See [Codex discovery](https://developers.openai.com/codex/skills) and [Claude Code precedence](https://code.claude.com/docs/en/skills).

## Privacy and review

- Use routing metadata alone for sensitive decisions. A hosted assistant may process chat content before the skill runs.
- Only preview sanitized public or synthetic text. The helper blocks common credential patterns but cannot reliably detect private content. Drafts appear in terminal output, and shell history may persist.
- Check the recipient, exact text, attachments, implicit context, tool access and possible costs before each handoff. Returning an answer to another host is a separate disclosure.
- Keep credentials, real prompts, logs and account settings outside the repository. The [ignore rules](.gitignore) allow only reviewed paths. They cannot detect secrets pasted into those files. Review any new paths and the actual diff before committing.

## Build and test

Keep the Claude Code symlink intact. Edit the source under `.agents/skills/route-assistant/`, then run these commands in order.

```sh
python3 -I -B -S package_skill.py
python3 -I -B -S -m unittest discover -s tests -v
node --test tests/test_chatgpt.mjs
```

The generated ZIP stays local and excludes both the live runner and OAuth bootstrap. It contains only `SKILL.md`, the two reference documents and `scripts/route.py` inside a single `route-assistant/` folder. The offline suite checks mocked adapter requests and responses, routing, privacy gates, invalid input, discovery paths and byte-for-byte agreement between the ZIP and source files. It does not exercise live accounts, host discovery or delivery.
