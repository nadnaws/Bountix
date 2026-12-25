"""Use isolated disk fixtures and simulated systemd responses for destructive paths."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, call

import provision
import remove


class RemovalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("ETC", "UNITS", "APP", "CLI", "STATE", "QB", "AUTO", "SITE", "ENABLED", "BACKUPS"):
            self.swap(remove, name, self.root / getattr(remove, name).relative_to("/"))
        self.swap(provision, "RESET", remove.ETC/"reset.json")
        self.swap(provision, "STATE", remove.ETC/"setup.json")
        self.run = self.swap(remove, "run")
        self.swap(remove, "active").return_value = False
        self.swap(provision, "classify_service").return_value = True
        self.confirm = self.swap(__import__("builtins"), "input")
        self.confirm.return_value = "REINSTALL"
        for path in [remove.ETC, remove.UNITS, remove.APP, remove.QB, remove.AUTO,
                     remove.STATE, remove.CLI.parent, remove.SITE.parent, remove.ENABLED.parent]:
            path.mkdir(parents=True, exist_ok=True)
        for unit in ("bountix-qb", "bountix-auto"):
            (remove.UNITS/(unit+".service")).write_text("managed")
        (remove.UNITS/"bountix.service").write_text(Path("bountix.service").read_text())
        remove.CLI.write_text(Path("bountix-cli").read_text())
        for path in [remove.ETC/"setup.json", remove.ETC/"config.json", remove.QB/"qBittorrent.conf",
                     remove.AUTO/"autobrr.db", remove.STATE/"rss.sqlite3", remove.APP/"autobrr"]:
            path.write_text("private")
        self.media = remove.QB.parents[1]/"Downloads"/"fixture"
        self.queue = remove.QB.parents[1]/".local/share/qBittorrent/BT_backup"/"fixture.fastresume"
        for file in [self.media, self.queue]:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("keep")

    def swap(self, module, name, value=unittest.mock.DEFAULT):
        item = patch.object(module, name, value)
        self.addCleanup(item.stop)
        return item.start()

    def test_reinstall_moves_only_managed_settings(self):
        remove.remove("reinstall")
        self.assertEqual(self.media.read_text(), "keep")
        self.assertEqual(self.queue.read_text(), "keep")
        backup = Path(json.loads(provision.RESET.read_text())["backup"])
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        for f in [remove.AUTO/"autobrr.db", remove.QB/"qBittorrent.conf",
                  remove.ETC/"setup.json", remove.ETC/"config.json", remove.STATE/"rss.sqlite3"]:
            self.assertFalse(f.exists())
            self.assertEqual((backup/f.relative_to("/")).read_text(), "private")
        self.assertFalse(remove.CLI.exists())
        self.run.assert_has_calls([call("systemctl","disable","--now",name+".service")
                                   for name in ("bountix","bountix-auto","bountix-qb")])
        with patch.object(provision,"check_ports"), patch.object(provision.subprocess,"run"):
            self.assertEqual(provision.inspect_host(), [])

    def test_uninstall_twice(self):
        self.confirm.return_value = "UNINSTALL"
        remove.remove("uninstall")
        remove.remove("uninstall")
        self.confirm.assert_called_once()
        self.assertEqual(len(list(remove.BACKUPS.iterdir())), 1)

    def test_wrong_confirmation_does_nothing(self):
        with self.assertRaises(SystemExit):
            remove.remove("uninstall")
        self.run.assert_not_called()
        self.assertTrue(remove.CLI.exists())
        self.assertFalse(remove.BACKUPS.exists())

    def test_no_moving_data_if_service_will_not_stop(self):
        with patch.object(remove,"active",return_value=True), self.assertRaises(SystemExit):
            remove.remove("reinstall")
        self.assertTrue((remove.AUTO/"autobrr.db").exists())
        self.assertTrue((remove.ETC/"config.json").exists())

    def test_managed_https_is_reusable(self):
        (remove.ETC/"https-managed").touch()
        remove.SITE.write_text("location / { root /var/www/bountix; }")
        remove.ENABLED.symlink_to(remove.SITE)
        remove.remove("reinstall")
        self.assertFalse(remove.ENABLED.is_symlink())
        self.assertTrue((remove.ETC/"https-managed").exists())
        self.assertFalse(remove.SITE.exists())

    def test_custom_link_is_untouched(self):
        (remove.ETC/"https-managed").touch()
        remove.ENABLED.symlink_to(self.media)
        with self.assertRaises(SystemExit):
            remove.remove("reinstall")
        self.assertTrue(remove.ENABLED.is_symlink())
        self.run.assert_not_called()

    def test_custom_dashboard_is_untouched(self):
        (remove.UNITS/"bountix.service").write_text("custom")
        with self.assertRaises(SystemExit):
            remove.remove("reinstall")
        self.run.assert_not_called()
