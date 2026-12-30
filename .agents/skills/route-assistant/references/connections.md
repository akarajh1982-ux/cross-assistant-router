# Connections and costs

The uploaded skill is an offline planner. It cannot verify the state of an account. Host applications can process chat content independently. Never paste keys, session cookies, sign-in codes or callback URLs into a chat.

## Optional local dispatch

The separate local software for macOS and Linux has two workflows.

- The **one-shot runner** makes a single text request after terminal approval. The source checkout includes detailed setup in `CONNECTIONS.md`.
- **Assistant Relay** lets ChatGPT and Claude take turns. See [collaboration](collaboration.md) before planning an exchange. The local package includes `RELAY.md`.

The uploadable ZIP contains neither workflow's network code. Renaming a skill, opening a chat or installing a ZIP cannot activate these features.

### Authorization checklist by route

| Route | What to check |
|---|---|
| ChatGPT plan | Use a registration for this app and the intended workspace. Check [Usage](https://chatgpt.com/settings/usage) for app and plan limits, credit use and automatic purchases. |
| Claude Messages | Check the developer key's workspace, available API credits, auto-reload and invoicing in [Console](https://platform.claude.com/spending/billing). Claude app access alone cannot authorize a Messages request. |
| OpenAI API | Only the separate one-shot runner supports this choice. [API billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform) is separate. It is never a fallback in Relay. |
| Copilot | Manual only. The user selects any eligible interface and handles the handoff. |

### ChatGPT local bootstrap

[Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source) can authorize eligible local apps. Identity and plan permission are separate. The local bootstrap requires separate registration, scope and owner-only plaintext storage approvals. Do not start it from an assistant.

For eligible personal plans, disabling app credit use or setting the app limit below 100% prevents that app from using credits. Automatic purchases are a separate setting. Business seats have workspace rules. Consult [OpenAI's usage controls](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites). To disconnect a registration, look under Settings → Security and login → Login connections → Sign in with ChatGPT. Removing a local file cannot revoke remote access.

### Claude API credits

[Anthropic's included API credits](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers) require an eligible plan and linked Console organization. Purchased balances and invoicing can allow usage to continue. Auto-reload can trigger while included credits remain. Review the current organization before sending. If the user requires a guarantee the chosen route cannot provide, stop at an unsent plan.

## Manual Copilot guidance

Copilot has no account field, executable, grant or transport in either workflow. Never infer access or identity from a project, host sign-in or repository. Do not include Copilot in Relay.

## Host setup and rollback

Use the project skill in [Codex](https://developers.openai.com/codex/skills) or [Claude Code](https://code.claude.com/docs/en/skills). For Claude Desktop, the user can review and upload the offline `route-assistant.zip` using [Claude's custom skill instructions](https://support.claude.com/en/articles/12512198-how-to-create-custom-skills). Avoid uploading the source checkout, local Relay package or any credential files. Disable or remove the uploaded skill to stop its discovery. Connected app grants and API keys are managed separately with the issuing provider.
