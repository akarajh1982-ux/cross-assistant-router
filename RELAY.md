# Assistant Relay

Ask ChatGPT for a first draft, then ask Claude to check it. In a second or third round, ChatGPT revises the work and Claude reviews it again. You choose the maximum number of rounds. The last Claude reply is the final review.

Use the separate **Route Assistant** skill when you want a single recommendation or an unsent plan. Uploading the skill to a chat host does not connect your accounts. Copilot remains manual.

## Start here

On macOS, extract the full folder and open **Start Here.html** for an interactive simulation. Choose a limit scenario to see what happens to the next turn. Then double-click **Open Relay.command** for the local menu. The launcher is unsigned. If macOS blocks it, review the source and follow your device's policies. Do not disable Gatekeeper.

On macOS or Linux, open a terminal in the folder containing `relay.py`. Use Python 3.9 or newer. No pip packages, local web server or cloud account are needed for the demo.

```sh
python3 -I -B -S relay.py demo
```

The demo uses fictional replies. There is no sign-in, file upload or network traffic. To inspect stopping behavior, run either simulation below. Each intentionally returns exit code 2 when the simulated limit ends the session.

```sh
python3 -I -B -S relay.py demo --scenario chatgpt-limit
python3 -I -B -S relay.py demo --scenario claude-limit
```

### Choose how to work

| Command after `python3 -I -B -S relay.py` | Action |
|---|---|
| No command | Open the local menu in an interactive terminal. |
| `demo` | Watch a simulated two-round review in English and Arabic. |
| `preview` | Inspect your own proposed prompts and a file extract offline. No accounts, approvals or usage records are needed. |
| `manual` | Review prompts and copy them yourself. The program makes no provider requests. Use of your external apps remains subject to their terms and limits. |
| `setup` | Read the setup requirements offline. |
| `models` | With separate approval, list ChatGPT model IDs for a saved registration. |
| `start` | Run a live session using your chosen accounts and models. |
| `usage` | Inspect locally recorded live usage without contacting either service. |
| `usage --html report.html` | Save a private, self-contained report to a new file. |
| `demo --html example.html` | Save a separate simulated report. |

The interactive modes require a foreground UTF-8 terminal. Avoid terminal recording, screen sharing and shared shell sessions. Text may remain in scrollback. The program hides raw pasted input before review. Finish a multiline entry with `/done` on its own line. Use `/stop` or Ctrl+C to cancel. Enter approvals individually, in response to the current prompt.

## Preview your own task offline

Choose **P** from the menu or run `python3 -I -B -S relay.py preview`. Choose `SYNTHETIC`, enter “Check the supply counts and suggest an action for each discrepancy.” and finish with `/done` on its own line. Enter `examples/sample.csv` for the file. Choose two rounds.

Review the extract and the exact first ChatGPT prompt. The three later prompts use labeled placeholders for replies. No provider sees this preview. Starting a manual or live review is a separate action and reads the file again.

## Try a manual review

1. Run `python3 -I -B -S relay.py manual`. Choose `SYNTHETIC`.
2. Type “Check the supply counts and suggest an action for each discrepancy.” Press Return, type `/done` and press Return again.
3. Enter `examples/sample.csv` or supply an absolute path to the included fictional file. You can also skip the attachment. Press Return for one round.
4. Review the extract, its fingerprint and any omissions. Approve only the exact text you intend to use. Confirm the session if the recipients and scope match your intent.
5. Copy the first prompt into your own ChatGPT conversation. Paste its public reply back into the terminal and end with `/done`. Review the second prompt before copying it into Claude. Paste the review and finish with `/done`. If either app reports a limit, enter `/limit` instead of a reply.

For a refusal or incomplete reply, enter `/stop`. Manual mode cannot detect what happens in an external app. The program does not read your clipboard, open a chat or verify that a pasted response came from a particular provider.

## Before using live mode

**A request can cost money, including a request that ends with an error.** Relay cannot verify the source of funds or impose a currency limit. If you require a guaranteed zero additional cost and cannot establish that for both routes, keep the review offline.

| Provider | What to check |
|---|---|
| ChatGPT plan | Use an eligible ChatGPT plan registration for this app. Open [Usage](https://chatgpt.com/settings/usage) in the intended account and workspace. On eligible personal plans, review app credit use, the app's weekly limit and automatic purchases separately. An app limit below 100% blocks credit use for that app. Business seats have additional workspace controls. See [OpenAI's guide](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites). |
| Claude Messages | Use an authorized, workspace-scoped [developer API key](https://platform.claude.com/docs/en/manage-claude/api-keys). Check [Console billing](https://platform.claude.com/spending/billing), the grant, purchased credits, auto-reload, invoicing and workspace limits. [Included API credits](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers) can be followed by paid usage. Auto-reload can trigger even while a grant remains. |

Relay never substitutes an OpenAI API key, Claude app session, another account, model or billing route. Provider-side credit settings still apply. A ChatGPT turn that finishes before Claude reaches a limit can consume usage. An app-specific limit can stop a session even when other allowance remains.

### Set up ChatGPT once

Use a trusted terminal and review [registration, scopes, storage and rollback](CONNECTIONS.md#chatgpt-local-bootstrap). This optional local helper needs Node 22 or newer. Its offline preview reads no profiles.

```sh
node .agents/skills/route-assistant/scripts/chatgpt.mjs preview
```

Only if you accept the permissions and local storage, choose a non-secret alias, such as `personal`. Run the following command yourself. Review the selected account and workspace in the system browser.

```sh
node .agents/skills/route-assistant/scripts/chatgpt.mjs connect personal
```

The bootstrap stores ID, access and refresh tokens as owner-only **plaintext** in `~/.route-assistant-chatgpt/`. A backup or program running as the same user could access them. Do not proceed if your policy requires a keychain. Relay never refreshes a token automatically. Reauthorize with the same alias if needed. Before starting, the token must cover the planned requests at 180 seconds each plus a 60-second margin. Long pauses for human review can still cause expiry.

For model choices, run `python3 -I -B -S relay.py models` and review the account and lookup permissions. This optional lookup contacts [OpenAI's model catalog](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference). It sends no task. Use an exact model ID for that account. Check the [Claude model list](https://platform.claude.com/docs/en/models/overview) and select a supported, exact Claude API model ID. An alias that resolves to a different model can stop the session.

### Run a live review

Run `python3 -I -B -S relay.py start`. Enter the task, optional file, rounds, saved alias and exact model IDs. Start with a short public or synthetic example. Supply the Claude key only at the terminal's hidden key prompt. Never add it to a chat, shell command, file, environment variable or saved transcript.

**Step mode** is the default. Read the prompt before each send. Each new turn includes the approved task and attachment plus prior accepted replies in this session. The tool adds role and review instructions. Nothing from previous provider chats or memory is imported. Responses have no access to local tools.

**Automatic forwarding** requires a separate, explicit choice for that session. Review the first prompt and sharing rules carefully. A future reply can be sent to the other provider without another prompt. Suspected credentials and flagged replies stop automatic sharing. Returning to the menu, cancelling or starting a new run never resumes an approval.

If you need approval for each disclosure, use step mode. If private or restricted content is necessary, do not use this version.

## File handling

Use one already sanitized public or synthetic file up to 1 MiB. Only the text shown for approval enters the conversation. The original stays unchanged. The tool holds the filtered snapshot in memory and binds approval to its SHA-256 digest. Later changes to the source file do not change the approved text. A filename or local path is never automatically attached.

- **TXT, Markdown and CSV** use UTF-8. CSV is shared as text. No formulas, links or embedded instructions execute.
- **XLSX** uses a limited extract of plain cell values with sheet numbers and cell coordinates. Explicitly hidden sheets, hidden rows and columns, formulas, cached formula results, comments and document metadata are omitted. The preview lists omissions and visible formula addresses. Sheet names are omitted. Numbers retain their stored values. Dates can appear as unformatted serials.
- The extractor rejects unsupported or ambiguous structures such as merged cells, multi-cell formulas, encrypted or macro-enabled files and oversized archives. The expanded workbook is limited to 8 MiB. For an unsupported workbook, review a separate, values-only export of the intended public range. Confirm every row before sharing.
- Detection of credentials, emails, phone numbers, card-like numbers and identifiers is heuristic. It can miss confidential material and redact harmless text. White-on-white text, custom number formats or other visual techniques can conceal values that still appear in the extract. Review the exact text. The program never edits the workbook or approves a model's suggested changes.

## How a stop works

| Condition | Result |
|---|---|
| Usage, rate or billing limit | Stop both participants. Check the provider's usage and reset details before another session. A generic rate limit does not establish that the weekly allowance ran out. |
| Mid-stream error, incomplete reply, refusal or timeout | Keep the partial reply out of the next turn. No retries. Check provider usage because the request may have been accepted. |
| Suspected credential or unsafe output | Withhold it. If the provider returned token counts they remain in the activity record. |
| Local cap, missing permission, expired access or storage failure | End the session and explain the next check. Previous completed requests remain counted. |

Relay has a maximum of three rounds, or six requests. Limits are 4,000 task characters, 16,000 attachment characters, 12,000 characters per accepted reply, 48,000 per prompt and 180,000 cumulative prompt characters. At 64,000 observed input and output tokens the program stops before another request. Missing counts are unknown. These checks cannot reserve quota or reverse consumption. Claude is asked for at most 4,096 output tokens. The [ChatGPT plan route](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations) has no equivalent output field. A single request can cross the observed threshold.

## Usage and privacy

The report covers this installation's recorded live sessions. It cannot show other apps' consumption, remaining balances, exact fees or whether an interrupted request was billed. The input and output counters reflect what providers report and may exclude cache details. Missing data stays unknown.

Live activity is stored in `~/.route-assistant-relay/usage.jsonl`. The metadata includes a random session identifier, timestamp, mode, planned rounds, turn, provider, outcome, attempt flag, prompt size and available token counts. No prompts, responses, filenames, model names, aliases or credentials belong there. Keep exports private. A local lock prevents concurrent live sessions in this installation. After an interruption or limit, check provider usage before a new session. Do not delete a marker to resume work.

For removal, stop Relay and revoke the appropriate app or key through the issuing provider. See [connection cleanup](CONNECTIONS.md#chatgpt-local-bootstrap). You can then remove the extracted application folder, your report files and the separate local usage folder if you no longer need them. Local removal cannot cancel a submitted request, undo charges or revoke remote credentials.

## دليل البدء السريع بالعربية

<div dir="rtl">

تختار مهارة **Route Assistant** مساعدًا واحدًا أو تُعدّ خطة مشتركة من دون إرسال. أما **Assistant Relay** فهو برنامج منفصل يُشغّل محليًا، ويتبادل فيه ChatGPT وClaude الأدوار. يبدأ ChatGPT بالمسودة، ثم يراجعها Claude. يمكنك اختيار جولة إلى ثلاث جولات، وفي كل جولة طلبان كحد أقصى.

1. بعد فك ضغط الحزمة، افتح <bdi>Start Here.html</bdi> لتجربة محاكاة بلا اتصال. جرّب حدّ ChatGPT أو حدّ Claude لترى متى يتوقف الحوار.
2. على جهاز Mac افتح <bdi>Open Relay.command</bdi>. يمكنك أيضًا فتح الطرفية داخل المجلد وتشغيل <bdi><code>python3 -I -B -S relay.py</code></bdi>.
3. اختر <bdi>Demo</bdi> للمحاكاة، أو اضغط <bdi>P</bdi> لمعاينة مهمتك وملفك محليًا من دون إرسال. يمكنك تجربة ملف <bdi><code>examples/sample.csv</code></bdi>. اختر <bdi>Manual</bdi> إذا رغبت في نقل النصوص بنفسك. أنهِ النص بكتابة <bdi><code>/done</code></bdi> في سطر مستقل. إذا ظهر حد الاستخدام في التطبيق فاكتب <bdi><code>/limit</code></bdi>، وإذا كان الرد ناقصًا أو مرفوضًا فاكتب <bdi><code>/stop</code></bdi>.
4. قبل التشغيل المباشر، راجع إعدادات الاستخدام والأرصدة والتعبئة التلقائية في الحسابين. يتطلب هذا الوضع تفويضًا خاصًا بـ ChatGPT ومفتاح مطور لـ Claude API. قد تُحتسب رسوم على الطلب حتى لو لم يصل الرد كاملًا. إذا تعذّر التأكد من عدم وجود تكلفة إضافية وكان ذلك شرطًا، فاكتفِ بالمحاكاة أو المعاينة المحلية.
5. لا تستخدم مستندات سرية أو بيانات شخصية حقيقية. راجع النص المستخرج من الملف والمحذوفات قبل الموافقة. تُستبعد الخلايا المخفية صراحةً والصيغ ونتائجها المحفوظة من ملفات Excel المدعومة. قد تظهر بعض القيم التي يخفيها التنسيق البصري.
6. إذا بلغ أحد المساعدين حد الاستخدام، تتوقف الجلسة ولا ينتقل البرنامج إلى مفتاح أو حساب بديل. تعرض لوحة الاستخدام ما سجله البرنامج محليًا، ولا تحدد الرصيد المتبقي لدى المزود.

</div>
