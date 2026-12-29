from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from kubernetes import stage_restore, verify_backup
from lab import Lab, confirmed_inventory, public_cidr
from portal import verify_access, verify_portal
from progress import Stage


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
    def test_current_project_card_opens_its_article(self):
        from html import escape
        from xml.etree import ElementTree

        materials = Path(__file__).resolve().parents[1] / "portal/materials.xml"
        namespace = "{http://wordpress.org/export/1.2/}"
        home = "http://8.8.8.8/"
        pages = {}
        cards = []
        for item in ElementTree.parse(materials).findall("./channel/item"):
            slug = item.findtext(namespace + "post_name")
            title = escape(item.findtext("title"))
            url = f"{home}articles/{slug}/"
            cards.append(f'<article class="lesson-card"><a href="{url}">{title}</a></article>')
            pages[url] = f"<article><h2>{title}</h2></article>"
        pages[home] = "".join(cards)
        slugs = list(verify_portal(materials, "8.8.8.8", pages.__getitem__))
        self.assertEqual(len(slugs), 12)
        self.assertEqual(slugs[-1], "kubernetes-portal")

    def test_requires_all_cards(self):
        materials = Path(__file__).resolve().parents[1] / "portal/materials.xml"
        with self.assertRaises(RuntimeError):
            list(verify_portal(materials, "8.8.8.8", lambda url: "<html></html>"))

    def test_http_browsing_and_https_administration(self):
        http = "http://8.8.8.8"
        https = "https://8.8.8.8"
        responses = {
            (http + "/wp-login.php", "GET"): (301, {"Location": https + "/wp-login.php"}, ""),
            (http + "/wp-admin/", "GET"): (301, {"Location": https + "/wp-admin/"}, ""),
            (http + "/", "POST"): (405, {}, ""),
            (http + "/wp-login.php", "POST"): (405, {}, ""),
            (http + "/?rest_route=/wp/v2/posts", "GET"): (404, {}, ""),
            (http + "/wp-content/themes/otus-portal/style.css", "GET"): (200, {}, "Theme Name: OTUS"),
            (https + "/wp-login.php", "GET"): (200, {}, '<form id="loginform">'),
            (https + "/wp-admin/", "GET"): (302, {"Location": https + "/wp-login.php?redirect_to=admin"}, ""),
        }

        def request(url, method="GET"):
            return responses[url, method]

        verify_access("8.8.8.8", request)
        responses[http + "/wp-login.php", "POST"] = (200, {}, "")
        with self.assertRaisesRegex(RuntimeError, "POST"):
            verify_access("8.8.8.8", request)


class ProgressTest(unittest.TestCase):
    def test_wait_message_appears_before_failure(self):
        from threading import Event

        waiting = Event()
        output = io.StringIO()
        write = output.write

        def record(message):
            if " [ожидание]" in message:
                waiting.set()
            return write(message)

        output.write = record
        with redirect_stdout(output), self.assertRaises(RuntimeError):
            with Stage("Проверка", interval=0.01):
                if not waiting.wait(2):
                    self.fail("Сообщение ожидания не появилось во время операции")
                raise RuntimeError("synthetic-secret")
        self.assertIn("[начало]", output.getvalue())
        self.assertRegex(output.getvalue(), r"^\d{2}:\d{2}:\d{2} \[начало\]")
        self.assertIn("[ошибка]", output.getvalue())
        self.assertNotIn("[готово]", output.getvalue())
        self.assertNotIn("synthetic-secret", output.getvalue())

    def test_remote_stage_reports_only_known_markers(self):
        lab = object.__new__(Lab)
        lab.ssh = Mock(return_value="active\nsuccess\nDZ12_STAGE:portal-ingress\nDZ12_STAGE:synthetic-secret")
        output = io.StringIO()
        with redirect_stdout(output):
            lab.wait_job("dz12-edge", "portal")
        self.assertIn("[этап] dz12-edge: Запуск HTTP и HTTPS для портала", output.getvalue())
        self.assertNotIn("synthetic-secret", output.getvalue())
