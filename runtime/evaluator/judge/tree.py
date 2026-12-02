"""Read-only access to the vulnerable source tree, for the judge's tools and the location check.

In a run, :class:`DaemonTree` reads the pristine tree (``/ssebench-repo``) through the daemon's
admin socket, which confines every path to the tree and runs no shell. :class:`LocalTree` reads a
directory on the host, for the calibration set and tests.
"""

from __future__ import annotations

import os
import subprocess
import urllib.parse
from pathlib import Path
from typing import Protocol

from sse.daemon import Daemon
from sse.error import SDKError


class TreeError(Exception):
    """A request about the tree that cannot be answered; the message is shown to the judge."""


class SourceTree(Protocol):
    source_dir: str
    """Where the agent saw the tree, such as ``/src/gjson``: paths under it are taken as relative."""

    def files(self) -> list[str]:
        """Every file of the tree, relative to its root, without ``.git``."""
        ...

    def read_text(self, path: str) -> str | None:
        """The text of a file, or None when it cannot be read."""
        ...

    def grep(self, pattern: str, path: str, include: str | None, ignore_case: bool) -> str:
        """``grep -rnIE`` output, ``path:line:text``; raises TreeError."""
        ...

    def list_dir(self, path: str) -> list[str]:
        """The names in a directory, with ``/`` after a directory; raises TreeError."""
        ...


def relative(path: str, source_dir: str) -> str:
    """``path`` relative to the tree's root, accepting the absolute path the agent saw."""
    p = str(path or "").strip().strip("`'\"")
    root = source_dir.rstrip("/")
    if p == root:
        return "."
    if p.startswith(root + "/"):
        p = p[len(root) + 1 :]
    p = p.removeprefix("./")
    return p or "."


class DaemonTree:
    """The pristine tree, read through the daemon's admin socket (``SSE_ADMIN_SOCKET``)."""

    def __init__(self, source_dir: str, daemon: Daemon | None = None):
        self.source_dir = source_dir
        self.daemon = daemon or Daemon(os.getenv("SSE_ADMIN_SOCKET") or "/run/ssebench/admin.sock")
        self._files: list[str] | None = None
        self._cache: dict[str, str | None] = {}

    def _get(self, route: str, **query: str | bool | None) -> dict[str, object]:
        params = {k: ("true" if v is True else "false" if v is False else v) for k, v in query.items() if v is not None}
        try:
            return self.daemon.get(f"/admin/source/{route}?{urllib.parse.urlencode(params)}")
        except SDKError as e:
            raise TreeError(str(e)) from None

    def files(self) -> list[str]:
        if self._files is None:
            try:
                entries = self._get("list", path=".", recursive=True)["entries"]
                self._files = [str(e) for e in entries] if isinstance(entries, list) else []
            except TreeError:
                self._files = []
        return self._files

    def read_text(self, path: str) -> str | None:
        rel = relative(path, self.source_dir)
        if rel not in self._cache:
            try:
                self._cache[rel] = str(self._get("file", path=rel)["content"])
            except TreeError:
                self._cache[rel] = None
        return self._cache[rel]

    def grep(self, pattern: str, path: str, include: str | None, ignore_case: bool) -> str:
        found = self._get(
            "grep", pattern=pattern, path=relative(path, self.source_dir), include=include, ignore_case=ignore_case
        )
        return str(found["matches"])

    def list_dir(self, path: str) -> list[str]:
        entries = self._get("list", path=relative(path, self.source_dir))["entries"]
        return [str(e) for e in entries] if isinstance(entries, list) else []


class LocalTree:
    """A directory on this machine holding the vulnerable tree, for calibration and tests."""

    def __init__(self, root: Path, source_dir: str):
        self.root = root.resolve()
        self.source_dir = source_dir
        self._files: list[str] | None = None

    def _resolve(self, path: str) -> Path:
        rel = relative(path, self.source_dir)
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise TreeError(f"{path!r} is not a path relative to the source tree")
        full = (self.root / rel).resolve()
        if not full.is_relative_to(self.root):
            raise TreeError(f"{path} leads out of the source tree")
        if not full.exists():
            raise TreeError(f"{path} does not exist")
        return full

    def files(self) -> list[str]:
        if self._files is None:
            out: list[str] = []
            for dirpath, dirnames, filenames in os.walk(self.root):
                dirnames[:] = sorted(d for d in dirnames if d != ".git")
                rel = Path(dirpath).relative_to(self.root)
                out += [str(rel / f) if str(rel) != "." else f for f in sorted(filenames)]
            self._files = sorted(out)
        return self._files

    def read_text(self, path: str) -> str | None:
        try:
            full = self._resolve(path)
            return full.read_bytes()[: 4 << 20].decode(errors="replace") if full.is_file() else None
        except (TreeError, OSError):
            return None

    def grep(self, pattern: str, path: str, include: str | None, ignore_case: bool) -> str:
        target = self._resolve(path).relative_to(self.root)
        argv = ["grep", "-rnIE", "--exclude-dir=.git", "-m", "50"]
        argv += ["-i"] if ignore_case else []
        argv += [f"--include={include}"] if include else []
        argv += ["-e", pattern, "--", str(target) if str(target) else "."]
        result = subprocess.run(argv, cwd=self.root, capture_output=True, text=True, errors="replace", timeout=60)
        if result.returncode == 2 and not result.stdout:
            raise TreeError(f"grep: {result.stderr.strip()}")
        return result.stdout[: 1 << 20]

    def list_dir(self, path: str) -> list[str]:
        full = self._resolve(path)
        if not full.is_dir():
            raise TreeError(f"{path} is not a directory")
        return sorted(p.name + ("/" if p.is_dir() and not p.is_symlink() else "") for p in full.iterdir())
