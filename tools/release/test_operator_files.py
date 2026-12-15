"""Exercise a real operator directory with an immutable fixture release."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import operator_files as package
from release_plan import ReleaseRejected, file_hash


class OperatorFilesTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.release = self.root / "candidate"
        self.operator = self.root / "operator"
        self.script = Path("tools/release/operator_deploy.py")
        self.check = Path("tools/release/checks/fixture_checks.py")
        self.module = Path("packages/server/src/taskboard_server/site_branding.py")
        self.put(self.operator, self.script, "prior")
        self.put(self.operator, "tools/release/deploy_hosted.py", "prior launcher")
        self.put(self.operator, self.check, "independent")
        self.put(self.release, self.script, "candidate")
        self.put(self.release, self.check, "new check")
        self.put(self.release, self.module, "module")
        self.put(self.release, "tools/release/compatibility_browser.mjs", "browser")
        self.put(self.release, "tools/release/deploy_hosted.py", "launcher")
        self.put(self.release, "web/dist/index.html", "web")
        self.digest = self.manifest()

    @staticmethod
    def put(root, relative, value):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def manifest(self):
        manifest = self.release / "SHA256SUMS"
        manifest.write_text("".join(
            f"{file_hash(path)}  {path.relative_to(self.release)}\n"
            for path in sorted(self.release.rglob("*")) if path.is_file() and path != manifest
        ))
        return file_hash(manifest)

    def install(self):
        return package.install(self.release, self.digest, self.operator)

    def test_commit_preserves_pinned_checks_and_web_only_release_skips_exchange(self):
        self.operator.chmod(0o700)
        self.assertIsNone(package.pending(self.operator))
        self.assertTrue(self.install())
        self.assertEqual(self.operator.stat().st_mode & 0o777, 0o700)
        self.assertEqual(package.pending(self.operator), self.digest)
        self.assertFalse(self.operator.is_symlink())
        self.assertEqual((self.operator / "tools/release/compatibility_browser.mjs").read_text(), "browser")
        self.assertEqual((self.operator / self.script).read_text(), "candidate")
        self.assertEqual((self.operator / self.module).read_text(), "module")
        self.assertEqual((self.operator / self.check).read_text(), "independent")
        self.assertFalse((self.operator / "web").exists())
        self.assertTrue(package.finish(self.operator))
        self.assertFalse(package.finish(self.operator))
        self.assertIsNone(package.pending(self.operator))
        inode = self.operator.stat().st_ino
        self.put(self.release, "web/dist/index.html", "next")
        self.digest = self.manifest()
        self.assertFalse(self.install())
        self.assertFalse(package.restore(self.operator))
        self.assertEqual(self.operator.stat().st_ino, inode)

    def test_replay_and_reverse_keep_the_original_directory(self):
        prior = self.operator.stat().st_ino
        self.assertTrue(self.install())
        active = self.operator.stat().st_ino
        self.assertTrue(self.install())
        self.assertEqual(self.operator.stat().st_ino, active)
        self.put(self.release, self.script, "another candidate")
        self.digest = self.manifest()
        with self.assertRaises(ReleaseRejected):
            self.install()
        self.assertTrue(package.restore(self.operator))
        self.assertFalse(package.restore(self.operator))
        self.assertEqual(self.operator.stat().st_ino, prior)
        self.assertEqual((self.operator / self.script).read_text(), "prior")

    def test_interrupted_before_exchange_can_resume_or_roll_back(self):
        with patch.object(package, "_exchange", side_effect=OSError):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual((self.operator / self.script).read_text(), "prior")
        self.assertTrue(self.install())
        self.assertTrue(package.restore(self.operator))
        with patch.object(package, "_exchange", side_effect=OSError):
            with self.assertRaises(OSError):
                self.install()
        self.assertFalse(package.restore(self.operator))
        self.assertTrue(self.install())
        self.assertTrue(package.finish(self.operator))

    def test_reject_altered_candidate_or_saved_tree(self):
        self.put(self.release, self.script, "altered")
        with self.assertRaises(ReleaseRejected):
            self.install()
        self.put(self.release, self.script, "candidate")
        self.install()
        self.put(package._pending(self.operator) / "other", self.script, "wrong")
        for action in (package.restore, package.finish):
            with self.assertRaises(ReleaseRejected):
                action(self.operator)
        self.assertEqual((self.operator / self.script).read_text(), "candidate")

    def test_refuse_incomplete_rollback_package(self):
        (self.operator / self.script).unlink()
        with self.assertRaisesRegex(ReleaseRejected, "missing its launchers"):
            self.install()
        self.assertIsNone(package.pending(self.operator))

    def test_refuse_settings_and_links_before_exchange(self):
        settings = self.operator / "local.json"
        settings.write_text("preserve")
        with self.assertRaises(ReleaseRejected):
            self.install()
        self.assertEqual(settings.read_text(), "preserve")
        settings.unlink()
        alias = self.operator / "tools/release/local.py"
        alias.symlink_to(self.release / self.script)
        with self.assertRaises(ReleaseRejected):
            self.install()
        self.assertEqual((self.operator / self.script).read_text(), "prior")
