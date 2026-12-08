import os
import pprint
import subprocess
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import TypeAdapter, ValidationError

from .contracts import LeadObservation, ScraperConfig
from .templates import PreparationError, Template, config_line, source_host

OBSERVATIONS = TypeAdapter(list[LeadObservation])
SMOKE_RUNNER = """
import contextlib
import inspect
import json
import os
import runpy
import sys

def block_io(event, args):
    if event.startswith(("socket.", "subprocess.", "ctypes.")) or event in {
        "os.system", "os.posix_spawn", "os.exec", "os.spawn", "os.startfile",
    }:
        raise RuntimeError("Live network and child processes are disabled in fixture validation")

sys.path.insert(0, sys.argv[2])
sys.addaudithook(block_io)
with open(os.devnull, "w", encoding="utf-8") as sink:
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        module = runpy.run_path(sys.argv[1])
        config = module["LEADGEN_CONFIG"]
        inspect.signature(module["scrape"]).bind(config)
        findings = module["leadgen_smoke"](config)

if not isinstance(findings, list) or not 1 <= len(findings) <= config["max_leads_per_run"]:
    raise ValueError("The fixture must return at least one result within the campaign limit")
data = json.dumps(findings, ensure_ascii=True, allow_nan=False)
if len(data) > 262144:
    raise ValueError("Fixture output is too large")
print(data)
"""


@dataclass(frozen=True)
class PreparedArtifact:
    config: ScraperConfig
    template_revision: str
    script: str
    script_sha256: str
    smoke_observation_count: int

    @property
    def reference(self) -> str:
        return f"scraper:{self.config.campaign_id}:{self.config.plan_version}:{self.script_sha256}"


def prepare_artifact(template: Template, config: ScraperConfig, *, smoke_timeout: float = 8.0) -> PreparedArtifact:
    lines = template.source.splitlines()
    lines[config_line(template.source)] = "LEADGEN_CONFIG = " + pprint.pformat(
        config.model_dump(mode="json"), width=100, sort_dicts=True,
    )
    script = "\n".join(lines) + "\n"
    try:
        compile(script, "campaign_scraper.py", "exec")
    except (SyntaxError, ValueError):
        raise PreparationError("campaign_syntax") from None

    with TemporaryDirectory(prefix="leadgen-smoke-") as directory:
        script_path = Path(directory) / "campaign_scraper.py"
        script_path.write_text(script, encoding="utf-8", newline="\n")
        environment = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
        environment.update({"TEMP": directory, "TMP": directory, "TMPDIR": directory})
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-B", "-c", SMOKE_RUNNER, str(script_path),
                 str(Path(__file__).resolve().parents[2])],
                cwd=directory, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=smoke_timeout, check=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired:
            raise PreparationError("smoke_timeout") from None
        except (OSError, subprocess.CalledProcessError):
            raise PreparationError("smoke_execution") from None

    try:
        observations = OBSERVATIONS.validate_json(completed.stdout)
    except ValidationError:
        raise PreparationError("smoke_invalid_observations") from None
    scope = set(config.allowed_hosts)
    for observation in observations:
        if source_host(observation.source_url) not in scope:
            raise PreparationError("smoke_source_scope")
    return PreparedArtifact(
        config=config, template_revision=template.revision, script=script,
        script_sha256=sha256(script.encode("utf-8")).hexdigest(),
        smoke_observation_count=len(observations),
    )
