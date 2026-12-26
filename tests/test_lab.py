import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from kubernetes import stage_restore, verify_backup
from lab import confirmed_inventory, public_cidr
from portal import verify_portal


class BackupTest(unittest.TestCase):
    def validate(self, revision, include_snapshot=True, restore=False, extra=None):
        files = {
            "status.json": json.dumps({"revision": revision}).encode(),
            "portal.yaml": b"portal",
            "volumes.yaml": b"volumes",
            "kubernetes/pki/ca.crt": b"certificate",
            "kubernetes/pki/ca.key": b"synthetic key",
            "kubernetes/manifests/etcd.yaml": b"etcd",
        }
        if include_snapshot:
            files["etcd.db"] = b"snapshot"
        files.update(extra or {})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                for name, body in files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(body)
                    archive.addfile(info, io.BytesIO(body))
            if restore:
                staged = path.with_name("staged.tar.gz")
                self.assertEqual(len(stage_restore(path, staged)), 64)
                with tarfile.open(staged) as archive:
                    self.assertEqual(archive.getmember("kubernetes/pki/ca.key").mode, 0o600)
                    self.assertNotIn("portal.yaml", archive.getnames())
            else:
                verify_backup(path)

    def test_backup_manifest_and_snapshot(self):
        self.validate(12)

    def test_backup_rejects_missing_snapshot(self):
        with self.assertRaises((KeyError, RuntimeError)):
            self.validate(12, include_snapshot=False)

    def test_backup_rejects_empty_etcd(self):
        with self.assertRaises(RuntimeError):
            self.validate(0)

    def test_restore_stages_only_required_files(self):
        self.validate(12, restore=True)

    def test_restore_rejects_paths_outside_archive(self):
        with self.assertRaises(RuntimeError):
            self.validate(12, restore=True, extra={"kubernetes/pki/../../outside": b"invalid"})


class AccessTest(unittest.TestCase):
    def test_accepts_public_single_ipv4(self):
        self.assertEqual(public_cidr("8.8.8.8/32"), "8.8.8.8/32")

    def test_rejects_private_or_wide_network(self):
        for cidr in ("10.0.0.1/32", "0.0.0.0/0", "224.1.1.1/32", "::1/128"):
            with self.subTest(cidr=cidr), self.assertRaises(ValueError):
                public_cidr(cidr)

    def test_rejects_foreign_resource(self):
        state = {"resources": [{"mode": "managed", "type": "yandex_function",
                                "instances": [{"attributes": {"id": "id", "name": "other"}}]}]}
        with self.assertRaises(RuntimeError):
            confirmed_inventory(state)


class PortalTest(unittest.TestCase):
    def test_requires_all_cards(self):
        materials = Path(__file__).resolve().parents[1] / "portal/materials.xml"
        with self.assertRaises(RuntimeError):
            list(verify_portal(materials, "8.8.8.8", lambda url: "<html></html>"))
