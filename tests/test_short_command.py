"""Tests for the short command: 'afl' installed next to 'audezeforlinux', 'db', and no command."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from maxwell2 import system

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
CLI = os.path.join(REPO, "maxwell_ctl.py")


class InstallShortCommandTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin)
        self.source = os.path.join(self.tmp.name, "audezeforlinux")
        open(self.source, "w").close()
        path = mock.patch.dict(os.environ, {"PATH": self.bin})
        path.start()
        self.addCleanup(path.stop)

    def test_adds_afl_and_is_idempotent(self):
        self.assertIn("✔", system.install_short_command(self.bin, self.source))
        link = os.path.join(self.bin, "afl")
        self.assertEqual(os.path.realpath(link), os.path.realpath(self.source))
        self.assertIn("✔", system.install_short_command(self.bin, self.source))  # already there: fine

    def test_never_replaces_someone_elses_afl(self):
        foreign = os.path.join(self.bin, "afl")
        with open(foreign, "w") as f:
            f.write("#!/bin/sh\n")
        self.assertIn("not added", system.install_short_command(self.bin, self.source))
        with open(foreign) as f:
            self.assertEqual(f.read(), "#!/bin/sh\n")

    def test_skips_when_another_program_on_path_is_called_afl(self):
        elsewhere = os.path.join(self.tmp.name, "usr-bin")
        os.makedirs(elsewhere)
        other = os.path.join(elsewhere, "afl")
        with open(other, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(other, 0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{self.bin}:{elsewhere}"}):
            self.assertIn("another program", system.install_short_command(self.bin, self.source))
        self.assertFalse(os.path.lexists(os.path.join(self.bin, "afl")))


class InstallDesktopIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "usr-bin")
        os.makedirs(self.bin)
        env = mock.patch.dict(os.environ, {"HOME": self.tmp.name, "PATH": self.bin})
        env.start()
        self.addCleanup(env.stop)
        self.local_link = os.path.join(self.tmp.name, ".local", "bin", "audezeforlinux")
        self.desktop = os.path.join(self.tmp.name, ".local", "share", "applications", "audezeforlinux.desktop")

    def exec_line(self):
        with open(self.desktop) as f:
            return next(l for l in f if l.startswith("Exec="))

    def test_package_install_launches_the_installed_command(self):
        # Issue #13: from site-packages there is no repo script, only the package's console scripts
        installed = os.path.join(self.bin, "audezeforlinux")
        with open(installed, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(installed, 0o755)
        os.makedirs(os.path.dirname(self.local_link))
        os.symlink(os.path.join(self.tmp.name, "site-packages", "audezeforlinux"), self.local_link)  # old dangling link
        ok, _ = system.install_desktop_integration(os.path.join(self.tmp.name, "site-packages"))
        self.assertTrue(ok)
        self.assertEqual(self.exec_line(), f'Exec="{installed}" dashboard\n')
        self.assertFalse(os.path.lexists(self.local_link))

    def test_package_install_without_the_command_fails_instead_of_writing_a_dead_launcher(self):
        ok, _ = system.install_desktop_integration(os.path.join(self.tmp.name, "site-packages"))
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(self.desktop))

    def test_checkout_links_the_repo_script_and_launches_it_directly(self):
        repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(repo)
        script = os.path.join(repo, "audezeforlinux")
        open(script, "w").close()
        ok, _ = system.install_desktop_integration(repo)
        self.assertTrue(ok)
        self.assertEqual(os.path.realpath(self.local_link), os.path.realpath(script))
        self.assertEqual(self.exec_line(), f'Exec="{script}" dashboard\n')


class CommandLineTests(unittest.TestCase):

    def run_cli(self, *args):
        return subprocess.run([sys.executable, CLI, *args], cwd=REPO, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

    def test_dry_run_install_system_writes_nothing(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            out = self.run_cli("--dry-run", "install-system")
            self.assertEqual(out.returncode, 0)
            self.assertIn("nothing was changed", out.stdout)
            self.assertEqual(os.listdir(home), [])

    def test_db_is_an_alias_for_dashboard(self):
        out = self.run_cli("db", "--help")
        self.assertEqual(out.returncode, 0)
        self.assertIn("usage:", out.stdout)

    def test_no_command_outside_a_terminal_prints_help(self):
        out = self.run_cli()
        self.assertEqual(out.returncode, 2)
        self.assertIn("opens the dashboard", out.stdout)


if __name__ == "__main__":
    unittest.main()
