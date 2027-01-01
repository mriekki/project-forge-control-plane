#!/usr/bin/env python3
"""Default-off operational Bootstrap source materialization.

The exact public logical revision remains the generated Project's identity.
The physical private source locator stays in protected source-only policy.
Neither generated target credentials nor source execution are in this stage.
Fail closed on any unreviewed identity, source bytes, copy drift or artifact.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from bootstrap_binding_preview import fetch, verify_public_bytes, strict_json, write_private
from bootstrap_source_binding import DIGEST, exact, fields, need, validate_binding_policy
from bootstrap_source_transport import create_jwt, qualify_one, stage
import public_contract

MAX_FILES = 20000
MAX_BYTES = 128 * 1024 * 1024
SNAPSHOT_FILE = "pf-bootstrap-operational-descriptor.json"
PROOF_FILE = "pf-bootstrap-operational-source.json"


def bootstrap_sha256(descriptor):
    # Bind all public Bootstrap fields (including the portable projection),
    # not unrelated package-version/contract-document changes. The exact
    # descriptor bytes are also bound to the individual generation run.
    bootstrap = descriptor["generation"]["bootstrap"]
    raw = json.dumps(bootstrap, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_operational_policy(raw, descriptor_bytes):
    """Review-bound singleton source policy; no legacy operational fallback."""
    policy = strict_json(raw)
    fields(policy, {"schemaVersion", "bootstrapSha256", "binding"},
           "protected operational source policy")
    need(type(policy["schemaVersion"]) is int and policy["schemaVersion"] == 2
         and exact(policy["bootstrapSha256"], DIGEST),
         "Invalid operational source policy version or identity")
    descriptor = strict_json(descriptor_bytes)
    need(isinstance(descriptor, dict), "Invalid public descriptor")
    documents = public_contract.validate_descriptor(descriptor)
    public_contract.validate_generation_descriptor(descriptor)
    expected = {descriptor["snapshotPath"] + "/" + n for n in public_contract.REQUIRED_DOCUMENTS}
    need(len(documents) == len(expected) and {d["path"] for d in documents} == expected,
         "Unexpected immutable contract document set")
    need(bootstrap_sha256(descriptor) == policy["bootstrapSha256"],
         "Exact reviewed public Bootstrap identity differs")
    binding = validate_binding_policy(descriptor, policy["binding"])
    need(binding["mode"] == "nested-source", "Standalone nested source required")
    return binding, descriptor


def inventory(root):
    root = Path(root)
    need(root.is_dir() and not root.is_symlink(), "Invalid qualified source root")
    result, total, seen = {}, 0, set()
    for directory, directories, files in os.walk(root, followlinks=False):
        cur = Path(directory)
        for name in directories + files:
            p = cur / name
            relative = p.relative_to(root).as_posix()
            need(relative not in seen and not p.is_symlink()
                 and all(seg and seg not in (".", "..") and seg.casefold() != ".git"
                         for seg in relative.split("/")), "Unsafe source content")
            seen.add(relative)
            mode = p.lstat().st_mode
            if name in directories:
                need(stat.S_ISDIR(mode), "Non-directory source entry")
                continue
            need(stat.S_ISREG(mode) and p.stat().st_nlink == 1, "Nonregular source content")
            size = p.stat().st_size
            total += size
            need(len(result) < MAX_FILES and total <= MAX_BYTES,
                 "Qualified source exceeds materialization limits")
            result[relative] = ("100755" if mode & stat.S_IXUSR else "100644",
                                hashlib.sha256(p.read_bytes()).hexdigest())
    need(result, "Empty Bootstrap source")
    return result


def materialize_qualified(binding, descriptor, client_id, key, scratch, destination,
                          *, jwt_fn=create_jwt, qualify_fn=qualify_one):
    destination = Path(destination)
    need(not destination.exists() and not destination.is_symlink(),
         "Refusing to overwrite any source checkout")
    scratch = Path(scratch)
    need(scratch.is_dir() and scratch.resolve() != destination.resolve(),
         "Invalid isolated source scratch")
    created = False
    with tempfile.TemporaryDirectory(prefix="pf-operational-source-", dir=scratch) as tmp:
        root = Path(tmp)
        jwt = stage("app-jwt", jwt_fn, client_id, key, root)
        observed = stage("candidate-binding", qualify_fn, binding, descriptor,
                         jwt, root / "candidate")
        need(isinstance(observed, dict) and observed.get("result") == "BOOTSTRAP_SOURCE_BINDING_MATCH"
             and observed.get("logicalRevision") == binding["logicalRevision"]
             and observed.get("sourceBindingActivated") is False
             and observed.get("generationAuthorized") is False
             and observed.get("productionAuthorized") is False,
             "Missing qualified source observation")
        candidate = root / "candidate"
        for seg in binding["sourceRoot"].split("/"):
            candidate = candidate / seg
            need(candidate.is_dir() and not candidate.is_symlink(), "Unsafe relocated source root")
        source = inventory(candidate)
        need(type(observed.get("fileCount")) is int and observed["fileCount"] == len(source),
             "Qualified source inventory differs")
        try:
            # Even a partial copy error must leave no executable source tree.
            created = True
            shutil.copytree(candidate, destination, symlinks=True, copy_function=shutil.copy2)
            need(inventory(destination) == source, "Materialized Bootstrap bytes/modes differ")
        except Exception:
            if created and destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination)
            raise
    return {"schemaVersion": 2, "logicalRevision": binding["logicalRevision"],
            "sourceTree": binding["sourceTree"], "sourceFileCount": len(source),
            "fileInventorySha256": hashlib.sha256(
                json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "sourceBindingActivated": False, "targetWritten": False, "productionAuthorized": False}


def run_materialize(destination, scratch):
    need(os.environ.get("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED") == "true",
         "Operational source migration is disabled")
    need(os.environ.get("GITHUB_REPOSITORY") == "mriekki/project-forge-control-plane",
         "Unexpected operational Control Plane")
    # A new explicitly configured protected secret is mandatory. The
    # existing read-only preview secret is not an activation authorization.
    raw = os.environ.pop("PROTECTED_OPERATIONAL_BINDINGS", "").encode()
    need(bool(raw), "Separately accepted operational source policy missing")
    descriptor_bytes = fetch(public_contract.DEFAULT_DESCRIPTOR_URL)
    binding, descriptor = resolve_operational_policy(raw, descriptor_bytes)
    verify_public_bytes(descriptor)
    scratch = Path(scratch)
    snapshot = scratch / SNAPSHOT_FILE
    proof = scratch / PROOF_FILE
    need(not snapshot.exists() and not snapshot.is_symlink()
         and not proof.exists() and not proof.is_symlink(),
         "Refusing to replace an existing operational witness")
    client = os.environ.pop("APP_CLIENT_ID")
    key = os.environ.pop("APP_PRIVATE_KEY")
    result = materialize_qualified(binding, descriptor, client, key, scratch, destination)
    try:
        need(result["logicalRevision"] == descriptor["generation"]["bootstrap"]["revision"],
             "Operational logical revision differs")
        # The generation pin and package/profile resolver will consume this same
        # verified byte snapshot, not a second independently fetched descriptor.
        result["descriptorSha256"] = hashlib.sha256(descriptor_bytes).hexdigest()
        write_private(snapshot, descriptor_bytes)
        write_private(proof, json.dumps(result, sort_keys=True).encode("utf-8"))
    except Exception:
        # Do not leave executable materialization after failing to write its
        # witness. A partial witness also prevents retry in the same scratch.
        dest = Path(destination)
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest)
        raise
    print("BOOTSTRAP_OPERATIONAL_SOURCE_QUALIFIED NO_TARGET_TOKEN=true SOURCE_LOGICAL_REVISION_PRESERVED=true")


def verify_proof(scratch, accepted_revision, materialized):
    scratch = Path(scratch)
    proof_path, snapshot_path = scratch / PROOF_FILE, scratch / SNAPSHOT_FILE
    need(all(p.is_file() and not p.is_symlink() for p in (proof_path, snapshot_path)),
         "Missing regular operational witness files")
    proof = strict_json(proof_path.read_bytes())
    snapshot = snapshot_path.read_bytes()
    need(isinstance(proof, dict) and type(proof.get("schemaVersion")) is int
         and proof["schemaVersion"] == 2
         and proof.get("logicalRevision") == accepted_revision
         and type(proof.get("sourceFileCount")) is int
         and proof.get("descriptorSha256") == hashlib.sha256(snapshot).hexdigest()
         and proof.get("sourceBindingActivated") is False
         and proof.get("targetWritten") is False and proof.get("productionAuthorized") is False,
         "Missing authenticated operational source witness")
    actual = inventory(materialized)
    need(len(actual) == proof["sourceFileCount"] and
         hashlib.sha256(json.dumps(actual, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
         == proof["fileInventorySha256"], "Qualified source changed before verification")
    descriptor = strict_json(snapshot)
    need(descriptor["generation"]["bootstrap"]["revision"] == accepted_revision,
         "Operational descriptor revision differs")
    # A descriptor change during this run, even a package-only change, requires
    # retrying with one new consistent snapshot, not changing the source binding.
    need(fetch(public_contract.DEFAULT_DESCRIPTOR_URL) == snapshot,
         "Public descriptor changed during operational qualification")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=("materialize", "verify"))
    ap.add_argument("--scratch", required=True, type=Path)
    ap.add_argument("--output", default="bootstrap", type=Path)
    ap.add_argument("--revision")
    args = ap.parse_args()
    try:
        need(args.output == Path("bootstrap"), "Only isolated Bootstrap checkout may be materialized")
        if args.mode == "materialize":
            run_materialize(args.output, args.scratch)
        else:
            need(args.revision is not None, "Exact logical revision missing")
            verify_proof(args.scratch, args.revision, args.output)
        return 0
    except Exception:
        # No protected locator, API response, checkout data or credentials.
        print("Operational Bootstrap source materialization refused", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
