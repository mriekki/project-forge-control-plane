import copy
import json
from pathlib import Path
import tempfile
import unittest

from tools.optional_generation_policy import PolicyError, load, select

ROOT = Path(__file__).resolve().parents[1]
STANDARD = "greenfield-project"
AUTH = "greenfield-household-project"
FEEDBACK = "greenfield-household-feedback-project"
QUALIFIED_RELEASES = (
    ("ccffdc6ea46d14f1d0fd32483ad80be5c5499d4a", "4.36.3"),
    ("ccffdc6ea46d14f1d0fd32483ad80be5c5499d4a", "4.36.4"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.36.4"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.36.6"),
)


class OptionalGenerationPolicyTests(unittest.TestCase):
    def fixture(self, profile=FEEDBACK):
        approval = {"targetRepository": "builder-example/disposable-project",
                    "bootstrapRevision": "a" * 40, "packageVersion": "4.36.3",
                    "profile": profile}
        policy = {"schemaVersion": 1, "approvals": [approval]}
        manifest = {"schemaVersion": 2, "state": "approved",
                    "project": {"repository": approval["targetRepository"]},
                    "bootstrap": {"commit": approval["bootstrapRevision"]},
                    "generation": {"project-forge": {
                        "package": "@mriekki/project-forge", "version": "4.36.3", "profile": profile}}}
        inputs = dict(revision="a" * 40, stable_version="4.36.3",
                      repository=approval["targetRepository"], author="builder-example")
        return policy, manifest, inputs

    def test_default_policy_does_not_activate_optional_profiles(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        self.assertEqual(policy, {"schemaVersion": 2, "qualifiedProfiles": [
            {"bootstrapRevision": revision,
             "packageVersion": version, "profile": profile}
            for revision, version in QUALIFIED_RELEASES
            for profile in (AUTH, FEEDBACK)
        ]})
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            with self.assertRaises(PolicyError):
                select(policy, manifest, **inputs)
        _, manifest, inputs = self.fixture(STANDARD)
        self.assertEqual(select(policy, manifest, **inputs),
                         {"profile": STANDARD, "package_version": ""})

    def test_general_availability_requires_both_exact_qualification_and_advertisement(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        for revision, version in QUALIFIED_RELEASES:
            for owner in ("builder-one", "builder-two"):
                for profile in (AUTH, FEEDBACK):
                    _, manifest, inputs = self.fixture(profile)
                    repository = owner + "/disposable-project"
                    manifest["project"]["repository"] = repository
                    manifest["bootstrap"]["commit"] = revision
                    manifest["generation"]["project-forge"]["version"] = version
                    inputs.update(repository=repository, author=owner,
                                  revision=revision,
                                  stable_version=version)
                    with self.subTest(revision=revision, version=version, owner=owner, profile=profile):
                        with self.assertRaises(PolicyError):
                            select(policy, manifest, **inputs)
                        self.assertEqual(select(policy, manifest, **inputs,
                                                advertised_profiles=[AUTH, FEEDBACK]),
                                         {"profile": profile, "package_version": version})
                        for changes in ({"author": "another-builder"}, {"repository": owner + "/other"},
                                        {"revision": "b" * 40}, {"stable_version": "4.36.5"}):
                            with self.assertRaises(PolicyError):
                                select(policy, manifest, **{**inputs, **changes},
                                       advertised_profiles=[AUTH, FEEDBACK])
                        with self.assertRaises(PolicyError):
                            select(policy, manifest, **inputs, advertised_profiles=[])
                        other_profile = FEEDBACK if profile == AUTH else AUTH
                        with self.assertRaises(PolicyError):
                            select(policy, manifest, **inputs, advertised_profiles=[other_profile])
                        with self.assertRaises(PolicyError):
                            select(policy, manifest, **inputs, advertised_profiles=[profile, profile])
                        with self.assertRaises(PolicyError):
                            select(policy, manifest, **inputs, advertised_profiles=[profile, "greenfield-release-notes-project"])
                        with self.assertRaises(PolicyError):
                            select({"schemaVersion": 2, "qualifiedProfiles": []}, manifest, **inputs,
                                   advertised_profiles=[profile])
                        # Even a consistent future manifest/descriptor cannot borrow old qualification.
                        future = copy.deepcopy(manifest)
                        future["generation"]["project-forge"]["version"] = "4.36.5"
                        with self.assertRaises(PolicyError):
                            select(policy, future, **{**inputs, "stable_version": "4.36.5"},
                                   advertised_profiles=[profile])
                        future = copy.deepcopy(manifest)
                        future["bootstrap"]["commit"] = "b" * 40
                        with self.assertRaises(PolicyError):
                            select(policy, future, **{**inputs, "revision": "b" * 40},
                                   advertised_profiles=[profile])

    def test_current_qualification_never_authorizes_unmatched_manifest_or_future_release(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        revision, version = QUALIFIED_RELEASES[-1]
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = version
            inputs.update(revision=revision, stable_version=version)
            self.assertEqual(select(policy, manifest, **inputs, advertised_profiles=[profile]),
                             {"profile": profile, "package_version": version})
            for field, value in (("state", "draft"), ("schemaVersion", 1)):
                bad = copy.deepcopy(manifest)
                bad[field] = value
                with self.subTest(profile=profile, field=field), self.assertRaises(PolicyError):
                    select(policy, bad, **inputs, advertised_profiles=[profile])
            for invalid in ("4.36.5", "4.36.7"):
                bad = copy.deepcopy(manifest)
                bad["generation"]["project-forge"]["version"] = invalid
                with self.subTest(profile=profile, version=invalid), self.assertRaises(PolicyError):
                    select(policy, bad, **{**inputs, "stable_version": invalid},
                           advertised_profiles=[profile])
            bad = copy.deepcopy(manifest)
            bad["generation"]["project-forge"]["profile"] = "greenfield-release-notes-project"
            with self.assertRaises(PolicyError):
                select(policy, bad, **inputs, advertised_profiles=[profile])

    def test_corrected_revision_cannot_borrow_old_package_qualification(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            revision = QUALIFIED_RELEASES[-1][0]
            manifest["bootstrap"]["commit"] = revision
            inputs["revision"] = revision
            # 4.36.3 remains qualified only against the previous revision.
            with self.subTest(profile=profile), self.assertRaises(PolicyError):
                select(policy, manifest, **inputs, advertised_profiles=[profile])

    def test_invalid_general_policy_rejected(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        _, manifest, inputs = self.fixture(STANDARD)
        for bad in ({**policy, "qualifiedProfiles": policy["qualifiedProfiles"] * 2},
                    {**policy, "qualifiedProfiles": [{"profile": FEEDBACK}]},
                    {**policy, "extra": True}):
            with self.assertRaises(PolicyError):
                select(bad, manifest, **inputs)

    def test_exact_independently_reviewed_optional_profiles(self):
        for profile in (AUTH, FEEDBACK):
            policy, manifest, inputs = self.fixture(profile)
            self.assertEqual(select(policy, manifest, **inputs),
                             {"profile": profile, "package_version": "4.36.3"})

    def test_wrong_owner_target_revision_version_and_profile_refused(self):
        for field, value in (("author", "other-owner"),
                             ("repository", "builder-example/other-project"),
                             ("revision", "b" * 40), ("stable_version", "4.36.4")):
            policy, manifest, inputs = self.fixture()
            with self.subTest(field=field), self.assertRaises(PolicyError):
                select(policy, manifest, **{**inputs, field: value})
        for field, value in (("profile", AUTH), ("profile", "greenfield-release-notes-project"),
                             ("version", "latest"), ("package", "other-package")):
            policy, manifest, inputs = self.fixture()
            manifest["generation"]["project-forge"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(PolicyError):
                select(policy, manifest, **inputs)

    def test_invalid_or_duplicate_policy_refused_even_for_standard(self):
        policy, manifest, inputs = self.fixture()
        for bad in ({**policy, "schemaVersion": True},
                    {**policy, "approvals": policy["approvals"] * 2},
                    {**policy, "approvals": [{"profile": FEEDBACK}]},
                    {**policy, "extra": True}):
            with self.assertRaises(PolicyError):
                select(bad, manifest, **inputs)
        manifest["generation"]["project-forge"]["profile"] = STANDARD
        with self.assertRaises(PolicyError):
            select({**policy, "approvals": [None]}, manifest, **inputs)

    def test_duplicate_json_fields_refused(self):
        with tempfile.TemporaryDirectory() as holder:
            path = Path(holder) / "duplicate.json"
            path.write_text('{"profile":"greenfield-project","profile":"greenfield-household-project"}')
            with self.assertRaises(PolicyError):
                load(path)


if __name__ == "__main__":
    unittest.main()
