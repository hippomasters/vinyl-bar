"""Process smoke probe: run in a private D-Bus session, on headless sway.

  dbus-run-session -- /usr/bin/python3 tests/panel_process_probe.py

Needs `wtype` for the Esc check. Optional VINYL_BAR_TEST_POINTER names a helper
that moves to (100,100) and clicks with a persistent virtual pointer. No host access.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(VINYL_BAR_FAKE="1", VINYL_BAR_TIMING="1", PYTHONPATH=str(ROOT))


def start():
    f = open("/tmp/vinyl-panel-probe.log", "w+")
    p = subprocess.Popen([sys.executable, "-m", "vinyl_bar.panel", "--toggle"], cwd=ROOT,
                         stdout=f, stderr=f)
    time.sleep(0.9)
    assert p.poll() is None, "panel did not stay open"
    return p, f


def ended(p, log):
    p.wait(timeout=4)
    assert p.returncode == 0
    log.seek(0)
    text = log.read()
    assert "Traceback" not in text, text
    print(text.strip())
    return text


results = {}
p, log = start()
r = subprocess.run([sys.executable, "-m", "vinyl_bar.panel", "--toggle"], cwd=ROOT,
                   capture_output=True, text=True, timeout=4, check=True)
ended(p, log)
results["second_toggle_closes"] = r.returncode == 0

if shutil.which("wtype"):
    p, log = start()
    subprocess.run(["wtype", "-s", "300", "-k", "Escape", "-s", "100"], check=True)
    ended(p, log)
    results["exclusive_keyboard_escape_closes"] = True

if os.environ.get("VINYL_BAR_TEST_POINTER"):
    p, log = start()
    subprocess.run([os.environ["VINYL_BAR_TEST_POINTER"]], check=True)
    ended(p, log)
    results["transparent_catcher_outside_click_closes"] = True
print(json.dumps(results, indent=2))
