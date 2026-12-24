#!/usr/bin/env python3
"""
Omarchy Flow — Speech Dictation & AI Transcription Backend Engine
Handles audio recording, VAD, local Whisper / Gemini Cloud transcription,
state coordination, and IPC signaling to the Quickshell HUD pill and Omarchy bar.
"""

import os
import sys
import re
import time
import json
import copy
import glob
import contextlib
import fcntl
import signal
import stat
import subprocess
import datetime
import tempfile
import warnings
import shutil
import importlib.util
import selectors
import base64
import multiprocessing

# Dynamically discover and include virtual environment site-packages (e.g. ~/.venv)
def _ensure_venv_packages():
    candidates = [
        os.environ.get("VIRTUAL_ENV"),
        os.path.expanduser("~/.venv"),
        os.path.expanduser("~/.local/share/venvs/default"),
    ]
    # Insert lower-priority locations first so the active environment remains
    # first on sys.path when more than one local environment exists.
    for cand in reversed(candidates):
        if not cand:
            continue
        # Search for site-packages inside candidates
        site_patterns = [
            os.path.join(cand, "lib", "python*", "site-packages"),
            os.path.join(cand, "lib64", "python*", "site-packages"),
        ]
        for pattern in site_patterns:
            for site_dir in glob.glob(pattern):
                if os.path.isdir(site_dir) and site_dir not in sys.path:
                    sys.path.insert(0, site_dir)

_ensure_venv_packages()

# Suppress google-genai AFC warnings
warnings.filterwarnings("ignore", category=UserWarning)

def _xdg_home(variable, fallback):
    value = os.environ.get(variable) or fallback
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        expanded = os.path.expanduser(fallback)
    return os.path.abspath(expanded)


def _runtime_home():
    configured = os.environ.get("XDG_RUNTIME_DIR")
    if configured:
        expanded = os.path.expanduser(configured)
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
    # A shared /tmp directory would allow another local user to read or
    # replace recordings. Keep the fallback user-scoped and private.
    return os.path.join(tempfile.gettempdir(), f"omarchy-flow-{os.getuid()}")


def _is_within_runtime(path):
    try:
        runtime_real = os.path.realpath(RUNTIME_DIR)
        path_real = os.path.realpath(path)
        return os.path.commonpath([path_real, runtime_real]) == runtime_real
    except (ValueError, OSError):
        return False


def _ensure_private_dir(path):
    if os.path.islink(path):
        raise OSError(f"refusing symlink directory: {path}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError(f"private directory is not owned by current user: {path}")
    os.chmod(path, 0o700)


# XDG Standard Directories
XDG_CONFIG_HOME = _xdg_home("XDG_CONFIG_HOME", "~/.config")
XDG_RUNTIME_DIR = _runtime_home()
XDG_STATE_HOME = _xdg_home("XDG_STATE_HOME", "~/.local/state")

CONFIG_DIR = os.path.join(XDG_CONFIG_HOME, "omarchy-flow")
LEGACY_CONFIG_DIR = os.path.join(XDG_CONFIG_HOME, "gemini-pill")
RUNTIME_DIR = os.path.join(XDG_RUNTIME_DIR, "omarchy-flow")
STATE_DIR = os.path.join(XDG_STATE_HOME, "omarchy-flow")

LOG_FILE = os.path.join(STATE_DIR, "flow.log")
TEMP_AUDIO = os.path.join(RUNTIME_DIR, "recording.wav")
PID_FILE = os.path.join(RUNTIME_DIR, "recording.pid")
STATE_FILE = os.path.join(RUNTIME_DIR, "state.json")
LOCK_FILE = os.path.join(RUNTIME_DIR, "operation.lock")
MODEL_FILE = os.path.join(CONFIG_DIR, "selected_model.txt")
LEGACY_MODEL_FILE = os.path.join(LEGACY_CONFIG_DIR, "selected_model.txt")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")

# Legacy compatibility files. They are only read/written when they are owned
# by the current user and are never followed as symlinks.
LEGACY_RUNTIME_DIR = tempfile.gettempdir()
LEGACY_TEMP_AUDIO = os.path.join(LEGACY_RUNTIME_DIR, "gemini_dictation.wav")
LEGACY_PID_FILE = os.path.join(LEGACY_RUNTIME_DIR, "gemini_dictation.pid")
LEGACY_STATE_FILE = os.path.join(LEGACY_RUNTIME_DIR, "gemini_dictation.state")

LOCAL_MODEL_ID = "whisper-base.en"
LOCAL_VOXTYPE_MODEL = "base.en"
# Only documented compiled offline speech-to-text engines. Cloud, remote
# Whisper and custom executables are never discovered.
LOCAL_ENGINES = {
    "whisper": "Whisper", "parakeet": "Parakeet", "cohere": "Cohere",
    "moonshine": "Moonshine", "sensevoice": "SenseVoice", "paraformer": "Paraformer",
    "dolphin": "Dolphin", "omnilingual": "Omnilingual", "openvino": "OpenVINO Whisper",
    "gguf": "GGUF ASR",
}
LOCAL_GGUF_ARCHITECTURES = frozenset({
    "qwen3_asr", "moonshine", "moonshine_streaming", "gigaam", "parakeet", "sensevoice",
})
LOCAL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,57}\Z")
MODEL_ID_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,127}\Z")
MAX_CATALOG_MODELS = 32
MODEL_DISCOVERY_TIMEOUT = 2
MODEL_DISCOVERY_OUTPUT_BYTES = 128 * 1024

# Existing cloud choices retain their model ID and request semantics. The
# newly offered models are opt-in; no error causes another model to be used.
SUPPORTED_MODELS = [
    {"id": LOCAL_MODEL_ID, "name": "Local Whisper (base.en)", "title": "Local Whisper", "shortName": "Whisper base.en", "desc": "base.en · Offline", "provider": "local"},
    {"id": "gemini-transcribe-1", "name": "Gemini Transcribe 1", "title": "Gemini Transcribe 1", "shortName": "Transcribe 1", "desc": "Cloud · Verbatim transcription", "provider": "gemini", "route": "transcribe"},
    {"id": "gemini-3.5-flash-lite", "name": "Gemini 3.5 Flash-Lite", "title": "Gemini 3.5 Flash-Lite", "shortName": "3.5 Flash-Lite", "desc": "Cloud · Lightweight dictation", "provider": "gemini", "route": "content", "thinking_level": "low"},
    {"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash", "title": "Gemini 3.8 Flash", "shortName": "3.8 Flash", "desc": "Cloud · Speech understanding", "provider": "gemini", "route": "content", "thinking_level": "low"},
    {"id": "gemini-3.5-transcribe", "name": "Gemini 3.5 Transcribe (legacy)", "title": "Gemini 3.5 Transcribe", "shortName": "3.5 Transcribe", "desc": "Cloud · Legacy smart dictation", "provider": "gemini", "route": "legacy-transcribe"},
]
DEFAULT_MODEL_ID = LOCAL_MODEL_ID
SUPPORTED_MODEL_IDS = frozenset(model["id"] for model in SUPPORTED_MODELS)
MODELS_BY_ID = {model["id"]: model for model in SUPPORTED_MODELS}


def _local_model_id(engine, name):
    if engine not in LOCAL_ENGINES or not isinstance(name, str) or not LOCAL_NAME_RE.fullmatch(name):
        return None
    if engine == "whisper" and name == LOCAL_VOXTYPE_MODEL:
        return LOCAL_MODEL_ID
    # Catalog filenames are case sensitive, including GGUF. Use reversible
    # lowercase base32, not lossy normalization or an arbitrary model path.
    encoded = base64.b32encode(name.encode("ascii")).decode("ascii").rstrip("=").lower()
    model_id = f"voxtype-{engine}.{encoded}"
    return model_id if MODEL_ID_RE.fullmatch(model_id) else None


def _local_model_parts(model_id):
    if model_id == LOCAL_MODEL_ID:
        return "whisper", LOCAL_VOXTYPE_MODEL
    if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
        return None
    match = re.fullmatch(r"voxtype-([a-z]+)\.([a-z2-7]+)", model_id)
    if not match or match[1] not in LOCAL_ENGINES:
        return None
    try:
        token = match[2].upper()
        name = base64.b32decode(token + "=" * (-len(token) % 8)).decode("ascii")
    except (ValueError, UnicodeError):
        return None
    return (match[1], name) if _local_model_id(match[1], name) == model_id else None


def _valid_model_id(model_id):
    return isinstance(model_id, str) and (
        model_id in SUPPORTED_MODEL_IDS or _local_model_parts(model_id) is not None
    )


@contextlib.contextmanager
def _private_voxtype_config(engine="whisper", name=LOCAL_VOXTYPE_MODEL, architecture=None):
    """Ephemeral private config prevents global remote/CLI Whisper or postprocess
    commands from receiving audio selected as local within Flow.
    """
    if _local_model_id(engine, name) is None:
        raise ValueError("unsupported local model")
    if engine == "gguf" and (not isinstance(architecture, str) or architecture not in LOCAL_GGUF_ARCHITECTURES):
        raise ValueError("unsupported local GGUF architecture")
    _ensure_private_dir(RUNTIME_DIR)
    with tempfile.TemporaryDirectory(prefix=".voxtype-", dir=RUNTIME_DIR) as directory:
        path = os.path.join(directory, "config.toml")
        config = f'engine = "{engine}"\n[whisper]\nmode = "local"\nbackend = "local"\n'
        if engine == "whisper":
            language = "en" if name.endswith(".en") else "auto"
            config += f'model = "{name}"\nlanguage = "{language}"\n'
        else:
            config += f'[{engine}]\nmodel = "{name}"\n'
            if engine == "gguf":
                config += f'architecture = "{architecture}"\nstreaming = false\n'
        # Flow supplies finalized recordings; avoid additional VAD model loads.
        config += "[vad]\nenabled = false\n"
        _write_private_text(path, config)
        yield path


def _parse_voxtype_inventory(engines, inventory):
    """Accept only installed and non-corrupt choices of compiled local engines."""
    if not isinstance(engines, list) or not isinstance(inventory, dict):
        return {}
    groups = inventory.get("engines")
    if not isinstance(groups, dict):
        return {}
    local = {
        item.get("name") for item in engines if isinstance(item, dict)
        and isinstance(item.get("name"), str) and item["name"] in LOCAL_ENGINES
        and item.get("compiled") is True and item.get("location", "local") == "local"
    }
    pending = inventory.get("pending_gguf", [])
    blocked = {
        item.get("name") for item in pending if isinstance(item, dict)
        and isinstance(item.get("name"), str) and item.get("runnable") is not True
    } if isinstance(pending, list) else set()
    found = {}
    for engine in sorted(local):
        group = groups.get(engine, {})
        entries = group.get("models", []) if isinstance(group, dict) else []
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict) or item.get("installed") is not True:
                continue
            if item.get("corrupt", False) is not False or item.get("verified") == "corrupt":
                continue
            name = item.get("name")
            model_id = _local_model_id(engine, name)
            if not model_id or name in blocked:
                continue
            architecture = item.get("architecture")
            if engine == "gguf" and (not isinstance(architecture, str) or architecture not in LOCAL_GGUF_ARCHITECTURES):
                continue
            found[model_id] = {
                "engine": engine, "model": name,
                "architecture": architecture if engine == "gguf" else None,
            }
    return found


def _discover_local_models():
    """Read the bounded native inventory without download or model execution."""
    try:
        with _private_voxtype_config() as config:
            prefix = ["voxtype", "--config", config]
            args = {"text": True, "timeout": MODEL_DISCOVERY_TIMEOUT,
                    "max_output_bytes": MODEL_DISCOVERY_OUTPUT_BYTES}
            engines = _run_captured(prefix + ["info", "engines", "--json"], **args)
            if engines.returncode == 0:
                models = _run_captured(prefix + ["info", "models", "--json"], **args)
                if models.returncode == 0:
                    return _parse_voxtype_inventory(json.loads(engines.stdout), json.loads(models.stdout))
            # Older releases list installed Whisper models explicitly. Keep
            # only the original base.en route in that compatibility mode.
            legacy = _run_captured(prefix + ["setup", "model", "--list"], **args)
            if legacy.returncode == 0 and isinstance(legacy.stdout, str):
                installed_section = False
                for line in legacy.stdout.splitlines():
                    if line.strip() == "Installed Whisper Models":
                        installed_section = True
                    elif installed_section and line and not line[0].isspace():
                        break
                    elif installed_section and re.match(r"^\s+base\.en(?:\s|$)", line):
                        return {LOCAL_MODEL_ID: {"engine": "whisper", "model": LOCAL_VOXTYPE_MODEL, "architecture": None}}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        pass
    return {}


def model_catalog():
    installed = _discover_local_models()
    selected = get_selected_model()
    base = dict(SUPPORTED_MODELS[0])
    base["desc"] = "base.en · Offline · " + ("Installed" if LOCAL_MODEL_ID in installed else "Not detected")
    entries = [base]

    def display(model_id, spec):
        engine, name = spec["engine"], spec["model"]
        title = LOCAL_ENGINES[engine]
        return {"id": model_id, "name": f"{title} ({name})", "title": f"{title} {name}",
                "shortName": f"{title} {name}"[:32], "desc": "Offline · Installed", "provider": "local"}

    # A previously selected model can disappear; preserve it visibly.
    if selected != LOCAL_MODEL_ID and _local_model_parts(selected) and selected not in installed:
        engine, name = _local_model_parts(selected)
        missing = display(selected, {"engine": engine, "model": name})
        missing["desc"] = "Offline · Not detected"
        entries.append(missing)
    # Retain the selected installed model when the bounded UI list fills up.
    ordered = sorted(installed, key=lambda x: (x != selected, installed[x]["engine"], installed[x]["model"]))
    for model_id in ordered:
        if model_id != LOCAL_MODEL_ID and len(entries) < MAX_CATALOG_MODELS - (len(SUPPORTED_MODELS) - 1):
            entries.append(display(model_id, installed[model_id]))
    for model in SUPPORTED_MODELS[1:]:
        entries.append({k: model[k] for k in ("id", "name", "title", "shortName", "desc", "provider")})
    return entries


# Application-owned resource ceilings. Ten minutes of 16 kHz mono PCM is
# about 19.2 MB, leaving room for the WAV header inside the byte ceiling.
MAX_RECORDING_SECONDS = 600
MAX_AUDIO_BYTES = 20 * 1024 * 1024
MIN_FREE_SPACE_BYTES = 64 * 1024 * 1024
NETWORK_TIMEOUT_MS = 60_000
MAX_CAPTURED_OUTPUT_BYTES = 1024 * 1024
MAX_QML_OUTPUT_BYTES = 16 * 1024
QML_JOB_TIMEOUT_SECONDS = 130
MAX_READ_BYTES = 1 * 1024 * 1024
MAX_LOG_BYTES = 512 * 1024
MAX_LOG_BACKUPS = 3
MAX_TRANSCRIPT_CHARS = 20000
MAX_TRANSCRIPT_BYTES = 65536
# JSON can expand each control character to a six-byte escape. Bound the
# complete IPC envelope separately; never truncate serialized JSON bytes.
MAX_CLOUD_RESULT_BYTES = MAX_TRANSCRIPT_CHARS * 6 + 2048
TRANSCRIBE_DEADLINE_SECONDS = 90
CLOUD_CLEANUP_RESERVE_SECONDS = 5
CAPTURE_DIR_PREFIX = ".cap-"
WATCHDOG_GRACE_TERM_SECONDS = 0.5
WATCHDOG_GRACE_KILL_SECONDS = 0.5

# External desktop helpers are system packages on Omarchy. Never resolve them
# through the caller's PATH, which may point at a substituted executable.
TRUSTED_EXECUTABLE_DIRS = ("/usr/bin",)
SAFE_SUBPROCESS_ENV_KEYS = (
    "DBUS_SESSION_BUS_ADDRESS",
    "DISPLAY",
    "HOME",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LOGNAME",
    "PIPEWIRE_REMOTE",
    "PULSE_SERVER",
    "TZ",
    "USER",
    "WAYLAND_DISPLAY",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CURRENT_DESKTOP",
    "XDG_DATA_DIRS",
    "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    "XDG_SESSION_DESKTOP",
    "XDG_STATE_HOME",
)

DEFAULT_SETTINGS = {
    "toggle_action": "transcribe",
    "audio_source": "default",
    "copy_to_clipboard": True,
    "hud_enabled": True,
    "hud_position": "bottom",
    "waveform_enabled": True,
    "hotkeys": {
        "toggle": "SUPER + ALT + V",
        "toggle_submit": "SUPER + ALT + SHIFT + V",
        "push_to_talk": "F6",
        "pause": "SUPER + ALT + P",
        "cancel": "SUPER + ALT + C",
    },
}

HOTKEY_MODIFIERS = {
    "SUPER": "SUPER",
    "META": "SUPER",
    "WIN": "SUPER",
    "MOD4": "SUPER",
    "CTRL": "CTRL",
    "CONTROL": "CTRL",
    "ALT": "ALT",
    "SHIFT": "SHIFT",
}
HOTKEY_MODMASKS = {"SHIFT": 1, "CTRL": 4, "ALT": 8, "SUPER": 64}
HOTKEY_IDS = (
    "toggle",
    "toggle_submit",
    "push_to_talk",
    "pause",
    "cancel",
)
HOTKEY_MARKER_START = "-- >>> omarchy-flow managed hotkeys >>>"
HOTKEY_MARKER_END = "-- <<< omarchy-flow managed hotkeys <<<"

for directory in [XDG_RUNTIME_DIR, CONFIG_DIR, RUNTIME_DIR, STATE_DIR]:
    try:
        _ensure_private_dir(directory)
    except OSError:
        # Individual operations report failures through their normal error
        # paths. Importing the module must remain safe in a read-only setup.
        pass


class CapturedOutputLimitError(subprocess.SubprocessError):
    """Raised after stopping a child that exceeds a captured-output ceiling."""


def _safe_subprocess_env(source=None):
    """Build a minimal desktop environment without credentials or loader hooks."""
    source = os.environ if source is None else source
    child_env = {
        key: source[key]
        for key in SAFE_SUBPROCESS_ENV_KEYS
        if key in source and isinstance(source[key], str)
    }
    child_env["PATH"] = os.pathsep.join(TRUSTED_EXECUTABLE_DIRS)
    return child_env


def _trusted_executable(command):
    """Resolve a helper from fixed system directories and validate its inode."""
    if not isinstance(command, str) or not command or "\x00" in command:
        raise FileNotFoundError("invalid executable")
    if os.path.isabs(command):
        command_path = os.path.abspath(command)
        trusted_location = any(
            command_path.startswith(os.path.abspath(directory) + os.sep)
            for directory in TRUSTED_EXECUTABLE_DIRS
        )
        approved_application_paths = {
            os.path.realpath(sys.executable),
            os.path.realpath(os.path.join(os.path.dirname(__file__), "flowctl")),
        }
        if not trusted_location and os.path.realpath(command_path) not in approved_application_paths:
            raise FileNotFoundError("absolute executable is outside approved locations")
        candidates = [command]
    elif os.sep in command:
        raise FileNotFoundError("relative executable paths are not allowed")
    else:
        candidates = [os.path.join(directory, command) for directory in TRUSTED_EXECUTABLE_DIRS]

    for candidate in candidates:
        resolved = os.path.realpath(candidate)
        try:
            info = os.stat(resolved)
            parent_info = os.stat(os.path.dirname(resolved))
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
            continue
        if info.st_uid not in {0, os.getuid()} or info.st_mode & 0o022:
            continue
        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or parent_info.st_uid not in {0, os.getuid()}
            or parent_info.st_mode & 0o022
        ):
            continue
        return resolved
    raise FileNotFoundError(f"trusted executable not found: {command}")


def _kill_process_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except OSError:
        pass


def _process_group_exists(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _descendant_pidfds(root_pid, pinned=None):
    """Snapshot same-UID descendants and pin identities against PID reuse."""
    pinned = {} if pinned is None else pinned
    if not hasattr(os, "pidfd_open"):
        return pinned
    children = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
                fields = handle.read(8192)
            closing = fields.rfind(")")
            ppid = int(fields[closing + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(pid)
    pending = list(children.get(root_pid, []))
    descendants = []
    while pending:
        pid = pending.pop()
        descendants.append(pid)
        pending.extend(children.get(pid, []))
    for pid in descendants:
        if pid in pinned:
            continue
        try:
            pinned[pid] = os.pidfd_open(pid)
        except OSError:
            pass
    return pinned


def _pipe_holder_pidfds(streams, pinned=None):
    """Pin same-UID processes retaining either captured pipe endpoint."""
    pinned = {} if pinned is None else pinned
    if not hasattr(os, "pidfd_open"):
        return pinned
    pipe_targets = set()
    for stream in streams:
        try:
            target = os.readlink(f"/proc/self/fd/{stream.fileno()}")
            if target.startswith("pipe:["):
                pipe_targets.add(target)
        except OSError:
            pass
    if not pipe_targets:
        return pinned
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid in pinned or pid == os.getpid():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            for fd_name in os.listdir(f"/proc/{pid}/fd"):
                try:
                    if os.readlink(f"/proc/{pid}/fd/{fd_name}") in pipe_targets:
                        pinned[pid] = os.pidfd_open(pid)
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return pinned


def _signal_pidfds(pidfds, sig):
    if not hasattr(signal, "pidfd_send_signal"):
        return
    for pidfd in pidfds.values():
        try:
            signal.pidfd_send_signal(pidfd, sig)
        except OSError:
            pass


def _wait_pidfds(pidfds, timeout):
    """Wait boundedly for pinned processes to exit after signaling."""
    if not pidfds:
        return
    selector = selectors.DefaultSelector()
    try:
        for pidfd in pidfds.values():
            try:
                selector.register(pidfd, selectors.EVENT_READ)
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            for key, _ in selector.select(remaining):
                try:
                    selector.unregister(key.fileobj)
                except Exception:
                    pass
    finally:
        selector.close()


def _stop_captured_process_group(process, pgid, streams=(), descendant_pidfds=None):
    """Stop the stored group even when its original leader already exited."""
    descendant_pidfds = _descendant_pidfds(process.pid, descendant_pidfds)
    descendant_pidfds = _pipe_holder_pidfds(streams, descendant_pidfds)
    process.poll()  # Reap an already-exited leader without losing the stored pgid.
    _kill_process_group(pgid, signal.SIGTERM)
    _signal_pidfds(descendant_pidfds, signal.SIGTERM)
    term_deadline = time.monotonic() + WATCHDOG_GRACE_TERM_SECONDS
    while _process_group_exists(pgid) and time.monotonic() < term_deadline:
        time.sleep(0.01)
    if _process_group_exists(pgid):
        _kill_process_group(pgid, signal.SIGKILL)
        kill_deadline = time.monotonic() + WATCHDOG_GRACE_KILL_SECONDS
        while _process_group_exists(pgid) and time.monotonic() < kill_deadline:
            time.sleep(0.01)
    _signal_pidfds(descendant_pidfds, signal.SIGKILL)
    _wait_pidfds(descendant_pidfds, WATCHDOG_GRACE_KILL_SECONDS)
    try:
        process.wait(timeout=WATCHDOG_GRACE_KILL_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        for pidfd in descendant_pidfds.values():
            try:
                os.close(pidfd)
            except OSError:
                pass


def _run_captured(args, *, timeout, text=False, env=None,
                  max_output_bytes=MAX_CAPTURED_OUTPUT_BYTES, pass_fds=()):
    """Run a child in its own session with group-wide TERM->KILL and output caps."""
    args = list(args)
    args[0] = _trusted_executable(args[0])
    env = _safe_subprocess_env(os.environ if env is None else env)
    process = subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    # Hold pgid early; start_new_session makes pgid == pid
    try:
        pgid = os.getpgid(process.pid)
    except OSError:
        pgid = process.pid
    streams = {process.stdout: bytearray(), process.stderr: bytearray()}
    selector = selectors.DefaultSelector()
    for stream in streams:
        try:
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        except OSError:
            pass

    deadline = time.monotonic() + timeout
    cleanup_attempted = False
    descendant_pidfds = {}
    try:
        while selector.get_map():
            _descendant_pidfds(process.pid, descendant_pidfds)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, timeout)
            timeout_for_select = min(0.05, max(0, remaining))
            # Use small chunk timeout to remain responsive
            try:
                ready = selector.select(timeout_for_select)
            except OSError:
                break
            if not ready:
                continue
            for key, _ in ready:
                try:
                    chunk = os.read(key.fileobj.fileno(), 65536)
                except OSError:
                    try:
                        selector.unregister(key.fileobj)
                    except Exception:
                        pass
                    continue
                if not chunk:
                    try:
                        selector.unregister(key.fileobj)
                    except Exception:
                        pass
                    continue
                output = streams[key.fileobj]
                if len(output) + len(chunk) > max_output_bytes:
                    raise CapturedOutputLimitError(
                        f"child output exceeded {max_output_bytes} bytes"
                    )
                output.extend(chunk)
        # Drain remaining with bounded wait
        remaining = max(0, deadline - time.monotonic())
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise subprocess.TimeoutExpired(args, timeout)
    except BaseException:
        _stop_captured_process_group(process, pgid, streams, descendant_pidfds)
        cleanup_attempted = True
        raise
    finally:
        # Inspect retained pipe endpoints before closing our stream objects;
        # fileno() is unavailable after close.
        if not cleanup_attempted:
            pipe_holder_pidfds = _pipe_holder_pidfds(streams)
            if process.poll() is None or _process_group_exists(pgid) or pipe_holder_pidfds:
                # On successful completion, detached descendants are allowed
                # only when they closed the captured pipes (the recorder is
                # intentionally launched this way). Retained pipe holders are
                # still terminated so collectors cannot hang indefinitely.
                _stop_captured_process_group(process, pgid, streams, pipe_holder_pidfds)
                cleanup_attempted = True
        try:
            selector.close()
        except Exception:
            pass
        for stream in list(streams.keys()):
            try:
                stream.close()
            except Exception:
                pass
        # Close any inherited pipe ends by ensuring process pipes are closed
        # Reap if still alive
        if not cleanup_attempted:
            for pidfd in descendant_pidfds.values():
                try:
                    os.close(pidfd)
                except OSError:
                    pass
        else:
            for pidfd in descendant_pidfds.values():
                try:
                    os.close(pidfd)
                except OSError:
                    pass

    stdout = bytes(streams[process.stdout])
    stderr = bytes(streams[process.stderr])
    if text:
        stdout = stdout.decode("utf-8", errors="replace")
        stderr = stderr.decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


def _owned_path(path, allow_symlink=False):
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if info.st_uid != os.getuid():
        return None
    if stat.S_ISLNK(info.st_mode) and not allow_symlink:
        return None
    if not (stat.S_ISREG(info.st_mode) or (allow_symlink and stat.S_ISLNK(info.st_mode))):
        return None
    return info


def _read_owned_text(path, max_bytes=MAX_READ_BYTES):
    # Descriptor-relative, O_NOFOLLOW/O_NONBLOCK, fstat validation, size ceiling
    parent = os.path.dirname(path) or "."
    base = os.path.basename(path)
    dir_fd = None
    fd = None
    try:
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
        dir_flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            dir_fd = os.open(parent, dir_flags)
        except OSError:
            return None
        try:
            di = os.fstat(dir_fd)
        except OSError:
            return None
        # Directory link counts are filesystem-specific (btrfs commonly
        # reports 1). The held no-follow fd plus type/owner checks are the
        # security boundary.
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            return None
        if stat.S_ISLNK(di.st_mode):
            return None
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(base, flags, dir_fd=dir_fd)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
        except OSError:
            return None
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        # Reject overly permissive modes: group/other writable private files are suspicious
        if info.st_mode & 0o022:
            return None
        if info.st_size > max_bytes:
            return None
        # Use fdopen to read with ceiling
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = None
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                return None
            return data
    except (OSError, UnicodeError):
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _remove_owned_path(path):
    # Unlinking a symlink itself is safe, while following one is not. This is
    # intentionally limited to files owned by this user.
    if _owned_path(path, allow_symlink=True) is None:
        return False
    try:
        os.unlink(path)
        return True
    except OSError:
        return False


def _write_private_text(path, content):
    if len(content.encode("utf-8")) > MAX_READ_BYTES:
        raise ValueError("content exceeds application byte ceiling")
    parent = os.path.dirname(path) or "."
    base = os.path.basename(path)
    dir_fd = None
    tmp_fd = None
    tmp_name = None
    try:
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        dir_fd = os.open(parent, dir_flags)
        di = os.fstat(dir_fd)
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            raise OSError(f"private parent directory unavailable: {parent}")
        # Create temp file descriptor-relative with O_EXCL
        import secrets
        for _ in range(5):
            rand = secrets.token_hex(8)
            tmp_name = f".{base}.tmp-{rand}"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                tmp_fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)
                break
            except FileExistsError:
                continue
            except OSError:
                raise
        else:
            raise OSError("could not create private temp file")
        os.fchmod(tmp_fd, 0o600)
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            tmp_fd = None
            # Enforce ceiling while writing
            if len(content) > MAX_READ_BYTES:
                raise ValueError("content too large")
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # Validate temp is still regular owned file with single link
        try:
            tfd = os.open(tmp_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError as e:
            raise OSError(f"temp file vanished: {e}")
        try:
            ti = os.fstat(tfd)
            if not stat.S_ISREG(ti.st_mode) or ti.st_uid != os.getuid() or ti.st_nlink != 1:
                raise OSError("temp file is not a private regular file")
        finally:
            try:
                os.close(tfd)
            except OSError:
                pass
        # Atomic replace via renameat with dir_fd for both sides
        try:
            os.rename(tmp_name, base, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except OSError:
            # Fallback: re-validate parent then absolute replace (renameat may be unavailable)
            try:
                di2 = os.fstat(dir_fd)
                if not stat.S_ISDIR(di2.st_mode) or di2.st_uid != os.getuid():
                    raise OSError("parent mutated")
            except OSError:
                raise
            os.replace(os.path.join(parent, tmp_name), path)
        tmp_name = None
        # Ensure final file is 0600 and regular
        try:
            ffd = os.open(base, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError:
            pass
        else:
            try:
                fi = os.fstat(ffd)
                if stat.S_ISREG(fi.st_mode) and fi.st_uid == os.getuid() and fi.st_nlink == 1:
                    try:
                        os.fchmod(ffd, 0o600)
                    except OSError:
                        pass
            finally:
                try:
                    os.close(ffd)
                except OSError:
                    pass
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_name is not None and dir_fd is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
            # fallback
            try:
                _remove_owned_path(os.path.join(parent, tmp_name))
            except Exception:
                pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _coerce_bool(value, fallback):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return fallback


def _normalise_audio_source(value):
    if value is None:
        return None
    source = str(value).strip()
    if source == "default":
        return source
    if not source or len(source) > 255 or not re.fullmatch(r"[A-Za-z0-9_.:@%/-]+", source):
        return None
    return source


def _normalise_hotkey(value):
    raw = str(value or "").strip().upper()
    if not raw:
        return ""

    parts = [part.strip() for part in raw.split("+")]
    if not parts or any(not part for part in parts):
        return None

    modifiers = []
    for part in parts[:-1]:
        modifier = HOTKEY_MODIFIERS.get(part)
        if modifier is None or modifier in modifiers:
            return None
        modifiers.append(modifier)

    key = parts[-1]
    if key in HOTKEY_MODIFIERS or not re.fullmatch(r"[A-Z0-9][A-Z0-9:_-]*", key):
        return None

    ordered_modifiers = [
        modifier for modifier in ("SUPER", "CTRL", "ALT", "SHIFT") if modifier in modifiers
    ]
    return " + ".join(ordered_modifiers + [key])


def _normalise_settings(raw):
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return settings

    toggle_action = str(raw.get("toggle_action", settings["toggle_action"])).strip().lower()
    if toggle_action in {"transcribe", "submit"}:
        settings["toggle_action"] = toggle_action

    audio_source = _normalise_audio_source(raw.get("audio_source", settings["audio_source"]))
    if audio_source:
        settings["audio_source"] = audio_source

    for key in ["copy_to_clipboard", "hud_enabled", "waveform_enabled"]:
        settings[key] = _coerce_bool(raw.get(key), settings[key])

    hud_position = str(raw.get("hud_position", settings["hud_position"])).strip().lower()
    if hud_position in {"top", "bottom"}:
        settings["hud_position"] = hud_position

    raw_hotkeys = raw.get("hotkeys")
    if isinstance(raw_hotkeys, dict):
        for hotkey_id in HOTKEY_IDS:
            if hotkey_id not in raw_hotkeys:
                continue
            normalised = _normalise_hotkey(raw_hotkeys[hotkey_id])
            if normalised is not None:
                settings["hotkeys"][hotkey_id] = normalised

    return settings


def get_settings():
    raw = _read_owned_text(SETTINGS_FILE)
    if raw is None:
        return copy.deepcopy(DEFAULT_SETTINGS)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        log("Ignoring invalid settings file")
        return copy.deepcopy(DEFAULT_SETTINGS)
    return _normalise_settings(parsed)


def _write_settings(settings):
    _ensure_private_dir(CONFIG_DIR)
    _write_private_text(SETTINGS_FILE, json.dumps(_normalise_settings(settings), separators=(",", ":")))


def set_setting(key, value):
    settings = get_settings()
    if key == "toggle_action":
        normalised = str(value).strip().lower()
        if normalised not in {"transcribe", "submit"}:
            return False
        settings[key] = normalised
    elif key == "audio_source":
        normalised = _normalise_audio_source(value)
        if normalised is None:
            return False
        settings[key] = normalised
    elif key in {"copy_to_clipboard", "hud_enabled", "waveform_enabled"}:
        normalised = _coerce_bool(value, None)
        if normalised is None:
            return False
        settings[key] = normalised
    elif key == "hud_position":
        normalised = str(value).strip().lower()
        if normalised not in {"top", "bottom"}:
            return False
        settings[key] = normalised
    elif key.startswith("hotkeys."):
        hotkey_id = key.split(".", 1)[1]
        if hotkey_id not in HOTKEY_IDS:
            return False
        normalised = _normalise_hotkey(value)
        if normalised is None:
            return False
        settings["hotkeys"][hotkey_id] = normalised
    else:
        return False

    try:
        _write_settings(settings)
    except OSError as error:
        log(f"Error updating settings: {type(error).__name__}")
        return False
    return True


def reset_settings():
    try:
        bindings_path = _bindings_file()
        bindings_content = _read_owned_text(bindings_path) or ""
        if HOTKEY_MARKER_START in bindings_content and HOTKEY_MARKER_END in bindings_content:
            return apply_hotkeys(
                copy.deepcopy(DEFAULT_SETTINGS["hotkeys"]),
                settings_template=copy.deepcopy(DEFAULT_SETTINGS),
            )
        _write_settings(DEFAULT_SETTINGS)
    except OSError as error:
        log(f"Error resetting settings: {type(error).__name__}")
        return False
    return True


def list_audio_sources():
    sources = [{"id": "default", "name": "System default"}]
    try:
        result = _run_captured(
            ["pactl", "-f", "json", "list", "sources"],
            text=True,
            timeout=3,
        )
        if result.returncode != 0:
            return sources
        parsed = json.loads(result.stdout or "[]")
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return sources

    if not isinstance(parsed, list):
        return sources
    seen = {"default"}
    for source in parsed:
        if not isinstance(source, dict):
            continue
        properties = source.get("properties")
        media_class = properties.get("media.class") if isinstance(properties, dict) else None
        if media_class and media_class != "Audio/Source":
            continue
        name = str(source.get("name") or "").strip()
        if not name or name in seen or _normalise_audio_source(name) is None:
            continue
        seen.add(name)
        description = str(source.get("description") or name).strip()
        sources.append({"id": name, "name": description})
    return sources


def _settings_hotkeys(overrides=None):
    settings = get_settings()
    hotkeys = dict(settings["hotkeys"])
    if overrides is not None:
        if not isinstance(overrides, dict):
            return None
        for hotkey_id in HOTKEY_IDS:
            if hotkey_id not in overrides:
                continue
            normalised = _normalise_hotkey(overrides[hotkey_id])
            if normalised is None:
                return None
            hotkeys[hotkey_id] = normalised

    assigned = [value for value in hotkeys.values() if value]
    if len(assigned) != len(set(assigned)):
        return None
    return hotkeys


def _bindings_file():
    return os.path.join(XDG_CONFIG_HOME, "hypr", "bindings.lua")


def _hotkey_modmask(shortcut):
    parts = [part.strip() for part in shortcut.split("+")]
    if not parts:
        return None, None
    mask = 0
    for modifier in parts[:-1]:
        if modifier not in HOTKEY_MODMASKS:
            return None, None
        mask |= HOTKEY_MODMASKS[modifier]
    return mask, parts[-1]


def _hotkey_conflicts(hotkeys):
    try:
        result = _run_captured(
            ["hyprctl", "-j", "binds"],
            text=True,
            timeout=3,
        )
        if result.returncode != 0:
            return []
        bindings = json.loads(result.stdout or "[]")
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return []

    conflicts = []
    for hotkey_id, shortcut in hotkeys.items():
        if not shortcut:
            continue
        mask, key = _hotkey_modmask(shortcut)
        if mask is None:
            continue
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            if binding.get("modmask") != mask or str(binding.get("key", "")).upper() != key:
                continue
            description = str(binding.get("description") or "Unlabelled binding")
            if description.startswith("Flow:"):
                continue
            conflicts.append(
                {
                    "action": hotkey_id,
                    "shortcut": shortcut,
                    "description": description,
                    "release": binding.get("release") is True,
                }
            )
    return conflicts


def hotkeys_status():
    settings = get_settings()
    bindings_path = _bindings_file()
    content = _read_owned_text(bindings_path) or ""
    return {
        "installed": HOTKEY_MARKER_START in content and HOTKEY_MARKER_END in content,
        "hotkeys": settings["hotkeys"],
        "conflicts": _hotkey_conflicts(settings["hotkeys"]),
    }


def _lua_string(value):
    return json.dumps(str(value), ensure_ascii=False)


def _hotkey_block(hotkeys):
    commands = {
        "toggle": ("Flow: Toggle dictation", "toggle"),
        "toggle_submit": ("Flow: Dictate & submit", "toggleSubmit"),
        "pause": ("Flow: Pause / resume", "pause"),
        "cancel": ("Flow: Cancel recording", "cancel"),
    }
    lines = [
        HOTKEY_MARKER_START,
        "-- Managed by Omarchy Flow. Configure these in the Flow settings menu.",
    ]
    for hotkey_id in HOTKEY_IDS:
        shortcut = hotkeys.get(hotkey_id, "")
        if not shortcut:
            continue
        lines.append(f"hl.unbind({_lua_string(shortcut)})")
        if hotkey_id == "push_to_talk":
            lines.append(
                f'o.bind({_lua_string(shortcut)}, "Flow: Push to talk", '
                '"omarchy-shell io.github.ef-code.omarchy-flow.service start")'
            )
            lines.append(
                f'o.bind({_lua_string(shortcut)}, "Flow: Push to talk (release)", '
                '"omarchy-shell io.github.ef-code.omarchy-flow.service stop", '
                "{ release = true })"
            )
            continue
        description, action = commands[hotkey_id]
        lines.append(
            f'o.bind({_lua_string(shortcut)}, {_lua_string(description)}, '
            f'"omarchy-shell io.github.ef-code.omarchy-flow.service {action}")'
        )
    lines.append(HOTKEY_MARKER_END)
    return "\n".join(lines)


def _without_hotkey_block(content):
    pattern = re.compile(
        rf"(?ms)^{re.escape(HOTKEY_MARKER_START)}\n.*?^{re.escape(HOTKEY_MARKER_END)}\n?"
    )
    return pattern.sub("", content)


def _restore_bindings(path, previous):
    try:
        if previous is None:
            _remove_owned_path(path)
        else:
            _write_private_text(path, previous)
        _run_captured(["hyprctl", "reload"], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def apply_hotkeys(overrides=None, settings_template=None):
    hotkeys = _settings_hotkeys(overrides)
    if hotkeys is None:
        return False

    bindings_path = _bindings_file()
    bindings_parent = os.path.dirname(bindings_path)
    if os.path.islink(bindings_parent):
        return False
    try:
        os.makedirs(bindings_parent, mode=0o700, exist_ok=True)
    except OSError:
        return False

    previous = _read_owned_text(bindings_path)
    if previous is None and os.path.lexists(bindings_path):
        return False
    base = previous or "-- Omarchy Flow managed bindings\n"
    new_content = _without_hotkey_block(base).rstrip() + "\n\n" + _hotkey_block(hotkeys) + "\n"
    old_settings = get_settings()

    try:
        candidate_settings = copy.deepcopy(
            settings_template if settings_template is not None else old_settings
        )
        candidate_settings["hotkeys"] = hotkeys
        _write_settings(candidate_settings)
        _write_private_text(bindings_path, new_content)
        reload_result = _run_captured(
            ["hyprctl", "reload"], text=True, timeout=5
        )
        if reload_result.returncode != 0:
            raise RuntimeError("hyprctl reload failed")
        errors_result = _run_captured(
            ["hyprctl", "configerrors"], text=True, timeout=5
        )
        if errors_result.returncode != 0 or (errors_result.stdout + errors_result.stderr).strip():
            raise RuntimeError("Hyprland reported configuration errors")
    except (OSError, subprocess.SubprocessError, RuntimeError):
        _restore_bindings(bindings_path, previous)
        try:
            _write_settings(old_settings)
        except OSError:
            pass
        return False
    return True


def remove_hotkeys():
    """Remove only Flow's managed Hyprland block and preserve user bindings."""
    bindings_path = _bindings_file()
    previous = _read_owned_text(bindings_path)
    if previous is None:
        return not os.path.lexists(bindings_path)
    if HOTKEY_MARKER_START not in previous or HOTKEY_MARKER_END not in previous:
        return True

    cleaned = _without_hotkey_block(previous).rstrip()
    try:
        if cleaned in {"", "-- Omarchy Flow managed bindings"}:
            _remove_owned_path(bindings_path)
        else:
            _write_private_text(bindings_path, cleaned + "\n")
        reload_result = _run_captured(
            ["hyprctl", "reload"], text=True, timeout=5
        )
        if reload_result.returncode != 0:
            raise RuntimeError("hyprctl reload failed")
        errors_result = _run_captured(
            ["hyprctl", "configerrors"], text=True, timeout=5
        )
        if errors_result.returncode != 0 or (errors_result.stdout + errors_result.stderr).strip():
            raise RuntimeError("Hyprland reported configuration errors")
    except (OSError, subprocess.SubprocessError, RuntimeError):
        _restore_bindings(bindings_path, previous)
        return False
    return True


def migrate_hotkeys():
    """Refresh an existing managed block without installing new shortcuts."""
    bindings_path = _bindings_file()
    content = _read_owned_text(bindings_path)
    if content is None:
        return not os.path.lexists(bindings_path)
    if HOTKEY_MARKER_START not in content or HOTKEY_MARKER_END not in content:
        return True
    expected_block = _hotkey_block(get_settings()["hotkeys"])
    if expected_block in content:
        return True
    return apply_hotkeys()


def run_audio_test():
    try:
        _trusted_executable("ffmpeg")
    except OSError:
        return {"ok": False, "message": "ffmpeg is not installed"}
    target = None
    capture_dir = None
    capture_fd = None
    try:
        target, capture_dir, capture_fd = _create_exclusive_capture_target()
        result = _run_captured(
            [
                "ffmpeg", "-loglevel", "error", "-f", "pulse",
                "-i", get_settings()["audio_source"], "-t", "0.5", "-ar", "16000",
                "-ac", "1", "-f", "wav", "-y", f"/proc/self/fd/{capture_fd}",
            ],
            text=True,
            timeout=5,
            pass_fds=(capture_fd,),
        )
        os.close(capture_fd)
        capture_fd = None
        size = os.path.getsize(target) if os.path.exists(target) else 0
        # Enforce size ceiling
        if size > MAX_AUDIO_BYTES:
            ok = False
        else:
            ok = result.returncode == 0 and size >= 1000
        return {"ok": ok, "message": "Microphone capture works" if ok else "Microphone capture failed"}
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "message": "Microphone capture failed"}
    finally:
        if capture_fd is not None:
            try:
                os.close(capture_fd)
            except OSError:
                pass
        if target and os.path.exists(target):
            _remove_owned_path(target)
        if capture_dir and os.path.isdir(capture_dir):
            try:
                # Validate before rmdir
                st = os.lstat(capture_dir)
                if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
                    os.rmdir(capture_dir)
            except OSError:
                pass


def diagnostics():
    settings = get_settings()
    selected_model = get_selected_model()
    checks = []

    def add_tool(tool, label, required):
        try:
            path = _trusted_executable(tool)
        except OSError:
            path = None
        checks.append({
            "id": tool,
            "label": label,
            "ok": bool(path),
            "detail": "Ready" if path else "Not found",
            "required": required,
        })

    add_tool("ffmpeg", "Audio recorder", True)
    add_tool("wtype", "Text insertion", True)
    add_tool("wl-copy", "Clipboard integration", False)
    if _local_model_parts(selected_model):
        add_tool("voxtype", "Local speech recognition", True)
        model_ready = selected_model in _discover_local_models()
        _engine, name = _local_model_parts(selected_model)
        checks.append({
            "id": "voxtype-model", "label": "Local model", "ok": model_ready,
            "detail": f"{name} installed" if model_ready else f"Install {name} with Voxtype",
            "required": True,
        })
    else:
        try:
            sdk_ready = importlib.util.find_spec("google.genai") is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            sdk_ready = False
        checks.append({
            "id": "google-genai",
            "label": "Google Gen AI SDK",
            "ok": sdk_ready,
            "detail": "Ready" if sdk_ready else "Not found",
            "required": True,
        })
        key_ready = bool(get_gemini_api_key())
        checks.append({
            "id": "gemini-api-key",
            "label": "Gemini API key",
            "ok": key_ready,
            "detail": "Configured" if key_ready else "Not configured",
            "required": True,
        })

    source_ids = {source["id"] for source in list_audio_sources()}
    source_ready = settings["audio_source"] == "default" or settings["audio_source"] in source_ids
    checks.append({
        "id": "audio-source",
        "label": "Audio input",
        "ok": source_ready,
        "detail": "System default" if settings["audio_source"] == "default" else settings["audio_source"],
        "required": True,
    })
    return {"ok": all(check["ok"] for check in checks if check["required"]), "checks": checks}

def _rotate_logs_if_needed():
    # Bounded rotation: keep MAX_LOG_BACKUPS files, each <= MAX_LOG_BYTES
    parent = os.path.dirname(LOG_FILE) or "."
    base = os.path.basename(LOG_FILE)
    dir_fd = None
    try:
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        dir_fd = os.open(parent, dir_flags)
        di = os.fstat(dir_fd)
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            return
        # Check current size
        try:
            fd = os.open(base, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError:
            return
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return
            if info.st_size < MAX_LOG_BYTES:
                return
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        # Rotate: .2 -> .3, .1 -> .2, base -> .1
        for i in range(MAX_LOG_BACKUPS - 1, 0, -1):
            src = f"{base}.{i}"
            dst = f"{base}.{i+1}"
            try:
                os.rename(src, dst, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except OSError:
                pass
        try:
            os.rename(base, f"{base}.1", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except OSError:
            pass
        # Truncate any backup that still exceeds ceiling (e.g., injected oversized log)
        for i in range(1, MAX_LOG_BACKUPS + 1):
            bname = f"{base}.{i}"
            try:
                bfd = os.open(bname, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
            except OSError:
                continue
            try:
                bi = os.fstat(bfd)
                if not stat.S_ISREG(bi.st_mode) or bi.st_uid != os.getuid() or bi.st_nlink != 1:
                    continue
                if bi.st_size > MAX_LOG_BYTES:
                    try:
                        os.ftruncate(bfd, MAX_LOG_BYTES)
                    except OSError:
                        pass
            finally:
                try:
                    os.close(bfd)
                except OSError:
                    pass
    except OSError:
        pass
    finally:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def log(msg):
    # Truncate message to avoid unbounded log growth from external strings
    if not isinstance(msg, str):
        msg = str(msg)
    if len(msg) > 1024:
        msg = msg[:1024]
    # Enforce rotation before append
    try:
        _rotate_logs_if_needed()
    except Exception:
        pass
    parent = os.path.dirname(LOG_FILE) or "."
    base = os.path.basename(LOG_FILE)
    dir_fd = None
    fd = None
    try:
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            dir_fd = os.open(parent, dir_flags)
        except OSError:
            return
        try:
            di = os.fstat(dir_fd)
        except OSError:
            return
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            return
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(base, flags, 0o600, dir_fd=dir_fd)
        except OSError:
            return
        try:
            info = os.fstat(fd)
        except OSError:
            return
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            try:
                os.close(fd)
                fd = None
            except OSError:
                pass
            return
        # Ensure owner-only permissions before mutation
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        # Enforce hard ceiling: truncate if still oversized after rotation
        if info.st_size > MAX_LOG_BYTES * (MAX_LOG_BACKUPS + 1):
            try:
                os.ftruncate(fd, 0)
            except OSError:
                pass
            # Force rotation again on next call
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            fd = None
            handle.write(f"[{datetime.datetime.now().isoformat()}] {msg}\n")
    except Exception:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _read_selected_model(path):
    raw = _read_owned_text(path)
    if raw is None:
        return None
    model_id = raw.strip()
    if _valid_model_id(model_id):
        return model_id
    if model_id:
        log("Ignoring unsupported model selection")
    return None

def get_selected_model():
    for fpath in [MODEL_FILE, LEGACY_MODEL_FILE]:
        model_id = _read_selected_model(fpath)
        if model_id:
            return model_id
    return DEFAULT_MODEL_ID

def set_selected_model(model_id):
    model_id = str(model_id).strip()
    if not _valid_model_id(model_id) or (
        model_id != LOCAL_MODEL_ID and _local_model_parts(model_id)
        and model_id not in _discover_local_models()
    ):
        log("Rejected unsupported or unavailable model selection")
        return False
    try:
        _ensure_private_dir(CONFIG_DIR)
        _write_private_text(MODEL_FILE, model_id + "\n")
        if os.path.isdir(LEGACY_CONFIG_DIR) and not os.path.islink(LEGACY_CONFIG_DIR):
            try:
                _write_private_text(LEGACY_MODEL_FILE, model_id + "\n")
            except OSError as error:
                log(f"Could not mirror selected model to legacy config: {type(error).__name__}")
        log("Selected model updated")
        return True
    except Exception as e:
        log(f"Error updating selected model: {type(e).__name__}")
        return False


def _secret_from_value(value):
    value = str(value).strip()
    if not value:
        return None
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict):
        token = data.get("token") or data.get("api_key") or data.get("access_token")
        if isinstance(token, str) and token.strip():
            return token.strip()
        if isinstance(token, dict):
            access_token = token.get("access_token")
            if isinstance(access_token, str) and access_token.strip():
                return access_token.strip()
    # Keyring entries are normally opaque strings. Do not print or log them.
    return value if len(value) > 10 else None


def _read_private_secret(path):
    info = _owned_path(path)
    if info is None or info.st_mode & 0o077:
        return None
    return _secret_from_value(_read_owned_text(path) or "")

def get_gemini_api_key(deadline=None):
    """Load a Gemini API key without logging or exposing its value."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key

    lookups = [
        ["secret-tool", "lookup", "service", "gemini", "account", "default"],
        ["secret-tool", "lookup", "name", "GEMINI_API_KEY"],
        ["secret-tool", "lookup", "label", "GEMINI_API_KEY"],
        ["secret-tool", "lookup", "service", "gemini"],
    ]
    for args in lookups:
        remaining = 2 if deadline is None else min(2, deadline - time.monotonic())
        if remaining <= 0:
            return None
        try:
            res = _run_captured(args, text=True, timeout=remaining)
            if res.returncode == 0:
                key = _secret_from_value(res.stdout)
                if key:
                    return key
        except Exception:
            pass

    key_files = [
        os.path.join(CONFIG_DIR, "gemini_api_key"),
        os.path.join(XDG_CONFIG_HOME, "gemini", "api_key"),
        os.path.join(XDG_CONFIG_HOME, "omarchy", "gemini_api_key"),
    ]
    for kf in key_files:
        if deadline is not None and time.monotonic() >= deadline:
            return None
        key = _read_private_secret(kf)
        if key:
            return key

    return None

def pill_ipc(action, *args):
    """Send one HUD IPC call, preferring the canonical namespaced target."""
    clean_env = _safe_subprocess_env()

    targets = ["io.github.ef-code.omarchy-flow.pill", "geminipill"]
    config_paths = [
        os.path.join(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"), "shell"),
        os.path.join(XDG_CONFIG_HOME, "gemini-pill", "shell.qml"),
        None,
    ]
    str_args = [str(a) for a in args]
    for cfg in config_paths:
        if cfg and not os.path.exists(cfg):
            continue
        for target in targets:
            cmd = ["quickshell", "ipc"]
            if cfg:
                cmd.extend(["-p", cfg])
            cmd.extend(["call", target, action, *str_args])
            try:
                res = _run_captured(cmd, text=True, env=clean_env, timeout=1.0)
                if res.returncode == 0 and res.stdout.strip() == "ok":
                    return True
            except Exception:
                pass
    return False


def _read_pid(path):
    raw = _read_owned_text(path)
    if raw is None:
        return None
    try:
        pid = int(raw.strip())
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _process_cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            raw = handle.read(8192)
        return [part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part]
    except (OSError, UnicodeError):
        return []


def _process_start_ticks(pid):
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            stat_line = handle.read(8192)
        closing_name = stat_line.rfind(")")
        if closing_name < 0:
            return None
        fields_after_name = stat_line[closing_name + 2 :].split()
        # /proc/<pid>/stat field 22 (starttime) is index 19 after field 2.
        return int(fields_after_name[19])
    except (OSError, ValueError, IndexError):
        return None


def _process_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            stat_line = handle.read(8192)
        closing_name = stat_line.rfind(")")
        if closing_name >= 0 and stat_line[closing_name + 2 :].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def _is_recorder_process(pid):
    if not _process_alive(pid):
        return False
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return False
    except OSError:
        return False

    args = _process_cmdline(pid)
    if not args or os.path.basename(args[0]) not in {"ffmpeg", "ffmpeg.bin"}:
        return False
    try:
        format_index = args.index("-f")
        input_index = args.index("-i")
        if args[format_index + 1] != "pulse" or not args[input_index + 1]:
            return False
    except (ValueError, IndexError):
        return False

    # Accept any output inside the private RUNTIME_DIR (including random cap dirs)
    # or the legacy path, to support exclusive random capture targets.
    runtime_abs = os.path.abspath(RUNTIME_DIR) + os.sep
    legacy_abs = os.path.abspath(LEGACY_TEMP_AUDIO)
    for arg in args[1:]:
        try:
            ap = os.path.abspath(arg)
        except Exception:
            continue
        if ap == legacy_abs or ap == os.path.abspath(TEMP_AUDIO):
            return True
        if ap.startswith(runtime_abs) and ap.endswith(".wav"):
            # Ensure path is under runtime and not a symlink outside
            return True
    # Hardened recorders write to an already-open inherited descriptor instead
    # of reopening the pathname. The PID/start-ticks state check binds this
    # otherwise fixed ffmpeg shape to the recorder Flow actually launched.
    if len(args) >= 4 and args[-4:-2] == ["-f", "wav"] and args[-2] == "-y":
        pipe_target = args[-1]
        if pipe_target.startswith("/proc/self/fd/") and pipe_target.rsplit("/", 1)[-1].isdigit():
            return True
    return False


def _load_runtime_state():
    raw = _read_owned_text(STATE_FILE)
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _valid_recording_pids(cleanup=True):
    state = _load_runtime_state()
    expected_pid = state.get("pid")
    expected_ticks = state.get("start_ticks")
    valid = []

    for pid_path in [PID_FILE, LEGACY_PID_FILE]:
        pid = _read_pid(pid_path)
        if pid is None:
            if cleanup and _owned_path(pid_path, allow_symlink=True) is not None:
                _remove_owned_path(pid_path)
            continue
        if pid in valid or not _is_recorder_process(pid):
            if cleanup:
                _remove_owned_path(pid_path)
            continue

        if expected_pid is not None:
            try:
                if int(expected_pid) != pid:
                    if cleanup:
                        _remove_owned_path(pid_path)
                    continue
            except (TypeError, ValueError):
                if cleanup:
                    _remove_owned_path(pid_path)
                continue
        if expected_ticks is not None:
            current_ticks = _process_start_ticks(pid)
            if current_ticks is None or str(current_ticks) != str(expected_ticks):
                if cleanup:
                    _remove_owned_path(pid_path)
                continue
        valid.append(pid)
    return valid


def _clear_runtime_markers():
    for path in [PID_FILE, LEGACY_PID_FILE, STATE_FILE, LEGACY_STATE_FILE]:
        _remove_owned_path(path)


def _clear_capture_dirs():
    # Remove exclusive capture directories under RUNTIME_DIR
    try:
        with os.scandir(RUNTIME_DIR) as it:
            for entry in it:
                name = entry.name
                if not (name.startswith(".cap-") or name.startswith(".rec-") or name.startswith(".audio-test-")):
                    continue
                try:
                    st = os.lstat(entry.path)
                    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                        continue
                    # Remove any wav inside
                    with os.scandir(entry.path) as it2:
                        for e2 in it2:
                            if e2.name.endswith(".wav"):
                                try:
                                    st2 = os.lstat(e2.path)
                                    if stat.S_ISREG(st2.st_mode) and st2.st_uid == os.getuid() and st2.st_nlink == 1:
                                        os.unlink(e2.path)
                                except OSError:
                                    pass
                    os.rmdir(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


def _clear_audio_files():
    seen = set()
    for path in [TEMP_AUDIO, LEGACY_TEMP_AUDIO]:
        absolute_path = os.path.abspath(path)
        if absolute_path in seen:
            continue
        seen.add(absolute_path)
        _remove_owned_path(path)
    _clear_capture_dirs()
    # Also clear any explicit audio_path from state
    try:
        state = _load_runtime_state()
        ap = state.get("audio_path")
        if ap and _is_within_runtime(ap):
            _remove_owned_path(ap)
            # Try to remove its parent cap dir if empty
            parent = os.path.dirname(ap)
            if parent != RUNTIME_DIR and _is_within_runtime(parent):
                try:
                    st = os.lstat(parent)
                    if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
                        os.rmdir(parent)
                except OSError:
                    pass
    except Exception:
        pass


@contextlib.contextmanager
def _operation_lock():
    dir_fd = None
    fd = None
    try:
        _ensure_private_dir(RUNTIME_DIR)
        parent = os.path.dirname(LOCK_FILE) or "."
        base = os.path.basename(LOCK_FILE)
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            dir_fd = os.open(parent, dir_flags)
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            yield False
            return
        try:
            di = os.fstat(dir_fd)
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            yield False
            return
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            log("Unable to acquire operation lock: OSError")
            yield False
            return
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(base, flags, 0o600, dir_fd=dir_fd)
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            yield False
            return
        try:
            info = os.fstat(fd)
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            try:
                os.close(fd)
                fd = None
            except OSError:
                pass
            yield False
            return
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            log("Unable to acquire operation lock: OSError")
            try:
                os.close(fd)
                fd = None
            except OSError:
                pass
            yield False
            return
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        # Check again after chmod that file is still regular and owned
        try:
            info2 = os.fstat(fd)
            if not stat.S_ISREG(info2.st_mode) or info2.st_uid != os.getuid() or info2.st_nlink != 1:
                raise OSError("lock file mutated")
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            try:
                os.close(fd)
                fd = None
            except OSError:
                pass
            yield False
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as error:
            log(f"Unable to acquire operation lock: {type(error).__name__}")
            try:
                os.close(fd)
                fd = None
            except OSError:
                pass
            yield False
            return
    except OSError as error:
        log(f"Unable to acquire operation lock: {type(error).__name__}")
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass
        yield False
        return

    try:
        yield True
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def is_recording(cleanup=True):
    valid = _valid_recording_pids(cleanup=cleanup)
    if cleanup and not valid and not _completed_recording_available():
        # A dead recorder must not leave a stale paused state behind.
        _remove_owned_path(STATE_FILE)
        _remove_owned_path(LEGACY_STATE_FILE)
    return bool(valid)

def get_current_state():
    # Pollers do not hold the operation lock. A recorder may be between its
    # marker and state writes, so a read must not remove either generation.
    rec = is_recording(cleanup=False)
    paused = False
    if rec:
        paused = _load_runtime_state().get("paused") is True
    recording_model = _load_runtime_state().get("model") if rec or _completed_recording_available() else ""
    if not _valid_model_id(recording_model):
        recording_model = ""
    return {
        "recording": rec,
        "paused": paused,
        "model": get_selected_model(),
        "recording_model": recording_model,
    }

def _create_exclusive_capture_target():
    """Create and hold the exact private inode ffmpeg will write."""
    _ensure_private_dir(RUNTIME_DIR)
    capture_dir = tempfile.mkdtemp(prefix=CAPTURE_DIR_PREFIX, dir=RUNTIME_DIR)
    capture_fd = None
    dir_fd = None
    try:
        os.chmod(capture_dir, 0o700)
        st = os.lstat(capture_dir)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise OSError("capture dir not owned")
        target = os.path.join(capture_dir, "audio.wav")
        dir_fd = os.open(
            capture_dir,
            os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
        capture_fd = os.open(
            "audio.wav",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=dir_fd,
        )
        info = os.fstat(capture_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise OSError("capture target is not a private regular file")
        os.fchmod(capture_fd, 0o600)
        os.close(dir_fd)
        dir_fd = None
        return target, capture_dir, capture_fd
    except Exception:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass
        if capture_fd is not None:
            try:
                os.close(capture_fd)
            except OSError:
                pass
        try:
            os.unlink(os.path.join(capture_dir, "audio.wav"))
        except OSError:
            pass
        try:
            os.rmdir(capture_dir)
        except OSError:
            pass
        raise

def update_runtime_state(status, paused=False, pid=None, start_ticks=None, audio_path=None, model=None):
    if start_ticks is None and pid:
        start_ticks = _process_start_ticks(pid)
    # Persist audio_path if provided or reuse existing
    if audio_path is None:
        try:
            existing = _load_runtime_state().get("audio_path")
            if existing and _is_within_runtime(existing):
                audio_path = existing
        except Exception:
            pass
    if model is None:
        try:
            existing_model = _load_runtime_state().get("model")
        except Exception:
            existing_model = None
        model = existing_model if _valid_model_id(existing_model) else get_selected_model()
    if not _valid_model_id(model):
        raise ValueError("unsupported runtime model")
    state_data = {
        "status": status,
        "paused": paused,
        "pid": pid,
        "start_ticks": start_ticks,
        "model": model,
        "timestamp": datetime.datetime.now().isoformat(),
        "audio_path": audio_path,
    }
    try:
        _ensure_private_dir(RUNTIME_DIR)
        _write_private_text(STATE_FILE, json.dumps(state_data, separators=(",", ":")))
    except OSError as error:
        log(f"Error updating runtime state: {type(error).__name__}")
        raise
    try:
        _write_private_text(LEGACY_STATE_FILE, "paused" if paused else "recording")
    except OSError:
        # The legacy mirror is optional and may be unavailable on a hardened
        # /tmp; the XDG runtime state remains authoritative.
        pass

def _write_pid_markers(pid):
    # The private XDG marker is authoritative. The predictable legacy /tmp
    # marker is best-effort so another local user cannot block recording by
    # pre-creating that compatibility path in a sticky shared directory.
    _write_private_text(PID_FILE, f"{pid}\n")
    if os.path.abspath(PID_FILE) == os.path.abspath(LEGACY_PID_FILE):
        return
    try:
        _write_private_text(LEGACY_PID_FILE, f"{pid}\n")
    except OSError as error:
        log(f"Could not mirror recorder PID to legacy runtime: {type(error).__name__}")


def _mirror_legacy_audio():
    if os.path.abspath(TEMP_AUDIO) == os.path.abspath(LEGACY_TEMP_AUDIO):
        return
    _remove_owned_path(LEGACY_TEMP_AUDIO)
    try:
        # A hard link preserves compatibility without creating a symlink at a
        # predictable /tmp path. Failure is harmless; the XDG path is primary.
        os.link(TEMP_AUDIO, LEGACY_TEMP_AUDIO, follow_symlinks=False)
    except OSError:
        pass


def _start_recording(expected_model=None):
    if is_recording():
        log("start called, but already recording")
        return False

    model_choice = get_selected_model()
    if expected_model is not None and (
        not _valid_model_id(expected_model) or expected_model != model_choice
    ):
        pill_ipc("setStatus", "Model changed; try again")
        return False
    if _local_model_parts(model_choice) and model_choice not in _discover_local_models():
        pill_ipc("setStatus", "Local model unavailable")
        return False

    log("Starting audio recording")
    _clear_audio_files()

    try:
        free_bytes = shutil.disk_usage(RUNTIME_DIR).free
    except OSError as error:
        log(f"Could not check recording storage: {type(error).__name__}")
        pill_ipc("setStatus", "Storage Error")
        return False
    if free_bytes < MAX_AUDIO_BYTES + MIN_FREE_SPACE_BYTES:
        log("Insufficient free space for bounded recording")
        pill_ipc("setStatus", "Storage Full")
        return False

    # Create exclusive private capture target instead of predictable clear-then-open
    capture_target = None
    capture_dir = None
    capture_fd = None
    try:
        capture_target, capture_dir, capture_fd = _create_exclusive_capture_target()
    except OSError as error:
        log(f"Could not create private capture target: {type(error).__name__}")
        pill_ipc("setStatus", "Recorder Error")
        return False

    try:
        _clean_env = _safe_subprocess_env()
        proc = subprocess.Popen(
            [
                _trusted_executable("ffmpeg"), "-loglevel", "error",
                "-f", "pulse", "-i", get_settings()["audio_source"],
                "-t", str(MAX_RECORDING_SECONDS),
                "-fs", str(MAX_AUDIO_BYTES),
                "-ar", "16000", "-ac", "1",
                "-f", "wav", "-y", f"/proc/self/fd/{capture_fd}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            pass_fds=(capture_fd,),
            umask=0o077,
            env=_clean_env,
        )
        os.close(capture_fd)
        capture_fd = None
        time.sleep(0.05)
        if proc.poll() is not None:
            log(f"ffmpeg failed to start with exit code {proc.returncode}")
            _clear_audio_files()
            # Cleanup capture dir
            try:
                if capture_target and os.path.exists(capture_target):
                    _remove_owned_path(capture_target)
                if capture_dir and os.path.isdir(capture_dir):
                    try:
                        os.rmdir(capture_dir)
                    except OSError:
                        pass
            except Exception:
                pass
            pill_ipc("setStatus", "Mic Error")
            return False
    except Exception as error:
        log(f"Failed to spawn ffmpeg: {type(error).__name__}")
        if capture_fd is not None:
            try:
                os.close(capture_fd)
            except OSError:
                pass
        try:
            if capture_target and os.path.exists(capture_target):
                _remove_owned_path(capture_target)
            if capture_dir and os.path.isdir(capture_dir):
                try:
                    os.rmdir(capture_dir)
                except OSError:
                    pass
        except Exception:
            pass
        pill_ipc("setStatus", "Recorder Error")
        return False

    try:
        _write_pid_markers(proc.pid)
        # Keep the sensitive capture single-linked. Runtime state is the
        # authoritative compatibility boundary; predictable hard-link mirrors
        # would weaken the inode checks used before transcription.
        update_runtime_state(
            "recording", paused=False, pid=proc.pid, audio_path=capture_target,
            model=model_choice,
        )
    except OSError as error:
        log(f"Failed to persist recording state: {type(error).__name__}")
        _terminate_recorder(proc.pid, signal.SIGTERM)
        _clear_runtime_markers()
        _clear_audio_files()
        try:
            if capture_target and os.path.exists(capture_target):
                _remove_owned_path(capture_target)
            if capture_dir and os.path.isdir(capture_dir):
                try:
                    os.rmdir(capture_dir)
                except OSError:
                    pass
        except Exception:
            pass
        pill_ipc("setStatus", "Recorder Error")
        return False

    log(f"Recording started with PID {proc.pid}")
    pill_ipc("setListening")
    return True


def start_recording(expected_model=None):
    with _operation_lock() as locked:
        return locked and _start_recording(expected_model=expected_model)


def _wait_for_process_exit(pid, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _process_alive(pid):
            return True
        time.sleep(0.05)
    return not _process_alive(pid)


def _terminate_recorder(pid, graceful_signal):
    if not _is_recorder_process(pid):
        return True
    try:
        # SIGCONT is required when the user paused the recorder with SIGSTOP.
        os.kill(pid, signal.SIGCONT)
        os.kill(pid, graceful_signal)
    except OSError:
        return not _process_alive(pid)

    if _wait_for_process_exit(pid, 1.0):
        return True

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    if _wait_for_process_exit(pid, 0.5):
        return True

    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    return _wait_for_process_exit(pid, 0.5)

def _active_recording_pids():
    return _valid_recording_pids()


def _set_recorder_paused(pid, paused):
    previous = _load_runtime_state().get("paused") is True
    os.kill(pid, signal.SIGSTOP if paused else signal.SIGCONT)
    try:
        update_runtime_state("paused" if paused else "recording", paused=paused, pid=pid)
    except OSError:
        # Preserve the old state machine when a disk error prevents the new
        # state from being committed; the next toggle must remain usable.
        try:
            os.kill(pid, signal.SIGSTOP if previous else signal.SIGCONT)
        except OSError:
            pass
        raise


def toggle_pause():
    with _operation_lock() as locked:
        if not locked:
            return False
        pids = _active_recording_pids()
        if not pids:
            log("toggle_pause called, but not recording")
            return False
        pid = pids[0]
        paused = _load_runtime_state().get("paused") is True
        try:
            _set_recorder_paused(pid, not paused)
            pill_ipc("setResumed" if paused else "setPaused")
            log("Recording resumed" if paused else "Recording paused")
            return True
        except OSError as error:
            log(f"Error changing recording pause state: {type(error).__name__}")
            return False


def resume_recording():
    with _operation_lock() as locked:
        if not locked:
            return False
        pids = _active_recording_pids()
        if not pids:
            return False
        try:
            _set_recorder_paused(pids[0], False)
            pill_ipc("setResumed")
            log("Recording resumed explicitly")
            return True
        except OSError as error:
            log(f"Error resuming recording: {type(error).__name__}")
            return False


def pause_recording():
    with _operation_lock() as locked:
        if not locked:
            return False
        pids = _active_recording_pids()
        if not pids:
            return False
        try:
            _set_recorder_paused(pids[0], True)
            pill_ipc("setPaused")
            log("Recording paused explicitly")
            return True
        except OSError as error:
            log(f"Error pausing recording: {type(error).__name__}")
            return False


def _cancel_recording(pids=None):
    log("Cancelling recording")
    pids = _active_recording_pids() if pids is None else pids
    stopped = [_terminate_recorder(pid, signal.SIGTERM) for pid in pids]
    if not all(stopped):
        pill_ipc("setStatus", "Recorder still running")
        return False
    _clear_runtime_markers()
    _clear_audio_files()
    pill_ipc("hide")
    log("Recording cancelled and discarded")
    return True


def cancel_recording():
    with _operation_lock() as locked:
        return locked and _cancel_recording()


def _audio_target():
    # Prefer explicit audio_path from runtime state (exclusive capture)
    try:
        state = _load_runtime_state()
        ap = state.get("audio_path")
        if ap and _is_within_runtime(ap):
            # Validate via owned descriptor
            info = _owned_path(ap)
            if info is not None:
                try:
                    # Open via dir_fd validation
                    parent = os.path.dirname(ap) or "."
                    base = os.path.basename(ap)
                    dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                    try:
                        # Validate file via dir_fd
                        fd = os.open(base, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
                        try:
                            fi = os.fstat(fd)
                            if fi.st_uid == os.getuid() and stat.S_ISREG(fi.st_mode) and fi.st_nlink == 1 and fi.st_size > 0:
                                return ap
                        finally:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                    finally:
                        try:
                            os.close(dir_fd)
                        except OSError:
                            pass
                except OSError:
                    pass
    except Exception:
        pass
    for path in [TEMP_AUDIO, LEGACY_TEMP_AUDIO]:
        info = _owned_path(path)
        if info is None:
            continue
        try:
            sz = os.path.getsize(path)
            if sz > 0:
                return path
        except OSError:
            pass
    # Fallback scan for capture dirs
    try:
        with os.scandir(RUNTIME_DIR) as it:
            candidates = []
            for entry in it:
                if not (entry.name.startswith(".cap-") or entry.name.startswith(".rec-")):
                    continue
                try:
                    st = os.lstat(entry.path)
                    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                        continue
                    with os.scandir(entry.path) as it2:
                        for e2 in it2:
                            if e2.name.endswith(".wav"):
                                try:
                                    s2 = os.lstat(e2.path)
                                    if stat.S_ISREG(s2.st_mode) and s2.st_uid == os.getuid() and s2.st_nlink == 1 and s2.st_size > 0:
                                        candidates.append((s2.st_mtime, e2.path))
                                except OSError:
                                    pass
                except OSError:
                    pass
            if candidates:
                candidates.sort()
                return candidates[-1][1]
    except OSError:
        pass
    return None


def _completed_recording_available():
    """Return true when a capped recorder exited after producing usable audio."""
    state = _load_runtime_state()
    if state.get("status") not in {"recording", "paused"}:
        return False
    pid = state.get("pid")
    try:
        if pid and _process_alive(int(pid)):
            return False
    except (TypeError, ValueError):
        return False
    target = _audio_target()
    if target is None:
        return False
    try:
        return 1000 <= os.path.getsize(target) <= MAX_AUDIO_BYTES
    except OSError:
        return False


def _extract_voxtype_text(output):
    clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output or "")
    if any(line.strip() == "No speech detected, skipping transcription." for line in clean.splitlines()):
        return ""
    parts = re.split(r"(?m)^Transcription completed in [^\n]+\n", clean, maxsplit=1)
    if len(parts) == 2:
        return parts[-1].strip()
    # Modern Voxtype transcribe prints diagnostics then a blank separator and
    # the literal transcript. Unknown or partial output is not a transcript.
    lines = clean.splitlines()
    saw_processing = False
    for index, line in enumerate(lines):
        if line.startswith("Processing ") and " samples (" in line:
            saw_processing = True
        if saw_processing and not line.strip():
            return "\n".join(lines[index+1:]).strip()
    return ""


class MissingApiKeyError(RuntimeError):
    """Raised when a cloud model is selected without a configured API key."""


class LocalModelUnavailableError(RuntimeError):
    """A pinned local model disappeared or cannot be discovered."""


class CloudTranscriptionError(RuntimeError):
    """Expose a fixed actionable status without forwarding service error text."""

    STATUS_MESSAGES = {
        401: "Cloud access denied",
        403: "Cloud access denied",
        404: "Model unavailable",
        429: "Cloud quota exceeded",
        500: "Cloud service unavailable",
        502: "Cloud service unavailable",
        503: "Cloud service unavailable",
        504: "Cloud service unavailable",
    }

    def __init__(self, code=None):
        self.status = self.STATUS_MESSAGES.get(code, "Transcription Error") if type(code) is int else "Transcription Error"
        super().__init__(self.status)


def _transcribe_local(target_audio, model_choice=LOCAL_MODEL_ID):
    deadline = time.monotonic() + TRANSCRIBE_DEADLINE_SECONDS
    available = _discover_local_models().get(model_choice)
    if available is None:
        raise LocalModelUnavailableError
    engine, name = available["engine"], available["model"]
    with _private_voxtype_config(engine, name, available["architecture"]) as config:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("local transcription deadline exceeded")
        # Exact engine/model config avoids ambiguous model aliases, for
        # example Moonshine base versus Whisper base.
        result = _run_captured(
            ["voxtype", "--config", config, "--engine", engine, "transcribe", target_audio],
            text=True, timeout=remaining,
        )
    if result.returncode != 0:
        raise RuntimeError("local transcription failed")
    return _bounded_transcript(_extract_voxtype_text(result.stdout))


def _bounded_transcript(text):
    text = (text or "").strip()
    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = text[:MAX_TRANSCRIPT_CHARS]
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_TRANSCRIPT_BYTES:
        text = encoded[:MAX_TRANSCRIPT_BYTES].decode("utf-8", errors="ignore")
    return text


def _cloud_transcription_operation(
    audio_bytes, model_choice, api_key, on_upload=None, on_cleanup_needed=None
):
    """Perform all SDK work inside the caller's cancellable process boundary."""
    model = MODELS_BY_ID.get(model_choice)
    if model is None or model["provider"] != "gemini":
        raise ValueError("unsupported cloud model selection")
    from google import genai
    from google.genai import types
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=NETWORK_TIMEOUT_MS,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    if model["route"] in {"transcribe", "legacy-transcribe"}:
        # Recordings are capped well below the Interactions API inline limit.
        # One request avoids File API upload, processing, and delete round trips
        # for ephemeral dictation audio.
        interaction = client.interactions.create(
            model=model_choice,
            input=[{
                "type": "audio",
                "data": base64.b64encode(audio_bytes).decode("ascii"),
                "mime_type": "audio/wav",
            }],
            generation_config={"transcription_config": {"mode": "smart"}}
            if model["route"] == "legacy-transcribe" else {"transcription_config": {"mode": {"type": "verbatim"}}},
            store=False,
        )
        return _bounded_transcript(getattr(interaction, "output_text", ""))
    response = client.models.generate_content(
        model=model_choice,
        contents=[
            types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav"),
            "Transcribe this speech accurately. Clean up disfluencies, remove filler words like ums/ahs, format punctuation and capitalization properly. Return ONLY the transcribed text without quotes or explanations.",
        ],
        config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=model["thinking_level"]),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    return _bounded_transcript(response.text)


def _cloud_transcription_worker(connection, audio_bytes, model_choice, api_key):
    try:
        def report_upload(name):
            if name:
                connection.send_bytes(json.dumps({
                    "event": "uploaded", "name": str(name)[:1024],
                }, separators=(",", ":")).encode("utf-8"))

        def report_cleanup_needed(name):
            if name:
                connection.send_bytes(json.dumps({
                    "event": "cleanup_needed", "name": str(name)[:1024],
                }, separators=(",", ":")).encode("utf-8"))

        result = _bounded_transcript(_cloud_transcription_operation(
            audio_bytes, model_choice, api_key,
            on_upload=report_upload,
            on_cleanup_needed=report_cleanup_needed,
        ))
        payload = json.dumps({"ok": True, "text": result}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_CLOUD_RESULT_BYTES:
            raise ValueError("cloud result exceeds IPC byte ceiling")
    except BaseException as error:
        code = getattr(error, "code", None)
        payload = json.dumps({
            "ok": False,
            "error": type(error).__name__[:128],
            "code": code if type(code) is int else None,
        }, separators=(",", ":")).encode("utf-8")
    try:
        connection.send_bytes(payload)
    finally:
        connection.close()


def _cloud_delete_worker(name, api_key):
    from google import genai
    from google.genai import types
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=int(CLOUD_CLEANUP_RESERVE_SECONDS * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    client.files.delete(name=name)


def _run_cloud_cleanup(context, name, api_key, deadline):
    if not name or time.monotonic() >= deadline:
        return False
    cleanup = context.Process(target=_cloud_delete_worker, args=(name, api_key), daemon=True)
    cleanup.start()
    cleanup.join(max(0, deadline - time.monotonic()))
    if cleanup.is_alive():
        cleanup.kill()
        cleanup.join(WATCHDOG_GRACE_KILL_SECONDS)
        return False
    return cleanup.exitcode == 0


def _transcribe_cloud(target_audio, model_choice):
    overall_deadline = time.monotonic() + TRANSCRIBE_DEADLINE_SECONDS
    api_key = get_gemini_api_key(deadline=overall_deadline)
    if not api_key:
        if time.monotonic() >= overall_deadline:
            raise TimeoutError("transcription deadline exceeded")
        raise MissingApiKeyError

    parent = os.path.dirname(target_audio) or "."
    base = os.path.basename(target_audio)
    dir_fd = None
    fd = None
    try:
        dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        di = os.fstat(dir_fd)
        if not stat.S_ISDIR(di.st_mode) or di.st_uid != os.getuid():
            raise ValueError("audio directory is not private")
        fd = os.open(base, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("audio file is not a private regular file")
        if info.st_size > MAX_AUDIO_BYTES:
            raise ValueError("audio file exceeds application byte limit")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            audio_bytes = handle.read(MAX_AUDIO_BYTES + 1)
        if len(audio_bytes) > MAX_AUDIO_BYTES:
            raise ValueError("audio file exceeds application byte limit")
    finally:
        if fd is not None:
            os.close(fd)
        if dir_fd is not None:
            os.close(dir_fd)

    if time.monotonic() >= overall_deadline:
        raise TimeoutError("transcription deadline exceeded")
    context = multiprocessing.get_context("fork")
    receive, send = context.Pipe(duplex=False)
    worker = context.Process(
        target=_cloud_transcription_worker,
        args=(send, audio_bytes, model_choice, api_key),
        daemon=True,
    )
    worker.start()
    send.close()
    operation_deadline = overall_deadline - min(
        CLOUD_CLEANUP_RESERVE_SECONDS, TRANSCRIBE_DEADLINE_SECONDS / 2
    )
    uploaded_name = ""
    cleanup_needed = ""
    result = None
    try:
        while time.monotonic() < operation_deadline:
            remaining = operation_deadline - time.monotonic()
            if not receive.poll(remaining):
                break
            payload = receive.recv_bytes(MAX_CLOUD_RESULT_BYTES)
            message = json.loads(payload.decode("utf-8"))
            if message.get("event") == "uploaded":
                uploaded_name = str(message.get("name", ""))[:1024]
                continue
            if message.get("event") == "cleanup_needed":
                cleanup_needed = str(message.get("name", ""))[:1024]
                continue
            result = message
            break

        if result is None:
            worker.terminate()
            worker.join(WATCHDOG_GRACE_TERM_SECONDS)
            if worker.is_alive():
                worker.kill()
                worker.join(WATCHDOG_GRACE_KILL_SECONDS)
            _run_cloud_cleanup(context, uploaded_name, api_key, overall_deadline)
            raise TimeoutError("transcription deadline exceeded")
        worker.join(WATCHDOG_GRACE_TERM_SECONDS)
        if worker.is_alive():
            worker.kill()
            worker.join(WATCHDOG_GRACE_KILL_SECONDS)
            raise TimeoutError("transcription worker did not exit")
        if not result.get("ok"):
            raise CloudTranscriptionError(result.get("code"))
        if cleanup_needed:
            _run_cloud_cleanup(context, cleanup_needed, api_key, overall_deadline)
        return _bounded_transcript(result.get("text", ""))
    finally:
        receive.close()
        if worker.is_alive():
            worker.kill()
            worker.join(WATCHDOG_GRACE_KILL_SECONDS)


def _transcribe_audio(target_audio, model_choice):
    if _local_model_parts(model_choice):
        return _transcribe_local(target_audio, model_choice)
    if model_choice in MODELS_BY_ID and MODELS_BY_ID[model_choice]["provider"] == "gemini":
        return _transcribe_cloud(target_audio, model_choice)
    raise ValueError("unsupported model selection")


def _inject_text(text, auto_submit=False):
    # Enforce transcript ceiling before injection
    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = text[:MAX_TRANSCRIPT_CHARS]
    if len(text.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
        b = text.encode("utf-8")[:MAX_TRANSCRIPT_BYTES]
        text = b.decode("utf-8", errors="ignore")
    if not text:
        return False
    _clean_env = _safe_subprocess_env()
    try:
        wtype = _trusted_executable("wtype")
    except OSError:
        return False
    clipboard_ok = False
    copy_to_clipboard = get_settings()["copy_to_clipboard"]
    if copy_to_clipboard:
        try:
            wl_copy = _trusted_executable("wl-copy")
            result = subprocess.run(
                [wl_copy, "--sensitive"], input=text, text=True, check=False, timeout=5,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean_env
            )
            clipboard_ok = result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
    if not clipboard_ok:
        if copy_to_clipboard:
            log("Clipboard copy failed; continuing with keyboard injection")

    try:
        typed = subprocess.run(
            [wtype, "-"], input=text, text=True, check=False, timeout=5,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean_env
        )
        if typed.returncode != 0:
            return False
    except (OSError, subprocess.SubprocessError):
        return False

    if auto_submit:
        time.sleep(0.08)
        try:
            submitted = subprocess.run([wtype, "-k", "Return"], check=False, timeout=5,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean_env)
            if submitted.returncode != 0:
                return False
            log("Auto-submit triggered")
        except (OSError, subprocess.SubprocessError):
            return False
    return True


def _stop_recording(auto_submit=False, pids=None):
    pids = _active_recording_pids() if pids is None else pids
    completed_recording = not pids and _completed_recording_available()
    if not pids and not completed_recording:
        log("stop called, but not recording")
        _clear_runtime_markers()
        _clear_audio_files()
        return False

    recording_state = _load_runtime_state()
    recording_model = recording_state.get("model")
    # A missing/invalid recording identity must never route captured audio
    # to today's selection, which might be a cloud provider.
    log(f"Stopping audio recording (auto_submit={auto_submit})")
    stopped = [_terminate_recorder(pid, signal.SIGINT) for pid in pids]
    if not all(stopped):
        pill_ipc("setStatus", "Recorder still running")
        return False

    # ffmpeg may buffer the WAV header and samples until SIGINT finalizes the
    # seekable output. Resolve the descriptor-validated capture only after the
    # recorder exits, but before clearing state that contains its randomized
    # private path.
    target_audio = _audio_target()
    _clear_runtime_markers()

    model_choice = recording_model
    log(f"Recording finalized; transcribing with model {model_choice}")
    pill_ipc("setTranscribing", "Transcribing...")
    try:
        if not _valid_model_id(model_choice):
            pill_ipc("setStatus", "Recording model unavailable")
            return False
        # Validate audio via descriptor-relative checks and size ceiling
        if target_audio is None:
            pill_ipc("setStatus", "Audio too short")
            log("Audio clip was too short or empty")
            return False
        try:
            # Use descriptor-relative stat to avoid TOCTOU
            parent = os.path.dirname(target_audio) or "."
            base = os.path.basename(target_audio)
            dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            try:
                fd = os.open(base, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
                try:
                    fi = os.fstat(fd)
                    audio_size = fi.st_size
                    if not stat.S_ISREG(fi.st_mode) or fi.st_uid != os.getuid() or fi.st_nlink != 1:
                        raise OSError("audio not private")
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            finally:
                try:
                    os.close(dir_fd)
                except OSError:
                    pass
        except OSError:
            try:
                audio_size = os.path.getsize(target_audio) if target_audio else 0
            except OSError:
                audio_size = 0
        if audio_size < 1000:
            pill_ipc("setStatus", "Audio too short")
            log("Audio clip was too short or empty")
            return False
        if audio_size > MAX_AUDIO_BYTES:
            pill_ipc("setStatus", "Audio too long")
            log("Audio clip exceeded the application byte limit")
            return False

        # Outer deadline for entire transcription+injection
        op_deadline = time.monotonic() + TRANSCRIBE_DEADLINE_SECONDS
        try:
            text = _transcribe_audio(target_audio, model_choice)
            if time.monotonic() > op_deadline:
                raise TimeoutError("operation deadline exceeded")
        except LocalModelUnavailableError:
            pill_ipc("setStatus", "Local model unavailable")
            return False
        except MissingApiKeyError:
            log("Gemini API key not configured")
            pill_ipc("setStatus", "No API Key")
            return False
        except CloudTranscriptionError as error:
            log("Cloud transcription request failed")
            pill_ipc("setStatus", error.status)
            return False
        except TimeoutError:
            log("Transcription operation timed out")
            pill_ipc("setStatus", "Transcription timed out")
            return False
        except Exception as error:
            log(f"Transcription failed: {type(error).__name__}")
            pill_ipc("setStatus", "Transcription Error")
            return False

        if not text:
            pill_ipc("setStatus", "No speech detected")
            log("No speech detected")
            return False
        # Enforce transcript ceiling before injection (already done in transcribers and inject, but double-check)
        if len(text) > MAX_TRANSCRIPT_CHARS:
            text = text[:MAX_TRANSCRIPT_CHARS]
        if len(text.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
            b = text.encode("utf-8")[:MAX_TRANSCRIPT_BYTES]
            text = b.decode("utf-8", errors="ignore")
        if time.monotonic() > op_deadline:
            log("Operation deadline exceeded before injection")
            pill_ipc("setStatus", "Transcription Error")
            return False

        if not _inject_text(text, auto_submit=auto_submit):
            pill_ipc("setStatus", "Typing Error")
            log("Keyboard injection failed")
            return False

        pill_ipc("setDone")
        log("Text injected successfully")
        return True
    finally:
        # Recordings are sensitive and are not needed after transcription.
        _clear_audio_files()


def stop_recording(auto_submit=False):
    with _operation_lock() as locked:
        if not locked:
            return False
        return _stop_recording(auto_submit=auto_submit)


def toggle_recording(auto_submit=None, expected_model=None):
    with _operation_lock() as locked:
        if not locked:
            return False
        pids = _active_recording_pids()
        if pids or _completed_recording_available():
            if auto_submit is None:
                auto_submit = get_settings()["toggle_action"] == "submit"
            return _stop_recording(auto_submit=auto_submit, pids=pids)
        return _start_recording(expected_model=expected_model)


def _run_qml_command(command, timeout=QML_JOB_TIMEOUT_SECONDS):
    """Return bounded stdout for a QML child, or fail without partial JSON."""
    try:
        result = _run_captured(
            command,
            timeout=timeout,
            max_output_bytes=MAX_QML_OUTPUT_BYTES,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def _qml_gateway(action_args):
    if not action_args:
        return False
    action = action_args[0]
    if action in {"stop", "done", "transcribe", "submit", "send", "toggle", "toggle-submit"}:
        timeout = 125
    elif action == "list-models":
        timeout = 10
    elif action in {"set-model", "start"}:
        timeout = 12
    elif action in {"status", "model", "get-model", "settings", "get-settings"}:
        timeout = 2
    elif action == "set-setting":
        timeout = 4
    elif action in {"apply-hotkeys", "remove-hotkeys", "migrate-hotkeys", "doctor"}:
        timeout = 20
    else:
        timeout = 7
    flowctl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flowctl")
    output = _run_qml_command([flowctl_path, *action_args], timeout=timeout)
    if output is None:
        return False
    if output:
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    return True


def _usage():
    return "Usage: gemini-dictate.py [start|stop|submit|pause|resume|cancel|toggle|toggle-submit|status|get-model|set-model <id>|list-models|settings|doctor|apply-hotkeys|remove-hotkeys|migrate-hotkeys]"


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "toggle"
    expected_model = None
    if action in {"start", "toggle", "toggle-submit"} and len(sys.argv) > 2:
        if len(sys.argv) != 3:
            print("Error: expected at most one model id", file=sys.stderr)
            sys.exit(1)
        # Validate at capture start, so an unconfirmed/stale expectation can
        # still stop existing audio without authorizing a fresh recording.
        expected_model = sys.argv[2]

    if action == "qml-gateway":
        success = _qml_gateway(sys.argv[2:])
    elif action == "start":
        success = start_recording(expected_model=expected_model)
    elif action in ("stop", "done", "transcribe"):
        success = stop_recording(auto_submit=False)
    elif action in ("submit", "send"):
        success = stop_recording(auto_submit=True)
    elif action in ("pause", "toggle-pause"):
        success = toggle_pause()
    elif action == "resume":
        success = resume_recording()
    elif action == "cancel":
        success = cancel_recording()
    elif action == "toggle":
        success = toggle_recording(expected_model=expected_model)
    elif action == "toggle-submit":
        success = toggle_recording(auto_submit=True, expected_model=expected_model)
    elif action == "status":
        print(json.dumps(get_current_state(), separators=(",", ":")))
        success = True
    elif action == "get-model":
        print(get_selected_model())
        success = True
    elif action == "set-model":
        if len(sys.argv) != 3:
            print("Error: model id required", file=sys.stderr)
            sys.exit(1)
        if not set_selected_model(sys.argv[2]):
            print(f"Error: unsupported model id: {sys.argv[2]}", file=sys.stderr)
            sys.exit(1)
        selected_model = get_selected_model()
        # Persist first, then tell any running pill. The pill also polls the
        # authoritative file so a temporarily unavailable IPC target converges.
        pill_ipc("refreshModel")
        print(selected_model)
        success = True
    elif action in ("settings", "get-settings"):
        print(json.dumps(get_settings(), separators=(",", ":")))
        success = True
    elif action == "set-setting":
        if len(sys.argv) != 4:
            print("Error: setting key and value required", file=sys.stderr)
            sys.exit(1)
        if not set_setting(sys.argv[2], sys.argv[3]):
            print(f"Error: invalid setting: {sys.argv[2]}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(get_settings(), separators=(",", ":")))
        success = True
    elif action == "reset-settings":
        if not reset_settings():
            print("Error: could not reset settings", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(get_settings(), separators=(",", ":")))
        success = True
    elif action == "list-audio-sources":
        print(json.dumps(list_audio_sources(), separators=(",", ":")))
        success = True
    elif action == "hotkeys-status":
        print(json.dumps(hotkeys_status(), separators=(",", ":")))
        success = True
    elif action == "apply-hotkeys":
        overrides = None
        if len(sys.argv) > 2:
            if len(sys.argv) != 3:
                print("Error: apply-hotkeys accepts one JSON object", file=sys.stderr)
                sys.exit(1)
            try:
                overrides = json.loads(sys.argv[2])
            except (TypeError, ValueError):
                print("Error: invalid hotkey JSON", file=sys.stderr)
                sys.exit(1)
        if not apply_hotkeys(overrides):
            print("Error: could not apply Flow hotkeys", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(hotkeys_status(), separators=(",", ":")))
        success = True
    elif action == "remove-hotkeys":
        if not remove_hotkeys():
            print("Error: could not remove Flow hotkeys", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(hotkeys_status(), separators=(",", ":")))
        success = True
    elif action == "migrate-hotkeys":
        if not migrate_hotkeys():
            print("Error: could not migrate Flow hotkeys", file=sys.stderr)
            sys.exit(1)
        success = True
    elif action == "doctor":
        print(json.dumps(diagnostics(), separators=(",", ":")))
        success = True
    elif action == "test-audio":
        result = run_audio_test()
        print(json.dumps(result, separators=(",", ":")))
        success = result["ok"] is True
    elif action == "list-models":
        print(json.dumps(model_catalog(), separators=(",", ":")))
        success = True
    else:
        print(_usage(), file=sys.stderr)
        sys.exit(1)

    if not success:
        sys.exit(1)
