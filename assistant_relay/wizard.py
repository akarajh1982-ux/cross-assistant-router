"""Interactive Assistant Relay, plus an offline, fixed-data simulation."""

import os
import select
import shlex
import signal
import sys
import termios
import threading

from . import intake, session


def _check_terminal():
    streams = (sys.stdin, sys.stdout, sys.stderr)
    if (threading.current_thread() is not threading.main_thread()
            or sys.gettrace() is not None or sys.getprofile() is not None
            or any(signal.getitimer(signal.ITIMER_REAL))
            or "SSLKEYLOGFILE" in os.environ
            or any(os.environ.get(name) not in (None, "", "0") for name in (
                "PYTHONINSPECT", "PYTHONBREAKPOINT", "PYTHONSTARTUP", "PYTHONDEBUG",
                "PYTHONTRACEMALLOC", "PYTHONFAULTHANDLER", "PYTHONDUMPREFS",
                "PYDEVD_LOAD_VALUES_ASYNC", "COVERAGE_PROCESS_START",
            ))):
        raise session.Blocked("Use a private terminal without TLS logging, tracing or debugging.")
    if (any(stream.fileno() != fd or not stream.isatty() or not os.isatty(fd)
            for fd, stream in enumerate(streams))
            or len({os.fstat(fd).st_rdev for fd in range(3)}) != 1
            or os.tcgetpgrp(0) != os.getpgrp()
            or not os.get_blocking(0)
            or sys.stdout.encoding.lower().replace("-", "") != "utf8"):
        raise session.Blocked("Use a private, foreground UTF-8 terminal with all streams connected.")


class Terminal:
    """Never read buffered stdin or let the terminal echo an unchecked paste."""

    def __enter__(self):
        _check_terminal()
        self.original = termios.tcgetattr(0)
        settings = termios.tcgetattr(0)
        settings[0] &= ~(termios.IXON | termios.ICRNL | termios.INLCR | termios.IGNCR | termios.ISTRIP)
        settings[3] &= ~(termios.ICANON | termios.ECHO | termios.ECHONL | termios.IEXTEN)
        settings[3] |= termios.ISIG
        settings[6][termios.VMIN] = 1
        settings[6][termios.VTIME] = 0
        settings[6][termios.VINTR] = b"\x03"
        disabled = bytes([os.fpathconf(0, "PC_VDISABLE")])
        settings[6][termios.VQUIT] = settings[6][termios.VSUSP] = disabled
        try:
            termios.tcsetattr(0, termios.TCSAFLUSH, settings)
            if termios.tcgetattr(0)[3] & (termios.ECHO | termios.ECHONL):
                raise session.Blocked("The terminal could not hide input.")
        except BaseException:
            termios.tcsetattr(0, termios.TCSAFLUSH, self.original)
            raise
        return self

    def __exit__(self, *args):
        termios.tcsetattr(0, termios.TCSAFLUSH, self.original)

    def say(self, text):
        print(text, flush=True)

    def _read(self, prompt, maximum, *, multiline=False, choices=()):
        # A new prompt always starts with an empty kernel input queue. Refuse
        # a second line bundled with any single-line answer or a terminator.
        termios.tcflush(0, termios.TCIFLUSH)
        sys.stdout.write(prompt + " > ")
        sys.stdout.flush()
        data = bytearray()
        previous_cr = False
        lines = 0
        prefixes = tuple(choice.encode("ascii") for choice in choices)
        try:
            while True:
                chunk = os.read(0, 4096)
                if not chunk:
                    raise EOFError
                for index, byte in enumerate(chunk):
                    if byte == 10 and previous_cr:
                        previous_cr = False
                        continue
                    previous_cr = byte == 13
                    if byte in (10, 13):
                        line = data[data.rfind(b"\n") + 1:]
                        if not multiline or line in (b"/done", b"/stop", b"/limit"):
                            tail = chunk[index + 1:]
                            if ((tail and not (previous_cr and tail == b"\n"))
                                    or select.select([0], [], [], 0)[0]):
                                raise EOFError
                            if multiline:
                                if line != b"/done":
                                    return line.decode("ascii")
                                del data[max(0, data.rfind(b"\n")):]
                            result = data.decode("utf-8")
                            if len(result) > maximum:
                                raise session.Blocked("Input too long. Try a shorter entry.")
                            return result
                        data.append(10)
                        lines += 1
                        if index == len(chunk) - 1:
                            unit = "line" if lines == 1 else "lines"
                            sys.stdout.write(f"  {lines} {unit} received · /done to finish\n  > ")
                            sys.stdout.flush()
                    elif byte in (8, 127):
                        while data and data[-1] & 0xC0 == 0x80:
                            data.pop()
                        if data and data[-1] != 10:
                            data.pop()
                    elif byte == 21:
                        del data[data.rfind(b"\n") + 1:]
                    elif byte < 32 and byte != 9:
                        raise EOFError
                    else:
                        data.append(byte)
                    if prefixes:
                        if byte in (8, 21, 127):
                            sys.stdout.write("\n  > ")
                            if any(prefix.startswith(data) for prefix in prefixes):
                                sys.stdout.write(data.decode("ascii"))
                        elif any(prefix.startswith(data) for prefix in prefixes):
                            sys.stdout.write(chr(byte))
                        else:
                            sys.stdout.write("?")
                        sys.stdout.flush()
                    if len(data) > 4 * maximum + 6:
                        raise session.Blocked("Input too long. Try a shorter entry.")
        finally:
            print(flush=True)

    def ask(self, prompt, maximum=128, *, choices=()):
        value = self._read(prompt, maximum, choices=choices)
        if value == "/stop":
            raise EOFError
        return value

    def confirm(self, phrase):
        return self.ask(f"Type {phrase} to continue. Anything else cancels", choices=(phrase,)) == phrase

    def secret(self):
        return self.ask("Claude Developer API key · hidden, this session only", 65_536)

    def reply(self, provider):
        self.say(f"Copy the prompt to {provider}. Enter /stop if it refuses or the reply is incomplete.")
        self.say("Enter /limit for a usage limit. Otherwise paste only the complete public or "
                 "synthetic reply and finish with /done on its own line.")
        return self._read("Reply", session.MAX_ANSWER, multiline=True)


def menu_choice(prompt: str) -> str:
    """Read one fresh line for the launcher using the same terminal protections."""
    with Terminal() as ui:
        return ui.ask(prompt, choices=tuple("0123456789Pp"))


def _path(entry):
    # A dropped path may have literal spaces, backslash escapes or quotes.
    # Tokenize only when needed. No shell, variable substitution or globbing.
    entry = entry.rstrip(" ")
    if entry.startswith(("'", '"')) or "\\" in entry:
        parts = shlex.split(entry, comments=False, posix=True)
        if len(parts) != 1:
            raise session.Blocked("Enter one file path. Quote paths with spaces if needed.")
        entry = parts[0]
    if not entry or not entry.isprintable():
        raise session.Blocked("Enter one printable file path.")
    return os.path.expanduser(entry) if entry.startswith("~/") else entry


def _interactive(ui, mode):
    ui.say(f"Assistant Relay · {mode.title()}")
    if mode == "preview":
        ui.say("Offline only. Review the prompts without sending anything.")
    ui.say("Use public or synthetic material only. Privacy checks can miss sensitive data.")
    ui.say("Text stays hidden until review. Ctrl+U clears a line. Ctrl+C or /stop cancels.")
    data = ui.ask("Type PUBLIC or SYNTHETIC", choices=("PUBLIC", "SYNTHETIC"))
    if data not in ("PUBLIC", "SYNTHETIC"):
        raise EOFError
    ui.say("Type or paste your task, up to 4,000 characters. Press Enter, then type /done")
    ui.say("on its own line and press Enter again.")
    task = ui._read("Task", session.MAX_TASK, multiline=True)
    if task in ("/stop", "/limit"):
        raise EOFError
    checked = session.check_task(task, ui)

    ui.say("Optional file · UTF-8 .txt, .md, .csv or a supported .xlsx, up to 1 MiB.")
    ui.say("Spreadsheet formatting can conceal visible cells. Review the extracted text.")
    entry = ui.ask("Enter a path to read it locally, or press Enter to skip", 4096)
    attachment = intake.extract(_path(entry)) if entry else None
    rounds = ui.ask("Rounds · 1 to 3, two turns each [1]", choices=("1", "2", "3"))
    if rounds not in ("", "1", "2", "3"):
        raise session.Blocked("Choose 1, 2 or 3 rounds.")
    options = {}
    if mode == "live":
        options["alias"] = ui.ask("Saved ChatGPT alias")
        options["chatgpt_model"] = ui.ask("Exact ChatGPT model ID")
        options["claude_model"] = ui.ask("Exact Claude API model ID")
        choice = ui.ask("Press Enter to approve each turn, or type AUTO for automatic forwarding",
                        choices=("AUTO",))
        if choice not in ("", "AUTO"):
            raise EOFError
        options["auto"] = choice == "AUTO"
    return session.Plan(mode, checked.text, data.lower(), rounds=int(rounds or "1"),
                        attachment=attachment, **options)


def run(mode: str, *, event_sink=None, scenario="complete") -> int:
    """Return 0 on completion or 2 when either assistant stops."""
    if mode == "demo":
        plan = session.Plan("demo", "Write a two-line invitation in Arabic for a fictional "
                            "moon picnic on Friday evening. Ask guests to bring a snack and a blanket. "
                            "Include a short English translation.",
                            "synthetic", rounds=2, scenario=scenario)
        return session.run(plan, Terminal(), event_sink=event_sink)
    if mode not in ("preview", "manual", "live") or scenario != "complete":
        print("Choose demo, preview, manual or live mode.")
        return 2
    try:
        with Terminal() as ui:
            plan = _interactive(ui, mode)
            return session.run(plan, ui, event_sink=event_sink)
    except (EOFError, KeyboardInterrupt):
        print("Session cancelled.")
    except (session.Blocked, intake.IntakeError) as exc:
        print(str(exc))
    except Exception:
        print("Session stopped. Check your terminal and file path.")
    return 2
