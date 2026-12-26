"""Select a reviewed optional generation profile, never authorize a target write.

Standard generation remains unchanged. Optional generation requires a reviewed
exact Bootstrap/package/profile tuple AND advertisement in the same stable
public descriptor. Target ownership and approved manifests are still mandatory.
Legacy schema-1 pilot policy is retained only for rollback compatibility.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

STANDARD = "greenfield-project"
OPTIONAL = {"greenfield-household-project", "greenfield-household-feedback-project"}
SHA = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9_.-]*")
KEYS = {"targetRepository", "bootstrapRevision", "packageVersion", "profile"}


class PolicyError(ValueError):
    pass


def need(condition, message):
    if not condition:
        raise PolicyError(message)


def load(path):
    def pairs(values):
        result = {}
        for key, value in values:
            need(key not in result, "Duplicate JSON field")
            result[key] = value
        return result
    return json.loads(Path(path).read_bytes(), object_pairs_hook=pairs)


def exact(value, regex):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def parse_version(value):
    need(exact(value, VERSION), "Invalid semantic version")
    return tuple(int(part) for part in value.split("."))


def _validate_advertised_profiles(advertised_profiles):
    need(isinstance(advertised_profiles, (list, tuple))
         and all(isinstance(p, str) and p in OPTIONAL for p in advertised_profiles)
         and len(set(advertised_profiles)) == len(advertised_profiles),
         "Invalid public optional profile advertisement")


def _schema3_rules(policy):
    need(set(policy) == {"schemaVersion", "qualifiedBootstrapProfiles"}
         and isinstance(policy["qualifiedBootstrapProfiles"], list),
         "Invalid schema-3 qualified profile policy")
    allowed_keys = {
        "bootstrapRevision", "minPackageVersion", "maxPackageVersion",
        "excludedPackageVersions", "profiles",
    }
    rules = {}
    for item in policy["qualifiedBootstrapProfiles"]:
        need(isinstance(item, dict)
             and {"bootstrapRevision", "minPackageVersion", "profiles"} <= set(item) <= allowed_keys
             and exact(item["bootstrapRevision"], SHA)
             and exact(item["minPackageVersion"], VERSION)
             and isinstance(item["profiles"], list) and len(item["profiles"]) > 0
             and all(isinstance(p, str) and p in OPTIONAL for p in item["profiles"])
             and len(set(item["profiles"])) == len(item["profiles"]),
             "Invalid schema-3 qualified profile rule")
        rev = item["bootstrapRevision"]
        need(rev not in rules, "Duplicate qualified bootstrap revision")
        min_ver = parse_version(item["minPackageVersion"])
        max_ver = None
        if "maxPackageVersion" in item:
            max_ver = parse_version(item["maxPackageVersion"])
            need(max_ver >= min_ver, "Invalid maxPackageVersion")
        excluded = set()
        if "excludedPackageVersions" in item:
            raw_ex = item["excludedPackageVersions"]
            need(isinstance(raw_ex, list)
                 and all(exact(v, VERSION) for v in raw_ex)
                 and len(set(raw_ex)) == len(raw_ex),
                 "Invalid excludedPackageVersions")
            excluded = set(raw_ex)
        rules[rev] = {
            "min": min_ver,
            "max": max_ver,
            "excluded": excluded,
            "profiles": set(item["profiles"]),
        }
    return rules


def select(policy, manifest, *, revision, stable_version, repository, author,
           advertised_profiles=()):
    need(isinstance(policy, dict), "Invalid optional generation policy")
    schema_ver = policy.get("schemaVersion")
    if type(schema_ver) is int and schema_ver == 3:
        rules_v3 = _schema3_rules(policy)
        _validate_advertised_profiles(advertised_profiles)
        qualified = None
        approvals = {}
    elif type(schema_ver) is int and schema_ver == 2:
        need(set(policy) == {"schemaVersion", "qualifiedProfiles"}
             and isinstance(policy["qualifiedProfiles"], list), "Invalid qualified profile policy")
        qualified = set()
        for item in policy["qualifiedProfiles"]:
            need(isinstance(item, dict) and set(item) == {"bootstrapRevision", "packageVersion", "profile"}
                 and exact(item["bootstrapRevision"], SHA) and exact(item["packageVersion"], VERSION)
                 and isinstance(item["profile"], str) and item["profile"] in OPTIONAL,
                 "Invalid qualified profile")
            key = (item["bootstrapRevision"], item["packageVersion"], item["profile"])
            need(key not in qualified, "Duplicate qualified profile")
            qualified.add(key)
        _validate_advertised_profiles(advertised_profiles)
        rules_v3 = None
        approvals = {}
    else:
        qualified = None
        rules_v3 = None
        approvals = _pilot_approvals(policy)
    return _select(policy, manifest, revision=revision, stable_version=stable_version,
                   repository=repository, author=author, qualified=qualified,
                   rules_v3=rules_v3, approvals=approvals,
                   advertised_profiles=advertised_profiles)


def _pilot_approvals(policy):
    need(isinstance(policy, dict) and set(policy) == {"schemaVersion", "approvals"}
         and type(policy["schemaVersion"]) is int and policy["schemaVersion"] == 1
         and isinstance(policy["approvals"], list), "Invalid optional generation policy")
    approvals = {}
    for item in policy["approvals"]:
        need(isinstance(item, dict) and set(item) == KEYS
             and exact(item["targetRepository"], REPOSITORY)
             and exact(item["bootstrapRevision"], SHA)
             and exact(item["packageVersion"], VERSION)
             and isinstance(item["profile"], str) and item["profile"] in OPTIONAL,
             "Invalid optional generation approval")
        key = item["targetRepository"].lower()
        need(key not in approvals, "Duplicate target approval")
        approvals[key] = item

    return approvals


def _select(policy, manifest, *, revision, stable_version, repository, author,
            qualified, rules_v3=None, approvals, advertised_profiles):
    need(isinstance(manifest, dict), "Invalid approved generation manifest")
    generation = manifest.get("generation")
    need(isinstance(generation, dict), "Missing generation selection")
    selected = generation.get("project-forge")
    need(isinstance(selected, dict), "Missing package selection")
    profile = selected.get("profile")
    if profile == STANDARD:
        return {"profile": STANDARD, "package_version": ""}

    need(isinstance(profile, str) and profile in OPTIONAL, "Unsupported optional profile")
    need(exact(repository, REPOSITORY) and isinstance(author, str)
         and repository.split("/")[0].lower() == author.lower(),
         "Optional target owner differs from request author")
    project = manifest.get("project")
    bootstrap = manifest.get("bootstrap")
    need(type(manifest.get("schemaVersion")) is int and manifest["schemaVersion"] == 2
         and manifest.get("state") == "approved"
         and isinstance(project, dict) and isinstance(project.get("repository"), str)
         and project["repository"].lower() == repository.lower()
         and isinstance(bootstrap, dict) and exact(revision, SHA)
         and bootstrap.get("commit") == revision
         and exact(stable_version, VERSION)
         and selected.get("package") == "@mriekki/project-forge"
         and selected.get("version") == stable_version,
         "Optional request does not match exact approved target and stable contract")
    if rules_v3 is not None:
        rule = rules_v3.get(revision)
        ver_tuple = parse_version(stable_version)
        ok = (
            rule is not None
            and profile in rule["profiles"]
            and ver_tuple >= rule["min"]
            and (rule["max"] is None or ver_tuple <= rule["max"])
            and stable_version not in rule["excluded"]
            and profile in advertised_profiles
        )
        need(ok, "Optional profile is not qualified and advertised for this exact stable release")
    elif qualified is not None:
        need((revision, stable_version, profile) in qualified
             and profile in advertised_profiles,
             "Optional profile is not qualified and advertised for this exact stable release")
    else:
        approval = approvals.get(repository.lower())
        need(approval is not None and approval["bootstrapRevision"] == revision
             and approval["packageVersion"] == stable_version and approval["profile"] == profile,
             "Optional generation has no matching independently reviewed approval")
    return {"profile": profile, "package_version": stable_version}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "manifest", "bootstrap-revision", "stable-package-version",
                 "target-repository", "request-author"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--advertised-profiles", default="[]")
    args = parser.parse_args()
    try:
        values = select(load(args.policy), load(args.manifest),
                        revision=args.bootstrap_revision, stable_version=args.stable_package_version,
                        repository=args.target_repository, author=args.request_author,
                        advertised_profiles=json.loads(args.advertised_profiles))
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                for key, value in values.items():
                    output.write(f"{key}={value}\n")
        print("Reviewed profile selection verified:", values["profile"])
        return 0
    except (OSError, ValueError, TypeError):
        # Never echo a private manifest, malformed JSON or configuration.
        print("FAIL generation profile policy: missing, invalid or unmatched reviewed selection.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
