"""Run a session: start the proxy, run the container, clean up."""

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time

from .options import Error
from .plan import Plan

# Hidden first argument: the detached session child reads its plan from stdin.
RUN_SESSION_FLAG = "--cs-_run-session"


def _is_socket(path):
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def _exit_status(rc):
    # Report "killed by signal N" as 128+N, like a shell does.
    return 128 - rc if rc < 0 else rc


def _run_container(cmd, detached):
    try:
        child = subprocess.Popen(cmd)
    except OSError as e:
        sys.stderr.write("code-secure: cannot run %s: %s\n" % (cmd[0], e))
        return 127

    def forward(signum, frame):
        try:
            child.send_signal(signum)
        except OSError:
            pass

    # Ctrl-C reaches the container through the terminal's process group;
    # we just keep waiting for it. Termination requests are passed on.
    previous = {signal.SIGINT: signal.signal(signal.SIGINT, signal.SIG_IGN),
                signal.SIGTERM: signal.signal(signal.SIGTERM, forward)}
    if not detached:
        previous[signal.SIGHUP] = signal.signal(signal.SIGHUP, forward)
    try:
        return _exit_status(child.wait())
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_session(plan, detached=False):
    """Start the proxy (filtered mode), run the container, clean up.

    Returns the container's exit status.
    """
    proxy = None
    try:
        if plan.proxy_cmd:
            with open(plan.proxy_log, "ab") as log:
                # Own session: Ctrl-C in a --cs-shell must not stop the proxy.
                # It exits by itself when this process is gone (--parent).
                proxy = subprocess.Popen(
                    plan.proxy_cmd + ["--parent", str(os.getpid())],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
            sock = os.path.join(plan.rt, "proxy.sock")
            for _ in range(50):
                if _is_socket(sock) or proxy.poll() is not None:
                    break
                time.sleep(0.1)
            if not _is_socket(sock):
                sys.stderr.write("code-secure: proxy did not start, see %s\n" % plan.proxy_log)
                return 1
        return _run_container(plan.apptainer_cmd, detached)
    finally:
        if proxy is not None and proxy.poll() is None:
            proxy.terminate()
            try:
                proxy.wait(5)
            except subprocess.TimeoutExpired:
                proxy.kill()
        if plan.rt:
            shutil.rmtree(plan.rt, ignore_errors=True)


def spawn_detached(plan, entry):
    """Run the session in a new background process that outlives the terminal.

    The launcher is started again with RUN_SESSION_FLAG instead of fork(),
    so the child starts clean (no GUI toolkit state from a dialog).
    """
    try:
        with open(plan.session_log, "wb") as log:
            child = subprocess.Popen(
                [sys.executable, entry, RUN_SESSION_FLAG],
                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True)
        child.stdin.write(json.dumps(plan.to_dict()).encode())
        child.stdin.close()
    except OSError as e:
        raise Error("cannot start the session: %s" % e)


def run_detached_child():
    """Entry point of the process started by spawn_detached()."""
    plan = Plan.from_dict(json.loads(sys.stdin.buffer.read().decode()))
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)    # inherited by proxy and container
    return run_session(plan, detached=True)
