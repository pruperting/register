"""Offline regression tests for Register estate sync."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.datastructures import MultiDict
import register
import estate_inventory as estate


class EstateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.vault = Path(folder.name)
        for item in (patch.object(register, "VAULT_PATH", self.vault),
                     patch.dict("os.environ", {"REGISTER_INDEX_PATH": ""})):
            item.start()
            self.addCleanup(item.stop)
        self.base = self.vault / "projects"
        for name in ("TestApp","Worker","archive/Legacy","_unprojected","_estate"):
            (self.base / name).mkdir(parents=True)
        (self.base / "TestApp/_project.md").write_text(
            "---\nurl: http://192.168.1.47:5557/private?key=hidden\n---\n")
        (self.base / "TestApp/TestApp_CONTEXT.md").write_text(
            "STACK\n- 10.0.0.5\nGOAL\n10.0.0.6\n")
        self.note = self.base / "_estate" / estate.NOTE

    def test_sources(self):
        data = estate.sync()
        self.assertEqual(set(data["rows"]), {"TestApp","Worker","Legacy"})
        self.assertTrue(data["rows"]["Legacy"]["archived"])
        self.assertEqual(data["rows"]["TestApp"]["hints"], ["10.0.0.5"])
        self.assertEqual(data["rows"]["TestApp"]["url"], "http://192.168.1.47:5557")
        self.assertNotIn("hidden", str(data))
        self.assertEqual(estate.endpoint("http://user:pass@example.org"), ("",""))
        self.assertTrue(register._is_generated_or_junk(estate.NOTE))
        before = self.note.stat().st_mtime_ns
        self.assertEqual(estate.sync(), data)
        self.assertEqual(self.note.stat().st_mtime_ns, before)

    def test_links(self):
        form = MultiDict(dict(action="hardware",rev=estate.sync()["rev"],
                              address="192.168.1.47",label="OptiFlex"))
        data = estate.sync(form)
        with self.assertRaises(ValueError):
            estate.sync(form)
        estate.sync(MultiDict(dict(action="links",rev=data["rev"],project="TestApp",
                                   machines="192.168.1.47",deps="Worker")))
        (self.base/"Worker").rename(self.base/"archive/Worker")
        data = estate.sync()
        self.assertTrue(data["rows"]["Worker"]["archived"])
        flags = estate.weekly_flags(self.vault, ["TestApp"])
        self.assertIn("Dependency unavailable", flags)
        self.assertNotIn("OptiFlex", flags)
        self.assertEqual(estate.weekly_flags(self.vault, ["Legacy"]), "")

    def test_guards(self):
        estate.sync()
        for body in ("My own note", self.note.read_text()+"manual change"):
            self.note.write_text(body)
            with self.assertRaises(ValueError):
                estate.sync()
            self.assertEqual(self.note.read_text(), body)

    def test_change_filter(self):
        import os
        import select
        fd, targets = estate._watch_set(self.vault)
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            def relevant():
                self.assertTrue(poll.poll(1500))
                return estate._relevant(os.read(fd, 65536), targets)
            estate.sync()
            self.assertFalse(poll.poll(100), "Inventory writes must not trigger inventory refresh")
            (self.base/"TestApp/notes.md").write_text("unrelated")
            self.assertFalse(relevant())
            (self.base/"TestApp/tmp").write_text("STACK")
            (self.base/"TestApp/tmp").replace(self.base/"TestApp/TestApp_CONTEXT.md")
            self.assertTrue(relevant())
            (self.base/"Worker").rename(self.base/"archive/Worker")
            self.assertTrue(relevant())
            with patch.object(estate, "collect", side_effect=AssertionError("unexpected scan")):
                self.assertIn("Worker", estate.snapshot()["rows"])
        finally:
            os.close(fd)
