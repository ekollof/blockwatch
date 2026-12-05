"""Behavioral checks for the detached Run reaper's run identity."""

import json
import importlib.util
import os
import select
import shutil
import signal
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


def run_reaper(pgid, leader_start=None, run_id=None, grace_ms="100"):
    command = [sys.executable, "-I", "-S", "-B", SUPERVISOR,
               "--kill-group", str(pgid), "--grace-ms", grace_ms]
    if leader_start is not None:
        command.extend(["--leader-start", str(leader_start)])
    if run_id is not None:
        command.extend(["--run-id", run_id])
    return subprocess.run(command, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=5)


def reaper_state(result):
    return json.loads(result.stdout)["state"]


def kill_pid(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

def load_supervisor_module():
    spec = importlib.util.spec_from_file_location("blockwatch_run_supervisor", SUPERVISOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReaperIdentityTests(unittest.TestCase):
    def sleeper(self, run_id):
        environment = dict(os.environ)
        environment["OMAKIT_RUN_ID"] = run_id
        proc = subprocess.Popen([SLEEP, "30"], start_new_session=True,
                                env=environment)
        self.addCleanup(terminate, proc)
        return proc, process_start(proc.pid)

    def test_matching_identity_terminates_the_group(self):
        run_id = os.urandom(16).hex()
        proc, start = self.sleeper(run_id)
        result = run_reaper(proc.pid, start, run_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "done")
        proc.wait(timeout=2)
        self.assertNotEqual(proc.returncode, 0)

    def test_wrong_leader_start_does_not_signal(self):
        run_id = os.urandom(16).hex()
        proc, start = self.sleeper(run_id)
        result = run_reaper(proc.pid, start + 1, run_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "skipped")
        time.sleep(0.3)
        self.assertIsNone(proc.poll())

    def test_known_leader_is_covered_before_exec(self):
        # A released child waiting to exec has no run id in /proc yet; the
        # leader start time is the only identity available.
        proc = subprocess.Popen([SLEEP, "30"], start_new_session=True)
        self.addCleanup(terminate, proc)
        start = process_start(proc.pid)
        result = run_reaper(proc.pid, start, os.urandom(16).hex())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "done")
        proc.wait(timeout=2)
        self.assertNotEqual(proc.returncode, 0)

    def test_missing_leader_start_is_refused(self):
        run_id = os.urandom(16).hex()
        proc, _start = self.sleeper(run_id)
        result = run_reaper(proc.pid, run_id=run_id)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(reaper_state(result), "error")
        time.sleep(0.3)
        self.assertIsNone(proc.poll())

    def test_missing_run_id_is_refused(self):
        proc, start = self.sleeper(os.urandom(16).hex())
        result = run_reaper(proc.pid, start)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(reaper_state(result), "error")
        time.sleep(0.3)
        self.assertIsNone(proc.poll())

    def test_reaper_signals_only_run_members(self):
        run_id = os.urandom(16).hex()
        script = (
            "import os, subprocess\n"
            "env = {k: v for k, v in os.environ.items() if k != 'OMAKIT_RUN_ID'}\n"
            "child = subprocess.Popen(['/bin/sleep', '30'], env=env)\n"
            "print(child.pid, flush=True)\n"
            "subprocess.run(['/bin/sleep', '30'])\n"
        )
        environment = dict(os.environ)
        environment["OMAKIT_RUN_ID"] = run_id
        proc = subprocess.Popen([sys.executable, "-c", script], text=True,
                                stdout=subprocess.PIPE, start_new_session=True,
                                env=environment)
        self.addCleanup(terminate, proc)
        ready = select.select([proc.stdout], [], [], 2)[0]
        self.assertTrue(ready, "the group leader did not report its child")
        child_pid = int(proc.stdout.readline())
        self.addCleanup(kill_pid, child_pid)
        start = process_start(proc.pid)
        result = run_reaper(proc.pid, start, run_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "done")
        proc.wait(timeout=2)
        time.sleep(0.3)
        self.assertTrue(alive(child_pid))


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
        self.addCleanup(run_reaper, event["pgid"], event["start"], event["runId"])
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
        self.assertRegex(event["runId"], r"^[0-9a-f]{32}$")

    def test_reported_identity_kills_after_supervisor_loss(self):
        proc, event = self.start_supervised()
        proc.kill()
        proc.wait()
        result = run_reaper(event["pgid"], event["start"], event["runId"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "done")
        deadline = time.monotonic() + 2
        while alive(event["pid"]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(alive(event["pid"]))

    def test_wrong_leader_start_does_not_signal_the_supervised_group(self):
        proc, event = self.start_supervised()
        proc.kill()
        proc.wait()
        result = run_reaper(event["pgid"], event["start"] + 1, event["runId"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reaper_state(result), "skipped")
        time.sleep(0.3)
        self.assertTrue(alive(event["pid"]))


class SupervisorStartTimeTests(unittest.TestCase):
    def test_unverifiable_start_time_fails_before_release(self):
        module = load_supervisor_module()
        events = []
        previous_emit = module.emit
        previous_start_time = module.start_time
        previous_env = os.environ.get(module.RUN_ENV)
        previous_wakeup = signal.set_wakeup_fd(-1)
        previous_term = signal.getsignal(signal.SIGTERM)
        previous_int = signal.getsignal(signal.SIGINT)
        opts = {
            "deadline_ms": 3000, "grace_ms": 100, "keep_bytes": 4096,
            "max_bytes": 8192, "max_lines": 100, "allow_shell_string": False,
            "kill_group": 0, "leader_start": 0, "run_id": "",
        }
        run = module.Supervisor(opts, [SLEEP, "30"])
        try:
            module.emit = lambda event: events.append(event)
            module.start_time = lambda pid: 0
            run.start()
            self.assertEqual(run.state, "ending")
            self.assertEqual(run.reason, "spawn-failed")
            self.assertFalse(any(event.get("ev") == "leader" for event in events))
            deadline = time.monotonic() + 3
            while not run.done() and time.monotonic() < deadline:
                run.step()
            self.assertTrue(run.done(), "the gated child did not exit")
            run.finish()
            result = [event for event in events if event.get("ev") == "result"][-1]
            self.assertEqual(result["state"], "spawn-failed")
            self.assertIn("leader start time unavailable", result["reason"])
        finally:
            module.emit = previous_emit
            module.start_time = previous_start_time
            signal.set_wakeup_fd(previous_wakeup)
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)
            if previous_env is None:
                os.environ.pop(module.RUN_ENV, None)
            else:
                os.environ[module.RUN_ENV] = previous_env
            for fd in (run.wake_r, run.wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass


if __name__ == "__main__":
    unittest.main()
