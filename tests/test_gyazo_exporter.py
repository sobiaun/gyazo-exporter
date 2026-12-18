import base64
import csv
import errno
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gyazo_exporter as gx


class URLAndRedirectGuardTests(unittest.TestCase):
    def test_accepts_gyazo_https_hosts(self):
        for url in (
            "https://gyazo.com/a",
            "https://i.gyazo.com/a.png",
            "https://sub.domain.gyazo.com/path?q=1",
        ):
            with self.subTest(url=url):
                self.assertTrue(gx.valid_gyazo_url(url))

    def test_rejects_unsafe_or_malformed_urls(self):
        for url in (
            "http://gyazo.com/a",
            "https://gyazo.com.evil.example/a",
            "https://evilgyazo.com/a",
            "https://user@gyazo.com/a",
            "https://user:pass@gyazo.com/a",
            "https://xn--.gyazo.com/a",
            "https://%zz.gyazo.com/a",
            "not a url",
            "https:///missing-host",
        ):
            with self.subTest(url=url):
                self.assertFalse(gx.valid_gyazo_url(url))


class IDAndAliasTests(unittest.TestCase):
    @staticmethod
    def alias(payload):
        encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        return "header." + encoded + ".signature"

    def test_id_field_precedence_and_fallbacks(self):
        self.assertEqual(gx.get_image_id({"id": " first ", "image_id": "second"}), "first")
        self.assertEqual(gx.get_image_id({"id": True, "image_id": "second"}), "second")
        self.assertEqual(gx.get_image_id({"id": "  ", "image_id": False, "short_id": 123}), "123")
        self.assertEqual(gx.get_image_id({"alias_id": self.alias({"img": "from-img"})}), "from-img")
        self.assertEqual(gx.get_image_id({"alias_id": self.alias({"id": "from-id"})}), "from-id")

    def test_ignores_boolean_and_blank_alias_values(self):
        for value in (True, False, "", "   ", None):
            with self.subTest(value=value):
                self.assertIsNone(gx.get_image_id({"id": value, "image_id": value, "short_id": value}))
        self.assertIsNone(gx.get_image_id({"alias_id": self.alias({"img": True, "id": False})}))

    def test_rejects_malformed_and_oversized_aliases(self):
        self.assertEqual(gx.decode_alias_id("x" * (gx.MAX_ALIAS_LENGTH + 1)), {})
        for token in (
            "",
            "no-separator",
            "a.!.b",
            "a.@@@.b",
            "a." + "A" * (gx.MAX_ALIAS_LENGTH + 1) + ".b",
        ):
            with self.subTest(token=token[:30]):
                self.assertEqual(gx.decode_alias_id(token), {})


class FilenameAndTimestampTests(unittest.TestCase):
    def test_safe_component_sanitizes_and_clamps(self):
        result = gx.safe_component('  bad<>:"/\\|?*name.  ')
        self.assertNotRegex(result, r'[<>:"/\\|?*]')
        self.assertEqual(len(gx.safe_component("x" * 200, limit=24)), 24)
        self.assertEqual(gx.safe_component("..."), "Gyazo")

    def test_windows_reserved_device_names_are_prefixed(self):
        for name in ("CON", "NUL", "PRN", "AUX", "COM1", "COM9", "LPT1", "LPT9", "con.txt"):
            with self.subTest(name=name):
                self.assertTrue(gx.safe_component(name).startswith("_"))

    def test_parse_timestamp_normalizes_to_utc(self):
        expected = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        self.assertEqual(gx.parse_timestamp("2024-01-02T03:04:05Z"), expected)
        self.assertEqual(gx.parse_timestamp("2024-01-02T04:04:05+01:00").astimezone(timezone.utc), expected)
        self.assertEqual(gx.parse_timestamp("2024-01-02T03:04:05"), expected)
        self.assertIsNone(gx.parse_timestamp("not-a-date"))


class RetryAndCandidateTests(unittest.TestCase):
    def test_retry_after_numeric_and_caps(self):
        self.assertEqual(gx.retry_delay(0, "12"), 12.0)
        self.assertEqual(gx.retry_delay(0, "-4"), 0.0)
        self.assertEqual(gx.retry_delay(0, "999"), 60.0)

    def test_retry_after_http_date_and_backoff_fallback(self):
        future = datetime.now(timezone.utc) + timedelta(seconds=20)
        delay = gx.retry_delay(0, format_datetime(future, usegmt=True))
        self.assertGreater(delay, 10.0)
        self.assertLessEqual(delay, 25.0)
        with mock.patch.object(gx.random, "random", return_value=0.25):
            self.assertEqual(gx.retry_delay(2, "invalid"), 4.25)

    def test_extension_and_candidates_dedupe(self):
        self.assertEqual(gx.extension_from_response("https://i.gyazo.com/a.webp", "image/png"), ".webp")
        self.assertEqual(gx.extension_from_response("https://i.gyazo.com/a", "image/jpeg; charset=utf-8"), ".jpg")
        candidates = gx.download_candidates(
            {
                "original_url": "https://i.gyazo.com/a.png",
                "url": "https://evil.example/a.png",
                "non_cropped_thumb": {"url": "https://i.gyazo.com/a.png"},
            },
            "a",
        )
        self.assertEqual(candidates, [("https://i.gyazo.com/a.png", "api:original_url")])


class ResumeAndIntegrityTests(unittest.TestCase):
    def test_file_is_complete_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"payload"
            digest = hashlib.sha256(data).hexdigest()
            (root / "img.png").write_bytes(data)
            row = {
                "image_id": "1",
                "filename": "img.png",
                "downloaded_bytes": str(len(data)),
                "sha256": digest,
                "status": "downloaded",
            }
            self.assertTrue(gx.file_is_complete(root, row, verify=True))
            self.assertFalse(gx.file_is_complete(root, {**row, "sha256": "0" * 64}, verify=True))
            self.assertFalse(gx.file_is_complete(root, {**row, "filename": "../escape.png"}, verify=False))


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "manifest.csv"

    def tearDown(self):
        self._dir.cleanup()

    @staticmethod
    def row(image_id, filename=None):
        return {
            "image_id": image_id,
            "filename": filename or f"{image_id}.png",
            "created_at": "2024-01-02T03:04:05Z",
            "source_url": f"https://i.gyazo.com/{image_id}.png",
            "downloaded_bytes": "3",
            "sha256": "abc",
            "quality_source": "standard",
            "status": "downloaded",
            "error": "",
        }

    def test_journal_overrides_and_rejects_malformed_rows(self):
        gx.write_manifest(self.path, {"ok": self.row("ok")})
        journal = gx.manifest_journal_path(self.path)
        short = "short," + ",".join(["x"] * (len(gx.MANIFEST_FIELDS) - 2))
        wide = ",".join(["wide"] + ["x"] * (len(gx.MANIFEST_FIELDS) - 1) + ["extra"])
        with journal.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=gx.MANIFEST_FIELDS)
            writer.writeheader()
            writer.writerow(self.row("valid", "valid2.png"))
            handle.write(short + "\n")
            handle.write(wide + "\n")
        loaded = gx.load_manifest(self.path)
        self.assertEqual(loaded["valid"]["filename"], "valid2.png")
        self.assertNotIn("short", loaded)
        self.assertNotIn("wide", loaded)

    def test_compaction_sorts_and_removes_journal(self):
        gx.append_manifest_updates(
            self.path,
            {"z": self.row("z"), "a": self.row("a"), "B": self.row("B")},
        )
        gx.write_manifest(self.path, gx.load_manifest(self.path))
        self.assertFalse(gx.manifest_journal_path(self.path).exists())
        with self.path.open(encoding="utf-8-sig", newline="") as handle:
            ids = [row["image_id"] for row in csv.DictReader(handle)]
        # Case-folded order puts lowercase "a" before uppercase "B".
        self.assertEqual(ids, ["a", "B", "z"])


class PublishingTests(unittest.TestCase):
    def test_hard_link_publish_and_collision_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t1 = root / "t1"
            t1.write_bytes(b"one")
            first = gx.publish_without_overwrite(t1, root, "Gyazo", "abc", ".png")
            t2 = root / "t2"
            t2.write_bytes(b"two")
            second = gx.publish_without_overwrite(t2, root, "Gyazo", "abc", ".png")
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), b"one")
            self.assertEqual(second.read_bytes(), b"two")

    def test_unsupported_hard_link_filesystem_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            temp = root / "temp"
            temp.write_bytes(b"data")
            with mock.patch.object(gx.os, "link", side_effect=OSError(errno.EPERM, "denied")):
                with self.assertRaisesRegex(RuntimeError, "link"):
                    gx.publish_without_overwrite(temp, root, "Gyazo", "abc", ".png")


class CLITests(unittest.TestCase):
    def test_parse_args(self):
        args = gx.parse_args(["--output", "backup", "--workers", "2", "--per-page", "50", "--verify"])
        self.assertEqual(args.output, Path("backup"))
        self.assertEqual(args.workers, 2)
        self.assertEqual(args.per_page, 50)
        self.assertTrue(args.verify)

    def test_main_missing_cookie_returns_two(self):
        with mock.patch.dict(os.environ, {"GYAZO_SESSION": ""}, clear=False), \
             mock.patch.object(gx, "getpass", return_value=""):
            self.assertEqual(gx.main(["--output", "unused-test-output"]), 2)

    def test_main_keyboard_interrupt_returns_130(self):
        class FakeFuture:
            def cancel(self):
                return True

        class FakePool:
            def __init__(self, *args, **kwargs):
                pass
            def submit(self, *args, **kwargs):
                return FakeFuture()
            def shutdown(self, *args, **kwargs):
                pass

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"GYAZO_SESSION": "test-cookie"}), \
             mock.patch.object(gx, "collect_images", return_value=[{"id": "one"}]), \
             mock.patch.object(gx, "download_one", return_value={}), \
             mock.patch.object(gx, "ThreadPoolExecutor", FakePool), \
             mock.patch.object(gx, "wait", side_effect=KeyboardInterrupt):
            self.assertEqual(gx.main(["--output", tmp]), 130)


if __name__ == "__main__":
    unittest.main(verbosity=2)