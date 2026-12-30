# Route Assistant and Assistant Relay

## Group Chat: the live room

ChatGPT and Claude take turns on your task and files, each seeing what the other said, and you join in between rounds. It runs on the ChatGPT and Claude plans you already have, with no API keys.

**Set up once** (macOS or Linux, Python 3.9+):

```sh
npm install -g @openai/codex && codex login                          # choose "Sign in with ChatGPT"
curl -fsSL https://claude.ai/install.sh | bash && claude auth login  # choose your Claude plan
```

**Use:** double-click **Open Group Chat.command** (or run `python3 -I -B chat.py`; if macOS blocks a downloaded launcher, right-click it and choose **Open**). Type the task, drag in files, type `y`. Press Enter for another round, type a message to steer them, or `/stop`. The conversation is saved in the `GroupChat` folder in your home folder.

| | |
|---|---|
| Files | docx, pptx, xlsx, txt, md, csv, json, png, jpg. PDF needs `pdftotext`. |
| What is sent | Body, cell and slide text of your documents (hidden Excel sheets too) and your images. **Not read:** charts, pictures, SmartArt, comments, headers, footers, speaker notes, hidden slides. Export those pages as PNG and add them. |
| Money | Each reply uses your plan allowance. Keep ChatGPT credits and Claude extra usage **off** if you never want to pay more: the room cannot switch them off or see ChatGPT's credit use. It stops if Claude reports extra usage, and on any limit or error, with no retry. |
| Safety | Both assistants run with shell, apps, browser and MCP turned off. They read what you attach and reply. |
| Privacy | Both providers receive what you approve. Check that you may share work files. Your providers' own data settings apply, and Claude Code adds your account details to its context. |
| Output | Advice only. It does not edit your files. |

**بالعربي:** ثبّت البرنامجين وسجّل الدخول مرة واحدة، ثم افتح `Open Group Chat.command`، اكتب المطلوب (بالعربي إن أردت)، اسحب الملفات، واكتب `y`. سيتناقش ChatGPT وClaude، وتشاركهما بين الجولات.

---

The tools below are the earlier router and API-key relay. You do not need them for Group Chat.

**Pick one assistant** with the offline Route Assistant skill, or **have ChatGPT and Claude take turns** with the separate local Assistant Relay. Neither tool treats an installed skill as permission to contact a provider.

| I want to… | Start with |
|---|---|
| Choose the right assistant for a task | Ask the [Route Assistant skill](.agents/skills/route-assistant/SKILL.md) for an unsent recommendation. |
| Plan a joint review in a chat | Explicitly request a [ChatGPT and Claude relay plan](.agents/skills/route-assistant/references/collaboration.md). |
| Try two assistants without connecting accounts | Run `python3 -I -B -S relay.py demo` or open **Start Here.html** in the extracted Relay package. |
| Inspect my own example without sending it | Choose **P** from the menu or run `python3 -I -B -S relay.py preview` with a public or synthetic task and optional file. |
| Work through turns in existing apps | Run `python3 -I -B -S relay.py manual` and copy reviewed prompts yourself. |
| Send real requests after review | Read [the local guide](RELAY.md) and run `python3 -I -B -S relay.py setup`. |
| Inspect usage and stopped turns | Run `python3 -I -B -S relay.py usage --html activity.html` to create a new report file. |

## Try a review

From this directory, run the following offline example with Python 3.9+ on macOS or Linux. No third-party runtime packages are needed.

```sh
python3 -I -B -S relay.py demo
python3 -I -B -S relay.py demo --scenario claude-limit
```

The first command simulates two rounds. The second demonstrates a stop after the first ChatGPT reply and intentionally exits with code 2. In the **Assistant Relay** release folder, macOS users can also open **Open Relay.command**. The HTML demo and activity reports need no server.

### Live behavior

ChatGPT drafts and Claude reviews. Choose one to three rounds. Each new prompt includes only the approved task, any reviewed text extract and the accepted responses from that session. You approve each prompt by default. Sharing future responses automatically requires separate consent and lasts for one session.

A limit, refusal, timeout, incomplete answer, identity error or blocked response ends the exchange. No retry or change of provider, key, model or billing path occurs. Stop conditions include a limit reported after response streaming starts.

**Check both billing routes.** Live Relay uses [ChatGPT plan access](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites) and an authorized [Claude Messages developer key](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers). Provider credit use, auto-reload and invoicing can allow charges after an included allowance. A failed request can consume usage. The local dashboard displays observed activity and cannot enforce a currency cap or show an authoritative remaining balance. Use Preview or Demo if zero additional spending is mandatory and cannot be confirmed.

Share only public or synthetic content. Text, Markdown, CSV and a limited XLSX subset are supported. The local reader previews the extract and its omissions. It cannot recognize every secret. Keep confidential work in its authorized environment. See [file restrictions and usage privacy](RELAY.md#file-handling).

## Use the offline skill

| Host | Invocation |
|---|---|
| Codex | `$route-assistant Choose where to create an editable Claude Artifact. Plan only.` |
| Claude Code | `/route-assistant Plan two rounds of review by ChatGPT and Claude using synthetic data. Do not send anything.` |
| Claude Desktop | Upload only `route-assistant.zip` after reviewing it. Ask for a recommendation or a relay plan. |

The project path for Codex is `.agents/skills/route-assistant/`. Claude Code uses the existing relative link at `.claude/skills/route-assistant`. The hosted ZIP contains five files and no live software. A chat host can still process what you type. The separately pinned `route-assistant-local` snapshot, if installed, does not update when this project changes.

### Planner examples

The planner accepts only routing metadata in `plan` and `relay`. A draft requires an explicit allow list and sanitized public or synthetic text. The single Copilot choice is always manual. It has no account access or transport.

```sh
router=.agents/skills/route-assistant/scripts/route.py
python3 -I -B -S "$router" status
echo '{"kind":"analysis","data":"synthetic"}' | python3 -I -B -S "$router" plan
echo '{"kind":"analysis","data":"synthetic","allow":["chatgpt","claude"],"rounds":2}' | python3 -I -B -S "$router" relay
echo '{"kind":"general","target":"claude","allow":["claude"],"data":"synthetic","prompt":"Write a fictional picnic invitation."}' | python3 -I -B -S "$router" draft
```

For other inputs see the [routing rules](.agents/skills/route-assistant/references/routing.md). If Python is unavailable the host can apply the instructions without running the helper.

### Separate one-shot runner

The existing single-recipient runner supports `chatgpt-plan`, `openai-api` and `anthropic-api`. A manually selected API key can incur independent charges. It never forwards a reply. [Connection and rollback instructions](CONNECTIONS.md) cover the separate ChatGPT registration, optional saved access and the differences between these billing modes. Run this example without credentials.

```sh
runner=.agents/skills/route-assistant/scripts/dispatch.py
echo '{"adapter":"chatgpt-plan","account":"demo","model":"fictional-model","task":{"kind":"general","allow":["chatgpt"],"data":"synthetic","prompt":"Name a fictional moon."}}' | python3 -I -B -S "$runner" preview
```

## Build and verify

Keep project inputs free of real credentials, transcripts, logs and account data. The build uses explicit file lists. Run from the project root on macOS or Linux with Python 3.9+ and Node 22+.

```sh
python3 -I -B -S -m unittest discover -s tests -v
node --test tests/test_chatgpt.mjs
python3 -I -B -S package_skill.py
python3 -I -B -S package_relay.py
```

- `route-assistant.zip` contains only the planning skill, guides and offline Python helper. This is the chat-host upload.
- `assistant-relay.zip` is the standalone local application with the macOS launcher, interactive example dashboard, CLI, setup helper, sample CSV and guides. Keep it on your computer. Do not upload it as a skill.

Tests use fictional fixtures, synthetic terminals, temporary stores and simulated provider traffic. They do not establish live account eligibility, model access, exact billing or an independent security certification.
