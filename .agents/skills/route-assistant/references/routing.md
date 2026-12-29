# Choosing a destination

Evidence reviewed 2026-12-29. These are feature matches. Vendor docs describe capabilities, without establishing comparative accuracy, speed, privacy or cost for this user's task. Model choice, plan, organization policy, rollout, inputs and tool access can change the result. Apply the user's hard constraints first. Classify by desired outcome, not a word in a pasted document.

| kind | When to use it | Default and reasoning | What could change the choice |
|---|---|---|---|
| `work` | Needs native work email, Teams or SharePoint grounding | `m365` only. [Microsoft's plan comparison](https://learn.microsoft.com/en-us/copilot/plan/copilot-overview) describes work grounding. | Confirm tenant, license, policy and scope. Web-only chat may lack it. |
| `github` | Needs GitHub repository, issue or PR context in GitHub | `github` only. [Copilot Chat on GitHub](https://docs.github.com/en/copilot/how-tos/copilot-on-github/chat-with-copilot/chat-in-github) supports these contexts. | Seat and repository access must be checked. [Requesting a review](https://docs.github.com/en/copilot/how-tos/copilot-on-github/use-copilot-agents/copilot-code-review) is a separate visible action. |
| `artifact` | Specifically wants an editable Claude Artifact | `claude` for [the Artifacts preview and editor](https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them). | Check availability. Never assume permission to publish. A generic HTML file does not require this feature. |
| `code` | Edit and test a local checkout using a coding client | Prefer the currently authorized [Codex](https://developers.openai.com/codex/cli) or [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) session. Both support files and commands. [GitHub Copilot CLI](https://docs.github.com/en/copilot/concepts/copilot-surfaces/copilot-cli) is also a manual target when available. | No quality winner established. Ask if tied. A code explanation from a public snippet can be general. |
| `research` | Source-linked multi-step web report | `chatgpt` for [Deep research](https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt). | Soft default. Check quota, allowed sources and search disclosure. Verify citations yourself. |
| `analysis` | Calculations and charts from supplied data | `chatgpt` for [file analysis and charting](https://help.openai.com/en/articles/8437071-data-analysis-with-chatgpt). | Soft default. Check file support and approval before any upload. [Claude also has spreadsheet tools](https://support.claude.com/en/articles/12512180-use-skills-in-claude). |
| `general` | Writing, summaries, brainstorming, ordinary Q&A | Current eligible host to minimize additional disclosure. [Personal Copilot](https://support.microsoft.com/en-us/microsoft-365-copilot/what-s-the-difference-between-microsoft-copilot-free-and-copilot-in-microsoft-365.) is also an option when selected. | Low confidence in any comparison. Ask for a preference if no current host or unique permitted choice. |

A conflict with a native requirement needs rescoping. For example, “use Claude to explain this public sample diff” is general. “Use Claude to request GitHub Copilot review” cannot be satisfied by switching destinations. Don't export context to make an override work. If a named capability is mandatory even for a soft default, confirm the override supports it first.

For future tuning, record user preferences only with permission. Compare accepted outcomes, correction effort, elapsed time and actual usage across **different** tasks of the same kind. Small or unmatched samples are weak evidence. Never fan out a prompt to measure performance.

## Optional offline helper

Python 3.9+ standard library. Run from the directory containing SKILL.md. Use plain instructions above if Python is unavailable. Only running locally outside an assistant keeps the input out of that assistant's chat. Terminal history and scrollback can persist. Use the dummy examples as written.

```sh
python3 -I -B -S scripts/route.py status
echo '{"kind":"code","current":"codex","data":"synthetic"}' | python3 -I -B -S scripts/route.py plan
echo '{"kind":"general","target":"personal","allow":["personal"],"data":"synthetic","prompt":"Suggest two names for a fictional moon bakery."}' | python3 -I -B -S scripts/route.py draft
```

One JSON object per call. The host or human supplies the classification. The helper does no text inference or redaction.

- `kind` is required. Use one row above. `current` identifies the current host. `target` overrides the default. Surface IDs are `chatgpt`, `codex`, `claude`, `claude-code`, `github`, `github-cli`, `personal` and `m365`. A target of `copilot` pauses for clarification.
- `allow` lists destinations eligible for consideration after applying user restrictions, access and budget. Remove unavailable options. Omit it for hypothetical planning, use an empty list to block all, and include it explicitly for a draft. No field verifies an account or grants authority.
- `data` defaults to `unknown`. This and `private` allow metadata review only. `secret` stops routing. `public` or `synthetic` permits preview. Only `draft` accepts a `prompt` (1–4000 printable characters including tabs and line breaks). Supply only already sanitized text. The exact decoded prompt will appear in stdout. A false label can expose it there. Never provide sensitive material, even to test the gate.
- Read `state`. A hold has no destination. Review and recommendation carry no prompt. Only an unsent draft contains a prompt. Malformed requests exit 2. No state authorizes dispatch. The planner has no logging, saved preference, network access, clipboard operation or fallback transport. The separate [local runner](connections.md#optional-local-dispatch) repeats this decision before accepting a single explicit adapter. A text API cannot supply native application features.
