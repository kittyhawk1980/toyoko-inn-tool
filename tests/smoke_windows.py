"""Run a newly packaged EXE against an isolated Windows user data folder."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from urllib.request import Request, urlopen


def wait_until_ready(base, process):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Application exited with code {process.returncode}")
        try:
            with urlopen(base + "/state", timeout=2) as response:
                return json.load(response)
        except OSError:
            time.sleep(0.25)
    raise TimeoutError("Application did not start")


def stop(process):
    if process.poll() is None:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=True)
    process.wait(timeout=10)


def main():
    executable = Path(sys.argv[1]).resolve(strict=True)
    live = "--live" in sys.argv[2:]
    with tempfile.TemporaryDirectory() as temp:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = dict(os.environ, LOCALAPPDATA=temp)
        # The EXE should work without access to a command-line Python.
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")
        command = [str(executable), "--no-browser", "--port", str(port)]
        day = str(date.today() + timedelta(days=35))
        for restart in (False, True):
            process = subprocess.Popen(command, env=env, cwd=temp)
            try:
                state = wait_until_ready(base, process)
                if restart:
                    assert state["wishes"][0]["first"] == day
                    continue
                assert state["wishes"] == []
                with urlopen(base, timeout=5) as page:
                    assert "空房追蹤工具" in page.read().decode()
                with urlopen(base + "/hotels", timeout=5) as catalog:
                    assert "00059" in json.load(catalog)
                payload = json.dumps(dict(hotel="00059", first=day, last=day)).encode()
                req = Request(base + "/add", payload, headers={"Content-Type":"application/json", "Origin":base})
                with urlopen(req, timeout=5) as reply:
                    assert json.load(reply)["ok"]
                if live:
                    for _ in range(35):
                        with urlopen(base + "/state", timeout=5) as reply:
                            nights = json.load(reply)["wishes"][0]["nights"]
                        if nights:
                            assert nights[0]["state"] in ("有空房", "無可訂房"), nights
                            break
                        time.sleep(1)
                    else:
                        raise TimeoutError("No nightly availability result")
                assert (Path(temp) / "ToyokoInnHunter" / "wishlist.sqlite3").is_file()
            finally:
                stop(process)
    print("Packaged application and data persistence checks passed.")


if __name__ == "__main__":
    main()
