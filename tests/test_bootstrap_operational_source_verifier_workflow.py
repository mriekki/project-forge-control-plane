from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/bootstrap-operational-source-verify.yml").read_text(encoding="utf-8")
STEPS = re.split(r"(?m)^      - name: ", WORKFLOW)[1:]
SECRETS = {
    "PROTECTED_OPERATIONAL_BINDINGS": "fixture-binding",
    "APP_CLIENT_ID": "fixture-client",
    "APP_PRIVATE_KEY": "fixture-key",
}
MAIN = "a" * 40
REVISION = "b" * 40
DESCRIPTOR = json.dumps({"generation": {
    "bootstrap": {"revision": REVISION, "protocolVersion": 12, "catalogVersion": 14},
    "package": "@mriekki/project-forge", "packageVersion": "4.57.0",
}})
SUCCESS = "BOOTSTRAP_OPERATIONAL_SOURCE_VERIFIED"


class OperationalSourceVerifierWorkflowTests(unittest.TestCase):
    def simulate(self, *, failure="", **overrides):
        # Run the actual shell steps, with fixture Git/HTTP/App boundaries and no ambient credentials.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, runner, bin_dir = (root / name for name in ("checkout", "runner", "bin"))
            tools = workspace / "tools"
            tools.mkdir(parents=True)
            runner.mkdir()
            bin_dir.mkdir()
            (bin_dir / "python").symlink_to(sys.executable)
            (root / "live-main").write_text(MAIN)
            (root / "live-descriptor").write_text(DESCRIPTOR)
            git = bin_dir / "git"
            git.write_text(textwrap.dedent("""\
                #!/bin/bash
                set -euo pipefail
                case "$1" in
                  rev-parse) printf '%s\\n' "$CHECKOUT_SHA" ;;
                  ls-remote) printf '%s\\trefs/heads/main\\n' "$(cat "$FIXTURE/live-main")" ;;
                  *) exit 2 ;;
                esac
                """))
            git.chmod(0o755)
            (tools / "bootstrap_binding_preview.py").write_text(textwrap.dedent("""\
                import os
                from pathlib import Path
                def fetch(url):
                    assert url == "https://raw.githubusercontent.com/mriekki/project-forge-platform/main/chatgpt/current.json"
                    assert not {"APP_CLIENT_ID", "APP_PRIVATE_KEY", "PROTECTED_OPERATIONAL_BINDINGS"} & os.environ.keys()
                    return (Path(os.environ["FIXTURE"]) / "live-descriptor").read_bytes()
                """))
            (tools / "public_contract.py").symlink_to(ROOT / "tools/public_contract.py")
            (tools / "project_forge_contract.py").write_text(textwrap.dedent(f"""\
                import os, runpy, sys
                from pathlib import Path
                assert not {set(SECRETS)!r} & os.environ.keys()
                with (Path(os.environ["FIXTURE"]) / "trace").open("a") as log:
                    print(sys.argv[1], file=log)
                runpy.run_path({str(ROOT / "tools/project_forge_contract.py")!r}, run_name="__main__")
                """))
            (tools / "bootstrap_operational_source.py").write_text(textwrap.dedent(f"""\
                import os, sys
                from pathlib import Path
                mode = sys.argv[1]
                root = Path(os.environ["FIXTURE"])
                failure = os.environ["FAILURE"]
                with (root / "trace").open("a") as log:
                    print(mode, file=log)
                assert sys.argv[2:6] == ["--scratch", str(Path.cwd()), "--output", "bootstrap"]
                assert Path.cwd().parent == Path(os.environ["RUNNER_TEMP"])
                snapshot = Path("pf-bootstrap-operational-descriptor.json")
                if mode == "materialize":
                    assert all(os.environ[key] == value for key, value in {SECRETS!r}.items())
                    assert os.environ["PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED"] == "true"
                    Path("pf-bootstrap-operational-source.json").write_text("private witness")
                    if failure == mode:
                        sys.exit("private fixture detail")
                    snapshot.write_bytes((root / "live-descriptor").read_bytes())
                    if failure == "snapshot":
                        snapshot.write_text("unexpected descriptor")
                    catalog = Path("bootstrap/catalog/CATALOG.json")
                    catalog.parent.mkdir(parents=True)
                    catalog.write_text('{{"protocol": {{"version": 12}}, "catalogVersion": ' +
                                       ('"private fixture detail"' if failure == "catalog" else '14') + '}}')
                elif mode == "verify":
                    assert not {set(SECRETS)!r} & os.environ.keys()
                    assert sys.argv[6:] == ["--revision", {REVISION!r}]
                    if failure == mode:
                        sys.exit("private fixture detail")
                    if failure == "late-main":
                        (root / "live-main").write_text("0" * 40)
                    if failure == "late-descriptor":
                        (root / "live-descriptor").write_text("changed descriptor")
                else:
                    sys.exit(2)
                """))

            env = {
                "PATH": str(bin_dir) + os.pathsep + os.defpath,
                "GITHUB_REPOSITORY": "mriekki/project-forge-control-plane",
                "GITHUB_REPOSITORY_OWNER": "mriekki",
                "GITHUB_ACTOR": "mriekki", "GITHUB_TRIGGERING_ACTOR": "mriekki",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
                "GITHUB_SHA": MAIN, "CHECKOUT_SHA": MAIN, "GITHUB_WORKSPACE": str(workspace),
                "RUNNER_TEMP": str(runner), "PYTHONDONTWRITEBYTECODE": "1",
                "EXPECTED_DESCRIPTOR_SHA256": hashlib.sha256(DESCRIPTOR.encode()).hexdigest(),
                "FIXTURE": str(root), "FAILURE": failure,
            }
            selector = overrides.pop("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED", "true")
            protected = {key: overrides.pop(key, value) for key, value in SECRETS.items()}
            env.update(overrides)
            if failure == "resolve":
                (root / "live-descriptor").write_text("{}")
                env["EXPECTED_DESCRIPTOR_SHA256"] = hashlib.sha256(b"{}").hexdigest()
            if failure == "early-main":
                (root / "live-main").write_text("0" * 40)

            scratch, outputs, diagnostics, status = "", {}, [], 0
            for step in STEPS:
                name = step.splitlines()[0]
                if match := re.search(r"(?ms)^        run: \|\n(.*)", step):
                    script = textwrap.dedent(match[1])
                elif match := re.search(r"(?m)^        run: (.+)$", step):
                    script = match[1]
                else:
                    self.assertIn("\n        uses: actions/", step)
                    continue
                cleanup = "always() && steps.scratch.outputs.path != ''" in step
                if (cleanup and not scratch) or (status and not cleanup):
                    continue
                output = root / "output"
                output.write_text("")
                step_env = {**env, "GITHUB_OUTPUT": str(output)}
                if "vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED" in step:
                    step_env["PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED"] = selector
                step_env.update({key: value for key, value in protected.items() if f"\n          {key}:" in step})
                pins = re.findall(r"(?m)^          (BOOTSTRAP_\w+): \$\{\{ steps.pins.outputs\.(\w+) }}", step)
                step_env.update({key: outputs[value] for key, value in pins})
                if cleanup:
                    step_env["SCRATCH"] = scratch
                result = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
                                        cwd=scratch if "working-directory:" in step else workspace,
                                        env=step_env, capture_output=True, text=True, check=False)
                status = status or result.returncode
                diagnostics.append(result.stdout + result.stderr)
                outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                if name == "Allocate private runner scratch":
                    scratch = outputs.get("path", "")
            self.assertFalse(list(runner.iterdir()), "Materialization or witness survived verifier cleanup")
            trace = root / "trace"
            return status, "".join(diagnostics), trace.read_text().splitlines() if trace.exists() else []

    def test_verified_source_only_success_requires_all_four_commands_in_order(self):
        status, diagnostics, trace = self.simulate()
        self.assertEqual(status, 0, diagnostics)
        self.assertIn(SUCCESS, diagnostics)
        self.assertEqual(trace, ["materialize", "resolve-bootstrap", "verify", "verify-bootstrap"])

    def test_invalid_dispatch_context_or_digest_stops_before_app_access(self):
        for variable, value in (
            ("GITHUB_REPOSITORY", "other/project-forge-control-plane"),
            ("GITHUB_ACTOR", "other"), ("GITHUB_TRIGGERING_ACTOR", "other"),
            ("GITHUB_TRIGGERING_ACTOR", ""), ("GITHUB_REF", "refs/heads/work/test"),
            ("GITHUB_EVENT_NAME", "push"), ("EXPECTED_DESCRIPTOR_SHA256", ""),
            ("EXPECTED_DESCRIPTOR_SHA256", "A" * 64), ("EXPECTED_DESCRIPTOR_SHA256", "not-a-digest"),
            ("EXPECTED_DESCRIPTOR_SHA256", "0" * 64), ("CHECKOUT_SHA", "c" * 40),
            ("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED", ""), ("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED", "false"),
            *((key, "") for key in SECRETS),
        ):
            with self.subTest(variable=variable, value=value):
                status, diagnostics, trace = self.simulate(**{variable: value})
                self.assertNotEqual(status, 0, diagnostics)
                self.assertNotIn(SUCCESS, diagnostics)
                self.assertEqual(trace, [])

    def test_drift_and_command_errors_propagate_without_success_or_private_diagnostics(self):
        commands = ["materialize", "resolve-bootstrap", "verify", "verify-bootstrap"]
        for failure, count in (("early-main", 0), ("materialize", 1), ("snapshot", 1),
                               ("resolve", 2), ("verify", 3), ("catalog", 4),
                               ("late-main", 4), ("late-descriptor", 4)):
            with self.subTest(failure=failure):
                status, diagnostics, trace = self.simulate(failure=failure)
                self.assertNotEqual(status, 0, diagnostics)
                self.assertNotIn(SUCCESS, diagnostics)
                self.assertNotIn("private fixture detail", diagnostics)
                self.assertEqual(trace, commands[:count])

    def test_workflow_cannot_reach_target_or_publish_private_artifacts(self):
        header = WORKFLOW.split("\njobs:", 1)[0]
        self.assertRegex(header, r"(?m)^on:\n  workflow_dispatch:\n")
        self.assertEqual(re.findall(r"(?m)^  ([\w-]+):", header), ["workflow_dispatch", "contents"])
        self.assertIn("permissions:\n  contents: read\n", header)
        self.assertNotIn("continue-on-error:", WORKFLOW)
        self.assertEqual(re.findall(r"uses: ([^@]+)@", WORKFLOW), ["actions/checkout", "actions/setup-python"])
        self.assertNotRegex(WORKFLOW, r"\b(?:target-token|bootstrap/tools/|git push|npm publish|upload-artifact)\b")
        for step in STEPS:
            refs = re.findall(r"\b(?:secrets\.\w+|vars\.APP_CLIENT_ID)\b", step)
            self.assertEqual(refs, [
                "secrets.BOOTSTRAP_OPERATIONAL_SOURCE_BINDING", "vars.APP_CLIENT_ID", "secrets.APP_PRIVATE_KEY",
            ] if step.startswith("Materialize with the source-only Builder App\n") else [])


if __name__ == "__main__":
    unittest.main()
