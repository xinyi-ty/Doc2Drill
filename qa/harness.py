"""Isolated QA runtime harness for launching backend/mock servers without touching prod DB."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Self

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
PROD_DB_PATH = (PROJECT_ROOT / "backend" / "data" / "doc2drill.db").resolve()


def find_free_port() -> int:
    """Bind an ephemeral TCP port on localhost and return its port number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def resolve_backend_python() -> str:
    """Return the backend virtualenv Python executable when available."""
    venv_py = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


class IsolatedBackendProcess:
    """Manage an isolated uvicorn backend process bound to a temporary SQLite DB."""

    def __init__(
        self,
        *,
        llm_base_url: str,
        llm_api_key: str = "sk-qa-dummy",
        llm_model: str = "qa-mock-model",
        db_path: Path | None = None,
        port: int | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self._owns_temp_dir = db_path is None
        self.temp_dir = Path(tempfile.mkdtemp(prefix="doc2drill_qa_")) if db_path is None else db_path.parent
        self.db_path = (self.temp_dir / "qa_isolated.db") if db_path is None else db_path
        if self.db_path.resolve() == PROD_DB_PATH:
            raise RuntimeError("QA harness refuses to run against production doc2drill.db")

        self.port = port or find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.llm_base_url = llm_base_url
        self.llm_api_key = llm_api_key
        self.llm_model = llm_model
        self.extra_env = extra_env or {}
        self.proc: subprocess.Popen[str] | None = None
        self.log_path = self.temp_dir / "uvicorn.log"
        self._log_fh = None

    def start(self, timeout_sec: float = 20.0) -> None:
        """Start uvicorn against the isolated DB and wait until /api/health responds."""
        env = os.environ.copy()
        env.update(
            {
                "DOC2DRILL_SQLITE_PATH": str(self.db_path),
                "LLM_BASE_URL": self.llm_base_url,
                "LLM_API_KEY": self.llm_api_key,
                "LLM_DEFAULT_MODEL": self.llm_model,
                "LLM_AGENT1_MODEL": self.llm_model,
                "LLM_AGENT2_MODEL": self.llm_model,
                "LLM_AGENT3_MODEL": self.llm_model,
                "PYTHONUNBUFFERED": "1",
            }
        )
        env.update(self.extra_env)

        bootstrap = (
            "from pathlib import Path; "
            "import os, uvicorn; "
            "from src.core.database import set_db_path; "
            "set_db_path(Path(os.environ['QA_ISOLATED_DB_PATH'])); "
            f"uvicorn.run('src.main:app', host='127.0.0.1', port={self.port})"
        )
        env["QA_ISOLATED_DB_PATH"] = str(self.db_path)
        cmd = [
            resolve_backend_python(),
            "-c",
            bootstrap,
        ]
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_fh = self.log_path.open("w", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=self._log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        deadline = time.monotonic() + timeout_sec
        with httpx.Client(timeout=2.0, trust_env=False) as client:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    out = self.log_path.read_text(encoding="utf-8", errors="replace")
                    raise RuntimeError(f"Backend exited early ({self.proc.returncode}):\n{out}")
                try:
                    resp = client.get(f"{self.base_url}/api/health")
                    if resp.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
        self.kill()
        raise TimeoutError(f"Backend failed to become healthy within {timeout_sec}s")

    def kill(self) -> None:
        """Forcefully kill the backend process (for crash/resume chaos tests)."""
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None
        if self._log_fh is not None:
            self._log_fh.close()
            self._log_fh = None

    def stop(self) -> None:
        """Gracefully terminate the backend process."""
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None
        if self._log_fh is not None:
            self._log_fh.close()
            self._log_fh = None

    def cleanup(self) -> None:
        """Stop process and remove owned temporary SQLite directory."""
        self.stop()
        if self._owns_temp_dir and self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.cleanup()
