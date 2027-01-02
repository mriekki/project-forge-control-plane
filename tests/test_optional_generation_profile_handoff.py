import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.check_baseline_handoff import (
    BaselineHandoffError, validate_generated, validate_copied, validate_staged,
)
from tools.check_staged_baselines import StagedBaselineError, validate_staged_baselines
from tools.profile_baselines import FILES, PROFILES

HOUSEHOLD = "greenfield-household-project"
FEEDBACK = "greenfield-household-feedback-project"
LOCAL = "local-docs"
GITHUB = "github-issues"


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def write(root, name, doc):
    (root / name).write_text(json.dumps(doc) + "\n", encoding="utf-8")


class OptionalProfileHandoffTests(unittest.TestCase):
    def fixture(self, profile=FEEDBACK, tracking=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        generated = Path(tmp.name) / "generated"
        generated.mkdir()
        package = {"package": "@mriekki/project-forge", "version": "4.36.0", "profile": profile}
        gen = {"project-forge": package}
        if tracking is not None:
            gen["workItemSource"] = tracking
        ids = PROFILES[profile]
        if "authentication" in ids:
            gen["householdAuth"] = {"mode": "google-invite-only"}
        if "feedback" in ids:
            gen["feedback"] = {"repository": "example/project"}
        write(generated, "PROJECT_BOOTSTRAP.json", {"generation": gen})
        components = {}
        identity = {"consumer": "example", "consumerBaseline": "fixture"}
        for i, component in enumerate(ids, 1):
            metadata = {"revision": str(i) * 40, "distribution": profile}
            if component == "core":
                metadata["version"] = "4.5.1"
            components[component] = metadata
            data = (component + "\n").encode()
            filename = component + ".txt"
            (generated / filename).write_bytes(data)
            write(generated, FILES[component], {"schemaVersion": 2, "component": component,
                **metadata, **identity, "managedPaths": [{"source": filename, "path": filename,
                "sha256": hashlib.sha256(data).hexdigest()}]})
        write(generated, "PROJECT_FORGE_BASELINE.json", {
            "schemaVersion": 2, **package, **identity, "components": components,
            **({"componentVariants": {"core": "existing-github"}} if tracking == GITHUB else {})})
        target = Path(tmp.name) / "target"
        shutil.copytree(generated, target)
        git(target, "init", "-q")
        git(target, "config", "core.autocrlf", "false")
        git(target, "add", "-A")
        return generated, target

    def test_all_profiles_and_tracking_modes_cross_handoff_boundaries(self):
        for profile in PROFILES:
            for tracking in (None, LOCAL, GITHUB):
                with self.subTest(profile=profile, tracking=tracking):
                    generated, target = self.fixture(profile, tracking)
                    kwargs = {"approved_profile": profile, "approved_tracking": tracking or LOCAL}
                    validate_generated(generated, **kwargs)
                    validate_copied(generated, target, **kwargs)
                    validate_staged(generated, target, **kwargs)
                    self.assertEqual(validate_staged_baselines(target, **kwargs), len(PROFILES[profile]))

    def test_default_legacy_validators_do_not_enable_optional_profiles(self):
        generated, target = self.fixture()
        with self.assertRaises(BaselineHandoffError):
            validate_generated(generated)
        with self.assertRaises(StagedBaselineError):
            validate_staged_baselines(target)
        with self.assertRaisesRegex(BaselineHandoffError, "Manifest package/profile differs"):
            validate_generated(generated, approved_profile=HOUSEHOLD, approved_tracking=LOCAL)
        with self.assertRaisesRegex(BaselineHandoffError, "Unsupported independently selected generation profile"):
            validate_generated(generated, approved_profile="greenfield-release-notes-project", approved_tracking=LOCAL)

    def test_explicit_selection_requires_both_supported_selectors(self):
        generated, target = self.fixture()
        for selection in ({"approved_profile": FEEDBACK}, {"approved_tracking": LOCAL},
                          {"approved_profile": FEEDBACK, "approved_tracking": "unknown"}):
            with self.subTest(selection=selection):
                with self.assertRaisesRegex(BaselineHandoffError, "Unsupported independently selected"):
                    validate_generated(generated, **selection)
                with self.assertRaisesRegex(StagedBaselineError, "Unsupported independently selected"):
                    validate_staged_baselines(target, **selection)

    def test_valid_tracking_and_variant_pair_still_requires_seed_approval(self):
        generated, target = self.fixture(FEEDBACK, GITHUB)
        with self.assertRaisesRegex(BaselineHandoffError, "Manifest tracking differs"):
            validate_generated(generated, approved_profile=FEEDBACK, approved_tracking=LOCAL)
        with self.assertRaisesRegex(StagedBaselineError, "Manifest tracking differs"):
            validate_staged_baselines(target, approved_profile=FEEDBACK, approved_tracking=LOCAL)

    def test_unsupported_explicit_tracking_is_not_defaulted(self):
        for tracking in (None, "", "unknown", [], False):
            generated, _ = self.fixture()
            name = "PROJECT_BOOTSTRAP.json"
            manifest = json.loads((generated / name).read_bytes())
            manifest["generation"]["workItemSource"] = tracking
            write(generated, name, manifest)
            with self.subTest(tracking=tracking), self.assertRaisesRegex(
                BaselineHandoffError, "Unsupported work-item tracking selection"
            ):
                validate_generated(generated, approved_profile=FEEDBACK, approved_tracking=LOCAL)

    def test_only_exact_tracking_variants_are_admitted(self):
        for tracking, variants in (
            (LOCAL, {"core": "existing-github"}),
            (GITHUB, None),
            (GITHUB, {}),
            (GITHUB, {"core": "unknown"}),
            (GITHUB, {"core": "existing-github", "feedback": "extra"}),
        ):
            generated, target = self.fixture(FEEDBACK, tracking)
            name = "PROJECT_FORGE_BASELINE.json"
            baseline = json.loads((generated / name).read_bytes())
            if variants is None:
                del baseline["componentVariants"]
            else:
                baseline["componentVariants"] = variants
            write(target, name, baseline)
            git(target, "add", name)
            selection = {"approved_profile": FEEDBACK, "approved_tracking": tracking}
            with self.subTest(tracking=tracking, variants=variants):
                with self.assertRaisesRegex(BaselineHandoffError, "Unapproved generation component variants"):
                    validate_copied(generated, target, **selection)
                with self.assertRaisesRegex(StagedBaselineError, "Unapproved generation component variants"):
                    validate_staged_baselines(target, **selection)

    def test_staged_manifest_drift_is_detected_with_clean_worktree(self):
        generated, target = self.fixture(FEEDBACK, GITHUB)
        name = "PROJECT_BOOTSTRAP.json"
        manifest = json.loads((generated / name).read_bytes())
        manifest["generation"]["workItemSource"] = LOCAL
        write(target, name, manifest)
        git(target, "add", name)
        shutil.copy2(generated / name, target / name)
        selection = {"approved_profile": FEEDBACK, "approved_tracking": GITHUB}
        with self.assertRaisesRegex(BaselineHandoffError, "baseline bytes changed: PROJECT_BOOTSTRAP.json"):
            validate_staged(generated, target, **selection)
        with self.assertRaisesRegex(StagedBaselineError, "Manifest tracking differs"):
            validate_staged_baselines(target, **selection)

    def test_wrong_optional_metadata_missing_or_extra_baseline_refused(self):
        for scenario in ("missing", "extra", "revision", "collision", "unapproved capability"):
            generated, target = self.fixture()
            if scenario == "missing":
                (generated / FILES["feedback"]).unlink()
            elif scenario == "extra":
                (generated / FILES["release-notes"]).write_text("{}")
            elif scenario == "unapproved capability":
                p = generated / "PROJECT_BOOTSTRAP.json"
                doc = json.loads(p.read_bytes())
                doc["generation"].pop("householdAuth")
                write(generated, p.name, doc)
            else:
                p = generated / FILES["feedback"]
                doc = json.loads(p.read_bytes())
                if scenario == "revision":
                    doc["revision"] = "0" * 40
                else:
                    doc["managedPaths"] = json.loads((generated / FILES["authentication"]).read_bytes())["managedPaths"]
                write(generated, p.name, doc)
            with self.subTest(scenario=scenario), self.assertRaises(BaselineHandoffError):
                validate_generated(generated, approved_profile=FEEDBACK, approved_tracking=LOCAL)

    def test_copy_and_index_reject_optional_baseline_byte_mutation(self):
        generated, target = self.fixture()
        p = target / FILES["feedback"]
        p.write_bytes(p.read_bytes() + b"\n")
        with self.assertRaisesRegex(BaselineHandoffError, "baseline bytes changed"):
            validate_copied(generated, target, approved_profile=FEEDBACK, approved_tracking=LOCAL)
        git(target, "add", "-A")
        shutil.copy2(generated / p.name, p)
        with self.assertRaisesRegex(BaselineHandoffError, "baseline bytes changed"):
            validate_staged(generated, target, approved_profile=FEEDBACK, approved_tracking=LOCAL)

    def test_managed_file_mutation_rejected_at_copy_and_index(self):
        generated, target = self.fixture()
        p = target / "authentication.txt"
        p.write_bytes(b"changed")
        with self.assertRaisesRegex(BaselineHandoffError, "Managed file bytes differ"):
            validate_copied(generated, target, approved_profile=FEEDBACK, approved_tracking=LOCAL)
        git(target, "add", "-A")
        shutil.copy2(generated / p.name, p)
        with self.assertRaisesRegex(StagedBaselineError, "Managed file bytes differ"):
            validate_staged_baselines(target, approved_profile=FEEDBACK, approved_tracking=LOCAL)

    def test_workflow_binds_all_handoff_checks_to_reviewed_profile_and_approved_seed_tracking(self):
        path = Path(__file__).resolve().parents[1] / ".github/workflows/generate-project.yml"
        workflow = path.read_text()
        self.assertLess(workflow.index("Select independently reviewed generation profile"),
                        workflow.index("Validate private approved manifest"))
        self.assertIn("APPROVED_PROFILE: ${{ steps.profile-policy.outputs.profile }}", workflow)
        self.assertIn('--approved-generation-profile "$APPROVED_PROFILE"', workflow)
        validate = workflow.split("- name: Validate private approved manifest", 1)[1].split("- name:", 1)[0]
        self.assertLess(validate.index("validate-manifest"), validate.index("tracking = resolve_tracking"))
        self.assertIn("Path('target/PROJECT_BOOTSTRAP.json')", validate)
        self.assertIn("approved_tracking={tracking}", validate)
        for step, checks in (
            ("Validate generated workspace", ("check_baseline_handoff.py generated",)),
            ("Publish generated baseline", ("check_baseline_handoff.py copied",
                                            "check_baseline_handoff.py staged", "check_staged_baselines.py --root")),
        ):
            block = workflow.split(f"- name: {step}", 1)[1].split("- name:", 1)[0]
            self.assertIn("APPROVED_PROFILE: ${{ steps.profile-policy.outputs.profile }}", block)
            self.assertIn("APPROVED_TRACKING: ${{ steps.manifest.outputs.approved_tracking }}", block)
            self.assertNotIn("greenfield-project", block)
            self.assertIn('profile_args=(--approved-profile "$APPROVED_PROFILE" --approved-tracking "$APPROVED_TRACKING")', block)
            for command in checks:
                line = next(line for line in block.splitlines() if command in line)
                self.assertIn('"${profile_args[@]}"', line)


    def test_failed_generation_report_preserves_request_and_safe_resume_guidance(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/generate-project.yml").read_text()
        report = workflow.split("      - name: Report failed generation\n", 1)[1]
        for marker in (
            "if: failure()",
            'gh issue comment "$ISSUE_NUMBER" --repo "$GITHUB_REPOSITORY"',
            "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID",
            "$GITHUB_RUN_ATTEMPT",
            "Keep this request as the coordination record",
            "live target, approved seed/manifest and current supported stable package/profile read-only",
            "A failed run may have written the target",
            "Do not duplicate active requests or blindly rerun stale inputs",
            "https://github.com/mriekki/project-forge-platform/issues",
            "search existing open and closed requests",
            "obtain explicit submission approval",
            "Do not copy private Project details, source, raw logs, credentials or secrets",
            "No local workspace or private platform repository access is required",
            "current supported generation trigger and authorization",
            "obtain approval and link the terminal original",
            "Do not silently change the manifest or restart discovery",
        ):
            self.assertIn(marker, report)
        self.assertEqual(report.count("gh issue comment"), 1)
        for forbidden in ("gh issue create", "gh issue close", "gh run rerun", "gh workflow run",
                          "steps.", "github.event.issue.body", "mriekki/project-forge-source"):
            self.assertNotIn(forbidden, report)


if __name__ == "__main__":
    unittest.main()
