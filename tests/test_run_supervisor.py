"""Behavioral checks for the detached Run reaper's leader identity."""

import json
import os
import select
import shutil
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUPERVISOR = os.path.join(ROOT, "omakit", "run-supervisor.py")
SLEEP = shutil.which("sleep") or "/bin/sleep"


def process_start(pid):
    with open(f"/proc/{pid}/stat", "rb") as handle:
        stat = handle.read()
    rest = stat[stat.rfind(b")") + 2:].split()
    return int(rest[19])


def process_state(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read()
    except OSError:
        return None
    return stat[stat.rfind(b")") + 2:].split()[0]


def alive(pid):
    state = process_state(pid)
    return state is not None and state != b"Z"


def terminate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def run_reaper(pgid, leader_start=None, grace_ms="100"):
    command = [sys.executable, "-I", "-S", "-B", SUPERVISOR,
               "--kill-group", str(pgid), "--grace-ms", grace_ms]
    if leader_start is not None:
        command.extend(["--leader-start", str(leader_start)])
    return subprocess.run(command, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=5)


class ReaperIdentityTests(unittest.TestCase):
    def sleeper(self):
        proc = subprocess.Popen([SLEEP, "30"], start_new_session=True)
        self.addCleanup(terminate, proc)
        return proc, process_start(proc.pid)

    def test_matching_identity_terminates_the_group(self):
        proc, start = self.sleeper()
        result = run_reaper(proc.pid, start)
        self.assertEqual(result.returncode, 0, result.stderr)
        proc.wait(timeout=2)
        self.assertNotEqual(proc.returncode, 0)

    def test_mismatched_identity_does_not_signal(self):
        proc, start = self.sleeper()
        result = run_reaper(proc.pid, start + 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        time.sleep(0.3)
        self.assertIsNone(proc.poll())

    def test_missing_identity_is_refused(self):
        proc, _start = self.sleeper()
        result = run_reaper(proc.pid)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"--leader-start", result.stderr)
        time.sleep(0.3)
        self.assertIsNone(proc.poll())


class SupervisorIdentityTests(unittest.TestCase):
    def start_supervised(self):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", SUPERVISOR,
             "--deadline-ms", "30000", "--", SLEEP, "30"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        self.addCleanup(terminate, proc)
        token = "a" * 32
        proc.stdin.write(token + "\n")
        proc.stdin.flush()
        ready = select.select([proc.stdout], [], [], 2)[0]
        self.assertTrue(ready, "supervisor did not announce the leader")
        line = proc.stdout.readline()
        self.assertTrue(line.startswith(token + " "), line)
        event = json.loads(line.split(" ", 1)[1])
        self.assertEqual(event["ev"], "leader")
        self.addCleanup(run_reaper, event["pgid"], event["start"])
        proc.stdin.write("go\n")
        proc.stdin.flush()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                with open(f"/proc/{event['pid']}/comm", encoding="utf-8") as handle:
                    if handle.read().strip() == "sleep":
                        return proc, event
            except OSError:
                pass
            time.sleep(0.02)
        self.fail("the supervised child did not exec")

    def test_supervisor_reports_the_leader_identity(self):
        _proc, event = self.start_supervised()
        self.assertGreater(event["start"], 0)
        self.assertEqual(event["pgid"], event["pid"])

    def test_reported_identity_kills_after_supervisor_loss(self):
        proc, event = self.start_supervised()
        proc.kill()
        proc.wait()
        result = run_reaper(event["pgid"], event["start"])
        self.assertEqual(result.returncode, 0, result.stderr)
        deadline = time.monotonic() + 2
        while alive(event["pid"]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(alive(event["pid"]))

    def test_mismatched_identity_does_not_signal_the_supervised_group(self):
        proc, event = self.start_supervised()
        proc.kill()
        proc.wait()
        result = run_reaper(event["pgid"], event["start"] + 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        time.sleep(0.3)
        self.assertTrue(alive(event["pid"]))


if __name__ == "__main__":
    unittest.main()
