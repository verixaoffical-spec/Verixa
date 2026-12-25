"""T-058: where the runners' programs run (D-028, closes D-018).

TEST_SANDBOX=docker puts every run of uploaded tests into a container of its own: no network, no app files or secrets, a
read-only system, the server's own unprivileged user without extra rights, and limits on memory and processes. It sees
its working folder, its evidence folder and the test programs (read-only). Its only way out is a proxy that connects to
the staging site and to SANDBOX_ALLOWED_HOSTS (backend/sandbox.js).

Empty (the default, for a team's own tests): a plain child process with a bare environment, as before.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

SCRIPT = Path(__file__).with_name("sandbox.js")
PROXY = "http://127.0.0.1:3128"  # the relay inside the container
SAFE_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE", "HOME", "PLAYWRIGHT_BROWSERS_PATH")
DOCKER_ENV = ("DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "XDG_RUNTIME_DIR")


class SandboxError(RuntimeError):
    """The sandbox is asked for and cannot be used: the tests must not run at all."""


def enabled() -> bool:
    mode = (os.environ.get("TEST_SANDBOX") or "").strip().lower()
    if mode not in ("", "docker"):  # a typing mistake must not switch the protection off
        raise SandboxError(f"TEST_SANDBOX is {mode!r}. Use docker, or leave it empty")
    return mode == "docker"


def image(node_modules: Path) -> str:
    """The container image with the browsers of the installed Playwright version."""
    if name := os.environ.get("SANDBOX_IMAGE"):
        return name
    version = json.loads((node_modules / "@playwright" / "test" / "package.json").read_text(encoding="utf-8"))["version"]
    return f"mcr.microsoft.com/playwright:v{version}-noble"


def allowed(base_url: str) -> list[str]:
    parts = urlsplit(base_url)
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    extra = (os.environ.get("SANDBOX_ALLOWED_HOSTS") or "").replace(",", " ").split()
    return [f"{host}:{parts.port or (443 if parts.scheme == 'https' else 80)}", *extra]


def docker_command(name: str, args: list[str], work: Path, writable: list[Path], sockets: Path, node_modules: Path) -> list[str]:
    def mount(path: Path, mode: str = "") -> list[str]:
        return ["--mount", f"type=bind,src={path},dst={path}{mode}"]
    user = "1000:1000"
    if sys.platform != "win32":  # the server's own user, so both can write in the run's folders
        user = f"{os.getuid()}:{os.getgid()}"
    return ["docker", "run", "--rm", "--init", "--pull", "never", "--name", name, "--network", "none", "--read-only",
            "--user", user, "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
            "--memory", "2g", "--memory-swap", "2g", "--shm-size", "512m", "--ulimit", "fsize=536870912",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m,mode=1777",
            "--env", "HOME=/tmp", "--env", f"HTTP_PROXY={PROXY}", "--env", f"HTTPS_PROXY={PROXY}",
            *mount(node_modules, ",readonly"), *mount(SCRIPT, ",readonly"), *mount(sockets, ",readonly"), *mount(work),
            *(m for path in writable for m in mount(path)), "--workdir", str(work), image(node_modules),
            "node", str(SCRIPT), "relay", str(sockets / "proxy.sock"), "node", *args]


def drop_specials(folder: Path) -> None:
    """Removes links, pipes and the like that a test left behind. The server reads and writes in these folders afterwards,
    and a link would lead it to one of its own files."""
    for here, dirs, files in os.walk(folder):
        for name in [*dirs, *files]:
            path = Path(here, name)
            mode = path.lstat().st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                path.unlink()


class Program:
    """What to start, and how to stop it."""
    def __init__(self, cmd: list[str], env: dict[str, str], container: str = ""):
        self.cmd, self.env, self.container = cmd, env, container

    def stop(self) -> None:
        if self.container:  # stopping the docker program alone leaves the container running
            subprocess.run(["docker", "kill", self.container], env=self.env, capture_output=True, timeout=60)


@contextmanager
def program(args: list[str], base_url: str, work: Path, writable: list[Path], node_modules: Path) -> Iterator[Program]:
    """`node <args>` ready to start, inside the sandbox when it is on. Leave the block before reading what it wrote."""
    env = {k: os.environ[k] for k in SAFE_ENV if k in os.environ}
    node = shutil.which("node") or "node"
    if not enabled():
        yield Program([node, *args], env)
        return
    if sys.platform == "win32" or not shutil.which("docker"):
        raise SandboxError("TEST_SANDBOX=docker needs a Linux server with Docker, so the tests were not run")
    env |= {k: os.environ[k] for k in DOCKER_ENV if k in os.environ}
    with tempfile.TemporaryDirectory(prefix="vx-") as tmp:  # a short path: a socket's name has a limit
        proxy = subprocess.Popen([node, str(SCRIPT), "proxy", str(Path(tmp, "proxy.sock")), *allowed(base_url)],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            assert proxy.stdout
            if proxy.stdout.readline().strip() != "ready":
                raise SandboxError("the sandbox's network filter did not start, so the tests were not run")
            for path in writable:
                path.mkdir(parents=True, exist_ok=True)
            name = f"verixa-{uuid.uuid4().hex[:12]}"
            box = Program(docker_command(name, args, work, writable, Path(tmp), node_modules), env, name)
            try:
                yield box
            finally:
                box.stop()  # nothing may still be writing below; does nothing when it has ended by itself
                for path in (work, *writable):
                    drop_specials(path)
        finally:
            proxy.kill()
            proxy.communicate()
