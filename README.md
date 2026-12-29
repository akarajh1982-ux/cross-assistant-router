# Route Assistant

Choose one destination for a task across ChatGPT, Claude and Copilot. The skill explains its recommendation, respects user overrides and pauses when a required feature or permitted destination is missing.

**Offline by default. No accounts connected.** Plan a route, prepare a manual handoff or opt into a single text request through the separate local runner. The runner requires a human at a terminal, per-task approval and an externally authorized credential. Only mock transports have been tested.

[Routing rules and evidence](.agents/skills/route-assistant/references/routing.md) · [Connection plan and costs](.agents/skills/route-assistant/references/connections.md) · [Skill instructions](.agents/skills/route-assistant/SKILL.md)

## Try it offline

Run these synthetic examples from the project root with Python 3.9+ and the standard library. No sign-in or package installation is needed.

```sh
router=.agents/skills/route-assistant/scripts/route.py
python3 -I -B -S "$router" status
echo '{"kind":"analysis","data":"synthetic"}' | python3 -I -B -S "$router" plan
echo '{"kind":"work","allow":["personal"],"data":"synthetic"}' | python3 -I -B -S "$router" plan
echo '{"kind":"general","target":"claude","allow":["claude"],"data":"synthetic","prompt":"Write a two-line invitation for a fictional moon picnic."}' | python3 -I -B -S "$router" draft
```

The first command reports the router's capabilities without checking any logins. The other three illustrate how a decision works.

| Request | Expected result |
|---|---|
| Analyze synthetic data | ChatGPT recommendation based on file analysis and charting, subject to feature access |
| Use work context with only personal Copilot allowed | Hold with no destination |
| Explicitly choose Claude for a fictional invitation | Unsent preview for Claude |

The host or user supplies a task category. The helper accepts structured JSON and trusts the supplied data classification. Use `target` to override a preference and `allow` to restrict destinations. A request for `copilot` alone pauses for clarification. No Copilot edition is preselected.

## Send and receive one response

[Review adapter requirements, consent and billing first](.agents/skills/route-assistant/references/connections.md#authorization-checklist-by-route). The source checkout includes six adapters. Plan-backed ChatGPT and separately billed OpenAI API requests have distinct modes. Claude uses the Anthropic API. GitHub Copilot uses its CLI. Microsoft work accounts can use Work IQ or the synthetic-only Graph beta adapter. Personal Microsoft Copilot stays manual.

Try a **preview** with a fictional model and no credentials. The planner must agree with the adapter.

```sh
runner=.agents/skills/route-assistant/scripts/dispatch.py
echo '{"adapter":"chatgpt-plan","account":"demo","model":"fictional-model","task":{"kind":"general","allow":["chatgpt"],"data":"synthetic","prompt":"Name a fictional moon."}}' | python3 -I -B -S "$runner" preview
```

The adapters require external provisioning. The project does not implement the OAuth registration, callback or token exchange. A ChatGPT sign-in alone cannot authorize plan inference. Claude identity sign-in alone cannot authorize API use.

Live mode is a separate interactive command. It displays the actual request, waits for one-time confirmation and asks for a credential via hidden input. It prints the answer locally. It does not register accounts, save secrets or automatically forward the response. A provider may charge for an attempt. No automatic retry or fallback is performed.

## Use the skill in an assistant

Open the project in a supported host or build the Desktop bundle below. Review the [host setup and rollback instructions](.agents/skills/route-assistant/references/connections.md#host-setup-and-rollback) before granting access or uploading anything.

| Host | Project entry | Example |
|---|---|---|
| Codex CLI or IDE | `.agents/skills/route-assistant/` | `$route-assistant Choose one destination for an editable Claude Artifact. Plan only.` |
| Claude Code | `.claude/skills/route-assistant` links to the same source | `/route-assistant Choose where to test a local change. Plan only.` |
| Claude Desktop | Build `route-assistant.zip` locally for optional upload | `Use route-assistant to choose where to research a public topic. Plan only.` |

The instructions also work without running Python. Feature matches come from vendor documentation. They do not predict model quality or verify a subscription. The connection plan covers GitHub Copilot, Microsoft Copilot for personal use and Microsoft 365 Copilot for work or school.

## Privacy and review

- Use routing metadata alone for sensitive decisions. A hosted assistant may process chat content before the skill runs.
- Only preview sanitized public or synthetic text. The helper does no automatic redaction. Drafts appear in terminal output, and shell history may persist.
- Check the recipient, exact text, attachments, implicit context, tool access and possible costs before each handoff. Returning an answer to another host is a separate disclosure.
- Keep credentials, real prompts, logs and account settings outside the repository. The [ignore rules](.gitignore) allow only reviewed paths. They cannot detect secrets pasted into those files. Review any new paths and the actual diff before committing.

## Build and test

Keep the Claude Code symlink intact. Edit the source under `.agents/skills/route-assistant/`, then run these commands in order.

```sh
python3 -I -B -S package_skill.py
python3 -I -B -S -m unittest discover -s tests -v
```

The generated ZIP stays local and excludes the live runner. It contains only `SKILL.md`, the two reference documents and `scripts/route.py` inside a single `route-assistant/` folder. The offline suite checks mocked adapter requests and responses, routing, privacy gates, invalid input, discovery paths and byte-for-byte agreement between the ZIP and source files. It does not exercise live accounts, host discovery or delivery.
