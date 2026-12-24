"""Install, start and remove the two local services: the helper (sidecar/server.py) and SearXNG. Linux and Windows.

Both are optional: without them the search still asks every remote index. Everything lives in one per-user folder, listens on
127.0.0.1 only and needs no administrator. Linux uses systemd user units; Windows, and Linux without a systemd user session, use
sidecar/launcher.py, which Windows starts at logon through the user's own Run key.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Callable

import httpx

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
SEARXNG_COMMIT = "83df62b08fba75f8bc54de31e44a105291cbd125"
SEARXNG_URL = f"https://codeload.github.com/searxng/searxng/tar.gz/{SEARXNG_COMMIT}"
PORTS = {"helper": 8899, "searxng": 8888}
UNITS = {"helper": "hermes-metasearch-helper", "searxng": "hermes-metasearch-searxng"}
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "HermesMetasearch"
Echo = Callable[[str], None]


class SetupError(RuntimeError):
    """A step that could not be done, in words for the user."""


def base_dir() -> Path:
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "hermes-metasearch"
    return Path.home() / ".local/share/hermes-metasearch"


def _run(argv: list, what: str, extra_env: dict | None = None, **kwargs) -> str:
    env = {**{k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}, **(extra_env or {})}
    try:
        done = subprocess.run([str(a) for a in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                              stdin=subprocess.DEVNULL, **({"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}), **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"{what}: {type(exc).__name__}: {exc}") from exc
    if done.returncode:
        raise SetupError(f"{what}: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


def _python(venv: Path, windowless: bool = False) -> Path:
    return venv / ("Scripts/pythonw.exe" if windowless else "Scripts/python.exe") if WINDOWS else venv / "bin/python"


def _systemd() -> bool:
    if WINDOWS or not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


class Local:
    def __init__(self, base: Path | None = None, echo: Echo = print):
        self.base, self.echo = base or base_dir(), echo
        self.etc, self.models = self.base / "etc", self.base / "models"
        self.venvs = {"helper": self.base / "venv-ranker", "searxng": self.base / "venv-searxng"}
        self.pid_file = self.etc / "launcher.pid"

    # ── what is installed ────────────────────────────────────────────────

    def ports(self) -> dict[str, int]:
        try:
            return {**PORTS, **{k: int(v) for k, v in json.loads((self.etc / "ports.json").read_text("utf-8")).items() if k in PORTS}}
        except (OSError, ValueError):
            return dict(PORTS)

    def urls(self) -> dict[str, str]:
        return {name: f"http://127.0.0.1:{port}" for name, port in self.ports().items()}

    def answers(self, name: str) -> bool:
        path, sign = {"helper": ("/health", '"reranker"'), "searxng": ("/config", "hermes-metasearch")}[name]
        try:
            with httpx.Client(trust_env=False) as client:  # a system proxy has no business with loopback
                reply = client.get(self.urls()[name] + path, timeout=3)
            return reply.status_code == 200 and sign in reply.text
        except httpx.HTTPError:
            return False

    # ── steps ────────────────────────────────────────────────────────────

    def _venv(self, name: str, requirements: Path) -> None:
        """Build the environment, or keep it when its interpreter runs and the pinned list did not change."""
        venv, stamp = self.venvs[name], hashlib.sha256(requirements.read_bytes()).hexdigest()
        mark = venv / "metasearch-requirements"
        if mark.is_file() and mark.read_text("utf-8") == stamp:
            try:
                _run([_python(venv), "-c", "pass"], "python")
                return
            except SetupError:
                self.echo("   o Python deste ambiente sumiu ou mudou; refazendo")
        _run([sys.executable, "-I", "-m", "venv", "--clear", venv], "criar o ambiente Python")
        _run([_python(venv), "-I", "-m", "pip", "install", "-q", "--disable-pip-version-check", "--only-binary", ":all:", "-r", requirements],
             "instalar os pacotes Python")
        mark.write_text(stamp, "utf-8")

    def _fetch(self, url: str, target: Path, sha256: str = "") -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        part, digest = target.with_name(target.name + ".part"), hashlib.sha256()
        for attempt in range(3):
            try:
                digest = hashlib.sha256()
                with httpx.stream("GET", url, follow_redirects=True, timeout=60) as reply, part.open("wb") as out:
                    reply.raise_for_status()
                    for block in reply.iter_bytes(1 << 20):
                        digest.update(block)
                        out.write(block)
                break
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise SetupError(f"baixar {url}: {type(exc).__name__}: {exc}") from exc
                time.sleep(2)
        if sha256 and digest.hexdigest() != sha256:
            part.unlink()
            raise SetupError(f"{target.name} veio diferente do esperado e foi descartado")
        os.replace(part, target)

    def _install_helper(self) -> None:
        self.echo("→ auxiliar local: ambiente Python")
        self._venv("helper", ROOT / "sidecar/requirements.txt")
        shutil.copyfile(ROOT / "sidecar/server.py", self.base / "server.py")
        for line in (ROOT / "sidecar/models.txt").read_text("utf-8").splitlines():
            sha256, path, url = line.split()
            target = self.models / path
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == sha256:
                continue
            self.echo(f"→ modelo {path}")
            self._fetch(url, target, sha256)

    def _install_searxng(self, port: int) -> None:
        self.echo("→ SearXNG")
        source, mark = self.base / "searxng", self.base / "searxng/metasearch-commit"
        if not (mark.is_file() and mark.read_text("utf-8") == SEARXNG_COMMIT):
            archive, fresh = self.base / "searxng.tar.gz", self.base / "searxng.new"
            self._fetch(SEARXNG_URL, archive)
            shutil.rmtree(fresh, ignore_errors=True)
            with tarfile.open(archive) as tar:  # only the program and its package list, without the leading folder
                for member in tar:
                    inside = member.name.partition("/")[2]
                    if member.isfile() and (inside.startswith("searx/") or inside == "requirements.txt"):
                        tar.extract(member.replace(name=inside, deep=False), fresh, filter="data")
            archive.unlink()
            (fresh / "searx/version_frozen.py").write_text(  # or it runs git to learn its own version
                f'VERSION_STRING = VERSION_TAG = DOCKER_TAG = "{SEARXNG_COMMIT[:9]}"\nGIT_URL = "https://github.com/searxng/searxng"\nGIT_BRANCH = "master"\n', "utf-8")
            (fresh / "metasearch-commit").write_text(SEARXNG_COMMIT, "utf-8")
            if source.exists():
                shutil.rmtree(source)
            fresh.rename(source)
        self._venv("searxng", source / "requirements.txt")
        if WINDOWS:  # searx imports this Unix module at start and calls it only to describe a failed Valkey login, unused here
            (self.venvs["searxng"] / "Lib/site-packages/pwd.py").write_text('def getpwuid(uid):\n    raise KeyError(uid)\n', "utf-8")
            # curl cannot open a path with accents here (C:\\Users\\João): give it one relative to the folder it runs in.
            shutil.copyfile(self.venvs["searxng"] / "Lib/site-packages/certifi/cacert.pem", source / "cacert.pem")
        settings = self.etc / "searxng-settings.yml"
        if settings.is_file():
            old = settings.read_text("utf-8")
            text = re.sub(r"(?m)^(  port: )\d+$", rf"\g<1>{port}", old, count=1)
        else:
            old, text = "", (ROOT / "services/searxng-settings.yml").read_text("utf-8").replace("@SECRET@", secrets.token_hex(32)).replace("@PORT@", str(port))
        if text != old:
            with open(os.open(settings, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
                out.write(text)

    # ── running them ─────────────────────────────────────────────────────

    def _commands(self) -> list[dict]:
        ports = self.ports()
        return [
            {"name": "helper", "argv": [str(_python(self.venvs["helper"])), "-I", str(self.base / "server.py")], "cwd": str(self.base),
             "env": {"METASEARCH_HELPER_PORT": str(ports["helper"]), "METASEARCH_MODELS": str(self.models)}},
            {"name": "searxng", "argv": [str(_python(self.venvs["searxng"])), "-m", "searx.webapp"], "cwd": str(self.base / "searxng"),
             "env": {"SEARXNG_SETTINGS_PATH": str(self.etc / "searxng-settings.yml"), "PYTHONUTF8": "1", **({"SSL_CERT_FILE": "cacert.pem"} if WINDOWS else {})}}]

    def stop(self) -> None:
        if _systemd():
            subprocess.run(["systemctl", "--user", "stop", *UNITS.values()], capture_output=True, check=False)
        try:
            pid = int(self.pid_file.read_text("utf-8"))
        except (OSError, ValueError):
            return
        self.pid_file.unlink(missing_ok=True)
        if not self._is_launcher(pid):
            return  # the number was reused by another program
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(pid, signal.SIGTERM)
        time.sleep(1.5)

    def _is_launcher(self, pid: int) -> bool:
        if WINDOWS:
            # Compared inside PowerShell: its output would arrive in the console's code page, with accents changed.
            query = f"([string](Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine).Contains($env:METASEARCH_LAUNCHER)"
            return "True" in subprocess.run(["powershell", "-NoProfile", "-Command", query], capture_output=True, text=True, errors="replace", check=False,
                                            env={**os.environ, "METASEARCH_LAUNCHER": str(self.base / "launcher.py")}, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        try:
            return os.fsencode(self.base / "launcher.py") in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            return False

    def start(self) -> str:
        """Start both and make them come back at login. Returns how."""
        if _systemd():
            folder = Path.home() / ".config/systemd/user"
            folder.mkdir(parents=True, exist_ok=True)
            for name, unit in UNITS.items():
                text = (ROOT / f"services/{unit}.service").read_text("utf-8")
                text = text.replace("@BASE@", str(self.base).replace("%", "%%")).replace("@PORT@", str(self.ports()[name]))
                (folder / f"{unit}.service").write_text(text, "utf-8")
            _run(["systemctl", "--user", "daemon-reload"], "systemd")
            _run(["systemctl", "--user", "enable", "-q", *UNITS.values()], "systemd")
            _run(["systemctl", "--user", "restart", *UNITS.values()], "systemd")
            return "systemd"
        shutil.copyfile(ROOT / "sidecar/launcher.py", self.base / "launcher.py")
        (self.etc / "services.json").write_text(json.dumps(self._commands(), indent=1), "utf-8")
        argv = [str(_python(self.venvs["helper"], windowless=True)), "-I", str(self.base / "launcher.py")]
        detached = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB}
                    if WINDOWS else {"start_new_session": True})
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(self.base), "close_fds": True}
        try:
            subprocess.Popen(argv, **quiet, **detached)
        except OSError:  # a job object that forbids breaking away
            if not WINDOWS:
                raise
            subprocess.Popen(argv, **quiet, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        if not WINDOWS:
            return "launcher"
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(argv))
        return "logon"

    # ── the two commands ─────────────────────────────────────────────────

    def install(self) -> dict[str, str]:
        """Install or repair. Returns the problem of each service that is not answering (empty when all is well)."""
        self.etc.mkdir(parents=True, exist_ok=True)
        self.stop()
        ports, problems = self.ports(), {}
        for name, wanted in ports.items():
            ports[name] = next((p for p in (wanted, *range(PORTS[name] + 10000, PORTS[name] + 10020)) if _free(p)), wanted)
            if ports[name] != wanted:
                self.echo(f"→ a porta {wanted} já tem dono; usando {ports[name]}")
        (self.etc / "ports.json").write_text(json.dumps(ports), "utf-8")
        for name, step in (("helper", self._install_helper), ("searxng", lambda: self._install_searxng(ports["searxng"]))):
            try:
                step()
            except (SetupError, OSError, tarfile.TarError) as exc:
                problems[name] = str(exc)
        how = self.start()
        self.echo("→ iniciando os serviços" + {"systemd": "", "logon": " (voltam a cada login no Windows)",
                                              "launcher": "; sem systemd, rode este comando de novo depois de reiniciar o computador"}[how])
        waiting = [n for n in PORTS if n not in problems]
        for _ in range(60):
            waiting = [n for n in waiting if not self.answers(n)]
            if not waiting:
                break
            time.sleep(1)
        return {**problems, **{n: "instalado, mas não respondeu em um minuto" for n in waiting}}

    def remove(self, purge: bool = False) -> None:
        self.stop()
        if WINDOWS:
            import winreg

            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass
        elif _systemd():
            subprocess.run(["systemctl", "--user", "disable", "-q", *UNITS.values()], capture_output=True, check=False)
            for unit in UNITS.values():
                (Path.home() / f".config/systemd/user/{unit}.service").unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
        if purge:
            for name in ("venv-ranker", "venv-searxng", "searxng", "models", "etc"):
                shutil.rmtree(self.base / name, ignore_errors=True)
            for name in ("server.py", "launcher.py"):
                (self.base / name).unlink(missing_ok=True)


def hermes(*args: str) -> None:
    """Run a Hermes command in the same installation and profile as this one."""
    spec = importlib.util.find_spec("hermes_cli")
    where = {"PYTHONPATH": str(Path(spec.origin).resolve().parents[1])} if spec and spec.origin else {}
    _run([sys.executable, "-m", "hermes_cli.main", *args], "hermes " + " ".join(args[:3]), where, timeout=180)
