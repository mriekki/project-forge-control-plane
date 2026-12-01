import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from adoption_source_transport import qualify_transport, resolve_policy, verify_checkout
from bootstrap_source_binding import SourceBindingError
from bootstrap_source_transport import PERMISSIONS


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args],
                                   stderr=subprocess.DEVNULL).decode().strip()


def fixture():
    schema = {"properties": {"adoptionKit": {"properties": {"protocolVersion": {"const": 1}}}}}
    artifacts = {"schema": json.dumps(schema, indent=2).encode(),
                 "operationsSchema": b'{"type":"object"}'}
    projection = {}
    for key, path in (("schema", "schema/project-adoption.schema.json"),
                      ("operationsSchema", "schema/project-forge-operations.schema.json")):
        projection[key] = {"path": path, "sha256": hashlib.sha256(artifacts[key]).hexdigest(),
                           "url": "https://raw.githubusercontent.com/mriekki/project-forge-platform/"
                                  + "a" * 40 + "/chatgpt/adoption-contracts/" + Path(path).name}
    descriptor = {"schemaVersion": 1, "channel": "stable",
                  "controlPlane": {"repository": "mriekki/project-forge-control-plane"},
                  "adoption": {"manifestFilename": "PROJECT_ADOPTION.json",
                               "kit": {"revision": "b" * 40, "protocolVersion": 1},
                               "contract": projection}}
    raw = json.dumps(descriptor).encode()
    original = {"schemaVersion": 1, "mode": "original-owner", "logicalRevision": "b" * 40,
                "repository": "example/legacy", "repositoryId": 1, "sourceCommit": "b" * 40,
                "sourceTree": "c" * 40, "sourceRoot": ""}
    nested = dict(original, mode="nested-source", repository="example/source", repositoryId=2,
                  sourceCommit="d" * 40, sourceRoot="evidence/adoption")
    return raw, artifacts, {"schemaVersion": 1, "descriptorSha256": hashlib.sha256(raw).hexdigest(),
                            "original": original, "candidate": nested}


class AdoptionSourceTransportTests(unittest.TestCase):
    def test_exact_protected_pair_and_public_projections(self):
        raw, artifacts, policy = fixture()
        self.assertEqual(resolve_policy(policy, raw, artifacts)["kit"]["revision"], "b" * 40)
        for mutation in (lambda p: p["candidate"].update(sourceTree="f" * 40),
                         lambda p: p["candidate"].update(sourceRoot="../escape"),
                         lambda p: p["candidate"].update(repositoryId=1),
                         lambda p: p["original"].update(sourceCommit="f" * 40),
                         lambda p: p.update(descriptorSha256="f" * 64)):
            bad = copy.deepcopy(policy)
            mutation(bad)
            with self.assertRaises(SourceBindingError):
                resolve_policy(bad, raw, artifacts)
        with self.assertRaises(SourceBindingError):
            resolve_policy(policy, raw, {**artifacts, "schema": b"{}"})

    def test_local_git_exact_tree_semantic_schema_and_extra_paths(self):
        raw, artifacts, policy = fixture()
        adoption = resolve_policy(policy, raw, artifacts)
        for mode in ("original", "candidate"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                checkout = Path(tmp)
                git(checkout, "init", "-q")
                binding = policy[mode].copy()
                root = checkout / binding["sourceRoot"]
                (root / "schema").mkdir(parents=True)
                (root / "installer").mkdir()
                (root / "schema/project-adoption.schema.json").write_text(
                    json.dumps(json.loads(artifacts["schema"]), separators=(",", ":")))
                (root / "schema/project-forge-operations.schema.json").write_bytes(artifacts["operationsSchema"])
                (root / "installer/apply-project-adoption.py").write_text("raise RuntimeError('must never execute')")
                (root / ".gitignore").write_text("ignored*\n")
                git(checkout, "add", "-A")
                git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "fixture")
                binding["sourceCommit"] = git(checkout, "rev-parse", "HEAD")
                tree = "HEAD:" + binding["sourceRoot"] if binding["sourceRoot"] else "HEAD^{tree}"
                binding["sourceTree"] = git(checkout, "rev-parse", tree)
                self.assertEqual(verify_checkout(checkout, binding, adoption, artifacts)["fileCount"], 4)
                (root / "ignored-extra").mkdir()
                with self.assertRaises(SourceBindingError):
                    verify_checkout(checkout, binding, adoption, artifacts)
                (root / "ignored-extra").rmdir()
                (root / "ignored-link").symlink_to(root / ".gitignore")
                with self.assertRaises(SourceBindingError):
                    verify_checkout(checkout, binding, adoption, artifacts)

    def test_source_tokens_scoped_sequential_and_revoked_on_failure(self):
        for failure in (None, "permissions", "scope", "proof", "revoke"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                raw, artifacts, policy = fixture()
                events = []
                current = {}
                def request(method, endpoint, credential, body=None):
                    events.append(method + " " + endpoint)
                    if method == "POST":
                        self.assertFalse(current)
                        rid = body["repository_ids"][0]
                        self.assertEqual(body["permissions"], {"contents": "read"})
                        binding = policy["original" if rid == 1 else "candidate"]
                        repo = {"id": rid, "full_name": binding["repository"],
                                "private": True, "archived": False}
                        current.update(repo=repo, token="synthetic-token")
                        return {"token": current["token"], "repositories": [repo],
                                "permissions": {"contents": "write"} if failure == "permissions"
                                else PERMISSIONS}
                    if method == "DELETE":
                        self.assertEqual(credential, current["token"])
                        current.clear()
                        return {} if failure == "revoke" else None
                    if endpoint.endswith("/installation"):
                        return {"id": 7, "account": {"login": "example"}, "suspended_at": None}
                    self.assertEqual(credential, current["token"])
                    if endpoint.startswith("/installation/repositories"):
                        return {"total_count": 2 if failure == "scope" else 1,
                                "repositories": [current["repo"]]}
                    return current["repo"]
                def checkout(binding, token, destination):
                    events.append("checkout")
                    destination.mkdir()
                def verify(*args):
                    events.append("verify")
                    if failure == "proof":
                        raise ValueError("private detail must not escape")
                    return {"same": True}
                if failure is None:
                    self.assertEqual(qualify_transport(policy, raw, artifacts, "synthetic-jwt", tmp,
                                      request=request, checkout=checkout, verify=verify), {"same": True})
                    self.assertEqual(events.count("checkout"), 2)
                    self.assertEqual(events.count("DELETE /installation/token"), 2)
                else:
                    with self.assertRaises(SourceBindingError) as ctx:
                        qualify_transport(policy, raw, artifacts, "synthetic-jwt", tmp,
                                          request=request, checkout=checkout, verify=verify)
                    self.assertNotIn("private detail", str(ctx.exception))
                    self.assertEqual(events.count("DELETE /installation/token"), 1)
                    if failure in ("permissions", "scope"):
                        self.assertNotIn("checkout", events)
                self.assertEqual(list(Path(tmp).iterdir()), [])
