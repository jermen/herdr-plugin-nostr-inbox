import shlex
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the plugin root on sys.path)

import install

COMMAND = "/usr/bin/python3 '/opt/nostr index/nostr_inbox.py' status"


def apply(text, **kwargs):
    return install.candidate(text, command=COMMAND, **kwargs)


class CandidateTest(unittest.TestCase):
    def test_inserts_status_entry_under_existing_ui_and_appends_key(self):
        before = 'onboarding = false\n[ui]\nagent_panel_sort = "priority"\n\n[keys]\nprefix = "ctrl+a"\n'
        after = apply(before)
        parsed = tomllib.loads(after)
        self.assertEqual(parsed["ui"]["agent_panel_sort"], "priority")
        self.assertEqual(parsed["ui"]["tab_bar_right"], [
            {"type": "command", "command": COMMAND, "interval_seconds": 120, "timeout_seconds": 60},
        ])
        self.assertEqual(parsed["keys"]["command"], [{
            "key": "prefix+m", "type": "plugin_action", "command": "jermen.nostr-inbox.open",
            "description": "Nostr messages",
        }])
        self.assertEqual(parsed["keys"]["prefix"], "ctrl+a")

    def test_is_idempotent_and_removable(self):
        before = '[ui]\nagent_panel_sort = "priority"\n\n[ui.sidebar.agents]\nrow_gap = 0\n'
        once = apply(before)
        self.assertEqual(apply(once), once)
        self.assertEqual(tomllib.loads(install.strip_managed(once)), tomllib.loads(before))

    def test_replaces_blocks_installed_under_the_old_plugin_id(self):
        old = (
            'onboarding = false\n[ui]\n# >>> nostr-index tab bar block\n'
            'tab_bar_right = [\n  { type = "command", command = "python3 /old/nostr_index.py status", interval_seconds = 120, timeout_seconds = 60 },\n]\n'
            '# <<< nostr-index tab bar block\nagent_panel_sort = "priority"\n\n'
            '# >>> nostr-index keybinding block\n[[keys.command]]\nkey = "prefix+m"\ntype = "plugin_action"\n'
            'command = "jermen.nostr-index.open"\ndescription = "Nostr messages"\n# <<< nostr-index keybinding block\n'
        )
        after = apply(old)
        self.assertNotIn("nostr-index", after)
        parsed = tomllib.loads(after)
        self.assertEqual([c["command"] for c in parsed["keys"]["command"]], ["jermen.nostr-inbox.open"])
        self.assertEqual(parsed["ui"]["tab_bar_right"][0]["command"], COMMAND)
        self.assertEqual(parsed["ui"]["agent_panel_sort"], "priority")
        self.assertNotIn("nostr-index", install.strip_managed(old))

    def test_keeps_entries_other_plugins_added_to_the_array(self):
        other = ('  # >>> desks tab bar entry\n'
                 '  { type = "command", command = "python3 /x/desks.py tabbar", interval_seconds = 10, timeout_seconds = 5 },\n'
                 '  # <<< desks tab bar entry\n')
        once = apply('[ui]\nagent_panel_sort = "priority"\n')
        shared = once.replace("tab_bar_right = [\n", "tab_bar_right = [\n" + other, 1)
        again = apply(shared)
        self.assertEqual(again, shared)  # reinstalling keeps it, in place
        commands = [e["command"] for e in tomllib.loads(again)["ui"]["tab_bar_right"]]
        self.assertEqual(commands, ["python3 /x/desks.py tabbar", COMMAND])
        removed = install.strip_managed(again)  # uninstalling leaves it in a plain array
        self.assertNotIn("nostr-inbox", removed)
        self.assertIn("# >>> desks tab bar entry", removed)
        self.assertEqual([e["command"] for e in tomllib.loads(removed)["ui"]["tab_bar_right"]],
                         ["python3 /x/desks.py tabbar"])

    def test_keeps_other_entries_on_their_side_of_ours(self):
        def entry(name, comma=","):
            return (f"  # >>> {name} tab bar entry\n"
                    f'  {{ type = "command", command = "{name}", interval_seconds = 10, timeout_seconds = 5 }}{comma}\n'
                    f"  # <<< {name} tab bar entry\n")
        once = apply('[ui]\nagent_panel_sort = "priority"\n')
        ours = next(line for line in once.splitlines(keepends=True) if COMMAND.split()[0] in line)
        # The last entry has no trailing comma, which TOML allows.
        shared = once.replace(ours, entry("first") + ours + entry("last", comma=""), 1)
        self.assertEqual([e["command"] for e in tomllib.loads(shared)["ui"]["tab_bar_right"]],
                         ["first", COMMAND, "last"])
        again = apply(shared)
        self.assertEqual(again, shared)  # order kept, and idempotent
        self.assertEqual(apply(again), again)
        removed = install.strip_managed(again)
        self.assertEqual([e["command"] for e in tomllib.loads(removed)["ui"]["tab_bar_right"]],
                         ["first", "last"])

    def test_refuses_unbalanced_or_mismatched_markers(self):
        once = apply('[ui]\nagent_panel_sort = "priority"\n')
        ours = next(line for line in once.splitlines(keepends=True) if COMMAND.split()[0] in line)
        entry = '  { type = "command", command = "x", interval_seconds = 10, timeout_seconds = 5 },\n'
        unclosed = once.replace(ours, "  # >>> desks tab bar entry\n" + entry + ours, 1)
        mismatched = once.replace(ours, "  # >>> desks tab bar entry\n" + entry + "  # <<< other entry\n" + ours, 1)
        for text in (unclosed, mismatched):
            tomllib.loads(text)  # the markers are comments: the config itself is valid
            with self.assertRaisesRegex(install.InstallError, "fix the config by hand"):
                apply(text)
            with self.assertRaisesRegex(install.InstallError, "fix the config by hand"):
                install.strip_managed(text)

    def test_adds_ui_table_after_existing_sub_tables(self):
        before = "[ui.sidebar.agents]\nrow_gap = 0\n"
        parsed = tomllib.loads(apply(before))
        self.assertEqual(parsed["ui"]["sidebar"]["agents"]["row_gap"], 0)
        self.assertEqual(parsed["ui"]["tab_bar_right"][0]["command"], COMMAND)
        self.assertIn("prefix+m", install.bound_keys(parsed))

    def test_empty_config(self):
        parsed = tomllib.loads(apply("", key="prefix+alt+m", interval=60, timeout=30))
        self.assertEqual(parsed["ui"]["tab_bar_right"][0]["interval_seconds"], 60)
        self.assertEqual(parsed["keys"]["command"][0]["key"], "prefix+alt+m")

    def test_refuses_foreign_tab_bar_and_taken_keys(self):
        with self.assertRaisesRegex(install.InstallError, "tab_bar_right is already set"):
            apply('[ui]\ntab_bar_right = [{ type = "zoom" }]\n')
        with self.assertRaisesRegex(install.InstallError, "already bound"):
            apply('[keys]\nsettings = ["prefix+m", "f2"]\n')
        with self.assertRaisesRegex(install.InstallError, "already bound"):
            apply('[[keys.command]]\nkey = "prefix+m"\ntype = "shell"\ncommand = "true"\n')
        with self.assertRaisesRegex(install.InstallError, "not valid TOML"):
            apply("[ui\n")

    def test_status_command_quotes_paths_with_spaces_and_commas(self):
        with mock.patch.object(install, "ROOT", Path("/home/u/Documents/dmDOX, s.r.o./Dev/plugin")):
            command = install.status_command("/usr/bin/python3")
        self.assertEqual(command, "/usr/bin/python3 '/home/u/Documents/dmDOX, s.r.o./Dev/plugin/nostr_inbox.py' status")
        self.assertEqual(shlex.split(command)[1], "/home/u/Documents/dmDOX, s.r.o./Dev/plugin/nostr_inbox.py")
        parsed = tomllib.loads(install.candidate("", command="python3 'a, b.c/x y' status"))
        self.assertEqual(parsed["ui"]["tab_bar_right"][0]["command"], "python3 'a, b.c/x y' status")


class InstalledCheckoutTest(unittest.TestCase):
    def run_install(self, registered_root):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('[ui]\nagent_panel_sort = "priority"\n')
            with mock.patch.object(install, "linked_root", return_value=registered_root), \
                    mock.patch.object(install, "herdr") as herdr, \
                    mock.patch.object(install, "backup_root", return_value=Path(directory) / "backups"), \
                    mock.patch("sys.stdout"):
                self.assertEqual(install.main(["--no-link", "--config", str(config)]), 0)
                self.assertIn("nostr-inbox tab bar block", config.read_text())
            return [call.args for call in herdr.call_args_list]

    def test_configure_in_the_installed_checkout_starts_without_linking(self):
        calls = self.run_install(str(install.ROOT))
        self.assertIn(("plugin", "action", "invoke", "start", "--plugin", install.PLUGIN_ID), calls)
        self.assertFalse([c for c in calls if c[:2] in (("plugin", "link"), ("plugin", "unlink"))])

    def test_config_only_install_elsewhere_does_not_start(self):
        calls = self.run_install(None)
        self.assertEqual(calls, [("server", "reload-config")])


    def test_uninstall_refuses_and_leaves_the_config_untouched(self):
        once = apply('[ui]\nagent_panel_sort = "priority"\n')
        ours = next(line for line in once.splitlines(keepends=True) if COMMAND.split()[0] in line)
        unclosed = once.replace(ours, "  # >>> desks tab bar entry\n" + ours, 1)
        for text, invalid_result in ((unclosed, False), (once, True)):
            with tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / "config.toml"
                config.write_text(text)
                strip = (lambda t: install.remove_block(t, install.KEY_BLOCK) + "[ui\n") if invalid_result \
                    else install.strip_managed
                with mock.patch.object(install, "strip_managed", strip), \
                        mock.patch.object(install, "herdr") as herdr, \
                        mock.patch.object(install, "backup_root", return_value=Path(directory) / "backups"), \
                        mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                    self.assertEqual(install.main(["--uninstall", "--no-link", "--config", str(config)]), 1)
                self.assertEqual(config.read_text(), text)
                self.assertFalse((Path(directory) / "backups").exists())
                herdr.assert_not_called()

if __name__ == "__main__":
    unittest.main()
