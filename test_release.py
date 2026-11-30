"""发布配置与窗口版工作进程入口检查。"""
import tempfile
from pathlib import Path
import unittest
import subprocess
from unittest.mock import patch

import app_config
import build_release
import unipus_runner


class ReleaseTests(unittest.TestCase):
    def test_cookie_helper_is_available_in_source_checkout(self):
        if not (build_release.ROOT / '.git').exists():
            self.skipTest('源代码归档中不带 Git 元数据')
        names = subprocess.check_output(['git','ls-files','unipus_guard/cookies.py'],
                                        cwd=build_release.ROOT,encoding='utf-8').splitlines()
        self.assertIn('unipus_guard/cookies.py', names)

    def test_builder_uses_application_version(self):
        self.assertEqual(build_release.VERSION, app_config.APP_VERSION)

    def test_frozen_unipus_worker_restores_streams_and_serves(self):
        entry = getattr(unipus_runner, 'run_worker', None)
        self.assertTrue(callable(entry), '窗口版需提供可验证的 U校园工作进程入口')
        with patch('course_worker.restore_worker_streams') as restore, \
                patch('unipus_guard.worker.serve', return_value=0) as serve:
            self.assertEqual(entry(), 0)
        restore.assert_called_once()
        serve.assert_called_once()

    def test_packages_include_unipus_help_and_release_notes(self):
        (build_release.ROOT / '.audit').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build_release.ROOT / '.audit') as directory:
            root = Path(directory)
            fake_exe = root / 'fake.exe'
            fake_exe.write_bytes(b'offline-test')
            with patch.object(build_release, 'RELEASE', root / 'out'):
                build_release.assemble(fake_exe)
                for edition in ('Generic', 'SCUFE'):
                    package = root / 'out' / f'CxSign-v{app_config.APP_VERSION}-{edition}'
                    self.assertTrue((package / 'docs' / 'UNIPUS.md').is_file())
                    self.assertTrue((package / f'RELEASE_NOTES_v{app_config.APP_VERSION}.md').is_file())
                    self.assertFalse((package / 'unipus-data').exists())


if __name__ == '__main__':
    unittest.main()
