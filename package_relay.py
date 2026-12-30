"""Build an offline local Assistant Relay release from reviewed source files."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    # Isolated mode omits the script directory. Use only this checkout's sibling modules.
    sys.path.insert(0, str(ROOT))

import package_skill

ARCHIVE = ROOT / "assistant-relay.zip"
FOLDER = "Assistant Relay/"
LAUNCHER = "Open Relay.command"
SKILL = ".agents/skills/route-assistant/"
FILES = (
    LAUNCHER, "RELAY.md", "CONNECTIONS.md", "relay.py", "examples/sample.csv",
    "assistant_relay/__init__.py", "assistant_relay/dashboard.py", "assistant_relay/dashboard.html",
    "assistant_relay/ledger.py", "assistant_relay/intake.py", "assistant_relay/session.py",
    "assistant_relay/transport.py", "assistant_relay/wizard.py",
    *(SKILL + name for name in package_skill.FILES),
    SKILL + "scripts/chatgpt.mjs", SKILL + "scripts/dispatch.py",
)


def _demo_events():
    from assistant_relay import ledger, wizard

    scenarios = (
        ("complete", 0, ["completed"] * 4),
        ("chatgpt-limit", 2, ["limit"]),
        ("claude-limit", 2, ["completed", "limit"]),
    )
    events = []
    for index, (scenario, expected_status, outcomes) in enumerate(scenarios, 1):
        run = []
        with redirect_stdout(io.StringIO()):
            status = wizard.run("demo", event_sink=run.append, scenario=scenario)
        rows = [ledger.validate_event(row) for row in run]
        if (status != expected_status or [row["outcome"] for row in rows] != outcomes
                or any(row["mode"] != "demo" or row["attempted"] or row["rounds"] != 2
                       or row["turn"] != turn for turn, row in enumerate(rows, 1))):
            raise ValueError("Unexpected demo activity. Release cancelled.")
        for row in rows:
            # Only the generated guide uses fixed simulation identifiers and times.
            events.append(dict(row, session=f"{index:016x}", time=1798621200 + len(events)))
    return events


def build(output=None):
    sources = package_skill.read_files(ROOT, FILES)
    from assistant_relay import dashboard

    guide = dashboard.render_dashboard(_demo_events(), mode="demo")
    if not guide.strip():
        raise ValueError("The demo guide is empty.")
    contents = {FOLDER + name: data for name, data in sources.items()}
    contents[FOLDER + "Start Here.html"] = guide.encode("utf-8")
    return package_skill.write_archive(contents, ARCHIVE, output, executable=FOLDER + LAUNCHER)


if __name__ == "__main__":
    print(build().name)
