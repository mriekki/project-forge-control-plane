#!/usr/bin/env python3
"""Resolve public Project Forge generation compatibility without exposing private source topology."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_DESCRIPTOR_URL = (
    "https://raw.githubusercontent.com/mriekki/project-forge-platform/main/chatgpt/current.json"
)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ProjectForgeContractError(RuntimeError):
    """Raised when Project Forge generation compatibility is invalid."""


def _load_json_source(source: str) -> dict[str, Any]:
    if source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=20) as response:
            raw = response.read().decode("utf-8")
    elif source.startswith("http://"):
        raise ProjectForgeContractError("Remote Project Forge descriptors must use HTTPS")
    else:
        raw = Path(source).read_text(encoding="utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ProjectForgeContractError("Project Forge descriptor must be a JSON object")
    return value


def _protected_bootstrap_repository() -> str:
    repository = os.getenv("PROJECT_FORGE_BOOTSTRAP_SOURCE_REPOSITORY", "").strip()
    if not _REPOSITORY_RE.fullmatch(repository):
        raise ProjectForgeContractError(
            "Protected Bootstrap source repository configuration is missing or invalid"
        )
    return repository


def resolve_bootstrap_generation(descriptor: dict[str, Any], *, source_mode: str = "legacy") -> dict[str, Any]:
    if source_mode not in ("legacy", "nested-source"):
        raise ProjectForgeContractError("Unexpected Bootstrap source mode")
    generation = descriptor.get("generation")
    if not isinstance(generation, dict):
        raise ProjectForgeContractError("Project Forge descriptor generation must be an object")

    bootstrap = generation.get("bootstrap")
    if not isinstance(bootstrap, dict):
        raise ProjectForgeContractError(
            "Project Forge descriptor generation.bootstrap pin is required"
        )

    protocol_version = bootstrap.get("protocolVersion")
    catalog_version = bootstrap.get("catalogVersion")
    if not isinstance(protocol_version, int) or isinstance(protocol_version, bool) or protocol_version < 1:
        raise ProjectForgeContractError("generation.bootstrap.protocolVersion must be a positive integer")
    if not isinstance(catalog_version, int) or isinstance(catalog_version, bool) or catalog_version < 1:
        raise ProjectForgeContractError("generation.bootstrap.catalogVersion must be a positive integer")

    # The standalone operational route has already authenticated its protected
    # binding. It resolves only privacy-safe public pins from the verified
    # descriptor snapshot and does not need the archived source locator.
    protected_repository = _protected_bootstrap_repository() if source_mode == "legacy" else None
    revision = bootstrap.get("revision")

    if revision is not None:
        if not isinstance(revision, str) or not _SHA_RE.fullmatch(revision):
            raise ProjectForgeContractError(
                "generation.bootstrap.revision must be an exact lowercase 40-character revision"
            )
        if "repository" in bootstrap or "commit" in bootstrap:
            raise ProjectForgeContractError(
                "Privacy-safe generation.bootstrap.revision must not be combined with source repository/commit fields"
            )
    else:
        if source_mode != "legacy":
            raise ProjectForgeContractError("Standalone source requires a privacy-safe Bootstrap revision")
        # Transitional compatibility for public contract v11. Remove this branch only
        # after every supported caller has advanced beyond the legacy descriptor shape.
        repository = bootstrap.get("repository")
        commit = bootstrap.get("commit")
        if repository != protected_repository:
            raise ProjectForgeContractError(
                "Legacy public Bootstrap repository does not match protected Control Plane configuration"
            )
        if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
            raise ProjectForgeContractError(
                "Legacy generation.bootstrap.commit must be an exact lowercase 40-character Git SHA"
            )
        revision = commit

    return {
        "revision": revision,
        "protocolVersion": protocol_version,
        "catalogVersion": catalog_version,
    }


def verify_bootstrap_catalog(
    root: Path,
    *,
    protocol_version: int,
    catalog_version: int,
) -> dict[str, Any]:
    catalog_path = root / "catalog" / "CATALOG.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(catalog, dict):
        raise ProjectForgeContractError("Bootstrap catalog must be a JSON object")

    actual_protocol = (catalog.get("protocol") or {}).get("version")
    actual_catalog = catalog.get("catalogVersion")

    if actual_protocol != protocol_version:
        raise ProjectForgeContractError(
            "Bootstrap protocol mismatch: "
            f"expected {protocol_version!r}, found {actual_protocol!r}"
        )
    if actual_catalog != catalog_version:
        raise ProjectForgeContractError(
            "Bootstrap catalog mismatch: "
            f"expected {catalog_version!r}, found {actual_catalog!r}"
        )
    return catalog


def _write_github_output(values: dict[str, str]) -> None:
    destination = os.getenv("GITHUB_OUTPUT")
    if not destination:
        return
    with Path(destination).open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ProjectForgeContractError(f"Unsafe multiline GitHub output: {key}")
            handle.write(f"{key}={value}\n")


def resolve_optional_profiles(generation: dict[str, Any]) -> list[str]:
    # Missing advertisement is the rollback/default-off state. Only the exact
    # stable descriptor read supplying the source and version may advertise.
    profiles = generation.get("optionalProfiles", [])
    allowed = {"greenfield-household-project", "greenfield-household-feedback-project"}
    if (not isinstance(profiles, list)
            or not all(isinstance(p, str) and p in allowed for p in profiles)
            or len(set(profiles)) != len(profiles)):
        raise ProjectForgeContractError("Invalid public optional generation profiles")
    return profiles


def _resolve_command(args: argparse.Namespace) -> int:
    if args.source_mode == "nested-source" and args.descriptor.startswith(("https://", "http://")):
        raise ProjectForgeContractError("Standalone source requires the verified local descriptor snapshot")
    descriptor = _load_json_source(args.descriptor)
    bootstrap = resolve_bootstrap_generation(descriptor, source_mode=args.source_mode)
    values = {
        "bootstrap_revision": str(bootstrap["revision"]),
        "bootstrap_protocol_version": str(bootstrap["protocolVersion"]),
        "bootstrap_catalog_version": str(bootstrap["catalogVersion"]),
    }
    # Optional profile selection uses the package version from this same
    # descriptor read, rather than fetching a potentially different snapshot.
    generation = descriptor["generation"]
    stable_version = generation.get("packageVersion")
    values["stable_package_version"] = (
        stable_version if generation.get("package") == "@mriekki/project-forge"
        and isinstance(stable_version, str)
        and re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", stable_version)
        else ""
    )
    values["advertised_optional_profiles"] = json.dumps(resolve_optional_profiles(generation), separators=(",", ":"))
    _write_github_output(values)
    print(json.dumps(values, sort_keys=True))
    return 0


def _verify_command(args: argparse.Namespace) -> int:
    verify_bootstrap_catalog(
        args.root,
        protocol_version=args.protocol_version,
        catalog_version=args.catalog_version,
    )
    print("Accepted Bootstrap catalog matches public generation compatibility")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="project_forge_contract.py")
    commands = parser.add_subparsers(dest="command", required=True)

    resolve = commands.add_parser("resolve-bootstrap")
    resolve.add_argument("--descriptor", default=DEFAULT_DESCRIPTOR_URL)
    resolve.add_argument("--source-mode", choices=("legacy", "nested-source"), default="legacy")
    resolve.set_defaults(func=_resolve_command)

    verify = commands.add_parser("verify-bootstrap")
    verify.add_argument("--root", type=Path, required=True)
    verify.add_argument("--protocol-version", type=int, required=True)
    verify.add_argument("--catalog-version", type=int, required=True)
    verify.set_defaults(func=_verify_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (OSError, ValueError, ProjectForgeContractError) as exc:
        print(f"Project Forge contract error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
