"""Local entry point for Assistant Relay. Run with python3 -I -B -S relay.py."""
import os
from pathlib import Path
import secrets
import sys
import time


HELP = """Assistant Relay

Run python3 -I -B -S relay.py followed by one of these commands.
  menu                        Choose one action in a private terminal
  demo                        Simulate two rounds offline
  demo --scenario NAME        Simulate complete, chatgpt-limit or claude-limit
  preview                     Review your task and optional file offline
  manual                      Copy prompts and replies yourself
  setup                       Read the offline setup guide
  models                      List IDs from a saved ChatGPT account with approval
  start                       Run one approved live session
  usage                       Read local live-session usage

Add --html PATH to demo or usage to save a new offline .html dashboard.
Press Enter in the menu for a simulation. A live session may incur charges."""

SETUP = """Assistant Relay · Setup

On macOS, open Open Relay.command. On macOS or Linux, open a private terminal
in this folder and run python3 -I -B -S relay.py with Python 3.9 or newer.
Read RELAY.md and CONNECTIONS.md for the full steps.

For a free simulation, choose demo. Use preview to review your own text offline.
In manual mode you copy prompts yourself.
If you require zero extra spending, check your own app limits before using them.

For live sessions, prepare both accounts separately.

Account     Access                         Exact model ID
ChatGPT     Saved plan registration        Run relay.py models with approval
Claude      Developer API key              Check the Claude Console model list

1. Check your ChatGPT plan, app usage and credit settings. Set an app limit
   below 100% if applicable. Verify whether paid credits can be used.
   With Node.js 22 or newer, review the registration steps using
   node .agents/skills/route-assistant/scripts/chatgpt.mjs preview
   To authorize a registration separately, run
   node .agents/skills/route-assistant/scripts/chatgpt.mjs connect personal
   Replace personal with your chosen lowercase alias. The registration stores
   plaintext credentials in ~/.route-assistant-chatgpt. To end access, revoke
   the app in ChatGPT settings and use the bootstrap's forget command.

2. Check your Claude Console workspace, payment method, spending limits,
   credits and auto-reload. Enter a Developer API key only at the hidden
   terminal prompt. Find available models at
   https://platform.claude.com/docs/en/models/overview

3. Run python3 -I -B -S relay.py models to check your ChatGPT IDs. Use exact
   IDs from both providers. A different returned ID stops the session.
   Run python3 -I -B -S relay.py start to review a live session.
   Failed or interrupted requests can still incur charges. Local limits
   cannot guarantee a spending cap. Check both accounts after a stop."""

_MENU = """Assistant Relay · Choose one action

  1  Demo · two simulated rounds
  2  Simulate a ChatGPT limit
  3  Simulate a Claude limit
  P  Preview your task and optional file offline
  4  Manual · copy prompts and replies yourself
  5  Setup guide
  6  Live session · charges may apply
  7  View local usage
  8  Save a usage dashboard to your home folder
  9  List ChatGPT models · requires approval
  0  Exit"""

_SCENARIOS = ("complete", "chatgpt-limit", "claude-limit")
_INTERRUPTED = ("A previous live session may have been interrupted. "
                "Check both providers for usage and charges before starting again.")


def _interactive():
    return all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))


def _menu():
    from assistant_relay import wizard

    print(_MENU)
    choice = wizard.menu_choice("Enter a number, P for preview or Enter for demo")
    actions = {"": ["demo"], "1": ["demo"], "2": ["demo", "--scenario", "chatgpt-limit"],
               "3": ["demo", "--scenario", "claude-limit"], "4": ["manual"], "5": ["setup"],
               "6": ["start"], "7": ["usage"], "9": ["models"], "P": ["preview"], "0": ["exit"]}
    if choice == "8":
        name = "Assistant-Relay-" + secrets.token_hex(8) + ".html"
        return ["usage", "--html", str(Path.home() / name)]
    return actions[choice.upper()]


def _options(args):
    if len(args) % 2 or len(args) > 4:
        raise ValueError()
    options = dict(zip(args[::2], args[1::2]))
    if len(options) != len(args) // 2 or options.keys() - {"--scenario", "--html"}:
        raise ValueError()
    scenario = options.get("--scenario", "complete")
    if scenario not in _SCENARIOS:
        raise ValueError()
    return scenario, options.get("--html")


def _save(path, html):
    target = Path(path)
    if (target.suffix != ".html" or target.name.startswith("-") or ".." in target.parts
            or not path.isprintable()):
        raise ValueError()
    parent = target.parent.resolve(strict=True)
    original = target.parent.absolute()
    # macOS exposes its temporary directories through /var and /tmp.
    if parent != original and not (sys.platform == "darwin" and original.parts[1:2] in (("tmp",), ("var",))
                                   and parent == Path("/private") / original.relative_to("/")):
        raise ValueError()
    folder = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(target.name, flags, 0o600, dir_fd=folder)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            stream.write(html.encode("utf-8"))
            stream.flush()
            os.fsync(fd)
    finally:
        os.close(folder)


def _report(events, mode, path=None, *, menu=False, interrupted=False):
    from assistant_relay import dashboard

    print(dashboard.terminal_summary(events, mode=mode))
    if interrupted:
        print(_INTERRUPTED)
    if path is not None:
        try:
            _save(path, dashboard.render_dashboard(events, mode=mode, interrupted=interrupted))
        except Exception:
            print("Could not save the dashboard. Choose a new .html file in an existing folder.")
            return 2
        print("Dashboard saved in your home folder as " + Path(path).name if menu
              else "Dashboard saved to the requested file.")
    return 0


def _models():
    from assistant_relay import transport, wizard

    with wizard.Terminal() as ui:
        ui.say("List models for one saved ChatGPT registration. This sends no task.")
        alias = ui.ask("Saved ChatGPT alias")
        if not transport.valid_alias(alias):
            ui.say("Enter a valid lowercase alias.")
            return 2
        if not ui.confirm(f"USE SAVED {alias}"):
            raise EOFError()
        ui.say(f"Request GET https://api.openai.com/v1/models using {alias}.")
        if not ui.confirm("LIST MODELS"):
            raise EOFError()
        try:
            token, expires = transport.load_saved(alias)
            if expires <= time.time() + transport.DEADLINE_SECONDS + 60:
                raise ValueError()
            models = transport.list_models(token)
        except Exception:
            ui.say("Could not list models. Check your saved registration, expiry and plan access.")
            return 2
        ui.say("ChatGPT model IDs for this registration" if models else "No listed models were returned.")
        for model in models:
            ui.say("  " + model)
    return 0


def _live():
    from assistant_relay import ledger, wizard

    events = []

    def confirm():
        with wizard.Terminal() as ui:
            ui.say("A prior session stopped or may have been interrupted.")
            ui.say("Check both providers for usage, charges and available limits before a new session.")
            return ui.confirm("CHECKED USAGE")

    try:
        with ledger.live(confirm) as record:
            def save(event):
                record(event)
                events.append(event)

            result = wizard.run("live", event_sink=save)
    except ledger.Cancelled:
        print("Cancelled. Check provider usage before starting again.")
        return 2
    except Exception:
        print("Usage storage unavailable. Check the private folder and whether another session is active.")
        print("If a request may have been sent, check both providers before starting again.")
        return 2
    if events:
        _report(events, "live")
    return result


def _run(args):
    from assistant_relay import ledger, wizard

    interactive = _interactive()
    if not args:
        args = ["menu"] if interactive else ["--help"]
    menu = args == ["menu"]
    if menu:
        if not interactive:
            raise ValueError()
        args = _menu()
        if args == ["exit"]:
            return 0
    if args in (["--help"], ["-h"], ["setup"]):
        print(SETUP if args == ["setup"] else HELP)
        return 0
    command = args[0]
    if command in ("preview", "manual", "start", "models"):
        if len(args) != 1:
            raise ValueError()
        if not interactive or "SSLKEYLOGFILE" in os.environ:
            print("Use a private terminal with TLS key logging disabled.")
            return 2
        wizard._check_terminal()
        if command == "preview":
            return wizard.run("preview")
        if command == "models":
            return _models()
        if command == "start":
            return _live()
    elif command not in ("demo", "usage") or (command == "usage" and "--scenario" in args):
        raise ValueError()
    scenario, path = _options(args[1:])
    if command == "usage":
        try:
            events, interrupted = ledger.history()
        except Exception:
            print("Cannot read local usage. Check the private folder and any active session.")
            return 2
        return _report(events, "live", path, menu=menu, interrupted=interrupted)
    events = []
    result = wizard.run(command, event_sink=events.append, scenario=scenario)
    if events and _report(events, command, path):
        return 2
    return result


def main(args=None):
    try:
        return _run(sys.argv[1:] if args is None else args)
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.")
    except (KeyError, ValueError):
        print("Choose one valid action. Run python3 -I -B -S relay.py --help for options.")
    except Exception:
        print("Relay stopped. Check the installation and terminal before trying again.")
    return 2


if __name__ == "__main__":
    if sys.version_info < (3, 9):
        sys.exit("Assistant Relay requires Python 3.9 or newer.")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
