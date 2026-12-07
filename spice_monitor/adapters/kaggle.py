# SPDX-License-Identifier: AGPL-3.0-or-later

"""Kaggle kernels and datasets.

Uses the official `kaggle` package when it is importable and falls back to the
CLI with the same method names, because the two disagree about a few details:
the CLI prints status words, the API returns an object, and dataset uploads
must go through a proxy while API calls must not.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone

from .base import AdapterError, JobSpec, normalize_status

_PROXY_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy",
               "ALL_PROXY", "all_proxy")


def _cli_env(proxy: str, use_proxy: bool) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _PROXY_KEYS}
    if use_proxy and proxy:
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            env[key] = proxy
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
    return env


class KaggleAdapter:
    name = "kaggle"
    capabilities = frozenset({"push", "status", "output", "logs", "state"})

    def __init__(self, kernel_id: str, kernel_dir: str = "",
                 state_dataset: str = "", proxy: str = "",
                 kaggle_bin: str | None = None, config_dir: str = "",
                 home: str = "", username: str = ""):
        self.kernel_id = kernel_id
        self.kernel_dir = kernel_dir
        self.state_dataset = state_dataset
        self.proxy = proxy
        # A managed account points both HOME and KAGGLE_CONFIG_DIR at its
        # own directory. The newer Kaggle package reads
        # `~/.kaggle/credentials.json` through HOME and ignores
        # KAGGLE_CONFIG_DIR for OAuth, so one of the two is not enough.
        self.config_dir = config_dir
        self.home = home
        self.username = username
        self.kaggle_bin = (kaggle_bin or os.environ.get("KAGGLE_BIN")
                           or shutil.which("kaggle")
                           or os.path.expanduser("~/kvenv/bin/kaggle"))
        self._api = None

    # ---------------------------------------------------------- plumbing
    def _env(self, proxy: bool) -> dict:
        env = _cli_env(self.proxy, proxy)
        if self.config_dir:
            env["KAGGLE_CONFIG_DIR"] = self.config_dir
        if self.home:
            env["HOME"] = self.home
        # `get_access_token_from_env` in kagglesdk looks at the variable or
        # at ~/.kaggle/access_token, never at KAGGLE_CONFIG_DIR. Passing the
        # value explicitly is what makes a token account work for the CLI.
        token_path = os.path.join(self.config_dir, "access_token") \
            if self.config_dir else ""
        if token_path and os.path.isfile(token_path):
            try:
                with open(token_path, encoding="utf-8") as stream:
                    token = stream.read().strip()
            except OSError:
                token = ""
            if token:
                env["KAGGLE_API_TOKEN"] = token
        return env

    def _cli(self, *args: str, check: bool = True, proxy: bool = False):
        if not self.kaggle_bin or not os.path.exists(self.kaggle_bin):
            raise AdapterError("kaggle CLI not found; set KAGGLE_BIN")
        proc = subprocess.run(
            [self.kaggle_bin, *args], text=True, capture_output=True,
            env=self._env(proxy))
        if check and proc.returncode != 0:
            raise AdapterError(
                f"kaggle {' '.join(args)} failed: "
                f"{(proc.stdout + proc.stderr).strip()[:800]}")
        return proc

    def _python_api(self):
        if self._api is not None:
            return self._api
        try:
            from kaggle.api.kaggle_api_extended import KaggleApi
        except Exception as exc:  # noqa: BLE001 - fall back to the CLI
            raise AdapterError("kaggle package is not installed") from exc
        api = KaggleApi()
        if self.config_dir:
            # `authenticate()` would read ~/.kaggle, which is the server's
            # login, not this account's. Fill the instance's values instead
            # of changing HOME for the whole process.
            from ..compute import kaggle as login
            try:
                values = login.adapter_config(self.config_dir, self.username)
            except (OSError, ValueError) as exc:
                raise AdapterError(
                    f"could not load the Kaggle account: {exc}") from exc
            api.config_values = {**getattr(api, "config_values", {}), **values}
            api._authenticated = True
        else:
            api.authenticate()
        self._api = api
        return api

    def probe(self) -> dict:
        out = {"kernel": self.kernel_id, "cli": bool(
            self.kaggle_bin and os.path.exists(self.kaggle_bin))}
        try:
            self._python_api()
            out["python_api"] = True
        except AdapterError:
            out["python_api"] = False
        return out

    # -------------------------------------------------------------- kernels
    def push(self, spec: JobSpec) -> str:
        folder = spec.extra.get("kernel_dir") or self.kernel_dir
        if not folder:
            raise AdapterError("kaggle adapter needs kernel_dir")
        try:
            self._python_api().kernels_push(folder)
        except Exception:  # noqa: BLE001 - CLI is the fallback path
            self._cli("kernels", "push", "-p", folder)
        return self.kernel_id

    def status(self, external_id: str = "") -> str:
        kernel = external_id or self.kernel_id
        try:
            res = self._python_api().kernels_status(kernel)
            raw = str(getattr(res, "status", res))
        except Exception:  # noqa: BLE001
            proc = self._cli("kernels", "status", kernel, check=False)
            raw = (proc.stdout or "") + (proc.stderr or "")
        return normalize_status(raw)

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        kernel = external_id or self.kernel_id
        os.makedirs(dest, exist_ok=True)
        try:
            self._python_api().kernels_output(kernel, dest, file_pattern=pattern)
        except Exception:  # noqa: BLE001
            proc = self._cli("kernels", "output", kernel, "-p", dest,
                             "--file-pattern", pattern, check=False)
            if proc.returncode != 0:
                raise AdapterError(
                    f"kaggle output failed: {(proc.stdout + proc.stderr)[:500]}")
        return sorted(glob.glob(os.path.join(dest, "**", "*"), recursive=True))

    def logs(self, external_id: str = "") -> str:
        kernel = external_id or self.kernel_id
        try:
            res = self._python_api().kernels_logs(kernel, quiet=True)
            if isinstance(res, str):
                return res
            if isinstance(res, tuple) and res:
                return str(res[0])
        except Exception:  # noqa: BLE001
            proc = self._cli("kernels", "logs", kernel, check=False)
            return (proc.stdout or "") + (proc.stderr or "")
        return ""

    def cancel(self, external_id: str = "") -> None:
        raise AdapterError("the Kaggle API has no cancel endpoint")

    # ------------------------------------------------------------- datasets
    def create_state(self, pkg_dir: str) -> str:
        self._cli("datasets", "create", "-p", pkg_dir, proxy=True)
        return self.state_dataset

    def version_state(self, pkg_dir: str, message: str) -> None:
        """Upload a new version and wait until the listing shows it.

        Kaggle reports a dataset as ready for the previous version while the
        upload is still processing, and the version number from the status
        endpoint can lag by one. A marker file rewritten by every version has
        a reliable creation date; wait for that instead.
        """
        started = time.time()
        try:
            self._python_api().dataset_create_version(
                self.state_dataset, pkg_dir, version_notes=message,
                quiet=True, delete_old_versions=True)
        except Exception:  # noqa: BLE001 - CLI is the fallback path
            # This includes AdapterError from a host without the `kaggle`
            # package: the CLI is authenticated on its own and is the normal
            # path there, so a missing package must not fail the job.
            self._cli("datasets", "version", "-p", pkg_dir, "-m", message,
                      "-d", proxy=True)
        self.wait_state_visible(started)

    def dataset_files(self, dataset_id: str = "") -> list[dict]:
        dataset = dataset_id or self.state_dataset
        try:
            rows = self._python_api().dataset_list_files(dataset)
            out = []
            for item in rows:
                name = getattr(item, "name", None) or (
                    item.get("name") if isinstance(item, dict) else "")
                created = getattr(item, "creationDate", None) or (
                    item.get("creationDate") if isinstance(item, dict) else "")
                out.append({"name": name, "created": str(created or "")})
            return out
        except Exception:  # noqa: BLE001
            proc = self._cli("datasets", "files", dataset, "--format", "csv",
                             "--page-size", "200", check=False)
            out = []
            for line in (proc.stdout or "").splitlines():
                line = line.strip()
                if not line or line.startswith("name,"):
                    continue
                parts = line.split(",", 2)
                if len(parts) == 3:
                    out.append({"name": parts[0], "created": parts[2]})
            return out

    def wait_state_visible(self, started: float, timeout_s: int = 1800) -> None:
        end = time.time() + timeout_s
        while time.time() < end:
            for item in self.dataset_files():
                name = item["name"].rsplit("/", 1)[-1]
                if name not in ("latest.json", "job.json"):
                    continue
                try:
                    ts = datetime.fromisoformat(
                        item["created"]).replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    continue
                if ts >= started - 120:
                    time.sleep(20)
                    return
            time.sleep(20)
        raise AdapterError(
            f"state dataset did not become visible within {timeout_s}s")