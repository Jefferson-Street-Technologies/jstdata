"""Local llama.cpp / Qwen3.5-0.8B helper for the Research assistant.

All assistant artifacts live under ``~/.jstdata`` (``APP_DIR``):

- ``models/`` — Qwen GGUF
- ``vendor/llama.cpp/`` — prebuilt llama.cpp binaries + libs
- ``bin/llama-cli`` — wrapper on PATH for this process
- ``env.sh`` — optional ``source`` snippet (no edits to ``~/.zshrc``)

``jst assistant setup`` (and first assistant open) installs those. Normal
``jst`` boot never auto-downloads. No Homebrew / global pip installs.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from ..client import APP_DIR

ProgressFn = Callable[[str], None]

# Small instruct GGUF suitable for JSON op drafting on CPU.
# Official Qwen/* GGUF repos are often gated (HTTP 401 without HF token);
# prefer public redistributions, with ordered fallbacks.
DEFAULT_MODEL_FILENAME = "Qwen3.5-0.8B-Q4_K_M.gguf"
_DEFAULT_MODEL_URLS = (
    "https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/"
    "Qwen3.5-0.8B-Q4_K_M.gguf",
    "https://huggingface.co/jc-builds/Qwen3.5-0.8B-Q4_K_M-GGUF/resolve/main/"
    "Qwen3.5-0.8B-Q4_K_M.gguf",
    "https://huggingface.co/bartowski/Qwen_Qwen3.5-0.8B-GGUF/resolve/main/"
    "Qwen_Qwen3.5-0.8B-Q4_K_M.gguf",
)
DEFAULT_MODEL_URL = os.environ.get(
    "JST_ASSISTANT_MODEL_URL", _DEFAULT_MODEL_URLS[0]
)
# Pinned llama.cpp release; override with JST_LLAMA_CPP_TAG (e.g. b13132).
DEFAULT_LLAMA_CPP_TAG = os.environ.get("JST_LLAMA_CPP_TAG", "b12655")
LLAMA_CPP_REPO = "ggml-org/llama.cpp"
PATH_MARKER = "# Added by jst assistant setup"

ASSISTANT_OPS = frozenset(
    {
        "query.add_resource",
        "research.open_table",
        "note.add",
        "query.propose",
        "release.propose",
    }
)


def _root(*, app_dir: Optional[Path] = None) -> Path:
    return Path(app_dir) if app_dir is not None else APP_DIR


def models_dir(*, app_dir: Optional[Path] = None) -> Path:
    return _root(app_dir=app_dir) / "models"


def bin_dir(*, app_dir: Optional[Path] = None) -> Path:
    return _root(app_dir=app_dir) / "bin"


def vendor_llama_dir(*, app_dir: Optional[Path] = None) -> Path:
    return _root(app_dir=app_dir) / "vendor" / "llama.cpp"


def default_model_path(*, app_dir: Optional[Path] = None) -> Path:
    override = os.environ.get("JST_ASSISTANT_MODEL")
    if override:
        return Path(override).expanduser()
    return models_dir(app_dir=app_dir) / DEFAULT_MODEL_FILENAME


def model_available(*, app_dir: Optional[Path] = None) -> bool:
    path = default_model_path(app_dir=app_dir)
    return path.is_file() and path.stat().st_size > 0


def ensure_bin_on_process_path(*, app_dir: Optional[Path] = None) -> Path:
    """Prepend ``~/.jstdata/bin`` to this process PATH."""
    path = bin_dir(app_dir=app_dir)
    path.mkdir(parents=True, exist_ok=True)
    current = os.environ.get("PATH", "")
    prefix = str(path)
    parts = [p for p in current.split(os.pathsep) if p]
    if prefix not in parts:
        os.environ["PATH"] = prefix + os.pathsep + current if current else prefix
    return path


def env_sh_path(*, app_dir: Optional[Path] = None) -> Path:
    return _root(app_dir=app_dir) / "env.sh"


def resolve_llama_cli(*, app_dir: Optional[Path] = None) -> Optional[str]:
    """Locate the jstdata-managed ``llama-cli`` (under ``~/.jstdata`` only)."""
    ensure_bin_on_process_path(app_dir=app_dir)
    bundled = bin_dir(app_dir=app_dir) / (
        "llama-cli.exe" if os.name == "nt" else "llama-cli"
    )
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    # Vendor tree may hold the real binary; wrapper may be missing.
    vendor = vendor_llama_dir(app_dir=app_dir)
    for name in ("llama-cli", "llama-cli.exe", "llama"):
        candidate = vendor / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def setup_status(*, app_dir: Optional[Path] = None) -> dict[str, Any]:
    path = default_model_path(app_dir=app_dir)
    cli = resolve_llama_cli(app_dir=app_dir)
    env_path = env_sh_path(app_dir=app_dir)
    return {
        "model_path": str(path),
        "available": model_available(app_dir=app_dir),
        "runtime_ready": bool(model_available(app_dir=app_dir) and cli),
        "llama_cli": cli,
        "bin_dir": str(bin_dir(app_dir=app_dir)),
        "vendor_dir": str(vendor_llama_dir(app_dir=app_dir)),
        "env_sh": str(env_path),
        "env_sh_present": env_path.is_file(),
        "url": DEFAULT_MODEL_URL,
        "llama_cpp_tag": DEFAULT_LLAMA_CPP_TAG,
        "root": str(_root(app_dir=app_dir)),
    }


def _model_candidate_urls(explicit: Optional[str] = None) -> list[str]:
    if explicit:
        return [explicit]
    env = os.environ.get("JST_ASSISTANT_MODEL_URL")
    if env:
        return [env]
    # Deduplicate while preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for u in (DEFAULT_MODEL_URL, *_DEFAULT_MODEL_URLS):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _urlretrieve(url: str, dest: Path, progress: Optional[ProgressFn]) -> None:
    """Download ``url`` to ``dest`` with a browser-like User-Agent."""

    def _report(block_num: int, block_size: int, total: int) -> None:
        if not progress or total <= 0:
            return
        done = min(total, block_num * block_size)
        pct = int(100 * done / total)
        progress(f"Downloading model… {pct}%")

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "jstdata-assistant/1.0 (+https://jeffersonst.io)",
            "Accept": "*/*",
        },
    )

    def _opener(request: urllib.request.Request, timeout: float = 120.0):
        return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310

    # Mirror urlretrieve semantics with custom headers.
    with _opener(req) as resp, dest.open("wb") as out:
        total = -1
        try:
            total = int(resp.headers.get("Content-Length") or -1)
        except ValueError:
            total = -1
        block_size = 1024 * 256
        block_num = 0
        while True:
            chunk = resp.read(block_size)
            if not chunk:
                break
            out.write(chunk)
            block_num += 1
            _report(block_num, block_size, total)


def download_model(
    *,
    app_dir: Optional[Path] = None,
    url: Optional[str] = None,
    progress: Optional[ProgressFn] = None,
) -> Path:
    """Fetch the default GGUF once into ``~/.jstdata/models/``."""
    dest = default_model_path(app_dir=app_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0:
        if progress:
            progress(f"Model already present: {dest}")
        return dest
    tmp = dest.with_suffix(dest.suffix + ".partial")
    errors: list[str] = []
    for target_url in _model_candidate_urls(url):
        if progress:
            progress(f"Downloading model → {dest}")
            progress(f"from {target_url}")
        try:
            if tmp.exists():
                tmp.unlink()
            _urlretrieve(target_url, tmp, progress)
            if not tmp.is_file() or tmp.stat().st_size <= 0:
                raise RuntimeError("download produced an empty file")
            tmp.replace(dest)
            return dest
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, RuntimeError) as exc:
            errors.append(f"{target_url}: {exc}")
            if progress:
                progress(f"Download failed ({exc}); trying next mirror…")
            continue
    detail = "; ".join(errors[-3:]) if errors else "no URLs tried"
    raise RuntimeError(
        "Could not download Qwen GGUF into ~/.jstdata/models. "
        "Set JST_ASSISTANT_MODEL_URL to a public GGUF URL, or place the file at "
        f"{dest}. Last errors: {detail}"
    )


def write_env_sh(*, app_dir: Optional[Path] = None) -> Path:
    """Write ``~/.jstdata/env.sh`` so users can ``source`` PATH without rc edits."""
    ensure_bin_on_process_path(app_dir=app_dir)
    path = env_sh_path(app_dir=app_dir)
    bin_path = bin_dir(app_dir=app_dir)
    root = _root(app_dir=app_dir)
    contents = (
        f"{PATH_MARKER}\n"
        f"# Source from your shell if you want `llama-cli` on PATH:\n"
        f"#   source {path}\n"
        f'export PATH="{bin_path}:$PATH"\n'
        f'export JSTDATA_DIR="{root}"\n'
    )
    path.write_text(contents, encoding="utf-8")
    return path


def ensure_path_persistence(*, app_dir: Optional[Path] = None) -> list[Path]:
    """Keep PATH helpers inside ``~/.jstdata`` (writes ``env.sh`` only)."""
    return [write_env_sh(app_dir=app_dir)]


def install_llama_cli(
    *,
    app_dir: Optional[Path] = None,
    progress: Optional[ProgressFn] = None,
) -> Path:
    """Install ``llama-cli`` under ``~/.jstdata`` only (vendor + bin wrapper)."""
    ensure_bin_on_process_path(app_dir=app_dir)
    bundled = bin_dir(app_dir=app_dir) / (
        "llama-cli.exe" if os.name == "nt" else "llama-cli"
    )
    if bundled.is_file() and os.access(bundled, os.X_OK):
        vendor = vendor_llama_dir(app_dir=app_dir)
        if vendor.is_dir() and any(vendor.iterdir()):
            if progress:
                progress(f"llama-cli already installed: {bundled}")
            return bundled
    return _install_cli_from_github(app_dir=app_dir, progress=progress)


def _install_cli_wrapper(
    real_cli: Path,
    *,
    app_dir: Optional[Path] = None,
    progress: Optional[ProgressFn] = None,
) -> Path:
    """Place an executable wrapper named llama-cli in ``~/.jstdata/bin``."""
    dest_dir = bin_dir(app_dir=app_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / ("llama-cli.exe" if os.name == "nt" else "llama-cli")
    real = real_cli.resolve()
    if os.name == "nt":
        shutil.copy2(real, dest)
    else:
        # Wrapper keeps DYLD/LD library path when pointing at vendor trees.
        lib_dir = real.parent
        script = (
            "#!/bin/sh\n"
            f'ROOT="{lib_dir}"\n'
            'export DYLD_LIBRARY_PATH="$ROOT${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"\n'
            'export LD_LIBRARY_PATH="$ROOT${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"\n'
            f'exec "{real}" "$@"\n'
        )
        dest.write_text(script, encoding="utf-8")
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if progress:
        progress(f"llama-cli ready at {dest}")
    ensure_bin_on_process_path(app_dir=app_dir)
    return dest


def _platform_asset_suffix() -> tuple[str, str]:
    """Return (asset_infix, archive_ext) for the current platform."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "x64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    else:
        raise RuntimeError(f"Unsupported architecture for llama.cpp: {machine}")
    if system == "darwin":
        return f"bin-macos-{arch}", "tar.gz"
    if system == "linux":
        # Official CPU builds are labeled ubuntu-*.
        return f"bin-ubuntu-{arch}", "tar.gz"
    if system == "windows":
        return f"bin-win-cpu-{arch}", "zip"
    raise RuntimeError(f"Unsupported OS for llama.cpp: {system}")


def _resolve_llama_tag(progress: Optional[ProgressFn] = None) -> str:
    env = os.environ.get("JST_LLAMA_CPP_TAG")
    if env:
        return env
    # Prefer the pinned default; optionally peek at latest if pin fails later.
    return DEFAULT_LLAMA_CPP_TAG


def _install_cli_from_github(
    *,
    app_dir: Optional[Path] = None,
    progress: Optional[ProgressFn] = None,
) -> Path:
    tag = _resolve_llama_tag(progress)
    infix, ext = _platform_asset_suffix()
    asset = f"llama-{tag}-{infix}.{ext}"
    url = (
        f"https://github.com/{LLAMA_CPP_REPO}/releases/download/"
        f"{tag}/{asset}"
    )
    vendor = vendor_llama_dir(app_dir=app_dir)
    if progress:
        progress(f"Downloading {asset}…")
    vendor.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="jst-llama-") as tmp:
        archive = Path(tmp) / asset
        try:
            urllib.request.urlretrieve(url, archive)  # noqa: S310
        except urllib.error.HTTPError as exc:
            # Retry once against the latest release tag from the API.
            if progress:
                progress(f"{asset} missing ({exc.code}); trying latest release…")
            tag = _latest_llama_tag()
            asset = f"llama-{tag}-{infix}.{ext}"
            url = (
                f"https://github.com/{LLAMA_CPP_REPO}/releases/download/"
                f"{tag}/{asset}"
            )
            urllib.request.urlretrieve(url, archive)  # noqa: S310
        extract_root = Path(tmp) / "extract"
        extract_root.mkdir()
        if ext == "zip":
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(extract_root)
        else:
            with tarfile.open(archive, "r:gz") as tf:
                tf.extractall(extract_root)
        binary = _find_extracted_cli(extract_root)
        if binary is None:
            raise RuntimeError(
                f"Downloaded {asset} but could not find llama-cli inside it."
            )
        # Replace vendor tree with extracted payload (keep libs beside binary).
        if vendor.exists():
            shutil.rmtree(vendor)
        # Prefer copying the directory that contains the binary.
        payload_dir = binary.parent
        shutil.copytree(payload_dir, vendor)
        installed = vendor / binary.name
        if platform.system() == "Darwin":
            # Clear Gatekeeper quarantine on downloaded Mach-O files.
            try:
                subprocess.run(
                    ["xattr", "-dr", "com.apple.quarantine", str(vendor)],
                    capture_output=True,
                    check=False,
                )
            except OSError:
                pass
        if not installed.is_file():
            # Flat copy may rename; search again.
            found = _find_extracted_cli(vendor)
            if found is None:
                raise RuntimeError("Failed to install llama-cli into vendor dir.")
            installed = found
        installed.chmod(
            installed.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return _install_cli_wrapper(installed, app_dir=app_dir, progress=progress)


def _latest_llama_tag() -> str:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{LLAMA_CPP_REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "jstdata"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        data = json.loads(resp.read().decode("utf-8"))
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        raise RuntimeError("Could not resolve latest llama.cpp release tag.")
    return tag.strip()


def _find_extracted_cli(root: Path) -> Optional[Path]:
    names = ("llama-cli", "llama-cli.exe")
    # Prefer exact names at shallow depth.
    for name in names:
        direct = root / name
        if direct.is_file():
            return direct
    matches: list[Path] = []
    for path in root.rglob("*"):
        if path.is_file() and path.name in names:
            matches.append(path)
    if matches:
        matches.sort(key=lambda p: len(p.parts))
        return matches[0]
    # Newer releases may only ship unified `llama`.
    for path in root.rglob("llama"):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    for path in root.rglob("llama.exe"):
        if path.is_file():
            return path
    return None


def ensure_assistant_runtime(
    *,
    app_dir: Optional[Path] = None,
    url: Optional[str] = None,
    progress: Optional[ProgressFn] = None,
) -> dict[str, Any]:
    """Download model + llama.cpp into ``~/.jstdata``; expose bin on process PATH."""
    model = download_model(app_dir=app_dir, url=url, progress=progress)
    cli = install_llama_cli(app_dir=app_dir, progress=progress)
    env_path = write_env_sh(app_dir=app_dir)
    if progress:
        progress(
            f"Assistant root {_root(app_dir=app_dir)} "
            f"(cli={cli}; source {env_path} for shell PATH)"
        )
    status = setup_status(app_dir=app_dir)
    status["model_path"] = str(model)
    status["llama_cli"] = str(cli)
    status["env_sh"] = str(env_path)
    return status


def _system_prompt(context: dict[str, Any]) -> str:
    from ..ops.session_commands import COMMANDS

    menu = "\n".join(f"{name} {spec.fields}" for name, spec in COMMANDS.items())
    return (
        "You are a JST research assistant. Reply with exactly one JSON object. "
        "Use the op field and only that operation's fields. Never invent resource IDs. "
        "Use clarify with a message if fields are missing or an operation is ambiguous. "
        'Example: {"op":"query.patch","query_id":1,"add_entity":["usa"]}. '
        'Use {"op":"save.view"} to save the focused view.\n'
        f"Operations:\n{menu}\nSession context: {json.dumps(context, separators=(',', ':'))}"
    )


def complete_json_op(
    user_text: str,
    *,
    context: Optional[dict[str, Any]] = None,
    app_dir: Optional[Path] = None,
    max_tokens: int = 256,
    auto_setup: bool = False,
    progress: Optional[ProgressFn] = None,
) -> dict[str, Any]:
    """Ask the local model for a JSON op; validate against the catalog.

    Returns a dict with keys ``op`` (catalog or ``clarify`` / ``unavailable``)
    plus op-specific fields. Never raises on missing model — returns
    ``unavailable`` unless ``auto_setup`` is true.
    """
    return stream_json_op(
        user_text,
        context=context,
        app_dir=app_dir,
        max_tokens=max_tokens,
        auto_setup=auto_setup,
        progress=progress,
        on_delta=None,
        should_cancel=None,
    )


def stream_json_op(
    user_text: str,
    *,
    context: Optional[dict[str, Any]] = None,
    app_dir: Optional[Path] = None,
    max_tokens: int = 256,
    auto_setup: bool = False,
    progress: Optional[ProgressFn] = None,
    on_delta: Optional[Callable[[str], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Like :func:`complete_json_op` but optionally streams visible deltas.

    ``on_delta`` receives chunks of the *model reply* (banner/chrome stripped
    as they arrive). ``should_cancel`` is polled; when true the subprocess is
    killed and an ``unavailable`` cancel result is returned.
    """
    text = (user_text or "").strip()
    if not text:
        return {"op": "clarify", "message": "Type an instruction first."}
    ctx = dict(context or {})
    if auto_setup and not setup_status(app_dir=app_dir).get("runtime_ready"):
        try:
            ensure_assistant_runtime(app_dir=app_dir, progress=progress)
        except Exception as exc:  # noqa: BLE001
            return {
                "op": "unavailable",
                "message": f"Assistant setup failed: {exc}",
            }
    if not model_available(app_dir=app_dir):
        return {
            "op": "unavailable",
            "message": (
                "Local model not installed. Run `jst assistant setup` "
                f"(expects {default_model_path(app_dir=app_dir)})."
            ),
        }
    if not resolve_llama_cli(app_dir=app_dir):
        return {
            "op": "unavailable",
            "message": (
                "llama-cli not found under ~/.jstdata. "
                "Run `jst assistant setup`."
            ),
        }
    raw = _generate_stream(
        user_text=text,
        context=ctx,
        app_dir=app_dir,
        max_tokens=max_tokens,
        on_delta=on_delta,
        should_cancel=should_cancel,
    )
    if raw is None:
        if should_cancel and should_cancel():
            return {"op": "unavailable", "message": "Cancelled."}
        return {
            "op": "unavailable",
            "message": (
                "Could not run ~/.jstdata llama-cli. "
                "Re-run `jst assistant setup`."
            ),
        }
    return validate_assistant_op(raw)


def parse_json_object(raw: Any) -> Optional[dict[str, Any]]:
    """Extract a JSON object from model text; None if unparseable."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def complete_free_json(
    user_text: str,
    *,
    system_prompt: str,
    app_dir: Optional[Path] = None,
    max_tokens: int = 180,
) -> Optional[dict[str, Any]]:
    """One-shot llama completion returning a raw JSON object (no op catalog)."""
    from ..debug_log import debug_log
    import time as _time

    t0 = _time.monotonic()
    if not model_available(app_dir=app_dir) or not resolve_llama_cli(app_dir=app_dir):
        debug_log(
            "assistant.llm.skip",
            app_dir=app_dir,
            name="assistant.log",
            reason="runtime_unavailable",
        )
        return None
    cli = resolve_llama_cli(app_dir=app_dir)
    if not cli:
        return None
    cmd = _llama_cli_cmd(
        cli=cli,
        model=default_model_path(app_dir=app_dir),
        system_prompt=system_prompt,
        user_text=user_text,
        max_tokens=max_tokens,
    )
    debug_log(
        "assistant.llm.begin",
        app_dir=app_dir,
        name="assistant.log",
        user_chars=len(user_text or ""),
        max_tokens=max_tokens,
        cli=str(cli),
    )
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        debug_log(
            "assistant.llm.popen_fail",
            app_dir=app_dir,
            name="assistant.log",
            error=str(exc),
        )
        return None
    assert proc.stdout is not None
    chunks: list[str] = []
    try:
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            chunks.append(ch)
        proc.wait(timeout=120)
    except Exception as exc:  # noqa: BLE001
        try:
            proc.kill()
        except OSError:
            pass
        debug_log(
            "assistant.llm.fail",
            app_dir=app_dir,
            name="assistant.log",
            error=f"{type(exc).__name__}: {exc}",
            dt_ms=int((_time.monotonic() - t0) * 1000),
        )
        return None
    raw = "".join(chunks)
    cleaned = _strip_llama_noise(raw)
    parsed = parse_json_object(cleaned)
    debug_log(
        "assistant.llm.done",
        app_dir=app_dir,
        name="assistant.log",
        dt_ms=int((_time.monotonic() - t0) * 1000),
        exit=proc.returncode,
        raw_chars=len(raw),
        cleaned_chars=len(cleaned),
        parsed_ok=parsed is not None,
        cleaned_preview=(cleaned[:200] + "…") if len(cleaned) > 200 else cleaned,
    )
    return parsed


def validate_assistant_op(raw: Any) -> dict[str, Any]:
    """Parse/validate assistant JSON without requiring a model."""
    data: Any = parse_json_object(raw) if not isinstance(raw, dict) else raw
    if data is None and isinstance(raw, str):
        return {
            "op": "clarify",
            "message": "Model reply was not valid JSON. Rephrase?",
        }
    if not isinstance(data, dict):
        return {"op": "clarify", "message": "Expected a JSON object."}
    op = data.get("op")
    if not isinstance(op, str) or not op.strip():
        return {"op": "clarify", "message": "Missing op field."}
    op = op.strip()
    if op == "clarify":
        msg = data.get("message") or data.get("text") or "Need more detail."
        return {"op": "clarify", "message": str(msg)}
    from ..ops.session_commands import COMMANDS, validate_request

    if op in {"save.view", "publish.preview"}:
        return {"op": op}
    if op in COMMANDS and not (op == "note.add" and ("body" in data or "analytical_config_id" in data)):
        try:
            request = validate_request(op, {key: value for key, value in data.items() if key != "op"})
        except ValueError as exc:
            return {"op": "clarify", "message": str(exc)}
        return {"op": op, **request}
    if op not in ASSISTANT_OPS:
        return {
            "op": "clarify",
            "message": (
                f"Unsupported op {op!r}. "
                f"Allowed: {', '.join(sorted(ASSISTANT_OPS))}."
            ),
        }
    return _normalize_op(op, data)


def _normalize_op(op: str, data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"op": op}
    if op == "query.add_resource":
        qid = data.get("query_id")
        if qid is not None:
            try:
                out["query_id"] = int(qid)
            except (TypeError, ValueError):
                return {
                    "op": "clarify",
                    "message": "query.add_resource needs integer query_id.",
                }
        for key in ("metric", "entity", "series"):
            val = data.get(key)
            if val is None:
                continue
            if isinstance(val, str):
                out[key] = [val] if val.strip() else []
            elif isinstance(val, list) and all(isinstance(x, str) for x in val):
                out[key] = [x.strip() for x in val if str(x).strip()]
            else:
                return {
                    "op": "clarify",
                    "message": f"{key} must be a string or list of strings.",
                }
        if not any(out.get(k) for k in ("metric", "entity", "series")):
            return {
                "op": "clarify",
                "message": "query.add_resource needs metric/entity/series ids.",
            }
        return out
    if op == "research.open_table":
        kind = data.get("kind") or "time_series"
        if kind not in ("cross_section", "time_series", "multi_metric"):
            return {
                "op": "clarify",
                "message": f"Unknown table kind {kind!r}.",
            }
        out["kind"] = kind
        qid = data.get("query_id")
        if qid is not None:
            try:
                out["query_id"] = int(qid)
            except (TypeError, ValueError):
                return {
                    "op": "clarify",
                    "message": "research.open_table needs integer query_id.",
                }
        cfg = data.get("config_id") or data.get("analytical_config_id")
        if cfg is not None:
            out["config_id"] = str(cfg).strip()
        return out
    if op == "note.add":
        text = data.get("text") or data.get("body") or ""
        if not isinstance(text, str) or not text.strip():
            return {"op": "clarify", "message": "note.add requires text."}
        out["text"] = text.strip()
        title = data.get("title")
        if title is not None:
            out["title"] = str(title).strip() or None
        pin = data.get("analytical_config_id")
        if pin is not None:
            out["analytical_config_id"] = str(pin).strip() or None
        return out
    if op == "query.propose":
        metrics = data.get("metric") or []
        entities = data.get("entity") or []
        if isinstance(metrics, str):
            metrics = [metrics]
        if isinstance(entities, str):
            entities = [entities]
        if not isinstance(metrics, list) or not isinstance(entities, list):
            return {
                "op": "clarify",
                "message": "query.propose needs metric[] and entity[].",
            }
        metrics = [str(m).strip() for m in metrics if str(m).strip()]
        entities = [str(e).strip() for e in entities if str(e).strip()]
        if not metrics or not entities:
            return {
                "op": "clarify",
                "message": "query.propose needs at least one metric and entity.",
            }
        out["metric"] = metrics
        out["entity"] = entities
        title = data.get("title")
        if title is not None:
            out["title"] = str(title).strip() or None
        labels = data.get("labels")
        if isinstance(labels, dict):
            out["labels"] = {
                str(k): str(v) for k, v in labels.items() if k and v is not None
            }
        return out
    if op == "release.propose":
        rid = data.get("release_id") or data.get("id")
        if not isinstance(rid, str) or not rid.strip():
            return {
                "op": "clarify",
                "message": "release.propose needs release_id.",
            }
        out["release_id"] = rid.strip()
        label = data.get("label") or data.get("title")
        if label is not None:
            out["label"] = str(label).strip() or rid.strip()
        title = data.get("title")
        if title is not None:
            out["title"] = str(title).strip() or None
        return out
    return {"op": "clarify", "message": f"Unhandled op {op!r}."}


def _llama_cli_cmd(
    *,
    cli: str,
    model: Path,
    system_prompt: str,
    user_text: str,
    max_tokens: int,
) -> list[str]:
    """Build a non-interactive, subprocess-safe ``llama-cli`` argv.

    Newer llama.cpp defaults to conversation/chat UI (banner, ``>`` prompt,
    thinking traces) and will paint the parent TTY unless stdin is detached
    and ``--simple-io`` / ``-st`` / ``--reasoning off`` are set.
    """
    return [
        cli,
        "-m",
        str(model),
        "-n",
        str(max_tokens),
        "--temp",
        "0.1",
        # One shot: system + user, then exit (no interactive chat loop).
        "-st",
        "--simple-io",
        "--no-display-prompt",
        "--log-disable",
        # Qwen3.5 otherwise burns the token budget on ``[Start thinking]``.
        "--reasoning",
        "off",
        "-sys",
        system_prompt,
        "-p",
        user_text,
    ]


def _strip_llama_noise(raw: str) -> str:
    """Drop llama.cpp banner / chat chrome; keep model text for JSON parse."""
    text = raw or ""
    # Drop common Qwen / llama thinking wrappers if reasoning somehow leaked.
    for open_tag, close_tag in (
        ("[Start thinking]", "[End thinking]"),
        ("<think>", "</think>"),
        ("<thinking>", "</thinking>"),
    ):
        while True:
            start = text.find(open_tag)
            if start < 0:
                break
            end = text.find(close_tag, start)
            if end < 0:
                text = text[:start]
                break
            text = text[:start] + text[end + len(close_tag) :]
    # Prefer the slice after the last chat ``> `` line (single-turn echo).
    lines = text.splitlines()
    for idx in range(len(lines) - 1, -1, -1):
        stripped = lines[idx].strip()
        if stripped.startswith(">") and len(stripped) > 1:
            return "\n".join(lines[idx + 1 :]).strip()
        if stripped == ">":
            # Prompt printed on following lines already; keep remainder.
            return "\n".join(lines[idx + 1 :]).strip()
    return text.strip()


class _ReplyStreamFilter:
    """Pass through model reply chars; hold banner / chat chrome / footers."""

    def __init__(self) -> None:
        self._buf = ""
        self._live = False
        self._emitted = 0

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        if not self._live:
            # Start at first JSON object, or right after the echoed ``> …`` line.
            brace = self._buf.find("{")
            if brace >= 0:
                self._live = True
                self._emitted = brace
            else:
                lines = self._buf.splitlines(keepends=True)
                consumed = 0
                for line in lines[:-1]:
                    stripped = line.strip()
                    consumed += len(line)
                    if stripped.startswith(">") and len(stripped) > 1:
                        self._live = True
                        self._emitted = consumed
                        break
                if not self._live:
                    return ""
        # Stop emitting once timing / exit chrome starts.
        stop_at = len(self._buf)
        for marker in ("\n[ Prompt:", "\nExiting...", "\nExiting…"):
            idx = self._buf.find(marker, self._emitted)
            if idx >= 0:
                stop_at = min(stop_at, idx)
        if stop_at <= self._emitted:
            return ""
        out = self._buf[self._emitted : stop_at]
        self._emitted = stop_at
        return out

    @property
    def raw(self) -> str:
        return self._buf


def _generate_stream(
    *,
    user_text: str,
    context: dict[str, Any],
    app_dir: Optional[Path],
    max_tokens: int,
    on_delta: Optional[Callable[[str], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    prompt_sys = _system_prompt(context)
    cli = resolve_llama_cli(app_dir=app_dir)
    if not cli:
        return None
    cmd = _llama_cli_cmd(
        cli=cli,
        model=default_model_path(app_dir=app_dir),
        system_prompt=prompt_sys,
        user_text=user_text,
        max_tokens=max_tokens,
    )
    gate = _ReplyStreamFilter()
    try:
        # stdin=DEVNULL + start_new_session: do not inherit the Textual TTY.
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return None

    assert proc.stdout is not None
    try:
        while True:
            if should_cancel and should_cancel():
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                return None
            ch = proc.stdout.read(1)
            if not ch:
                break
            visible = gate.feed(ch)
            if visible and on_delta is not None:
                on_delta(visible)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except OSError:
            pass
        return None

    out = _strip_llama_noise(gate.raw)
    if not out and proc.stderr is not None:
        err = proc.stderr.read() or ""
        out = _strip_llama_noise(err)
    return out or None


def _generate(
    *,
    user_text: str,
    context: dict[str, Any],
    app_dir: Optional[Path],
    max_tokens: int,
) -> Optional[str]:
    return _generate_stream(
        user_text=user_text,
        context=context,
        app_dir=app_dir,
        max_tokens=max_tokens,
    )
