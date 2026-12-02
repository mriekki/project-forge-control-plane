"""Dormant Adoption source-only transport preparation. No operational caller.

The reviewed protected policy must bind both source identities and the exact
public descriptor. This module does not issue target credentials, execute
Adoption code, alter active selection, or authorize distribution.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from bootstrap_source_binding import (
    DIGEST, FIELDS, REPO, SHA, SourceBindingError, exact, fields, need,
    positive, safe_root,
)
from bootstrap_source_transport import (
    PERMISSIONS, api, child_env, git_checkout, safe_installation_token, stage,
    validate_scope,
)

PROJECTIONS = {
    "schema": "schema/project-adoption.schema.json",
    "operationsSchema": "schema/project-forge-operations.schema.json",
}


def strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            need(key not in result, "Duplicate JSON key")
            result[key] = value
        return result
    need(isinstance(raw, bytes) and 0 < len(raw) <= 2 * 1024 * 1024,
         "Invalid public contract bytes")
    return json.loads(raw, object_pairs_hook=unique,
                      parse_float=finite_decimal,
                      parse_constant=lambda _: (_ for _ in ()).throw(
                          SourceBindingError("Invalid JSON constant")))


def finite_decimal(value):
    # Exact decimal semantics; reject numbers outside finite binary64 range
    # rather than letting a legal exponent silently overflow to infinity.
    from math import isfinite
    from decimal import InvalidOperation
    try:
        number = Decimal(value)
        need(number.is_finite() and isfinite(float(number)),
             "Nonfinite JSON number")
    except (InvalidOperation, OverflowError, ValueError):
        raise SourceBindingError("Invalid JSON number") from None
    return number


def json_semantically_equal(left, right):
    # JSON booleans are not numbers, even though bool subclasses int.
    if type(left) in (int, Decimal) and type(right) in (int, Decimal):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            json_semantically_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            json_semantically_equal(a, b) for a, b in zip(left, right))
    return left == right


def validate_descriptor(raw):
    descriptor = strict_json(raw)
    need(isinstance(descriptor, dict) and type(descriptor.get("schemaVersion")) is int
         and descriptor["schemaVersion"] == 1 and descriptor.get("channel") == "stable"
         and isinstance(descriptor.get("controlPlane"), dict)
         and descriptor["controlPlane"].get("repository") == "mriekki/project-forge-control-plane",
         "Invalid public descriptor")
    adoption = descriptor.get("adoption")
    fields(adoption, {"manifestFilename", "kit", "contract"}, "public Adoption section")
    need(adoption["manifestFilename"] == "PROJECT_ADOPTION.json", "Invalid manifest identity")
    kit = adoption["kit"]
    fields(kit, {"revision", "protocolVersion"}, "public Adoption kit")
    need(exact(kit["revision"], SHA) and positive(kit["protocolVersion"]), "Invalid public kit")
    fields(adoption["contract"], set(PROJECTIONS), "public Adoption projection")
    for label, relative in PROJECTIONS.items():
        record = adoption["contract"][label]
        fields(record, {"path", "url", "sha256"}, "public schema artifact")
        need(record["path"] == relative and exact(record["sha256"], DIGEST)
             and isinstance(record["url"], str)
             and re.fullmatch(r"https://raw\.githubusercontent\.com/mriekki/project-forge-platform/"
                              r"[0-9a-f]{40}/chatgpt/adoption-contracts/" +
                              re.escape(Path(relative).name), record["url"]),
             "Invalid public schema identity")
    return adoption


def resolve_policy(policy, descriptor_bytes, public_artifacts):
    fields(policy, {"schemaVersion", "descriptorSha256", "original", "candidate"},
           "protected Adoption policy")
    need(type(policy["schemaVersion"]) is int and policy["schemaVersion"] == 1
         and exact(policy["descriptorSha256"], DIGEST)
         and hashlib.sha256(descriptor_bytes).hexdigest() == policy["descriptorSha256"],
         "Reviewed descriptor differs")
    adoption = validate_descriptor(descriptor_bytes)
    fields(public_artifacts, set(PROJECTIONS), "public schema bytes")
    for label, record in adoption["contract"].items():
        raw = public_artifacts[label]
        need(isinstance(raw, bytes) and hashlib.sha256(raw).hexdigest() == record["sha256"],
             "Public schema digest differs")
        strict_json(raw)
    for label, mode in (("original", "original-owner"), ("candidate", "nested-source")):
        binding = policy[label]
        fields(binding, FIELDS, "protected Adoption source binding")
        need(type(binding["schemaVersion"]) is int and binding["schemaVersion"] == 1
             and binding["mode"] == mode and exact(binding["repository"], REPO)
             and positive(binding["repositoryId"])
             and all(exact(binding[key], SHA) for key in ("logicalRevision", "sourceCommit", "sourceTree"))
             and binding["logicalRevision"] == adoption["kit"]["revision"],
             "Invalid protected Adoption identity")
        root = safe_root(binding["sourceRoot"])
        need((mode == "original-owner" and not root
              and binding["sourceCommit"] == binding["logicalRevision"])
             or (mode == "nested-source" and bool(root)), "Invalid source root")
    a, b = policy["original"], policy["candidate"]
    need(a["repositoryId"] != b["repositoryId"] and a["repository"] != b["repository"]
         and a["sourceTree"] == b["sourceTree"], "Relocation identity differs")
    return adoption


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], env=child_env(),
                            capture_output=True, timeout=30)
    need(result.returncode == 0, "Source Git verification failed")
    return result.stdout


def verify_checkout(checkout, binding, adoption, public_artifacts):
    checkout = Path(checkout)
    need(checkout.is_dir() and not checkout.is_symlink(), "Invalid checkout directory")
    checkout = checkout.resolve(strict=True)
    need(Path(git(checkout, "rev-parse", "--show-toplevel").decode().strip()).resolve() == checkout
         and git(checkout, "rev-parse", "HEAD").decode().strip() == binding["sourceCommit"]
         and not git(checkout, "status", "--porcelain", "--untracked-files=all").strip(),
         "Source checkout identity or cleanliness differs")
    relative = safe_root(binding["sourceRoot"])
    root = checkout
    if relative:
        for segment in relative.split("/"):
            root = root / segment
            need(root.is_dir() and not root.is_symlink(), "Unsafe source root")
    ref = "HEAD:" + relative if relative else "HEAD^{tree}"
    need(git(checkout, "rev-parse", ref).decode().strip() == binding["sourceTree"]
         and git(checkout, "cat-file", "-t", binding["sourceTree"]).strip() == b"tree",
         "Exact source tree differs")
    files, dirs = set(), set()
    for entry in git(checkout, "ls-tree", "-r", "-z", binding["sourceTree"]).split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        name = name.decode("utf-8")
        parts = name.split("/")
        need(name not in files and all(p and p not in (".", "..") and p.casefold() != ".git"
                                       and "\\" not in p for p in parts)
             and mode in ("100644", "100755") and kind == "blob" and exact(oid, SHA),
             "Unsafe source tree entry")
        target = root
        for i, part in enumerate(parts):
            target = target / part
            need(not target.is_symlink(), "Source symlink refused")
            if i < len(parts) - 1:
                dirs.add("/".join(parts[:i+1]))
        need(stat.S_ISREG(target.lstat().st_mode), "Nonregular source file")
        if os.name == "posix":
            need(bool(target.stat().st_mode & stat.S_IXUSR) == (mode == "100755"),
                 "Source executable mode differs")
        raw = target.read_bytes()
        need(hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == oid,
             "Source file bytes differ")
        files.add(name)
    actual = set()
    for directory, children, names in os.walk(root, followlinks=False):
        current = Path(directory)
        if not relative and current == checkout:
            if ".git" in children:
                need(not (current / ".git").is_symlink(), "Unsafe Git metadata")
                children.remove(".git")
            if ".git" in names:
                need(not (current / ".git").is_symlink(), "Unsafe Git metadata")
                names.remove(".git")
        for name in children:
            entry = current / name
            need(not entry.is_symlink() and entry.is_dir()
                 and entry.relative_to(root).as_posix() in dirs, "Unexpected source directory")
        for name in names:
            entry = current / name
            need(not entry.is_symlink() and stat.S_ISREG(entry.lstat().st_mode),
                 "Unexpected source entry type")
            actual.add(entry.relative_to(root).as_posix())
    need(bool(files) and actual == files, "Source inventory differs")
    original_schema = strict_json((root / PROJECTIONS["schema"]).read_bytes())
    need(json_semantically_equal(original_schema, strict_json(public_artifacts["schema"])),
         "Adoption schema semantic projection differs")
    need((root / PROJECTIONS["operationsSchema"]).read_bytes() == public_artifacts["operationsSchema"],
         "Operations schema byte projection differs")
    protocol = original_schema.get("properties", {}).get("adoptionKit", {}).get(
        "properties", {}).get("protocolVersion", {}).get("const")
    need(type(protocol) is int and protocol == adoption["kit"]["protocolVersion"]
         and "installer/apply-project-adoption.py" in files, "Adoption protocol or entrypoint differs")
    return {"logicalRevision": binding["logicalRevision"], "protocolVersion": protocol,
            "fileCount": len(files), "sourceBindingActivated": False, "targetWrites": False}


def observe(binding, token, request):
    repo = validate_scope(binding, request("GET", "/installation/repositories?per_page=100", token))
    detail = request("GET", "/repos/" + binding["repository"], token)
    validate_scope(binding, {"total_count": 1, "repositories": [detail]})
    return repo


def qualify_one(binding, adoption, artifacts, jwt, destination, request, checkout, verify):
    installation = stage("adoption-installation-lookup", request, "GET",
                         "/repos/" + binding["repository"] + "/installation", jwt)
    owner = binding["repository"].split("/")[0]
    stage("adoption-installation-identity", need, isinstance(installation, dict)
          and positive(installation.get("id"))
          and isinstance(installation.get("account"), dict)
          and installation["account"].get("login") == owner
          and installation.get("suspended_at") is None, "Unexpected installation")
    minted = stage("adoption-token-mint", request, "POST",
                   f"/app/installations/{installation['id']}/access_tokens", jwt,
                   {"repository_ids": [binding["repositoryId"]], "permissions": {"contents": "read"}})
    token = minted.get("token") if isinstance(minted, dict) else None
    stage("adoption-token-format", need, safe_installation_token(token), "Invalid source token")
    try:
        stage("adoption-token-permissions", need, minted.get("permissions") == PERMISSIONS,
              "Source permissions differ")
        repos = minted.get("repositories")
        stage("adoption-mint-identity", need, isinstance(repos, list) and len(repos) == 1
              and isinstance(repos[0], dict) and type(repos[0].get("id")) is int
              and repos[0]["id"] == binding["repositoryId"]
              and repos[0].get("full_name") == binding["repository"], "Source mint identity differs")
        stage("adoption-scope-before", observe, binding, token, request)
        stage("adoption-exact-checkout", checkout, binding, token, destination)
        stage("adoption-scope-after", observe, binding, token, request)
        result = stage("adoption-tree-proof", verify, destination, binding, adoption, artifacts)
        stage("adoption-scope-final", observe, binding, token, request)
    finally:
        revoked = stage("adoption-source-revoke", request, "DELETE", "/installation/token", token)
        stage("adoption-source-revoke-confirmation", need, revoked is None, "Revocation unconfirmed")
    return result


def qualify_transport(policy, descriptor_bytes, public_artifacts, jwt, scratch,
                      *, request=api, checkout=git_checkout, verify=verify_checkout):
    """Return sanitized proof only after both source-only tokens are revoked.

    The supplied JWT belongs to the separate protected caller; no operational
    caller or credential is added by this preparation.
    """
    adoption = stage("adoption-policy", resolve_policy, policy, descriptor_bytes, public_artifacts)
    with tempfile.TemporaryDirectory(prefix="pf-adoption-source-", dir=scratch) as tmp:
        root = Path(tmp)
        a = qualify_one(policy["original"], adoption, public_artifacts, jwt,
                        root / "original", request, checkout, verify)
        b = qualify_one(policy["candidate"], adoption, public_artifacts, jwt,
                        root / "candidate", request, checkout, verify)
        need(a == b, "Original and nested observations differ")
    return a
