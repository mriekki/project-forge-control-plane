from __future__ import annotations
import hashlib
import json
import os
import subprocess
import sys
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from bootstrap_operational_source import (inventory, materialize_qualified, verify_proof,
    resolve_operational_policy, bootstrap_sha256, run_materialize, SNAPSHOT_FILE, PROOF_FILE)
from bootstrap_source_binding import SourceBindingError
from public_contract import REQUIRED_DOCUMENTS, DEFAULT_DESCRIPTOR_URL, PublicContractError


def fixture():
    rev = "a" * 40
    snapshot = "chatgpt/contracts/v19"
    projection = {"bootstrapRevision": rev}
    for label, path in (("schema", "schemas/project-requirements.schema.json"),
                        ("validator", "tools/project_requirements.py")):
        projection[label] = {"path": path, "sha256": "b" * 64,
                             "url": "https://raw.githubusercontent.com/mriekki/project-forge-platform/"
                             + "c" * 40 + "/chatgpt/bootstrap-contracts/" + Path(path).name}
    descriptor = {"schemaVersion": 1, "channel": "stable", "contractVersion": 19,
                  "snapshotPath": snapshot,
                  "documents": [{"path": snapshot + "/" + name, "sha256": "d" * 64}
                                for name in sorted(REQUIRED_DOCUMENTS)],
                  "controlPlane": {"repository": "mriekki/project-forge-control-plane"},
                  "generation": {"manifestFilename": "PROJECT_BOOTSTRAP.json",
                                 "bootstrap": {"revision": rev, "protocolVersion": 12,
                                               "catalogVersion": 13, "portableRequirements": projection},
                                 "package": "@mriekki/project-forge", "packageVersion": "4.36.0",
                                 "profile": "greenfield-project", "bootstrapProtocolVersion": 12},
                  "bootstrapUrl": DEFAULT_DESCRIPTOR_URL}
    binding = {"schemaVersion": 1, "mode": "nested-source", "logicalRevision": rev,
               "sourceTree": "e" * 40, "repository": "example/selected", "repositoryId": 2,
               "sourceCommit": "f" * 40, "sourceRoot": "components/bootstrap"}
    policy = {"schemaVersion": 2, "bootstrapSha256": bootstrap_sha256(descriptor), "binding": binding}
    return descriptor, policy


def encoded(value):
    return json.dumps(value).encode("utf-8")


def observation(binding, count):
    return {"result": "BOOTSTRAP_SOURCE_BINDING_MATCH", "logicalRevision": binding["logicalRevision"],
            "sourceBindingActivated": False, "generationAuthorized": False,
            "productionAuthorized": False, "fileCount": count}


def qualify_fixture(binding, descriptor, jwt, destination):
    selected = destination / binding["sourceRoot"]
    selected.mkdir(parents=True)
    (selected / "entry.py").write_text("print('fixture')\n")
    (selected / "data.json").write_text('{"version":12}\n')
    os.chmod(selected / "entry.py", 0o755)
    return observation(binding, 2)

class OperationalSourceTests(unittest.TestCase):
    def test_package_only_release_does_not_require_rebinding_but_bootstrap_change_does(self):
        descriptor, policy = fixture()
        selected, _ = resolve_operational_policy(encoded(policy), encoded(descriptor))
        self.assertEqual(selected, policy["binding"])
        descriptor["generation"]["packageVersion"] = "4.56.0"
        selected, resolved = resolve_operational_policy(encoded(policy), encoded(descriptor))
        self.assertEqual(selected, policy["binding"])
        self.assertEqual(resolved["generation"]["packageVersion"], "4.56.0")
        for field, value in (("revision", "9" * 40), ("catalogVersion", 14), ("protocolVersion", 13)):
            with self.subTest(field=field):
                fresh, policy = fixture()
                fresh["generation"]["bootstrap"][field] = value
                if field == "protocolVersion":
                    fresh["generation"]["bootstrapProtocolVersion"] = value
                with self.assertRaises(SourceBindingError):
                    resolve_operational_policy(encoded(policy), encoded(fresh))
        fresh, policy = fixture()
        fresh["generation"]["bootstrap"]["portableRequirements"]["schema"]["sha256"] = "0" * 64
        with self.assertRaises(SourceBindingError):
            resolve_operational_policy(encoded(policy), encoded(fresh))

    def test_policy_and_full_public_contract_remain_fail_closed(self):
        for change in ({"schemaVersion": 1}, {"schemaVersion": True}, {"bootstrapSha256": "0" * 64},
                       {"original": {}}, {"candidate": {}}, {"binding": None}):
            descriptor, policy = fixture()
            with self.subTest(change=change), self.assertRaises(SourceBindingError):
                resolve_operational_policy(encoded({**policy, **change}), encoded(descriptor))
        for change in ({"mode": "original-owner", "sourceRoot": "", "sourceCommit": "a" * 40},
                       {"sourceRoot": "../escape"}, {"sourceCommit": "main"},
                       {"repositoryId": True}, {"sourceTree": "not-a-tree"}, {"logicalRevision": "0" * 40}):
            descriptor, policy = fixture()
            policy["binding"].update(change)
            with self.subTest(change=change), self.assertRaises(SourceBindingError):
                resolve_operational_policy(encoded(policy), encoded(descriptor))
        descriptor, policy = fixture()
        with self.assertRaises(SourceBindingError):
            resolve_operational_policy(b'{"schemaVersion":2,"schemaVersion":2}', encoded(descriptor))
        descriptor["documents"].pop()
        with self.assertRaises(PublicContractError):
            resolve_operational_policy(encoded(policy), encoded(descriptor))
        descriptor, policy = fixture()
        descriptor["generation"]["packageVersion"] = "latest"
        with self.assertRaises(PublicContractError):
            resolve_operational_policy(encoded(policy), encoded(descriptor))

    def test_exact_candidate_preserves_content_and_logical_revision_without_target_token(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            dest=root/"bootstrap"
            descriptor, policy = fixture()
            raw = encoded(descriptor)
            calls = []
            def qualify_once(binding, descriptor, jwt, destination):
                calls.append(binding)
                self.assertEqual(binding, policy["binding"])
                return qualify_fixture(binding, descriptor, jwt, destination)
            def materialize(binding, descriptor, client, key, scratch, output):
                return materialize_qualified(binding, descriptor, client, key, scratch, output,
                    jwt_fn=lambda *a: "test-jwt", qualify_fn=qualify_once)
            env = {"PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED": "true",
                   "GITHUB_REPOSITORY": "mriekki/project-forge-control-plane",
                   "PROTECTED_OPERATIONAL_BINDINGS": encoded(policy).decode(),
                   "APP_CLIENT_ID": "fixture-client", "APP_PRIVATE_KEY": "fixture-key"}
            # No legacy source or target credentials are present.
            with patch.dict(os.environ, env, clear=True), \
                    patch("bootstrap_operational_source.fetch", return_value=raw) as fetch, \
                    patch("bootstrap_operational_source.verify_public_bytes") as public, \
                    patch("bootstrap_operational_source.materialize_qualified", side_effect=materialize):
                run_materialize(dest, root)
                public.assert_called_once_with(descriptor)
                fetch.assert_called_once_with(DEFAULT_DESCRIPTOR_URL)
                self.assertNotIn("APP_PRIVATE_KEY", os.environ)
                self.assertNotIn("PROTECTED_OPERATIONAL_BINDINGS", os.environ)
            self.assertEqual(calls, [policy["binding"]])
            result = json.loads((root / PROOF_FILE).read_bytes())
            self.assertEqual(result["logicalRevision"],"a"*40)
            self.assertFalse(result["targetWritten"])
            self.assertEqual(result["sourceFileCount"],2)
            self.assertEqual(inventory(dest)["entry.py"][0],"100755")
            self.assertEqual((root / SNAPSHOT_FILE).read_bytes(), raw)
            self.assertEqual(result["descriptorSha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual((root / SNAPSHOT_FILE).stat().st_mode & 0o777, 0o600)
            self.assertEqual((root / PROOF_FILE).stat().st_mode & 0o777, 0o600)
            with patch("bootstrap_operational_source.fetch", return_value=raw):
                self.assertTrue(verify_proof(root,"a"*40,dest))
                with self.assertRaises(SourceBindingError):
                    verify_proof(root, "b" * 40, dest)
            descriptor["generation"]["packageVersion"] = "4.56.0"
            with patch("bootstrap_operational_source.fetch", return_value=encoded(descriptor)):
                with self.assertRaisesRegex(SourceBindingError, "descriptor changed"):
                    verify_proof(root, "a" * 40, dest)
            (root / SNAPSHOT_FILE).write_bytes(raw + b" ")
            with self.assertRaises(SourceBindingError):
                verify_proof(root, "a" * 40, dest)
            (root / SNAPSHOT_FILE).write_bytes(raw)
            (dest/"entry.py").write_text("drift")
            with patch("bootstrap_operational_source.fetch", return_value=raw):
                with self.assertRaises(SourceBindingError):
                    verify_proof(root,"a"*40,dest)

    def test_public_byte_failure_prevents_source_access(self):
        descriptor, policy = fixture()
        env = {"PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED": "true",
               "GITHUB_REPOSITORY": "mriekki/project-forge-control-plane",
               "PROTECTED_OPERATIONAL_BINDINGS": encoded(policy).decode(),
               "APP_CLIENT_ID": "fixture-client", "APP_PRIVATE_KEY": "fixture-key"}
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, env, clear=True), \
                patch("bootstrap_operational_source.fetch", return_value=encoded(descriptor)), \
                patch("bootstrap_binding_preview.fetch", return_value=b"incorrect immutable bytes"), \
                patch("bootstrap_operational_source.materialize_qualified") as materialize:
            root = Path(temp)
            with self.assertRaises(SourceBindingError):
                run_materialize(root / "bootstrap", root)
            materialize.assert_not_called()
            self.assertFalse((root / "bootstrap").exists())
            self.assertFalse((root / SNAPSHOT_FILE).exists())

    def test_witness_failure_leaves_no_materialized_source(self):
        descriptor, policy = fixture()
        env = {"PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED": "true",
               "GITHUB_REPOSITORY": "mriekki/project-forge-control-plane",
               "PROTECTED_OPERATIONAL_BINDINGS": encoded(policy).decode(),
               "APP_CLIENT_ID": "fixture-client", "APP_PRIVATE_KEY": "fixture-key"}
        def materialize(binding, descriptor, client, key, scratch, output):
            return materialize_qualified(binding, descriptor, client, key, scratch, output,
                jwt_fn=lambda *a: "test-jwt", qualify_fn=qualify_fixture)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, env, clear=True), \
                patch("bootstrap_operational_source.fetch", return_value=encoded(descriptor)), \
                patch("bootstrap_operational_source.verify_public_bytes"), \
                patch("bootstrap_operational_source.materialize_qualified", side_effect=materialize), \
                patch("bootstrap_operational_source.write_private", side_effect=OSError("fixture")):
            root = Path(temp)
            with self.assertRaises(OSError):
                run_materialize(root / "bootstrap", root)
            self.assertFalse((root / "bootstrap").exists())

    def test_wrong_qualifier_or_existing_destination_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            descriptor, policy = fixture()
            def mismatch(binding,*unused):
                return {"result": "wrong"}
            with self.assertRaises(SourceBindingError):
                materialize_qualified(policy["binding"],descriptor,None,None,root,root/"bootstrap",
                    jwt_fn=lambda *a:"jwt",qualify_fn=mismatch)
            self.assertFalse((root/"bootstrap").exists())
            (root/"bootstrap").mkdir()
            with self.assertRaises(SourceBindingError):
                materialize_qualified(policy["binding"],descriptor,None,None,root,root/"bootstrap",
                    jwt_fn=lambda *a:"jwt",qualify_fn=mismatch)

    def test_partial_copy_is_removed_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            descriptor, policy = fixture()
            def interrupted(src,destination,**kwargs):
                destination.mkdir()
                (destination/"partial.txt").write_text("incomplete")
                raise OSError("interrupted")
            with patch("bootstrap_operational_source.shutil.copytree", side_effect=interrupted):
                with self.assertRaises(OSError):
                    materialize_qualified(policy["binding"],descriptor,None,None,root,root/"bootstrap",
                        jwt_fn=lambda *a:"jwt",qualify_fn=qualify_fixture)
            self.assertFalse((root/"bootstrap").exists())

    def test_link_and_excess_files_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/"source.txt").write_text("normal")
            (root/"link").symlink_to(root/"source.txt")
            with self.assertRaises(SourceBindingError):
                inventory(root)


    def test_adversarial_variable_remains_inert_shell_data(self):
        with tempfile.TemporaryDirectory() as temp:
            target=Path(temp)/"must-not-exist"
            hostile='true"; touch '+str(target)+'; echo "'
            command='if [ "$PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED" = "true" ]; then exit 99; fi'
            result=subprocess.run(["bash","--noprofile","--norc","-c",command],
                env={"PATH": os.environ.get("PATH","/usr/bin"),
                     "PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED":hostile},
                capture_output=True,check=False)
            self.assertEqual(result.returncode,0)
            self.assertFalse(target.exists())

    def test_workflow_default_off_and_target_token_after_source_revocation(self):
        workflow=Path(__file__).resolve().parents[1]/".github/workflows/generate-project.yml"
        raw=workflow.read_text()
        self.assertIn("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED",raw)
        self.assertIn("PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED: ${{ vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED }}",raw)
        self.assertIn('if [ "$PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED" = \'true\' ]; then',raw)
        self.assertNotIn('if [ "${{ vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED }}" = \'true\' ]; then',raw)
        self.assertIn("BOOTSTRAP_OPERATIONAL_SOURCE_BINDING",raw)
        self.assertIn("bootstrap_operational_source.py materialize",raw)
        self.assertIn("bootstrap_operational_source.py verify",raw)
        source=raw.index("Qualify approved monorepo Bootstrap source (separate gate)")
        resolve=raw.index("Resolve accepted Bootstrap generation pin")
        verify=raw.index("Verify accepted Bootstrap source and catalog")
        target=raw.index("Create target installation token")
        self.assertLess(source,resolve)
        self.assertLess(resolve,verify)
        self.assertLess(verify,target)
        self.assertNotIn("BOOTSTRAP_SOURCE_REPOSITORY",raw[source:resolve])
        self.assertNotIn("ORIGINAL_REPOSITORY",raw[source:resolve])
        self.assertIn('--descriptor "$RUNNER_TEMP/pf-bootstrap-operational-descriptor.json"',raw[resolve:verify])
        self.assertIn("--source-mode nested-source",raw[resolve:verify])
        self.assertIn("vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED != 'true' && secrets.BOOTSTRAP_SOURCE_REPOSITORY || ''",raw[resolve:verify])
        identity=raw.index("Resolve protected Bootstrap source identity")
        self.assertIn("if: vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED != 'true'",raw[identity:source])
        self.assertIn("if: vars.PF_BOOTSTRAP_MONOREPO_SOURCE_ENABLED != 'true'",raw)
