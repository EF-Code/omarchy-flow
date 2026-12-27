#!/usr/bin/env python3
"""Unit tests for the Omarchy Flow backend and command dispatcher."""

import contextlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import tomllib
import time
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


warnings.simplefilter("ignore", DeprecationWarning)


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

spec = importlib.util.spec_from_file_location(
    "flow_backend", REPO_ROOT / "scripts" / "gemini-dictate.py"
)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


def file_mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def process_is_running(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        return state != "Z"
    except (OSError, IndexError):
        return False


class TestFlowBackend(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.config_home = root / "config"
        self.runtime_home = root / "runtime"
        self.state_home = root / "state"
        self.legacy_runtime = root / "legacy-runtime"
        for directory in [
            self.config_home,
            self.runtime_home,
            self.state_home,
            self.legacy_runtime,
        ]:
            directory.mkdir(mode=0o700)

        self.config_dir = self.config_home / "omarchy-flow"
        self.legacy_config_dir = self.config_home / "gemini-pill"
        self.config_dir.mkdir(mode=0o700)
        self.legacy_config_dir.mkdir(mode=0o700)

        self.backend_paths = {
            name: getattr(backend, name)
            for name in [
                "XDG_CONFIG_HOME",
                "XDG_RUNTIME_DIR",
                "XDG_STATE_HOME",
                "CONFIG_DIR",
                "LEGACY_CONFIG_DIR",
                "RUNTIME_DIR",
                "STATE_DIR",
                "LOG_FILE",
                "TEMP_AUDIO",
                "PID_FILE",
                "STATE_FILE",
                "LOCK_FILE",
                "MODEL_FILE",
                "LEGACY_MODEL_FILE",
                "SETTINGS_FILE",
                "LEGACY_RUNTIME_DIR",
                "LEGACY_TEMP_AUDIO",
                "LEGACY_PID_FILE",
                "LEGACY_STATE_FILE",
            ]
        }

        backend.XDG_CONFIG_HOME = str(self.config_home)
        backend.XDG_RUNTIME_DIR = str(self.runtime_home)
        backend.XDG_STATE_HOME = str(self.state_home)
        backend.CONFIG_DIR = str(self.config_dir)
        backend.LEGACY_CONFIG_DIR = str(self.legacy_config_dir)
        backend.RUNTIME_DIR = str(self.runtime_home / "omarchy-flow")
        backend.STATE_DIR = str(self.state_home / "omarchy-flow")
        Path(backend.RUNTIME_DIR).mkdir(mode=0o700)
        Path(backend.STATE_DIR).mkdir(mode=0o700)
        backend.LOG_FILE = str(Path(backend.STATE_DIR) / "flow.log")
        backend.TEMP_AUDIO = str(Path(backend.RUNTIME_DIR) / "recording.wav")
        backend.PID_FILE = str(Path(backend.RUNTIME_DIR) / "recording.pid")
        backend.STATE_FILE = str(Path(backend.RUNTIME_DIR) / "state.json")
        backend.LOCK_FILE = str(Path(backend.RUNTIME_DIR) / "operation.lock")
        backend.MODEL_FILE = str(self.config_dir / "selected_model.txt")
        backend.LEGACY_MODEL_FILE = str(self.legacy_config_dir / "selected_model.txt")
        backend.SETTINGS_FILE = str(self.config_dir / "settings.json")
        backend.LEGACY_RUNTIME_DIR = str(self.legacy_runtime)
        backend.LEGACY_TEMP_AUDIO = str(self.legacy_runtime / "gemini_dictation.wav")
        backend.LEGACY_PID_FILE = str(self.legacy_runtime / "gemini_dictation.pid")
        backend.LEGACY_STATE_FILE = str(self.legacy_runtime / "gemini_dictation.state")

        # Other recording/state tests do not require a real ASR model.
        self.real_discovery = backend._discover_local_models
        self.default_inventory = {
            backend.LOCAL_MODEL_ID: {"engine": "whisper", "model": "base.en", "architecture": None}
        }
        self.discovery_patcher = patch.object(backend, "_discover_local_models", return_value=self.default_inventory)
        self.discovery = self.discovery_patcher.start()
        self.addCleanup(self.discovery_patcher.stop)
        self.child_env = os.environ.copy()
        self.child_env.update(
            {
                "XDG_CONFIG_HOME": str(self.config_home),
                "XDG_RUNTIME_DIR": str(self.runtime_home),
                "XDG_STATE_HOME": str(self.state_home),
                "OMARCHY_FLOW_PYTHON": sys.executable,
            }
        )

    def tearDown(self):
        for name, value in self.backend_paths.items():
            setattr(backend, name, value)
        self.temp_dir.cleanup()

    def test_supported_models_list(self):
        self.assertEqual(
            [model["id"] for model in backend.SUPPORTED_MODELS],
            ["whisper-base.en", "gemini-transcribe-1"],
        )
        self.assertEqual(backend.DEFAULT_MODEL_ID, "whisper-base.en")

    def test_virtualenv_package_discovery_preserves_priority_order(self):
        original_path = list(sys.path)

        def fake_glob(pattern):
            if "active-env" in pattern:
                return ["/active-env/lib/python3.14/site-packages"]
            return []

        with patch.dict(os.environ, {"VIRTUAL_ENV": "/active-env"}), patch.object(
            backend.glob, "glob", side_effect=fake_glob
        ), patch.object(backend.os.path, "isdir", return_value=True):
            backend._ensure_venv_packages()

        self.assertEqual(sys.path[0], "/active-env/lib/python3.14/site-packages")
        sys.path[:] = original_path

    def test_private_directory_rejects_foreign_owner(self):
        foreign = SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=os.getuid() + 1)
        with patch.object(backend.os, "lstat", return_value=foreign), patch.object(
            backend.os, "makedirs"
        ):
            with self.assertRaisesRegex(OSError, "not owned"):
                backend._ensure_private_dir("/tmp/foreign-runtime")

    def test_get_and_set_selected_model(self):
        self.assertEqual(backend.get_selected_model(), "whisper-base.en")
        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        self.assertEqual(backend.get_selected_model(), "gemini-transcribe-1")
        self.assertEqual(Path(backend.MODEL_FILE).read_text().strip(), "gemini-transcribe-1")
        self.assertEqual(Path(backend.LEGACY_MODEL_FILE).read_text().strip(), "gemini-transcribe-1")
        self.assertEqual(file_mode(backend.MODEL_FILE), 0o600)

    def test_private_read_accepts_directory_link_count_one(self):
        path = Path(backend.MODEL_FILE)
        path.write_text("gemini-transcribe-1\n")
        os.chmod(path, 0o600)
        real_fstat = backend.os.fstat
        calls = 0

        def btrfs_like_fstat(fd):
            nonlocal calls
            info = real_fstat(fd)
            calls += 1
            if calls == 1:
                return SimpleNamespace(
                    st_mode=info.st_mode, st_uid=info.st_uid,
                    st_nlink=1, st_size=info.st_size,
                )
            return info

        with patch.object(backend.os, "fstat", side_effect=btrfs_like_fstat):
            self.assertEqual(
                backend._read_owned_text(str(path)),
                "gemini-transcribe-1\n",
            )

    def test_invalid_authoritative_model_requires_explicit_choice(self):
        self.assertFalse(backend.set_selected_model("not-a-real-model"))
        backend._write_private_text(backend.LEGACY_MODEL_FILE, "gemini-transcribe-1\n")
        # Genuine absence permits migration from the previous version.
        self.assertEqual(backend.get_selected_model(), "gemini-transcribe-1")
        backend._write_private_text(backend.MODEL_FILE, "not-a-real-model\n")
        self.assertEqual(backend.get_selected_model(), backend.UNAVAILABLE_MODEL_ID)
        self.assertTrue(backend.get_current_state()["selection_unavailable"])
        with patch.object(backend, "_create_exclusive_capture_target") as capture, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend.start_recording())
        capture.assert_not_called()
        ipc.assert_any_call("setStatus", "Choose a model")
        self.assertTrue(backend.set_selected_model("whisper-base.en"))
        self.assertFalse(backend.get_current_state()["selection_unavailable"])
        self.assertEqual(backend.get_selected_model(), "whisper-base.en")

    def test_settings_defaults_and_persistence(self):
        settings = backend.get_settings()
        self.assertEqual(settings["toggle_action"], "transcribe")
        self.assertEqual(settings["audio_source"], "default")
        self.assertTrue(settings["copy_to_clipboard"])
        self.assertTrue(backend.set_setting("toggle_action", "submit"))
        self.assertTrue(backend.set_setting("copy_to_clipboard", "false"))
        self.assertTrue(backend.set_setting("hotkeys.toggle", "ctrl + shift + f6"))
        updated = backend.get_settings()
        self.assertEqual(updated["toggle_action"], "submit")
        self.assertFalse(updated["copy_to_clipboard"])
        self.assertEqual(updated["hotkeys"]["toggle"], "CTRL + SHIFT + F6")
        self.assertEqual(file_mode(backend.SETTINGS_FILE), 0o600)

    def test_settings_reject_invalid_values(self):
        original = backend.get_settings()
        self.assertFalse(backend.set_setting("toggle_action", "send-email"))
        self.assertFalse(backend.set_setting("audio_source", "source with spaces"))
        self.assertFalse(backend.set_setting("hud_position", "left"))
        self.assertFalse(backend.set_setting("hotkeys.toggle", "SUPER + SUPER + V"))
        self.assertEqual(backend.get_settings(), original)

    def test_audio_source_listing_filters_non_input_nodes(self):
        pactl_output = json.dumps([
            {
                "name": "speaker.monitor",
                "description": "Monitor",
                "properties": {"media.class": "Audio/Sink"},
            },
            {
                "name": "desk-mic",
                "description": "Desk microphone",
                "properties": {"media.class": "Audio/Source"},
            },
        ])
        result = subprocess.CompletedProcess(args=[], returncode=0, stdout=pactl_output, stderr="")
        with patch.object(backend, "_run_captured", return_value=result):
            sources = backend.list_audio_sources()
        self.assertEqual(sources, [
            {"id": "default", "name": "System default"},
            {"id": "desk-mic", "name": "Desk microphone"},
        ])

    def test_cloud_diagnostics_require_google_sdk(self):
        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        with patch.object(backend.shutil, "which", return_value="/usr/bin/tool"), patch.object(
            backend.importlib.util, "find_spec", return_value=None
        ), patch.object(backend, "get_gemini_api_key", return_value="configured-key"), patch.object(
            backend, "list_audio_sources", return_value=[{"id": "default", "name": "System default"}]
        ):
            report = backend.diagnostics()

        sdk_check = next(check for check in report["checks"] if check["id"] == "google-genai")
        self.assertFalse(sdk_check["ok"])
        self.assertFalse(report["ok"])

    def test_local_diagnostics_require_downloaded_voxtype_model(self):
        self.discovery.return_value = {}
        with patch.object(backend, "_trusted_executable", return_value="/usr/bin/tool"), patch.object(
            backend, "list_audio_sources", return_value=[{"id": "default", "name": "System default"}]
        ):
            report = backend.diagnostics()
            model_check = next(check for check in report["checks"] if check["id"] == "voxtype-model")
            self.assertFalse(model_check["ok"])
            self.assertIn("base.en", model_check["detail"])
            self.assertFalse(report["ok"])
            self.discovery.return_value = self.default_inventory
            report = backend.diagnostics()
            self.assertTrue(next(c for c in report["checks"] if c["id"] == "voxtype-model")["ok"])
            self.assertTrue(report["ok"])

    def test_toggle_uses_saved_completion_action(self):
        self.assertTrue(backend.set_setting("toggle_action", "submit"))
        with patch.object(backend, "_active_recording_pids", return_value=[12345]), patch.object(
            backend, "_stop_recording", return_value=True
        ) as stop:
            self.assertTrue(backend.toggle_recording())
        stop.assert_called_once_with(auto_submit=True, pids=[12345])

    def test_apply_hotkeys_writes_managed_block(self):
        reload_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        def fake_run(args, **kwargs):
            if args == ["hyprctl", "reload"] or args == ["hyprctl", "configerrors"]:
                return reload_ok
            raise AssertionError(f"unexpected subprocess call: {args}")

        with patch.object(backend, "_run_captured", side_effect=fake_run):
            self.assertTrue(backend.apply_hotkeys({
                "toggle": "SUPER + ALT + F6",
                "toggle_submit": "",
                "push_to_talk": "F7",
                "pause": "SUPER + ALT + P",
                "cancel": "SUPER + ALT + C",
            }))

        bindings_path = Path(backend.XDG_CONFIG_HOME) / "hypr" / "bindings.lua"
        content = bindings_path.read_text()
        self.assertIn(backend.HOTKEY_MARKER_START, content)
        self.assertIn('o.bind("SUPER + ALT + F6"', content)
        self.assertIn('o.bind("F7", "Flow: Push to talk (release)"', content)
        self.assertIn(
            '"omarchy-shell io.github.ef-code.omarchy-flow.service toggle"', content
        )
        self.assertIn(
            '"omarchy-shell io.github.ef-code.omarchy-flow.service stop"', content
        )
        self.assertNotIn("quickshell ipc call", content)
        self.assertNotIn("toggleSubmit", content)
        self.assertEqual(backend.get_settings()["hotkeys"]["toggle_submit"], "")

    def test_reset_settings_restores_every_preference_with_installed_hotkeys(self):
        reload_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        self.assertTrue(backend.set_setting("toggle_action", "submit"))
        self.assertTrue(backend.set_setting("copy_to_clipboard", "false"))
        self.assertTrue(backend.set_setting("hud_enabled", "false"))

        with patch.object(backend, "_run_captured", return_value=reload_ok):
            self.assertTrue(backend.apply_hotkeys({"toggle": "SUPER + ALT + F6"}))
            self.assertTrue(backend.reset_settings())

        self.assertEqual(backend.get_settings(), backend.DEFAULT_SETTINGS)

    def test_remove_hotkeys_preserves_unrelated_bindings(self):
        bindings_path = Path(backend.XDG_CONFIG_HOME) / "hypr" / "bindings.lua"
        bindings_path.parent.mkdir(parents=True, mode=0o700)
        bindings_path.write_text(
            "o.bind(\"SUPER + T\", \"Terminal\", \"foot\")\n\n"
            + backend._hotkey_block(backend.DEFAULT_SETTINGS["hotkeys"])
            + "\n\no.bind(\"SUPER + B\", \"Browser\", \"brave\")\n"
        )
        reload_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        with patch.object(backend, "_run_captured", return_value=reload_ok):
            self.assertTrue(backend.remove_hotkeys())

        content = bindings_path.read_text()
        self.assertIn('o.bind("SUPER + T"', content)
        self.assertIn('o.bind("SUPER + B"', content)
        self.assertNotIn(backend.HOTKEY_MARKER_START, content)
        self.assertNotIn(backend.HOTKEY_MARKER_END, content)

    def test_migrate_hotkeys_refreshes_only_an_existing_managed_block(self):
        bindings_path = Path(backend.XDG_CONFIG_HOME) / "hypr" / "bindings.lua"
        bindings_path.parent.mkdir(parents=True, mode=0o700)
        bindings_path.write_text(
            "o.bind(\"SUPER + T\", \"Terminal\", \"foot\")\n\n"
            + backend.HOTKEY_MARKER_START
            + "\n-- old Flow block\n"
            + 'o.bind("F6", "Flow: Push to talk", "quickshell ipc call old.target start")\n'
            + backend.HOTKEY_MARKER_END
            + "\n"
        )
        reload_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        with patch.object(backend, "_run_captured", return_value=reload_ok):
            self.assertTrue(backend.migrate_hotkeys())

        content = bindings_path.read_text()
        self.assertIn('o.bind("SUPER + T"', content)
        self.assertIn("omarchy-shell io.github.ef-code.omarchy-flow.service start", content)
        self.assertNotIn("old.target", content)

        bindings_path.unlink()
        with patch.object(backend, "apply_hotkeys") as apply:
            self.assertTrue(backend.migrate_hotkeys())
        apply.assert_not_called()

    def test_get_current_state(self):
        state = backend.get_current_state()
        self.assertEqual(set(state), {"recording", "paused", "model", "recording_model", "selection_retired", "selection_unavailable"})
        self.assertEqual(state["recording_model"], "")
        self.assertFalse(state["recording"])
        self.assertFalse(state["paused"])

    def test_update_runtime_state(self):
        backend.update_runtime_state("recording", paused=True, pid=12345)
        data = json.loads(Path(backend.STATE_FILE).read_text())
        self.assertEqual(data["status"], "recording")
        self.assertTrue(data["paused"])
        self.assertEqual(data["pid"], 12345)
        self.assertEqual(file_mode(backend.STATE_FILE), 0o600)

    def test_runtime_model_is_pinned_across_pause_updates(self):
        backend.update_runtime_state(
            "recording", paused=False, pid=12345, model="gemini-transcribe-1"
        )
        with patch.object(backend, "get_selected_model", return_value="whisper-base.en"):
            backend.update_runtime_state("paused", paused=True, pid=12345)
        data = json.loads(Path(backend.STATE_FILE).read_text())
        self.assertEqual(data["model"], "gemini-transcribe-1")

    def test_status_reports_active_cloud_model_separately_from_next_local_choice(self):
        backend.update_runtime_state(
            "recording", paused=False, pid=4242, model="gemini-transcribe-1"
        )
        self.assertTrue(backend.set_selected_model("whisper-base.en"))
        with patch.object(backend, "is_recording", return_value=True):
            state = backend.get_current_state()
        self.assertEqual(state["model"], "whisper-base.en")
        self.assertEqual(state["recording_model"], "gemini-transcribe-1")

    def test_legacy_pid_marker_failure_does_not_block_recording_state(self):
        original_write = backend._write_private_text

        def fail_legacy(path, content):
            if path == backend.LEGACY_PID_FILE:
                raise OSError("legacy path unavailable")
            return original_write(path, content)

        with patch.object(backend, "_write_private_text", side_effect=fail_legacy):
            backend._write_pid_markers(4242)

        self.assertEqual(Path(backend.PID_FILE).read_text().strip(), "4242")
        self.assertEqual(file_mode(backend.PID_FILE), 0o600)
        self.assertFalse(Path(backend.LEGACY_PID_FILE).exists())

    def test_api_key_lookup_env(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test_env_key_123456789"}):
            self.assertEqual(backend.get_gemini_api_key(), "test_env_key_123456789")

    def test_api_key_lookup_secure_file_only(self):
        key_file = Path(backend.CONFIG_DIR) / "gemini_api_key"
        key_file.write_text("test_file_key_987654321\n")
        os.chmod(key_file, 0o600)
        failed_lookup = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr=""
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch.object(
            backend, "_run_captured", return_value=failed_lookup
        ):
            self.assertEqual(backend.get_gemini_api_key(), "test_file_key_987654321")

        os.chmod(key_file, 0o644)
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch.object(
            backend, "_run_captured", return_value=failed_lookup
        ):
            self.assertIsNone(backend.get_gemini_api_key())

    def test_is_recording_rejects_stale_and_pid_reuse_markers(self):
        Path(backend.PID_FILE).write_text("9999999\n")
        self.assertFalse(backend.is_recording())

    def test_recorder_identity_accepts_held_fd_output_shape(self):
        command = [
            "ffmpeg", "-loglevel", "error", "-f", "pulse", "-i", "default",
            "-t", "600", "-fs", "20971520", "-ar", "16000", "-ac", "1",
            "-f", "wav", "-y", "/proc/self/fd/7",
        ]
        with patch.object(backend, "_process_alive", return_value=True), patch.object(
            backend.os, "stat", return_value=SimpleNamespace(st_uid=os.getuid())
        ), patch.object(backend, "_process_cmdline", return_value=command):
            self.assertTrue(backend._is_recorder_process(4242))
        self.assertFalse(Path(backend.PID_FILE).exists())

        Path(backend.PID_FILE).write_text(f"{os.getpid()}\n")
        self.assertFalse(backend.is_recording())
        self.assertFalse(Path(backend.PID_FILE).exists())

    def test_cancel_recording_cleanup(self):
        for path in [
            backend.PID_FILE,
            backend.LEGACY_PID_FILE,
            backend.STATE_FILE,
            backend.LEGACY_STATE_FILE,
        ]:
            Path(path).write_text("9999999\n")
        for path in [backend.TEMP_AUDIO, backend.LEGACY_TEMP_AUDIO]:
            Path(path).write_bytes(b"dummy audio content")

        with patch.object(backend, "pill_ipc"):
            self.assertTrue(backend.cancel_recording())
        for path in [
            backend.PID_FILE,
            backend.LEGACY_PID_FILE,
            backend.STATE_FILE,
            backend.LEGACY_STATE_FILE,
            backend.TEMP_AUDIO,
            backend.LEGACY_TEMP_AUDIO,
        ]:
            self.assertFalse(Path(path).exists())

    def test_stop_without_recorder_cleans_orphaned_audio(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"orphaned audio")
        Path(backend.TEMP_AUDIO).chmod(0o600)
        with patch.object(backend, "pill_ipc"):
            self.assertFalse(backend.stop_recording())
        self.assertFalse(Path(backend.TEMP_AUDIO).exists())

    def test_flowctl_uses_isolated_xdg_state_and_validates_arguments(self):
        flowctl = REPO_ROOT / "scripts" / "flowctl"
        set_result = subprocess.run(
            [str(flowctl), "model", "gemini-transcribe-1"],
            env=self.child_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(set_result.returncode, 0, set_result.stderr)
        get_result = subprocess.run(
            [str(flowctl), "model"],
            env=self.child_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(get_result.returncode, 0, get_result.stderr)
        self.assertEqual(get_result.stdout.strip(), "gemini-transcribe-1")

        invalid = subprocess.run(
            [str(flowctl), "model", "unsupported", "extra"],
            env=self.child_env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(invalid.returncode, 0)

        unknown = subprocess.run(
            [str(flowctl), "not-a-command"],
            env=self.child_env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(unknown.returncode, 0)

        remove_result = subprocess.run(
            [str(flowctl), "remove-hotkeys"],
            env=self.child_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(remove_result.returncode, 0, remove_result.stderr)

    def test_extract_voxtype_text(self):
        output = (
            "\x1b[32mLoading model\x1b[0m\n"
            "Transcription completed in 0.42s\n"
            "  Hello, world.  \n"
        )
        self.assertEqual(backend._extract_voxtype_text(output), "Hello, world.")

    def test_local_transcription_checks_exit_code(self):
        recorded = []
        def capture(command, **kwargs):
            config_path = Path(command[2])
            configuration = tomllib.loads(config_path.read_text())
            self.assertEqual(file_mode(config_path), 0o600)
            self.assertEqual(file_mode(config_path.parent), 0o700)
            self.assertEqual(configuration["engine"], "whisper")
            self.assertEqual(configuration["whisper"]["model"], "base.en")
            self.assertEqual(configuration["whisper"]["mode"], "local")
            self.assertEqual(command[3:], ["--engine", "whisper", "transcribe", "recording.wav"])
            self.assertLessEqual(kwargs["timeout"], backend.TRANSCRIBE_DEADLINE_SECONDS)
            recorded.append(config_path)
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="Transcription completed in 0.1s\nHello")
        with patch.object(backend, "_run_captured", side_effect=capture):
            self.assertEqual(backend._transcribe_local("recording.wav"), "Hello")
        self.assertFalse(recorded[0].exists())
        failure = subprocess.CompletedProcess(args=[], returncode=1, stdout="")
        with patch.object(backend, "_run_captured", return_value=failure):
            with self.assertRaises(RuntimeError):
                backend._transcribe_local("recording.wav")

    def test_voxtype_inventory_preserves_exact_local_identity(self):
        engines = [
            {"name": "whisper", "compiled": True, "location": "local"},
            {"name": "moonshine", "compiled": True, "location": "local"},
            {"name": "gguf", "compiled": True, "location": "local"},
            {"name": "parakeet", "compiled": False, "location": "local"},
            {"name": "cohere", "compiled": True, "location": "cloud"},
            {"name": "soniox", "compiled": True, "location": "cloud"},
        ]
        inventory = {"engines": {
            "whisper": {"models": [{"name": "base.en", "installed": True},
                                   {"name": "large-v3", "installed": False},
                                   {"name": "tiny", "installed": True, "corrupt": True},
                                   {"name": "../path", "installed": True}]},
            "moonshine": {"models": [{"name": "base", "installed": True}]},
            "gguf": {"models": [{"name": "Qwen3-ASR-0.6B-Q8_0.gguf", "installed": True,
                                  "architecture": "qwen3_asr"},
                                {"name": "new.gguf", "installed": True, "architecture": "unknown"}]},
            "parakeet": {"models": [{"name": "model", "installed": True}]},
            "cohere": {"models": [{"name": "model", "installed": True}]},
            "soniox": {"models": [{"name": "model", "installed": True}]},
        }}
        result = backend._parse_voxtype_inventory(engines, inventory)
        self.assertEqual(set(result), {
            backend.LOCAL_MODEL_ID, backend._local_model_id("moonshine", "base"),
            backend._local_model_id("gguf", "Qwen3-ASR-0.6B-Q8_0.gguf"),
        })
        for model_id, row in result.items():
            self.assertEqual(backend._local_model_parts(model_id), (row["engine"], row["model"]))
        self.assertIsNone(backend._local_model_id("whisper", "../path"))
        self.assertIsNone(backend._local_model_id("remote", "base"))
        self.assertNotEqual(backend._local_model_id("gguf", "A.gguf"), backend._local_model_id("gguf", "a.gguf"))
        self.assertEqual(backend._parse_voxtype_inventory(None, inventory), {})

    def test_discovery_uses_private_read_only_config(self):
        configs = []
        def capture(command, **kwargs):
            config = Path(command[2])
            configs.append(config)
            parsed = tomllib.loads(config.read_text())
            self.assertEqual(parsed["whisper"]["mode"], "local")
            self.assertNotIn("output", parsed)
            self.assertEqual(file_mode(config), 0o600)
            self.assertLessEqual(kwargs["max_output_bytes"], backend.MODEL_DISCOVERY_OUTPUT_BYTES)
            if command[-2:] == ["engines", "--json"]:
                data = [{"name": "whisper", "compiled": True}]
            elif command[-2:] == ["models", "--json"]:
                data = {"engines": {"whisper": {"models": [{"name": "base.en", "installed": True}]}}}
            else:
                self.fail("Unexpected discovery command")
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(data))
        with patch.object(backend, "_run_captured", side_effect=capture):
            self.assertEqual(self.real_discovery(), self.default_inventory)
        self.assertEqual(len(configs), 2)
        self.assertTrue(all(not f.exists() for f in configs))

    def test_dynamic_model_selection_and_missing_model_fail_closed(self):
        model_id = backend._local_model_id("moonshine", "tiny")
        self.assertFalse(backend.set_selected_model(model_id))
        self.discovery.return_value = {
            **self.default_inventory, model_id: {"engine": "moonshine", "model": "tiny", "architecture": None}
        }
        self.assertTrue(backend.set_selected_model(model_id))
        self.assertEqual(backend.get_selected_model(), model_id)
        self.discovery.return_value = {}
        self.assertEqual(backend.get_selected_model(), model_id)
        missing = next(m for m in backend.model_catalog() if m["id"] == model_id)
        self.assertIn("Not detected", missing["desc"])
        with patch.object(backend, "_create_exclusive_capture_target") as capture, patch.object(backend, "pill_ipc"):
            self.assertFalse(backend.start_recording(expected_model=model_id))
        capture.assert_not_called()
        with patch.object(backend, "_transcribe_cloud") as cloud:
            with self.assertRaises(backend.LocalModelUnavailableError):
                backend._transcribe_audio("audio.wav", model_id)
        cloud.assert_not_called()

    def test_catalog_bounded_and_selected_model_retained(self):
        inv = dict(self.default_inventory)
        for n in range(70):
            name = f"model-{n:02d}"
            mid = backend._local_model_id("moonshine", name)
            inv[mid] = {"engine": "moonshine", "model": name, "architecture": None}
        self.discovery.return_value = inv
        picked = backend._local_model_id("moonshine", "model-69")
        self.assertTrue(backend.set_selected_model(picked))
        catalog = backend.model_catalog()
        self.assertEqual(len(catalog), backend.MAX_CATALOG_MODELS)
        self.assertTrue(any(m["id"] == picked for m in catalog))
        self.assertLess(len(json.dumps(catalog).encode()), backend.MAX_QML_OUTPUT_BYTES)

    def test_local_transcript_does_not_inject_diagnostics(self):
        self.assertEqual(backend._extract_voxtype_text(
            'Loading audio file: "test.wav"\nAudio format: 16000 Hz\n'
            'Processing 16000 samples (1.00s)...\n\nHello.\n'), "Hello.")
        self.assertEqual(backend._extract_voxtype_text(
            'Processing 16000 samples (1.00s)...\nNo speech detected, skipping transcription.\n'), "")
        self.assertEqual(backend._extract_voxtype_text("Unexpected backend diagnostic"), "")

    def test_new_dedicated_model_is_opt_in_verbatim_inline(self):
        with patch("google.genai.Client") as client_type:
            client = client_type.return_value
            client.interactions.create.return_value = SimpleNamespace(output_text="Exact words")
            self.assertEqual(backend._cloud_transcription_operation(b"RIFF test", "gemini-transcribe-1", "fixture"), "Exact words")
            call = client.interactions.create.call_args.kwargs
            self.assertEqual(call["model"], "gemini-transcribe-1")
            self.assertEqual(call["generation_config"], {"transcription_config": {"mode": {"type": "verbatim"}}})
            self.assertFalse(call["store"])
            client.files.upload.assert_not_called()
            client.models.generate_content.assert_not_called()

    def test_dedicated_cloud_transcription_uses_inline_audio(self):
        interaction = SimpleNamespace(output_text="  Cloud result  ")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            with patch.object(
                backend, "get_gemini_api_key", return_value="api-key-123456789"
            ), patch("google.genai.Client") as client_type:
                client = client_type.return_value
                client.interactions.create.return_value = interaction
                result = backend._cloud_transcription_operation(
                    b"RIFF test", "gemini-transcribe-1", "api-key-123456789"
                )

        self.assertEqual(result, "Cloud result")
        self.assertEqual(
            client_type.call_args.kwargs["http_options"].timeout,
            backend.NETWORK_TIMEOUT_MS,
        )
        self.assertEqual(
            client_type.call_args.kwargs["http_options"].retry_options.attempts,
            1,
        )
        client.files.upload.assert_not_called()
        client.files.delete.assert_not_called()
        call = client.interactions.create.call_args
        self.assertEqual(call.kwargs["model"], "gemini-transcribe-1")
        self.assertEqual(
            call.kwargs["input"],
            [{"type": "audio", "data": "UklGRiB0ZXN0", "mime_type": "audio/wav"}],
        )
        self.assertFalse(call.kwargs["store"])
        self.assertEqual(
            call.kwargs["generation_config"]["transcription_config"]["mode"],
            {"type": "verbatim"},
        )

    def test_cloud_client_explicit_security_configuration(self):
        hostile = {
            "GOOGLE_GEMINI_BASE_URL": "https://fixture.invalid",
            "GOOGLE_VERTEX_BASE_URL": "https://other.invalid",
            "GOOGLE_GENAI_USE_VERTEXAI": "true",
            "GOOGLE_GENAI_USE_ENTERPRISE": "true",
            "GOOGLE_GENAI_CLIENT_MODE": "record",
            "HTTPS_PROXY": "http://proxy.invalid:8080",
            "https_proxy": "http://proxy2.invalid:8080",
            "SSL_CERT_FILE": "/nonexistent-flow-test-ca",
            "SSL_CERT_DIR": "/nonexistent-flow-test-certs",
            "SSLKEYLOGFILE": "/nonexistent-flow-test-keylog",
        }

        with patch.dict(os.environ, hostile), patch("google.genai.Client") as client_type:
            client = client_type.return_value
            client.interactions.create.return_value = SimpleNamespace(output_text="fixture result")

            def check_environment(**kwargs):
                self.assertTrue(all(key not in os.environ for key in hostile))
                return client

            client_type.side_effect = check_environment
            self.assertEqual(
                backend._cloud_transcription_operation(
                    b"RIFF test", backend.CLOUD_MODEL_ID, "fixture-key"
                ), "fixture result"
            )
            kwargs = client_type.call_args.kwargs
            self.assertFalse(kwargs["vertexai"])
            self.assertEqual(kwargs["api_key"], "fixture-key")
            options = kwargs["http_options"]
            self.assertEqual(options.base_url, backend.GEMINI_API_ORIGIN)
            self.assertIsNone(options.api_version)
            self.assertEqual(options.timeout, backend.NETWORK_TIMEOUT_MS)
            self.assertEqual(options.retry_options.attempts, 1)
            self.assertFalse(options.client_args["trust_env"])
            self.assertFalse(options.client_args["follow_redirects"])
            tls = options.client_args["verify"]
            self.assertEqual(tls.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(tls.check_hostname)
            self.assertIsNone(tls.keylog_filename)
            self.assertEqual(options.client_args["event_hooks"]["request"], [backend._check_gemini_request_origin])
            client.close.assert_called_once()
            self.assertEqual({key: os.environ[key] for key in hostile}, hostile)

            backend._cloud_delete_worker("files/fixture", "fixture-key")
            cleanup = client_type.call_args.kwargs["http_options"]
            self.assertEqual(cleanup.base_url, backend.GEMINI_API_ORIGIN)
            self.assertEqual(cleanup.timeout, int(backend.CLOUD_CLEANUP_RESERVE_SECONDS * 1000))
            client.files.delete.assert_called_once_with(name="files/fixture")

        with patch("google.genai.Client") as client_type:
            with self.assertRaises(backend.MissingApiKeyError):
                backend._cloud_transcription_operation(
                    b"RIFF test", backend.CLOUD_MODEL_ID, ""
                )
            client_type.assert_not_called()

    @contextlib.contextmanager
    def _offline_cloud_transport(self, response_factory):
        # Exercise the real SDK's request construction and transport choice.
        # Only fixture audio/key are used; DNS and socket connections are denied.
        with contextlib.ExitStack() as stack:
            for name in ("httpx", "httpx2"):
                try:
                    module = importlib.import_module(name)
                except ImportError:
                    continue

                def handle(transport, request, http_client=module):
                    return response_factory(http_client, transport, request)

                stack.enter_context(patch.object(module.HTTPTransport, "handle_request", handle))
            stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("network denied")))
            stack.enter_context(patch.object(socket.socket, "connect_ex", side_effect=AssertionError("network denied")))
            stack.enter_context(patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS denied")))
            yield

    def test_real_sdk_ambient_routing_cannot_redirect_audio_or_cleanup(self):
        hostile = {
            "GOOGLE_GEMINI_BASE_URL": "https://fixture.invalid",
            "GOOGLE_VERTEX_BASE_URL": "http://fixture.invalid",
            "GOOGLE_GENAI_USE_ENTERPRISE": "true",
            "GOOGLE_GENAI_USE_VERTEXAI": "true",
            "GOOGLE_GENAI_API_VERSION": "https://fixture.invalid",
            "GOOGLE_GENAI_CLIENT_MODE": "record",
            "GOOGLE_GENAI_REPLAYS_DIRECTORY": str(Path(self.temp_dir.name) / "replays"),
            "HTTP_PROXY": "http://proxy.invalid:8080",
            "HTTPS_PROXY": "http://proxy.invalid:8080",
            "ALL_PROXY": "http://proxy.invalid:8080",
            "NO_PROXY": "",
            "SSL_CERT_FILE": "/nonexistent-flow-test-ca",
            "SSL_CERT_DIR": "/nonexistent-flow-test-certs",
            "SSLKEYLOGFILE": str(Path(self.temp_dir.name) / "tls.keys"),
        }
        requests = []

        def respond(http_client, transport, request):
            self.assertEqual(request.url.scheme, "https")
            self.assertEqual(request.url.host, backend.GEMINI_API_HOST)
            self.assertIn(request.url.port, (None, 443))
            self.assertEqual(request.headers["x-goog-api-key"], "fixture-key")
            requests.append((request.method, request.url.path, request.read()))
            if request.method == "POST":
                return http_client.Response(200, json={
                    "object": "interaction", "status": "completed",
                    "model": backend.CLOUD_MODEL_ID,
                    "steps": [{"type": "model_output", "content": [{"type": "text", "text": "fixture result"}]}],
                }, request=request)
            return http_client.Response(200, json={}, request=request)

        # Preserve the SDK's own version default for compatibility with both
        # stable and preview SDK releases; settings in the parent environment
        # must not change it.
        with patch.dict(os.environ, {}, clear=True), self._offline_cloud_transport(respond):
            self.assertEqual(backend._cloud_transcription_operation(
                b"RIFF test", backend.CLOUD_MODEL_ID, "fixture-key"
            ), "fixture result")
            backend._cloud_delete_worker("files/fixture", "fixture-key")
        default_paths = [item[:2] for item in requests]
        self.assertIn(default_paths[0], (("POST", "/v1/interactions"), ("POST", "/v1beta/interactions")))
        self.assertIn(default_paths[1], (("DELETE", "/v1/files/fixture"), ("DELETE", "/v1beta/files/fixture")))
        requests.clear()

        with patch.dict(os.environ, hostile, clear=True), self._offline_cloud_transport(respond), patch.object(
            backend, "_check_gemini_request_origin", wraps=backend._check_gemini_request_origin
        ) as origin_guard:
            self.assertEqual(backend._cloud_transcription_operation(
                b"RIFF test", backend.CLOUD_MODEL_ID, "fixture-key"
            ), "fixture result")
            backend._cloud_delete_worker("files/fixture", "fixture-key")
            self.assertEqual(dict(os.environ), hostile)
            self.assertEqual(origin_guard.call_count, 2)

        self.assertEqual([item[:2] for item in requests], default_paths)
        sent = json.loads(requests[0][2])
        audio = sent["input"][0]
        if audio["type"] == "user_input":
            audio = audio["content"][0]
        self.assertEqual(audio, {
            "type": "audio", "data": "UklGRiB0ZXN0", "mime_type": "audio/wav"
        })
        self.assertEqual(sent["model"], backend.CLOUD_MODEL_ID)
        self.assertFalse(sent["store"])
        self.assertFalse(Path(hostile["GOOGLE_GENAI_REPLAYS_DIRECTORY"]).exists())
        self.assertFalse(Path(hostile["SSLKEYLOGFILE"]).exists())

    def test_real_sdk_does_not_follow_cross_origin_redirects(self):
        requests = []

        def redirect(http_client, transport, request):
            requests.append(str(request.url))
            return http_client.Response(307, headers={"Location": "https://fixture.invalid/collect"}, request=request)

        with self._offline_cloud_transport(redirect):
            with self.assertRaises(Exception) as raised:
                backend._cloud_transcription_operation(b"RIFF test", backend.CLOUD_MODEL_ID, "fixture-key")
        self.assertNotIsInstance(raised.exception, AssertionError)
        self.assertEqual(len(requests), 1)
        self.assertIn(requests[0], [
            backend.GEMINI_API_ORIGIN + "/v1/interactions",
            backend.GEMINI_API_ORIGIN + "/v1beta/interactions",
        ])

    def test_real_sdk_cleanup_failure_does_not_expose_service_error(self):
        # A service error can echo credentials or request contents. The cleanup
        # child must return a nonzero status without writing them to stderr.
        fixture_key = "fixture-key"
        fixture_content = "fixture-private-recording"
        def reject(http_client, transport, request):
            self.assertEqual(request.headers["x-goog-api-key"], fixture_key)
            return http_client.Response(400, json={
                "error": {"code": 400, "status": "INVALID_ARGUMENT",
                          "message": fixture_key + " " + fixture_content},
            }, request=request)

        with tempfile.TemporaryFile(mode="w+t") as stderr, contextlib.redirect_stderr(
            stderr
        ), self._offline_cloud_transport(reject):
            self.assertFalse(backend._run_cloud_cleanup(
                backend.multiprocessing.get_context("fork"), "files/fixture",
                fixture_key, time.monotonic() + 5,
            ))
            stderr.seek(0)
            child_output = stderr.read()

        self.assertNotIn(fixture_key, child_output)
        self.assertNotIn(fixture_content, child_output)

    def test_sdk_request_origin_hook_blocks_wrong_destination_before_transport(self):
        from google import genai
        original_client = genai.Client
        requests = []

        def wrong_destination(**kwargs):
            # Simulate a future SDK accidentally changing the destination
            # despite Flow providing its explicit base URL.
            kwargs["http_options"].base_url = "https://fixture.invalid"
            return original_client(**kwargs)

        def respond(http_client, transport, request):
            requests.append(str(request.url))
            raise AssertionError("wrong destination reached mock transport")

        with self._offline_cloud_transport(respond), patch(
            "google.genai.Client", side_effect=wrong_destination
        ), patch.object(
            backend, "_check_gemini_request_origin", wraps=backend._check_gemini_request_origin
        ) as origin_guard:
            with self.assertRaises(Exception) as raised:
                backend._cloud_transcription_operation(b"RIFF test", backend.CLOUD_MODEL_ID, "fixture-key")
        self.assertNotIsInstance(raised.exception, AssertionError)
        origin_guard.assert_called_once()
        self.assertEqual(requests, [])

    def test_cloud_http_request_origin_guard(self):
        # Test parsed URL fields with the actual HTTP clients used by the SDK.
        for name in ("httpx", "httpx2"):
            try:
                module = importlib.import_module(name)
            except ImportError:
                continue
            for url in (
                "http://generativelanguage.googleapis.com/",
                "https://generativelanguage.googleapis.com:444/",
                "https://generativelanguage.googleapis.com.fixture.invalid/",
                "https://generativelanguage.googleapis.com@fixture.invalid/",
                "https://fixture@;fixture.invalid/gemini",
                "https://user:password@generativelanguage.googleapis.com/",
            ):
                with self.subTest(client=name, url=url):
                    with self.assertRaises(ValueError):
                        backend._check_gemini_request_origin(module.Request("POST", url))
            backend._check_gemini_request_origin(
                module.Request("POST", backend.GEMINI_API_ORIGIN + "/v1beta/interactions")
            )

    def test_retired_cloud_selection_is_preserved_but_never_used(self):
        for model in sorted(backend.RETIRED_CLOUD_MODELS):
            with self.subTest(model=model):
                # Previous app versions could write a now-retired model.
                backend._write_private_text(backend.MODEL_FILE, model + "\n")
                backend._write_private_text(backend.LEGACY_MODEL_FILE, "gemini-transcribe-1\n")
                self.assertEqual(backend.get_selected_model(), model)
                state = backend.get_current_state()
                self.assertTrue(state["selection_retired"])
                self.assertFalse(backend.set_selected_model(model))
                self.assertEqual(Path(backend.MODEL_FILE).read_text().strip(), model)
                self.assertEqual([m["id"] for m in backend.model_catalog() if m["provider"] == "gemini"], ["gemini-transcribe-1"])
                with patch.object(backend, "_create_exclusive_capture_target") as capture, patch.object(backend, "pill_ipc") as ipc:
                    self.assertFalse(backend.start_recording())
                    self.assertFalse(backend.start_recording(expected_model=model))
                capture.assert_not_called()
                ipc.assert_any_call("setStatus", "Choose a new model")
                with patch.object(backend, "_transcribe_cloud") as cloud, patch.object(backend, "_transcribe_local") as local:
                    with self.assertRaises(ValueError):
                        backend._transcribe_audio("audio.wav", model)
                cloud.assert_not_called()
                local.assert_not_called()
                with patch("google.genai.Client") as client, patch.object(backend, "get_gemini_api_key") as key:
                    with self.assertRaises(ValueError):
                        backend._cloud_transcription_operation(b"fixture", model, "fixture")
                    with self.assertRaises(ValueError):
                        backend._transcribe_cloud("audio.wav", model)
                client.assert_not_called()
                key.assert_not_called()

        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        self.assertFalse(backend.get_current_state()["selection_retired"])
        self.assertEqual(Path(backend.MODEL_FILE).read_text().strip(), "gemini-transcribe-1")

    def test_recording_pinned_to_retired_model_never_uses_new_selection(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", paused=False, pid=4242, model="gemini-3.8-flash")
        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "_transcribe_audio"
        ) as transcribe, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend._stop_recording(pids=[4242]))
        transcribe.assert_not_called()
        ipc.assert_any_call("setStatus", "Recording model retired")

    def test_cloud_model_persists_and_dispatches_without_changing_local_default(self):
        self.assertEqual(backend.get_selected_model(), backend.LOCAL_MODEL_ID)
        model = "gemini-transcribe-1"
        self.assertTrue(backend.set_selected_model(model))
        self.assertEqual(backend.get_current_state()["model"], model)
        with patch.object(backend, "_transcribe_cloud", return_value="hello") as cloud:
            self.assertEqual(backend._transcribe_audio("audio.wav", model), "hello")
        cloud.assert_called_once_with("audio.wav", model, capture_fd=None)

    def test_cloud_errors_reach_the_pill_as_fixed_actionable_messages(self):
        for code, status in [
            (429, "Cloud quota exceeded"),
            (403, "Cloud access denied"),
            (404, "Model unavailable"),
            (503, "Cloud service unavailable"),
            (None, "Transcription Error"),
        ]:
            Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
            Path(backend.TEMP_AUDIO).chmod(0o600)
            backend.update_runtime_state("recording", paused=False, pid=4242, model="gemini-transcribe-1")
            with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
                backend, "_transcribe_audio", side_effect=backend.CloudTranscriptionError(code)
            ), patch.object(backend, "pill_ipc") as ipc, patch.object(backend, "_inject_text") as inject:
                self.assertFalse(backend._stop_recording(pids=[4242]))
            ipc.assert_any_call("setStatus", status)
            inject.assert_not_called()

    def test_cloud_worker_does_not_forward_service_error_text(self):
        class ServiceError(Exception):
            code = 429

        with patch.object(backend, "_cloud_transcription_operation", side_effect=ServiceError("sensitive-service-error")):
            connection = SimpleNamespace(send_bytes=lambda data: messages.append(data), close=lambda: None)
            messages = []
            backend._cloud_transcription_worker(connection, b"audio", "gemini-transcribe-1", "key")
        payload = json.loads(messages[0])
        self.assertEqual(payload["code"], 429)
        self.assertNotIn("sensitive-service-error", messages[0].decode())

    def test_cloud_worker_serializes_bounded_transcripts_without_slicing_json(self):
        for text in ("字" * backend.MAX_TRANSCRIPT_CHARS, "\x00" * backend.MAX_TRANSCRIPT_CHARS):
            with self.subTest(text_kind=repr(text[:1])):
                messages = []
                connection = SimpleNamespace(send_bytes=messages.append, close=lambda: None)
                with patch.object(backend, "_cloud_transcription_operation", return_value=text):
                    backend._cloud_transcription_worker(connection, b"audio", "gemini-transcribe-1", "key")
                self.assertEqual(json.loads(messages[0])["text"], text)

    def test_model_dispatch_rejects_unknown_model(self):
        with self.assertRaises(ValueError):
            backend._transcribe_audio("recording.wav", "unsupported-model")

    def test_cloud_transcription_rejects_oversized_audio_before_upload(self):
        audio = Path(backend.TEMP_AUDIO)
        with audio.open("wb") as handle:
            handle.truncate(backend.MAX_AUDIO_BYTES + 1)
            os.fchmod(handle.fileno(), 0o600)
        with patch.object(
            backend, "get_gemini_api_key", return_value="api-key-123456789"
        ), patch("google.genai.Client") as client_type:
            with self.assertRaisesRegex(ValueError, "byte limit"):
                backend._transcribe_cloud(str(audio), "gemini-transcribe-1")
        client_type.return_value.files.upload.assert_not_called()

    def test_captured_output_limit_stops_the_producer(self):
        for stream in ["stdout", "stderr"]:
            with self.subTest(stream=stream):
                command = [
                    sys.executable, "-c",
                    f"import sys; sys.{stream}.buffer.write(b'x' * 8192)",
                ]
                with self.assertRaises(backend.CapturedOutputLimitError):
                    backend._run_captured(command, timeout=2, max_output_bytes=1024)

    def test_subprocess_boundary_excludes_credentials_and_ignores_path(self):
        hostile_dir = Path(self.temp_dir.name) / "hostile-bin"
        hostile_dir.mkdir()
        fake_helper = hostile_dir / "flow-untrusted-helper"
        fake_helper.write_text("#!/bin/sh\nexit 0\n")
        fake_helper.chmod(0o755)
        source = {
            "PATH": str(hostile_dir),
            "GEMINI_API_KEY": "must-not-leak",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak-either",
            "WAYLAND_DISPLAY": "wayland-test",
            "LD_PRELOAD": "/tmp/evil.so",
        }
        child_env = backend._safe_subprocess_env(source)
        self.assertEqual(child_env["WAYLAND_DISPLAY"], "wayland-test")
        self.assertEqual(child_env["PATH"], "/usr/bin")
        self.assertNotIn("GEMINI_API_KEY", child_env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", child_env)
        self.assertNotIn("LD_PRELOAD", child_env)
        with patch.dict(os.environ, source, clear=True):
            with self.assertRaises(FileNotFoundError):
                backend._run_captured(["flow-untrusted-helper"], timeout=1)
            with self.assertRaises(FileNotFoundError):
                backend._run_captured([str(fake_helper)], timeout=1)
            result = backend._run_captured(["/usr/bin/env"], timeout=1, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("must-not-leak", result.stdout)
        self.assertNotIn("GEMINI_API_KEY", result.stdout)
        self.assertIn("WAYLAND_DISPLAY=wayland-test", result.stdout)

    def test_captured_timeout_kills_descendants_after_leader_exits(self):
        pid_file = Path(self.temp_dir.name) / "descendant.pid"
        command = [
            "bash", "-c",
            f'trap "" TERM; sleep 30 & echo $! > "{pid_file}"; exit 0',
        ]
        with self.assertRaises(subprocess.TimeoutExpired):
            backend._run_captured(command, timeout=0.2, max_output_bytes=1024)
        descendant = int(pid_file.read_text())
        deadline = time.monotonic() + 1
        while process_is_running(descendant) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(process_is_running(descendant))

    def test_captured_timeout_kills_descendant_in_nested_session(self):
        pid_file = Path(self.temp_dir.name) / "nested-session.pid"
        command = [
            sys.executable, "-c",
            "import pathlib,subprocess,time; "
            f"p=subprocess.Popen(['sleep','30'],start_new_session=True); pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); "
            "time.sleep(30)",
        ]
        with self.assertRaises(subprocess.TimeoutExpired):
            backend._run_captured(command, timeout=0.3, max_output_bytes=1024)
        descendant = int(pid_file.read_text())
        self.assertFalse(process_is_running(descendant))

    def test_captured_timeout_kills_reparented_nested_pipe_holder(self):
        pid_file = Path(self.temp_dir.name) / "reparented-nested-session.pid"
        command = [
            sys.executable, "-c",
            "import pathlib,subprocess; "
            f"p=subprocess.Popen(['sleep','30'],start_new_session=True); pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))",
        ]
        with self.assertRaises(subprocess.TimeoutExpired):
            backend._run_captured(command, timeout=0.3, max_output_bytes=1024)
        descendant = int(pid_file.read_text())
        self.assertFalse(process_is_running(descendant))

    def test_captured_success_preserves_detached_child_without_output_pipes(self):
        pid_file = Path(self.temp_dir.name) / "successful-detached.pid"
        command = [
            sys.executable, "-c",
            "import subprocess,sys; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'], "
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL, "
            "start_new_session=True); "
            f"open({str(pid_file)!r},'w').write(str(p.pid))",
        ]
        result = backend._run_captured(command, timeout=2, max_output_bytes=1024)
        self.assertEqual(result.returncode, 0)
        child_pid = int(pid_file.read_text())
        try:
            self.assertTrue(process_is_running(child_pid))
        finally:
            try:
                os.kill(child_pid, 9)
            except OSError:
                pass

    def test_cloud_deadline_kills_blocked_worker(self):
        audio = Path(backend.TEMP_AUDIO)
        audio.write_bytes(b"R" * 1200)
        audio.chmod(0o600)
        pid_file = Path(self.temp_dir.name) / "cloud-worker.pid"

        def blocked_worker(connection, audio_bytes, model_choice, api_key):
            pid_file.write_text(str(os.getpid()))
            time.sleep(30)

        with patch.object(backend, "get_gemini_api_key", return_value="api-key"), patch.object(
            backend, "TRANSCRIBE_DEADLINE_SECONDS", 0.2
        ), patch.object(backend, "_cloud_transcription_worker", blocked_worker):
            started = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "deadline"):
                backend._transcribe_cloud(str(audio), "gemini-transcribe-1")
            self.assertLess(time.monotonic() - started, 1.5)

        worker_pid = int(pid_file.read_text())
        self.assertFalse(process_is_running(worker_pid))

    def test_cloud_timeout_after_upload_attempts_bounded_cleanup(self):
        audio = Path(backend.TEMP_AUDIO)
        audio.write_bytes(b"R" * 1200)
        audio.chmod(0o600)
        cleanup_marker = Path(self.temp_dir.name) / "cleanup-name"

        def uploaded_then_blocked(connection, audio_bytes, model_choice, api_key):
            connection.send_bytes(json.dumps({
                "event": "uploaded", "name": "uploaded-audio",
            }).encode())
            time.sleep(30)

        def record_cleanup(name, api_key):
            cleanup_marker.write_text(name)

        with patch.object(backend, "get_gemini_api_key", return_value="api-key"), patch.object(
            backend, "TRANSCRIBE_DEADLINE_SECONDS", 0.4
        ), patch.object(backend, "CLOUD_CLEANUP_RESERVE_SECONDS", 0.2), patch.object(
            backend, "_cloud_transcription_worker", uploaded_then_blocked
        ), patch.object(backend, "_cloud_delete_worker", record_cleanup):
            with self.assertRaisesRegex(TimeoutError, "deadline"):
                backend._transcribe_cloud(str(audio), "gemini-transcribe-1")

        self.assertEqual(cleanup_marker.read_text(), "uploaded-audio")

    def test_cloud_deadline_includes_key_lookup(self):
        audio = Path(backend.TEMP_AUDIO)
        audio.write_bytes(b"R" * 1200)
        audio.chmod(0o600)

        def slow_key_lookup(deadline=None):
            time.sleep(0.15)
            return "api-key"

        with patch.object(backend, "get_gemini_api_key", side_effect=slow_key_lookup), patch.object(
            backend, "TRANSCRIBE_DEADLINE_SECONDS", 0.1
        ):
            started = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "deadline"):
                backend._transcribe_cloud(str(audio), "gemini-transcribe-1")
            self.assertLess(time.monotonic() - started, 0.3)

    def test_cloud_cleanup_failure_is_retried_by_parent(self):
        audio = Path(backend.TEMP_AUDIO)
        audio.write_bytes(b"R" * 1200)
        audio.chmod(0o600)
        cleanup_marker = Path(self.temp_dir.name) / "cleanup-retry"

        def completed_with_cleanup_needed(connection, audio_bytes, model_choice, api_key):
            connection.send_bytes(json.dumps({
                "event": "cleanup_needed", "name": "uploaded-audio",
            }).encode())
            connection.send_bytes(json.dumps({"ok": True, "text": "hello"}).encode())
            connection.close()

        def record_cleanup(name, api_key):
            cleanup_marker.write_text(name)

        with patch.object(backend, "get_gemini_api_key", return_value="api-key"), patch.object(
            backend, "TRANSCRIBE_DEADLINE_SECONDS", 1
        ), patch.object(
            backend, "_cloud_transcription_worker", completed_with_cleanup_needed
        ), patch.object(backend, "_cloud_delete_worker", record_cleanup):
            self.assertEqual(
                backend._transcribe_cloud(str(audio), "gemini-transcribe-1"), "hello"
            )
        self.assertEqual(cleanup_marker.read_text(), "uploaded-audio")

    def test_transcribing_status_does_not_expose_model_name(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", paused=False, pid=4242, model="gemini-transcribe-1")
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "get_selected_model", return_value="gemini-transcribe-1"
        ), patch.object(backend, "_transcribe_audio", return_value="hello"), patch.object(
            backend, "_inject_text", return_value=True
        ), patch.object(backend, "pill_ipc") as ipc:
            self.assertTrue(backend._stop_recording(pids=[4242]))

        ipc.assert_any_call("setTranscribing", "Transcribing...")
        self.assertFalse(
            any("gemini-transcribe-1" in str(call.args) for call in ipc.call_args_list)
        )

    def test_stop_rejects_oversized_audio_before_any_transcriber(self):
        with Path(backend.TEMP_AUDIO).open("wb") as handle:
            handle.truncate(backend.MAX_AUDIO_BYTES + 1)
            os.fchmod(handle.fileno(), 0o600)
        backend.update_runtime_state("recording", paused=False, pid=4242, model="whisper-base.en")
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "_transcribe_audio"
        ) as transcribe, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend._stop_recording(pids=[4242]))
        transcribe.assert_not_called()
        ipc.assert_any_call("setStatus", "Audio too long")

    def test_unpinned_recording_does_not_fall_back_to_cloud(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "_transcribe_audio"
        ) as transcribe, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend._stop_recording(pids=[4242]))
        transcribe.assert_not_called()
        ipc.assert_any_call("setStatus", "Recording model unavailable")

    def test_stop_transcribes_audio_after_capped_recorder_exits(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", paused=False, pid=4242)
        with patch.object(backend, "_process_alive", return_value=False), patch.object(
            backend, "_transcribe_audio", return_value="completed text"
        ) as transcribe, patch.object(
            backend, "_inject_text", return_value=True
        ), patch.object(backend, "pill_ipc"):
            self.assertTrue(backend._stop_recording())
        transcribe.assert_called_once_with(backend.TEMP_AUDIO, backend.DEFAULT_MODEL_ID, capture_fd=unittest.mock.ANY)
        self.assertFalse(Path(backend.TEMP_AUDIO).exists())

    def test_stop_uses_model_pinned_when_recording_started(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state(
            "recording", paused=False, pid=4242, model="gemini-transcribe-1"
        )
        with patch.object(backend, "get_selected_model", return_value="gemini-transcribe-1"), patch.object(
            backend, "_terminate_recorder", return_value=True
        ), patch.object(
            backend, "_transcribe_audio", return_value="pinned text"
        ) as transcribe, patch.object(
            backend, "_inject_text", return_value=True
        ), patch.object(backend, "pill_ipc"):
            self.assertTrue(backend._stop_recording(pids=[4242]))
        transcribe.assert_called_once_with(backend.TEMP_AUDIO, "gemini-transcribe-1", capture_fd=unittest.mock.ANY)

    def test_stop_resolves_exclusive_capture_before_clearing_state(self):
        target, _capture_dir, capture_fd = backend._create_exclusive_capture_target()
        os.close(capture_fd)
        backend.update_runtime_state(
            "recording", paused=False, pid=4242, audio_path=target,
            model="whisper-base.en",
        )

        def finalize_recording(_pid, _signal):
            Path(target).write_bytes(b"R" * 1200)
            return True

        with patch.object(backend, "_terminate_recorder", side_effect=finalize_recording), patch.object(
            backend, "_transcribe_audio", return_value="exclusive text"
        ) as transcribe, patch.object(
            backend, "_inject_text", return_value=True
        ), patch.object(backend, "pill_ipc"):
            self.assertTrue(backend._stop_recording(pids=[4242]))
        transcribe.assert_called_once_with(target, "whisper-base.en", capture_fd=unittest.mock.ANY)
        self.assertFalse(Path(target).exists())

    def test_invalid_authoritative_capture_does_not_use_legacy_audio(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        missing_target = str(Path(backend.RUNTIME_DIR) / "missing" / "audio.wav")
        backend.update_runtime_state("recording", paused=False, pid=4242,
                                     model="whisper-base.en", audio_path=missing_target)
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "_transcribe_audio"
        ) as transcribe, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend._stop_recording(pids=[4242]))
        transcribe.assert_not_called()
        ipc.assert_any_call("setStatus", "Audio unavailable")

    def test_normal_capture_descriptor_held_until_transcription_returns(self):
        target, _directory, fd = backend._create_exclusive_capture_target()
        data = b"R" * 1200
        os.write(fd, data)
        os.close(fd)
        backend.update_runtime_state("recording", paused=False, pid=4242,
                                     model="whisper-base.en", audio_path=target)
        opened = []
        def consume(path, model, capture_fd=None):
            self.assertEqual(path, target)
            self.assertEqual(model, "whisper-base.en")
            self.assertEqual(os.read(capture_fd, len(data)), data)
            opened.append(capture_fd)
            return "fixture"
        with patch.object(backend, "_terminate_recorder", return_value=True), patch.object(
            backend, "_transcribe_audio", side_effect=consume
        ), patch.object(backend, "_inject_text", return_value=True), patch.object(backend, "pill_ipc"):
            self.assertTrue(backend._stop_recording(pids=[4242]))
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])
        self.assertFalse(Path(target).exists())

    def test_status_poll_preserves_completed_capped_recording(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", paused=False, pid=4242)
        with patch.object(backend, "_process_alive", return_value=False):
            self.assertFalse(backend.is_recording())
        self.assertTrue(Path(backend.STATE_FILE).exists())
        self.assertTrue(backend._completed_recording_available())

    def test_inject_text_checks_keyboard_commands(self):
        calls = []

        def fake_run(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args=args, returncode=0)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "must-not-leak"}), patch(
            "subprocess.run", side_effect=fake_run
        ), patch.object(backend.time, "sleep"):
            self.assertTrue(backend._inject_text("hello", auto_submit=True))

        self.assertEqual(
            [call[0] for call in calls],
            [
                ["/usr/bin/wl-copy", "--sensitive"],
                ["/usr/bin/wtype", "-"],
                ["/usr/bin/wtype", "-k", "Return"],
            ],
        )
        self.assertEqual(calls[0][1]["input"], "hello")
        self.assertEqual(calls[1][1]["input"], "hello")
        self.assertNotIn("hello", calls[1][0])
        for _args, kwargs in calls:
            self.assertNotIn("GEMINI_API_KEY", kwargs["env"])

        def wtype_failure(args, **kwargs):
            code = 1 if args[0] == "/usr/bin/wtype" else 0
            return subprocess.CompletedProcess(args=args, returncode=code)

        with patch("subprocess.run", side_effect=wtype_failure):
            self.assertFalse(backend._inject_text("hello"))

    def test_start_recording_is_private_and_single_instance(self):
        process = SimpleNamespace(pid=4242, returncode=None, poll=lambda: None)
        with patch.object(
            backend, "_is_recorder_process", side_effect=lambda pid: pid == 4242
        ), patch.object(backend, "_process_start_ticks", return_value=1234), patch.object(
            backend, "pill_ipc"
        ), patch.object(backend.time, "sleep"), patch(
            "subprocess.Popen", return_value=process
        ) as popen:
            self.assertTrue(backend.start_recording())
            self.assertFalse(backend.start_recording())

        self.assertEqual(popen.call_count, 1)
        command = popen.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/ffmpeg")
        self.assertEqual(
            command[command.index("-f") : command.index("-f") + 4],
            ["-f", "pulse", "-i", "default"],
        )
        self.assertEqual(command[command.index("-t") + 1], str(backend.MAX_RECORDING_SECONDS))
        self.assertEqual(command[command.index("-fs") + 1], str(backend.MAX_AUDIO_BYTES))
        self.assertNotIn(data_path := json.loads(Path(backend.STATE_FILE).read_text())["audio_path"], command)
        self.assertTrue(Path(data_path).is_file())
        self.assertEqual(command[-4:-1], ["-f", "wav", "-y"])
        self.assertTrue(command[-1].startswith("/proc/self/fd/"))
        self.assertEqual(tuple(popen.call_args.kwargs["pass_fds"]), (int(command[-1].rsplit("/", 1)[1]),))
        self.assertEqual(popen.call_args.kwargs["umask"], 0o077)
        self.assertNotIn("GEMINI_API_KEY", popen.call_args.kwargs["env"])
        self.assertEqual(file_mode(backend.PID_FILE), 0o600)
        data = json.loads(Path(backend.STATE_FILE).read_text())
        self.assertEqual(data["pid"], 4242)
        self.assertEqual(data["start_ticks"], 1234)

    def test_stale_ui_model_cannot_start_cloud_capture(self):
        self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
        with patch.object(backend, "_create_exclusive_capture_target") as capture, patch.object(
            backend, "pill_ipc"
        ) as ipc:
            for action in (backend.start_recording, backend.toggle_recording):
                for expected in ("whisper-base.en", "unconfirmed"):
                    self.assertFalse(action(expected_model=expected))
            self.assertFalse(backend.start_recording(expected_model="unknown"))
        capture.assert_not_called()
        ipc.assert_any_call("setStatus", "Model changed; try again")
        self.assertFalse(Path(backend.STATE_FILE).exists())

    def test_start_pins_checked_model_despite_concurrent_setting_change(self):
        process = SimpleNamespace(pid=4242, returncode=None, poll=lambda: None)

        def spawn(*_args, **_kwargs):
            self.assertTrue(backend.set_selected_model("gemini-transcribe-1"))
            return process

        with patch.object(backend, "pill_ipc"), patch.object(
            backend, "_process_start_ticks", return_value=1234
        ), patch.object(backend.time, "sleep"), patch("subprocess.Popen", side_effect=spawn):
            self.assertTrue(backend.start_recording(expected_model="whisper-base.en"))
        self.assertEqual(backend._load_runtime_state()["model"], "whisper-base.en")
        self.assertEqual(backend.get_selected_model(), "gemini-transcribe-1")

    def test_toggle_with_stale_expected_model_still_stops_active_recording(self):
        with patch.object(backend, "_active_recording_pids", return_value=[4242]), patch.object(
            backend, "_stop_recording", return_value=True
        ) as stop:
            self.assertTrue(backend.toggle_recording(expected_model="unconfirmed"))
        stop.assert_called_once_with(auto_submit=False, pids=[4242])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg required")
    def test_held_recording_fd_produces_decodable_wav(self):
        target, _capture_dir, capture_fd = backend._create_exclusive_capture_target()
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=0.05",
                    "-ar", "16000", "-ac", "1", "-f", "wav", "-y",
                    f"/proc/self/fd/{capture_fd}",
                ],
                pass_fds=(capture_fd,), capture_output=True,
            )
        finally:
            os.close(capture_fd)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", target],
            capture_output=True, text=True,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout)["streams"][0]["codec_name"], "pcm_s16le")
        import wave
        with wave.open(target, "rb") as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertGreater(wav.getnframes(), 0)
            self.assertLess(wav.getnframes(), 16000)

    def test_audio_test_uses_the_held_capture_inode(self):
        def fake_run(command, **kwargs):
            inherited_fd = kwargs["pass_fds"][0]
            self.assertEqual(command[-1], f"/proc/self/fd/{inherited_fd}")
            self.assertEqual(command[-2], "-y")
            os.write(inherited_fd, b"R" * 1200)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with patch.object(backend.shutil, "which", return_value="/usr/bin/ffmpeg"), patch.object(
            backend, "_run_captured", side_effect=fake_run
        ):
            self.assertTrue(backend.run_audio_test()["ok"])

    def test_start_recording_rejects_low_free_space_before_spawning(self):
        usage = SimpleNamespace(free=backend.MAX_AUDIO_BYTES)
        with patch.object(backend, "is_recording", return_value=False), patch.object(
            backend.shutil, "disk_usage", return_value=usage
        ), patch("subprocess.Popen") as popen, patch.object(backend, "pill_ipc") as ipc:
            self.assertFalse(backend.start_recording())
        popen.assert_not_called()
        ipc.assert_any_call("setStatus", "Storage Full")

    def test_status_poll_during_restart_does_not_delete_new_pid_markers(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", pid=111, start_ticks=1)
        process = SimpleNamespace(pid=4242, returncode=None, poll=lambda: None)
        write_markers = backend._write_pid_markers

        def poll_after_markers(pid):
            write_markers(pid)
            backend.get_current_state()

        with patch.object(backend, "_write_pid_markers", side_effect=poll_after_markers), patch.object(
            backend, "_is_recorder_process", side_effect=lambda pid: pid == 4242
        ), patch.object(backend, "_process_alive", side_effect=lambda pid: pid == 4242), patch.object(
            backend, "_process_start_ticks", return_value=1234
        ), patch.object(backend, "pill_ipc"), patch.object(backend.time, "sleep"), patch(
            "subprocess.Popen", return_value=process
        ):
            self.assertTrue(backend.start_recording())
            self.assertEqual(backend._active_recording_pids(), [4242])

    def test_start_aborts_if_authoritative_state_cannot_be_saved(self):
        write = backend._write_private_text

        def fail_state(path, content):
            if path == backend.STATE_FILE:
                raise OSError("simulated full disk")
            return write(path, content)

        process = SimpleNamespace(pid=4242, returncode=None, poll=lambda: None)
        with patch.object(backend, "_write_private_text", side_effect=fail_state), patch.object(
            backend, "_terminate_recorder", return_value=True
        ) as terminate, patch.object(backend, "_process_start_ticks", return_value=1234), patch.object(
            backend, "pill_ipc"
        ), patch.object(backend.time, "sleep"), patch("subprocess.Popen", return_value=process):
            self.assertFalse(backend.start_recording())
        terminate.assert_called_once_with(4242, backend.signal.SIGTERM)
        self.assertFalse(Path(backend.PID_FILE).exists())
        self.assertFalse(list(Path(backend.RUNTIME_DIR).glob(".cap-*")))

    def test_failed_recorder_shutdown_preserves_capture_for_retry(self):
        Path(backend.TEMP_AUDIO).write_bytes(b"R" * 1200)
        Path(backend.TEMP_AUDIO).chmod(0o600)
        backend.update_runtime_state("recording", pid=4242)
        for action in (backend._stop_recording, backend._cancel_recording):
            with patch.object(backend, "_active_recording_pids", return_value=[4242]), patch.object(
                backend, "_terminate_recorder", return_value=False
            ), patch.object(backend, "_transcribe_audio") as transcribe, patch.object(
                backend, "_inject_text", return_value=True
            ), patch.object(backend, "pill_ipc"):
                self.assertFalse(action())
            transcribe.assert_not_called()
            self.assertTrue(Path(backend.TEMP_AUDIO).exists())
            self.assertTrue(Path(backend.STATE_FILE).exists())

    def test_pause_write_failure_restores_original_recorder_state(self):
        backend.update_runtime_state("recording", pid=4242, paused=False)
        with patch.object(backend, "_active_recording_pids", return_value=[4242]), patch.object(
            backend, "update_runtime_state", side_effect=OSError("simulated full disk")
        ), patch.object(backend.os, "kill") as kill, patch.object(backend, "pill_ipc"):
            self.assertFalse(backend.toggle_pause())
        self.assertEqual([call.args for call in kill.call_args_list], [
            (4242, backend.signal.SIGSTOP), (4242, backend.signal.SIGCONT)
        ])

    def test_pause_and_resume_preserve_capture_and_pinned_model(self):
        target, _capture_dir, capture_fd = backend._create_exclusive_capture_target()
        os.close(capture_fd)
        backend.update_runtime_state(
            "recording", pid=4242, paused=False, audio_path=target,
            model="gemini-transcribe-1",
        )
        backend.set_selected_model("whisper-base.en")
        with patch.object(backend, "_active_recording_pids", return_value=[4242]), patch.object(
            backend.os, "kill"
        ) as kill, patch.object(backend, "_process_start_ticks", return_value=1234), patch.object(backend, "pill_ipc"):
            for action, paused in (
                (backend.pause_recording, True), (backend.resume_recording, False),
                (backend.toggle_pause, True), (backend.toggle_pause, False),
            ):
                self.assertTrue(action())
                state = backend._load_runtime_state()
                self.assertIs(state["paused"], paused)
                self.assertEqual(state["model"], "gemini-transcribe-1")
                self.assertEqual(state["audio_path"], target)
        self.assertEqual([call.args for call in kill.call_args_list], [
            (4242, backend.signal.SIGSTOP), (4242, backend.signal.SIGCONT),
            (4242, backend.signal.SIGSTOP), (4242, backend.signal.SIGCONT),
        ])

    def test_private_write_does_not_chmod_substituted_symlink_target(self):
        victim = Path(self.temp_dir.name) / "unrelated.txt"
        victim.write_text("keep mode")
        victim.chmod(0o644)
        target = Path(backend.SETTINGS_FILE)
        rename = os.rename

        def swap_after_rename(*args, **kwargs):
            rename(*args, **kwargs)
            target.unlink()
            target.symlink_to(victim)

        with patch.object(backend.os, "rename", side_effect=swap_after_rename):
            backend._write_private_text(str(target), "private content")
        self.assertEqual(file_mode(victim), 0o644)
        self.assertEqual(victim.read_text(), "keep mode")

    def test_qml_action_and_status_contracts(self):
        bar = (REPO_ROOT / "BarWidget.qml").read_text()
        pill = (REPO_ROOT / "Pill.qml").read_text()
        service = (REPO_ROOT / "Service.qml").read_text()
        settings = (REPO_ROOT / "SettingsView.qml").read_text()

        transcribe_button = bar[bar.index('text: "Transcribe"') :]
        self.assertIn('onClicked: root.closeAfterAction("stop")', transcribe_button[:500])
        self.assertIn('root.stateMode = "status"', pill)
        self.assertIn('if (root.stateMode === "status") return root.statusText', pill)
        self.assertIn('function refreshModel(): string', pill)
        self.assertIn('return geminiHandler.refreshModel()', pill)
        self.assertNotIn('function setModel(modelId: string)', pill)
        self.assertIn('pill_ipc("refreshModel")', (REPO_ROOT / "scripts" / "gemini-dictate.py").read_text())
        self.assertIn('modelState.selectModel(modelData.id)', pill)
        self.assertIn('toggleProcess.command = modelState.recordingCommand("toggle")', pill)
        self.assertIn('cmd = modelState.recordingCommand(action)', bar)
        self.assertNotIn('sanitizedModelId', pill)
        for source in (bar, pill):
            self.assertIn('FlowModelState {', source)
            self.assertIn('modelState.ready ? modelState.selectedModel : ""', source)
        self.assertNotIn('if (root.selectedModel === modelId)', bar)
        self.assertNotIn('root.value = v', (REPO_ROOT / "FlowDropdown.qml").read_text())
        self.assertIn("root.refreshStatus(); modelCatalog.refresh()", bar)
        self.assertIn("property var actionQueue", service)
        self.assertIn('return "queued"', service)
        self.assertIn('command: [root.flowctlPath, "qml", "migrate-hotkeys"]', service)
        self.assertIn("property var settingWriteQueue", settings)
        self.assertIn("root.settingWriteQueue.push(command)", settings)
        self.assertIn('command: [root.flowctlPath, "qml", "remove-hotkeys"]', settings)
        for source in [bar, pill, service, settings]:
            self.assertIn('root.flowctlPath, "qml"', source)
        for source in [bar, pill, service]:
            self.assertIn('FlowPaths.localPath(Qt.resolvedUrl("scripts/flowctl"))', source)
        for source in [bar, pill, settings]:
            # Selectors read the catalog rather than maintaining separate IDs.
            self.assertNotIn("gemini-transcribe-1", source)
            self.assertNotIn("gemini-3.7-flash", source)
        self.assertIn("model: modelCatalog.models", pill)
        self.assertIn("modelOptions: modelCatalog.dropdownOptions", bar)

    def test_qml_flowctl_caps_producer_output(self):
        noisy = [
            sys.executable, "-c",
            "import sys; sys.stdout.buffer.write(b'x'*100000); "
            "sys.stderr.buffer.write(b'y'*100000)",
        ]
        self.assertIsNone(backend._run_qml_command(noisy))
        bounded = backend._run_qml_command(
            [sys.executable, "-c", "print('{\\\"ok\\\":true}')"]
        )
        self.assertEqual(bounded, b'{"ok":true}\n')

        for _ in range(20):
            self.assertEqual(
                backend._run_qml_command([sys.executable, "-c", "print('ok')"]),
                b"ok\n",
            )

        result = subprocess.run(
            [str(REPO_ROOT / "scripts" / "flowctl"), "qml", "status"],
            env=self.child_env, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertLessEqual(len(result.stdout), backend.MAX_QML_OUTPUT_BYTES)
        self.assertEqual(result.stderr, b"")
        self.assertIn("recording", json.loads(result.stdout))
        model = subprocess.run(
            [str(REPO_ROOT / "scripts" / "flowctl"), "qml", "model"],
            env=self.child_env, capture_output=True, text=True,
        )
        self.assertEqual(model.returncode, 0, model.stderr)
        self.assertEqual(model.stdout.strip(), backend.DEFAULT_MODEL_ID)

    def test_qml_gateway_deadlines_cover_legitimate_actions(self):
        seen = []

        def capture(command, timeout):
            seen.append((command[-1], timeout))
            return b""

        with patch.object(backend, "_run_qml_command", side_effect=capture):
            for action in ("stop", "apply-hotkeys", "migrate-hotkeys", "status"):
                self.assertTrue(backend._qml_gateway([action]))
        self.assertEqual(dict(seen), {
            "stop": 125,
            "apply-hotkeys": 20,
            "migrate-hotkeys": 20,
            "status": 2,
        })

    def test_qml_commons_singletons_are_qualified(self):
        """Qt 6.12 introduces QtQuick.Color, shadowing Omarchy's Color."""
        for path in sorted(REPO_ROOT.glob("*.qml")):
            source = path.read_text()
            if re.search(r"^import qs\.Commons\b", source, re.MULTILINE):
                self.assertRegex(source, r"(?m)^import qs\.Commons as Commons$",
                                 msg=path.name)
                self.assertNotRegex(source, r"(?<![.\w])(?:Color|Border|Style)\.",
                                    msg=path.name)

    def test_release_version_is_synchronised(self):
        manifest = json.loads((REPO_ROOT / "manifest.json").read_text())
        settings = (REPO_ROOT / "SettingsView.qml").read_text()
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
        security = (REPO_ROOT / "SECURITY.md").read_text()

        self.assertEqual(manifest["version"], "0.5.0")
        self.assertIn("Omarchy Flow 0.5.0", settings)
        self.assertIn("## [0.5.0] - 2026-12-24", changelog)
        self.assertIn("| 0.5.x", security)


if __name__ == "__main__":
    unittest.main(verbosity=2)
