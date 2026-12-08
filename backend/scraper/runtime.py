import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from ..coding.contracts import ScraperArtifact

OUTPUT_LIMIT = 8 * 1024 * 1024
PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = """
import asyncio
import contextlib
import inspect
import json
import os
import runpy
import sys

sys.path.insert(0, sys.argv[3])
with open(sys.argv[2], encoding="utf-8") as config_file:
    expected = json.load(config_file)
with open(os.devnull, "w", encoding="utf-8") as sink:
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        module = runpy.run_path(sys.argv[1])
        if module["LEADGEN_CONFIG"] != expected:
            raise ValueError("Saved script configuration does not match the artifact")
        result = module["scrape"](expected)
        if inspect.isawaitable(result):
            result = asyncio.run(result)

encoded = json.dumps(result, ensure_ascii=True, allow_nan=False)
if len(encoded) > int(sys.argv[4]):
    raise ValueError("Scraper output too large")
print(encoded, end="")
"""


class ExecutionError(Exception):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class ScraperRuntime:
    def __init__(self, *, timeout: int = 180, heartbeat_seconds: float = 20) -> None:
        if timeout < 1 or heartbeat_seconds <= 0:
            raise ValueError("Scraper deadline and heartbeat interval must be positive")
        self.timeout = timeout
        self.heartbeat_seconds = heartbeat_seconds

    def execute(self, artifact: ScraperArtifact, heartbeat: Callable[[], None]):
        with TemporaryDirectory(prefix="leadgen-run-", ignore_cleanup_errors=True) as workspace:
            directory = Path(workspace)
            script = directory / "scraper.py"
            config = directory / "config.json"
            script.write_text(artifact.script, encoding="utf-8", newline="\n")
            config.write_text(artifact.config.model_dump_json(), encoding="utf-8")
            env = self._environment(directory)
            with (directory / "output.json").open("w+b") as output:
                heartbeat()
                try:
                    process = subprocess.Popen(
                        [sys.executable, "-I", "-B", "-c", RUNNER, str(script), str(config),
                         str(PROJECT_ROOT), str(OUTPUT_LIMIT)],
                        cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=output,
                        stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                except OSError:
                    raise ExecutionError("scraper_start_failed", retryable=True) from None

                try:
                    self._wait(process, heartbeat)
                finally:
                    if process.poll() is None:
                        self._stop(process)
                if process.returncode != 0:
                    raise ExecutionError("scraper_process_failed")
                output.seek(0)
                data = output.read(OUTPUT_LIMIT + 1)
                if len(data) > OUTPUT_LIMIT:
                    raise ExecutionError("scraper_output_limit")
                try:
                    return json.loads(data)
                except (ValueError, RecursionError):
                    raise ExecutionError("invalid_scraper_output") from None

    def _wait(self, process, heartbeat):
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExecutionError("scraper_timeout", retryable=True)
            try:
                process.wait(timeout=min(remaining, self.heartbeat_seconds))
                return
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    raise ExecutionError("scraper_timeout", retryable=True) from None
                heartbeat()

    @staticmethod
    def _environment(directory: Path) -> dict[str, str]:
        names = (
            "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "PROCESSOR_ARCHITECTURE",
            "USERNAME", "USERDOMAIN", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
            "PLAYWRIGHT_BROWSERS_PATH", "LEADGEN_PLAYWRIGHT_CHANNEL",
            "LEADGEN_SELENIUM_DRIVER", "LEADGEN_SELENIUM_BROWSER",
        )
        env = {name: os.environ[name] for name in names if name in os.environ}
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(PROJECT_ROOT / ".runtime" / "browsers"))
        for name in ("LEADGEN_SELENIUM_DRIVER", "LEADGEN_SELENIUM_BROWSER", "PLAYWRIGHT_BROWSERS_PATH"):
            if name in env and env[name] != "0":
                env[name] = str(Path(env[name]).resolve())
        home = directory / "home"
        local = home / "local"
        roaming = home / "roaming"
        local.mkdir(parents=True)
        roaming.mkdir()
        env.update({
            "TEMP": str(directory), "TMP": str(directory), "TMPDIR": str(directory),
            "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(roaming), "LOCALAPPDATA": str(local),
        })
        if os.name == "nt":
            system_root = Path(env.get("SYSTEMROOT", "C:/Windows"))
            env["PATH"] = os.pathsep.join((str(system_root / "System32"), str(system_root)))
        return env

    @staticmethod
    def _stop(process) -> None:
        try:
            if os.name == "nt":
                taskkill = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "taskkill.exe"
                subprocess.run(
                    [str(taskkill), "/T", "/F", "/PID", str(process.pid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=8, check=False,
                )
            else:
                import signal

                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
