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
COMPOSE_REVISION = "649a5dbbd170b4f1261521e62dda14f7238684ef"
QUALIFIED_RELEASES = (
    ("ccffdc6ea46d14f1d0fd32483ad80be5c5499d4a", "4.36.3"),
    ("ccffdc6ea46d14f1d0fd32483ad80be5c5499d4a", "4.36.4"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.36.4"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.36.6"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.36.7"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.1"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.2"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.3"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.4"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.5"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.6"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.37.7"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.38.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.39.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.40.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.41.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.42.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.43.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.44.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.44.1"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.44.2"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.45.0"),
    ("40999197ec4e9cbf5b550d4045014bb4aea9cd85", "4.46.0"),
)


def policy_through(version):
    cutoff = max(index for index, (_, release) in enumerate(QUALIFIED_RELEASES)
                 if release == version)
    selected = QUALIFIED_RELEASES[:cutoff + 1]
    return {
        "schemaVersion": 2,
        "qualifiedProfiles": [
            {"bootstrapRevision": rev, "packageVersion": rel, "profile": profile}
            for rev, rel in selected
            for profile in (AUTH, FEEDBACK)
        ],
    }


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
        self.assertEqual(policy, {
            "schemaVersion": 3,
            "qualifiedBootstrapProfiles": [
                {
                    "bootstrapRevision": "ccffdc6ea46d14f1d0fd32483ad80be5c5499d4a",
                    "minPackageVersion": "4.36.3",
                    "maxPackageVersion": "4.36.4",
                    "profiles": [AUTH, FEEDBACK],
                },
                {
                    "bootstrapRevision": "40999197ec4e9cbf5b550d4045014bb4aea9cd85",
                    "minPackageVersion": "4.36.4",
                    "excludedPackageVersions": ["4.36.5"],
                    "profiles": [AUTH, FEEDBACK],
                },
                {
                    "bootstrapRevision": COMPOSE_REVISION,
                    "minPackageVersion": "4.57.0",
                    "profiles": [AUTH, FEEDBACK],
                },
            ],
        })
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            with self.assertRaises(PolicyError):
                select(policy, manifest, **inputs)
        _, manifest, inputs = self.fixture(STANDARD)
        self.assertEqual(select(policy, manifest, **inputs),
                         {"profile": STANDARD, "package_version": ""})

    def test_general_availability_requires_both_exact_qualification_and_advertisement(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        for revision, version in (*QUALIFIED_RELEASES, (COMPOSE_REVISION, "4.57.0")):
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

    def test_compose_revision_refuses_predecessor_even_if_advertised(self):
        policy = load(ROOT / "config/optional-generation-approvals.json")
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = COMPOSE_REVISION
            manifest["generation"]["project-forge"]["version"] = "4.56.0"
            inputs.update(revision=COMPOSE_REVISION, stable_version="4.56.0")
            with self.subTest(profile=profile), self.assertRaisesRegex(PolicyError, "not qualified"):
                select(policy, manifest, **inputs, advertised_profiles=[AUTH, FEEDBACK])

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
            for invalid in ("4.36.3", "4.36.5"):
                bad = copy.deepcopy(manifest)
                bad["generation"]["project-forge"]["version"] = invalid
                with self.subTest(profile=profile, version=invalid), self.assertRaises(PolicyError):
                    select(policy, bad, **{**inputs, "stable_version": invalid},
                           advertised_profiles=[profile])
            # Manifest requesting a newer version than live stable_version is refused until current.json advances.
            ahead = copy.deepcopy(manifest)
            ahead["generation"]["project-forge"]["version"] = "4.47.0"
            with self.assertRaises(PolicyError):
                select(policy, ahead, **inputs, advertised_profiles=[profile])
            # Once public current.json advances stable_version, schema v3 authorizes without a Control Plane PR.
            self.assertEqual(
                select(policy, ahead, **{**inputs, "stable_version": "4.47.0"}, advertised_profiles=[profile]),
                {"profile": profile, "package_version": "4.47.0"},
            )
            bad = copy.deepcopy(manifest)
            bad["generation"]["project-forge"]["profile"] = "greenfield-release-notes-project"
            with self.assertRaises(PolicyError):
                select(policy, bad, **inputs, advertised_profiles=[profile])


    def test_staged_4380_policy_keeps_4377_until_descriptor_advances(self):
        prior = policy_through("4.37.7")
        candidate = policy_through("4.38.0")
        revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = "4.37.7"
            inputs.update(revision=revision, stable_version="4.37.7",
                          advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                self.assertEqual(select(candidate, manifest, **inputs),
                                 {"profile": profile, "package_version": "4.37.7"})
                proposed = copy.deepcopy(manifest)
                proposed["generation"]["project-forge"]["version"] = "4.38.0"
                advanced = {**inputs, "stable_version": "4.38.0"}
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, proposed, **advanced)
                self.assertEqual(select(candidate, proposed, **advanced),
                                 {"profile": profile, "package_version": "4.38.0"})

    def test_staged_4390_policy_preserves_live_4380_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.38.0", "4.39.0")

    def test_staged_440_policy_preserves_live_4390_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.39.0", "4.40.0")

    def test_staged_441_policy_preserves_live_440_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.40.0", "4.41.0")

    def test_staged_442_policy_preserves_live_441_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.41.0", "4.42.0")

    def test_staged_443_policy_preserves_live_442_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.42.0", "4.43.0")

    def test_staged_444_policy_preserves_live_443_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.43.0", "4.44.0")

    def test_staged_4441_policy_preserves_live_4440_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.44.0", "4.44.1")

    def test_staged_4442_policy_preserves_live_4441_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.44.1", "4.44.2")

    def test_staged_4450_policy_preserves_live_4442_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.44.2", "4.45.0")

    def test_staged_4_46_0_policy_preserves_live_4_45_0_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.45.0", "4.46.0")

    def test_staged_4367_policy_preserves_live_4366_and_requires_exact_advancement(self):
        candidate = policy_through("4.36.7")
        revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
        prior = copy.deepcopy(candidate)
        prior["qualifiedProfiles"] = [
            entry for entry in candidate["qualifiedProfiles"]
            if entry["packageVersion"] != "4.36.7"
        ]
        self.assertEqual(len(prior["qualifiedProfiles"]), 8)
        self.assertEqual(candidate["qualifiedProfiles"][:8], prior["qualifiedProfiles"])
        self.assertEqual(len(candidate["qualifiedProfiles"]), 10)
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = "4.36.6"
            inputs.update(revision=revision, stable_version="4.36.6",
                          advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                expected = {"profile": profile, "package_version": "4.36.6"}
                self.assertEqual(select(prior, manifest, **inputs), expected)
                self.assertEqual(select(candidate, manifest, **inputs), expected)
                proposed = copy.deepcopy(manifest)
                proposed["generation"]["project-forge"]["version"] = "4.36.7"
                advanced = {**inputs, "stable_version": "4.36.7"}
                # Staged policy alone cannot authorize the proposed release
                # while the live descriptor still selects the previous one.
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, proposed, **advanced)
                with self.assertRaises(PolicyError):
                    select(candidate, manifest, **advanced)
                self.assertEqual(select(candidate, proposed, **advanced),
                                 {"profile": profile, "package_version": "4.36.7"})
                for ads in ([], [profile, profile],
                            [FEEDBACK if profile == AUTH else AUTH],
                            [profile, "greenfield-release-notes-project"]):
                    with self.subTest(advertisement=ads), self.assertRaises(PolicyError):
                        select(candidate, proposed, **{**advanced, "advertised_profiles": ads})
                for field, value in (("state", "draft"), ("schemaVersion", 1),
                                     ("schemaVersion", True)):
                    bad = copy.deepcopy(proposed)
                    bad[field] = value
                    with self.subTest(field=field, value=value), self.assertRaises(PolicyError):
                        select(candidate, bad, **advanced)
                for field, value in (("package", "other-package"),
                                     ("profile", "greenfield-release-notes-project"),
                                     ("version", "latest")):
                    bad = copy.deepcopy(proposed)
                    bad["generation"]["project-forge"][field] = value
                    with self.subTest(field=field, value=value), self.assertRaises(PolicyError):
                        select(candidate, bad, **advanced)
                for version in ("4.36.5", "4.36.8"):
                    bad = copy.deepcopy(proposed)
                    bad["generation"]["project-forge"]["version"] = version
                    with self.subTest(version=version), self.assertRaises(PolicyError):
                        select(candidate, bad, **{**advanced, "stable_version": version})
        _, standard, inputs = self.fixture(STANDARD)
        self.assertEqual(select(candidate, standard, **inputs),
                         select(prior, standard, **inputs))

    def test_staged_4370_policy_preserves_live_4367_and_requires_exact_advancement(self):
        candidate = policy_through("4.37.1")
        prior = copy.deepcopy(candidate)
        prior["qualifiedProfiles"] = [
            entry for entry in candidate["qualifiedProfiles"]
            if entry["packageVersion"] not in ("4.37.0", "4.37.1")
        ]
        self.assertEqual(candidate["qualifiedProfiles"][:10], prior["qualifiedProfiles"])
        revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = "4.36.7"
            inputs.update(revision=revision, stable_version="4.36.7",
                          advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                expected = {"profile": profile, "package_version": "4.36.7"}
                self.assertEqual(select(prior, manifest, **inputs), expected)
                self.assertEqual(select(candidate, manifest, **inputs), expected)
                proposed = copy.deepcopy(manifest)
                proposed["generation"]["project-forge"]["version"] = "4.37.0"
                advanced = {**inputs, "stable_version": "4.37.0"}
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, proposed, **advanced)
                with self.assertRaises(PolicyError):
                    select(candidate, manifest, **advanced)
                self.assertEqual(select(candidate, proposed, **advanced),
                                 {"profile": profile, "package_version": "4.37.0"})
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **{**advanced, "advertised_profiles": []})
        _, standard, inputs = self.fixture(STANDARD)
        self.assertEqual(select(candidate, standard, **inputs),
                         select(prior, standard, **inputs))

    def test_staged_4372_policy_preserves_live_4371_and_requires_exact_advancement(self):
        candidate = policy_through("4.37.2")
        revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
        expected_new = [
            {"bootstrapRevision": revision, "packageVersion": "4.37.2", "profile": AUTH},
            {"bootstrapRevision": revision, "packageVersion": "4.37.2", "profile": FEEDBACK},
        ]
        self.assertEqual(candidate["qualifiedProfiles"][-2:], expected_new)
        prior = copy.deepcopy(candidate)
        prior["qualifiedProfiles"] = prior["qualifiedProfiles"][:-2]
        self.assertEqual(candidate["qualifiedProfiles"][:-2], prior["qualifiedProfiles"])

        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = "4.37.1"
            inputs.update(revision=revision, stable_version="4.37.1",
                          advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                current = {"profile": profile, "package_version": "4.37.1"}
                self.assertEqual(select(prior, manifest, **inputs), current)
                self.assertEqual(select(candidate, manifest, **inputs), current)

                proposed = copy.deepcopy(manifest)
                proposed["generation"]["project-forge"]["version"] = "4.37.2"
                advanced = {**inputs, "stable_version": "4.37.2"}
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, proposed, **advanced)
                with self.assertRaises(PolicyError):
                    select(candidate, manifest, **advanced)
                self.assertEqual(select(candidate, proposed, **advanced),
                                 {"profile": profile, "package_version": "4.37.2"})

                for advertisements in ([], [profile, profile],
                                       [FEEDBACK if profile == AUTH else AUTH]):
                    with self.subTest(advertisement=advertisements), self.assertRaises(PolicyError):
                        select(candidate, proposed,
                               **{**advanced, "advertised_profiles": advertisements})
                future = copy.deepcopy(proposed)
                future["generation"]["project-forge"]["version"] = "4.37.3"
                with self.assertRaises(PolicyError):
                    select(candidate, future,
                           **{**advanced, "stable_version": "4.37.3"})

        _, standard, inputs = self.fixture(STANDARD)
        self.assertEqual(select(candidate, standard, **inputs),
                         select(prior, standard, **inputs))

    def test_staged_4373_policy_preserves_live_4372_and_requires_exact_advancement(self):
        candidate = policy_through("4.37.3")
        revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
        expected_new = [
            {"bootstrapRevision": revision, "packageVersion": "4.37.3", "profile": AUTH},
            {"bootstrapRevision": revision, "packageVersion": "4.37.3", "profile": FEEDBACK},
        ]
        self.assertEqual(candidate["qualifiedProfiles"][-2:], expected_new)
        prior = copy.deepcopy(candidate)
        prior["qualifiedProfiles"] = prior["qualifiedProfiles"][:-2]

        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = "4.37.2"
            inputs.update(revision=revision, stable_version="4.37.2",
                          advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                current = {"profile": profile, "package_version": "4.37.2"}
                self.assertEqual(select(prior, manifest, **inputs), current)
                self.assertEqual(select(candidate, manifest, **inputs), current)

                proposed = copy.deepcopy(manifest)
                proposed["generation"]["project-forge"]["version"] = "4.37.3"
                advanced = {**inputs, "stable_version": "4.37.3"}
                with self.assertRaises(PolicyError):
                    select(candidate, proposed, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, proposed, **advanced)
                with self.assertRaises(PolicyError):
                    select(candidate, manifest, **advanced)
                self.assertEqual(select(candidate, proposed, **advanced),
                                 {"profile": profile, "package_version": "4.37.3"})

                for advertisements in ([], [profile, profile],
                                       [FEEDBACK if profile == AUTH else AUTH]):
                    with self.subTest(advertisement=advertisements), self.assertRaises(PolicyError):
                        select(candidate, proposed,
                               **{**advanced, "advertised_profiles": advertisements})
                for changes in ({"revision": "b" * 40}, {"stable_version": "4.37.4"}):
                    with self.subTest(changes=changes), self.assertRaises(PolicyError):
                        select(candidate, proposed, **{**advanced, **changes})
                future = copy.deepcopy(proposed)
                future["generation"]["project-forge"]["version"] = "4.37.4"
                with self.assertRaises(PolicyError):
                    select(candidate, future,
                           **{**advanced, "stable_version": "4.37.4"})

        _, standard, inputs = self.fixture(STANDARD)
        self.assertEqual(select(candidate, standard, **inputs),
                         select(prior, standard, **inputs))

    def test_staged_4374_policy_preserves_live_4373_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.37.3", "4.37.4")

    def test_staged_4375_policy_preserves_live_4374_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.37.4", "4.37.5")

    def test_staged_4376_policy_preserves_live_4375_until_alignment(self):
        self.assert_staged_policy_requires_alignment("4.37.5", "4.37.6")

    def assert_staged_policy_requires_alignment(self, stable, proposed):
        candidate = policy_through(proposed)
        prior = {**candidate, "qualifiedProfiles": [
            entry for entry in candidate["qualifiedProfiles"]
            if entry["packageVersion"] != proposed
        ]}
        for profile in (AUTH, FEEDBACK):
            _, manifest, inputs = self.fixture(profile)
            revision = "40999197ec4e9cbf5b550d4045014bb4aea9cd85"
            manifest["bootstrap"]["commit"] = revision
            manifest["generation"]["project-forge"]["version"] = stable
            inputs.update(revision=revision, stable_version=stable, advertised_profiles=[AUTH, FEEDBACK])
            with self.subTest(profile=profile):
                self.assertEqual(select(candidate, manifest, **inputs),
                                 {"profile": profile, "package_version": stable})
                manifest["generation"]["project-forge"]["version"] = proposed
                advanced = {**inputs, "stable_version": proposed}
                with self.assertRaises(PolicyError):
                    select(candidate, manifest, **inputs)
                with self.assertRaises(PolicyError):
                    select(prior, manifest, **advanced)
                self.assertEqual(select(candidate, manifest, **advanced),
                                 {"profile": profile, "package_version": proposed})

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
        for bad in (
            {**policy, "qualifiedBootstrapProfiles": policy["qualifiedBootstrapProfiles"] * 2},
            {**policy, "qualifiedBootstrapProfiles": [{"profiles": [FEEDBACK]}]},
            {"schemaVersion": 3, "qualifiedBootstrapProfiles": [{
                "bootstrapRevision": "a" * 40,
                "minPackageVersion": "4.37.0",
                "maxPackageVersion": "4.36.4",
                "profiles": [AUTH],
            }]},
            {"schemaVersion": 3, "qualifiedBootstrapProfiles": [{
                "bootstrapRevision": "a" * 40,
                "minPackageVersion": "4.36.4",
                "profiles": [],
            }]},
            {"schemaVersion": 2, "qualifiedProfiles": [{"profile": FEEDBACK}]},
            {**policy, "extra": True},
        ):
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
