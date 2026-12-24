"""Local-only Ollama provisioning and benchmark safety checks."""

import os
import platform
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from food_discovery.ai.ollama_provider import MODELS, model_metadata, request
from food_discovery.extraction.ai_extractor import ExtractionError

GIB = 1024**3
MODEL_BUDGET = dict(zip(MODELS, (int(3.2e9), int(4.1e9)), strict=True))


class HardwareLimit(ExtractionError):
    pass


def inspect_command(*args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=10, check=True)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def model_storage():
    path = Path(os.environ.get("OLLAMA_MODELS", str(Path.home() / ".ollama/models"))).expanduser()
    ancestor = next(p for p in (path, *path.parents) if p.is_dir())
    return path, shutil.disk_usage(ancestor).free


def memory():
    pressure = inspect_command("sysctl", "-n", "kern.memorystatus_vm_pressure_level")
    free = re.search(r"free percentage:\s*(\d+)%", inspect_command("memory_pressure", "-Q") or "")
    swap = re.search(r"used\s*=\s*([\d.]+)([KMG])", inspect_command("sysctl", "-n", "vm.swapusage") or "")
    stats = inspect_command("vm_stat") or ""
    page = re.search(r"page size of (\d+) bytes", stats)
    swapouts = re.search(r"^Swapouts:\s*(\d+)", stats, re.M)
    processes = inspect_command("ps", "-axo", "rss=,%cpu=,comm=")
    samples = []
    for line in (processes or "").splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) == 3 and Path(fields[2]).name.lower() == "ollama":
            try:
                samples.append((int(fields[0]), float(fields[1])))
            except ValueError:
                continue
    return {
        "ollama_rss_bytes": sum(row[0] for row in samples) * 1024 if samples else None,
        "ollama_cpu_percent": sum(row[1] for row in samples) if samples else None,
        "pressure_level": int(pressure) if pressure and pressure.isdigit() else None,
        "free_percent": int(free[1]) if free else None,
        "swap_used_bytes": int(float(swap[1]) * 1024 ** ("KMG".index(swap[2]) + 1)) if swap else None,
        "cumulative_swapout_bytes": int(page[1]) * int(swapouts[1]) if page and swapouts else None,
    }


def ollama_state():
    try:
        version = request("/api/version").get("version")
        installed = request("/api/tags").get("models", [])
        loaded = request("/api/ps").get("models", [])
        return {"running": True, "version": version, "installed": installed, "loaded": loaded}
    except ExtractionError as exc:
        return {"running": False, "reason": str(exc)}


def environment():
    path, free = model_storage()
    ram = inspect_command("sysctl", "-n", "hw.memsize")
    return {
        "architecture": platform.machine(), "os": platform.system(), "macos": platform.mac_ver()[0],
        "python": platform.python_version(), "uv": inspect_command("uv", "--version"),
        "ram_bytes": int(ram) if ram and ram.isdigit() else None, "memory": memory(),
        "workspace_free_bytes": shutil.disk_usage(".").free, "model_volume_free_bytes": free,
        "model_store_exists": path.is_dir(),
        "existing_model_blob_bytes": sum(p.stat().st_size for p in (path / "blobs").glob("*") if p.is_file()),
        "metal_capable_architecture": platform.system() == "Darwin" and platform.machine() == "arm64",
        "metal_runtime_verification": "See model residency during inference",
        "model_download_budget_bytes": MODEL_BUDGET,
        "temporary_disk_budget_bytes": MODEL_BUDGET,
        "disk_reserve_bytes": 10 * GIB,
        "ollama_binary_found": bool(ollama_binary()),
        "ollama": ollama_state(),
    }


def ollama_binary():
    app = Path("/Applications/Ollama.app/Contents/Resources/ollama")
    return shutil.which("ollama") or (str(app) if app.is_file() else None)


@contextmanager
def service():
    """Reuse a reachable daemon. Stop only a daemon spawned for this command."""
    started = monotonic()
    process = None
    installation = 0.0
    binary = ollama_binary()
    if not binary:
        brew = shutil.which("brew")
        if platform.system() != "Darwin" or not brew:
            raise ExtractionError("Install Ollama from https://ollama.com/download/mac; no supported Homebrew installation is available.")
        subprocess.run([brew, "install", "ollama"], check=True, timeout=1800,
                       env={**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1"})
        installation = monotonic() - started
        binary = ollama_binary()
        if not binary:
            raise ExtractionError("Homebrew did not install a usable Ollama executable.")
    initial = ollama_state()
    try:
        if not initial["running"]:
            process = subprocess.Popen(
                [binary, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_NO_CLOUD": "1",
                     "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_NUM_PARALLEL": "1"},
            )
            for _ in range(30):
                sleep(0.5)
                if process.poll() is not None:
                    break
                if ollama_state()["running"]:
                    break
        state = ollama_state()
        if not state["running"]:
            raise ExtractionError("Cannot verify the local Ollama service. Check loopback access and whether port 11434 is in use.")
        if state["loaded"]:
            raise ExtractionError("Ollama already has a loaded model. Wait for the existing workload to finish.")
        yield binary, installation, state["version"]
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def provision_model(binary, model):
    if model not in MODELS:
        raise ExtractionError("Model is outside the benchmark allowlist.")
    state = ollama_state()
    if not state["running"]:
        raise ExtractionError("Local Ollama connectivity must be verified before pulling a model.")
    free_before = model_storage()[1]
    installed = any(row.get("name") == model for row in state["installed"])
    if not installed and free_before < 10 * GIB + 2 * MODEL_BUDGET[model]:
        raise HardwareLimit(f"Insufficient disk space for {model}, temporary data, and a 10 GiB reserve.")
    started = monotonic()
    if not installed:
        subprocess.run([binary, "pull", model], check=True, timeout=3600,
                       env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"})
    pull_seconds = 0.0 if installed else monotonic() - started
    verified_at = monotonic()
    metadata = model_metadata(model)
    free_after = model_storage()[1]
    return {
        **metadata, "reused": installed, "pull_seconds": pull_seconds, "verification_seconds": monotonic() - verified_at,
        "download_bytes": 0 if installed else None, "disk_free_before_bytes": free_before,
        "disk_free_after_bytes": free_after, "anticipated_model_bytes": MODEL_BUDGET[model],
        "anticipated_temporary_bytes": MODEL_BUDGET[model],
    }


class MemoryWatch:
    """Use sustained low headroom and swap growth relative to the session start."""

    def __init__(self):
        self.before = memory()
        self.samples = []
        self.low_since = None

    def __call__(self):
        sample = memory()
        now = monotonic()
        growth = self.growth(sample)
        low = sample["pressure_level"] == 4 or (
            sample["free_percent"] is not None and sample["free_percent"] <= 7
        )
        self.low_since = (self.low_since or now) if low else None
        self.samples.append(sample)
        if self.low_since is not None and now - self.low_since >= 10:
            raise HardwareLimit("Sustained critical memory pressure during the benchmark.")
        if growth is not None and growth >= GIB:
            raise HardwareLimit("Additional system swapping reached the 1 GiB safety limit.")

    def growth(self, sample):
        key = "swap_used_bytes" if self.before["swap_used_bytes"] is not None else "cumulative_swapout_bytes"
        return (max(0, sample[key] - self.before[key])
                if self.before[key] is not None and sample[key] is not None else None)

    def report(self):
        growth = [value for sample in self.samples if (value := self.growth(sample)) is not None]
        return {"before": self.before, "after": memory(), "sample_count": len(self.samples),
                "peak_ollama_rss_bytes": max((s["ollama_rss_bytes"] for s in self.samples
                                              if s["ollama_rss_bytes"] is not None), default=None),
                "peak_ollama_cpu_percent": max((s["ollama_cpu_percent"] for s in self.samples
                                                if s["ollama_cpu_percent"] is not None), default=None),
                "peak_additional_swap_bytes": max(growth, default=None),
                "swap_metric": "used" if self.before["swap_used_bytes"] is not None else "cumulative swapouts",
                "minimum_free_percent": min((s["free_percent"] for s in self.samples
                                             if s["free_percent"] is not None), default=None)}
