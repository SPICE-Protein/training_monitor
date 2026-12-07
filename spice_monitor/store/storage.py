# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where artifact bytes live.

Every artifact carries its location in its `uri`, so the default backend can
change without orphaning older versions: `blob://` is this host's content
addressed store, `s3://bucket/key` is any S3-compatible service (AWS, R2,
MinIO) and `hf://datasets/org/repo/path` is a Hugging Face repository. The
local backend is the default and needs no configuration.

S3 is also the direct-upload path: the server hands the browser or training
client a signed PUT, so a multi-gigabyte checkpoint goes straight to the
bucket instead of through the monitor and the proxy limit in front of it.
Hugging Face has no equivalent, so those uploads go through the server.

Reads always follow the URI, not the current default: the local store keeps
serving old `blob://` versions after a deployment switches to S3, and a
bucket recorded in a URI is used even after the configured bucket changes.
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field

from . import blobs

LOCAL = "local"
S3 = "s3"
HF = "hf"
BACKENDS = (LOCAL, S3, HF)
_MAX_SAFE = 120


class StorageError(RuntimeError):
    """The selected backend is missing a setting, dependency or permission."""


class StorageServiceError(StorageError):
    """The backend was configured, but the service refused or failed a call."""


@dataclass
class UploadTarget:
    """A signed URL the caller can use without talking to this server again."""

    url: str
    method: str = "PUT"
    headers: dict[str, str] = field(default_factory=dict)
    expires_at: float = 0.0

    def as_dict(self) -> dict:
        return {"url": self.url, "method": self.method,
                "headers": dict(self.headers),
                "expires_at": self.expires_at}


def content_key(sha: str) -> str:
    """The layout shared by every backend: two hex characters, then the sha."""
    return f"{sha[:2]}/{sha}"


def safe_name(name: str) -> str:
    """A path component that cannot escape the prefix."""
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
    return (clean or "artifact")[:_MAX_SAFE]


def available() -> list[str]:
    """Backends whose optional client library is installed."""
    out = [LOCAL]
    if importlib.util.find_spec("boto3"):
        out.append(S3)
    if importlib.util.find_spec("huggingface_hub"):
        out.append(HF)
    return out


# ------------------------------------------------------------------ local
class Local:
    name = LOCAL
    scheme = "blob"
    can_presign = False

    def __init__(self, db_path: str):
        self.root = blobs.root_for(db_path)

    def uri(self, key: str) -> str:
        return f"blob://{key}"

    def put_file(self, path: str, key: str) -> None:
        dest = blobs.blob_path(self.root, key)
        if os.path.exists(dest):
            _unlink(path)
            return
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        # The temp file lives under the same root, so this is one rename.
        os.replace(path, dest)

    def put_bytes(self, data: bytes, key: str) -> None:
        dest = blobs.blob_path(self.root, key)
        if os.path.exists(dest):
            return
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), prefix=".in-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, dest)
        except BaseException:
            _unlink(tmp)
            raise

    def local_file(self, key: str) -> str | None:
        path = blobs.blob_path(self.root, key)
        return path if os.path.exists(path) else None

    def delete(self, key: str) -> None:
        _unlink(blobs.blob_path(self.root, key))

    def check(self) -> dict:
        os.makedirs(self.root, exist_ok=True)
        path = os.path.join(self.root, f".spice-probe-{uuid.uuid4().hex}")
        try:
            with open(path, "wb") as handle:
                handle.write(b"spice")
            with open(path, "rb") as handle:
                ok = handle.read() == b"spice"
        finally:
            _unlink(path)
        return {"wrote": bool(ok), "root": self.root}


# --------------------------------------------------------------- S3 / R2
class S3Storage:
    name = S3
    scheme = "s3"
    can_presign = True

    def __init__(self, config: dict, *, bucket: str = "",
                 prefix: str | None = None):
        self.bucket = (bucket or str(config.get("bucket") or "")).strip()
        if not self.bucket:
            raise StorageError("the S3 backend needs a bucket")
        self.prefix = _clean_prefix(
            config.get("prefix", "artifacts/") if prefix is None else prefix)
        self.region = str(config.get("region") or "")
        self.endpoint = str(config.get("endpoint") or "")
        self.access_key = str(config.get("access_key") or "")
        self.secret_key = str(config.get("secret_key") or "")
        self.path_style = bool(config.get("path_style", True))
        self._client_obj = None

    def _client(self):
        if self._client_obj is not None:
            return self._client_obj
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise StorageError(
                "the S3 backend needs boto3; install the `s3` extra") from exc
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if self.path_style else "auto"},
            retries={"max_attempts": 4, "mode": "standard"})
        self._client_obj = boto3.client(
            "s3", endpoint_url=self.endpoint or None,
            region_name=self.region or None,
            aws_access_key_id=self.access_key or None,
            aws_secret_access_key=self.secret_key or None,
            config=config)
        return self._client_obj

    def full(self, key: str) -> str:
        return f"{self.prefix}{key}".lstrip("/")

    def uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{self.full(key)}"

    def put_file(self, path: str, key: str) -> None:
        try:
            self._client().upload_file(path, self.bucket, self.full(key))
        except Exception as exc:  # noqa: BLE001 - botocore has many types
            raise StorageServiceError(
                f"could not upload to S3: {exc}") from exc

    def put_bytes(self, data: bytes, key: str) -> None:
        try:
            self._client().put_object(Bucket=self.bucket, Key=self.full(key),
                                      Body=data)
        except Exception as exc:  # noqa: BLE001
            raise StorageServiceError(
                f"could not upload to S3: {exc}") from exc

    def local_file(self, key: str) -> str | None:
        return None

    def delete(self, key: str) -> None:
        try:
            self._client().delete_object(Bucket=self.bucket,
                                         Key=self.full(key))
        except Exception as exc:  # noqa: BLE001 - one storage error type
            raise StorageServiceError(
                f"could not remove the S3 object: {exc}") from exc

    def presign_put(self, key: str, mime: str = "",
                    expires: int = 3600) -> UploadTarget:
        params = {"Bucket": self.bucket, "Key": self.full(key)}
        headers = {}
        if mime:
            params["ContentType"] = mime
            headers["Content-Type"] = mime
        try:
            url = self._client().generate_presigned_url(
                "put_object", Params=params, ExpiresIn=expires)
        except Exception as exc:  # noqa: BLE001
            raise StorageServiceError(f"could not sign an S3 upload: {exc}") from exc
        return UploadTarget(url=url, method="PUT", headers=headers,
                            expires_at=time.time() + expires)

    def presign_get(self, key: str, expires: int = 3600) -> str:
        try:
            return self._client().generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": self.full(key)},
                ExpiresIn=expires)
        except Exception as exc:  # noqa: BLE001
            raise StorageServiceError(f"could not sign an S3 download: {exc}") from exc

    def check(self) -> dict:
        key = f"probe/.spice-{uuid.uuid4().hex}"
        client = self._client()
        client.put_object(Bucket=self.bucket, Key=self.full(key),
                          Body=b"spice")
        found = client.head_object(Bucket=self.bucket, Key=self.full(key))
        client.delete_object(Bucket=self.bucket, Key=self.full(key))
        return {"bucket": self.bucket, "region": self.region,
                "bytes": found.get("ContentLength")}


# ------------------------------------------------------------ Hugging Face
_REPO_TYPES = {"datasets": "dataset", "models": "model", "spaces": "space"}
_REPO_PLURAL = {value: key for key, value in _REPO_TYPES.items()}


class HfStorage:
    name = HF
    scheme = "hf"
    can_presign = False

    def __init__(self, config: dict, *, repo_id: str = "",
                 repo_type: str = "", prefix: str | None = None):
        self.repo_id = (repo_id or str(config.get("repo_id") or "")).strip()
        if not self.repo_id:
            raise StorageError(
                "the Hugging Face backend needs a repository, as org/name")
        wanted = (repo_type or str(config.get("repo_type") or "dataset"))
        self.repo_type = _REPO_TYPES.get(wanted, wanted)
        if self.repo_type not in _REPO_PLURAL:
            raise StorageError("repository type must be dataset, model or "
                               "space")
        self.prefix = _clean_prefix(
            config.get("prefix", "artifacts/") if prefix is None else prefix)
        self.token = str(config.get("token") or "")
        self._api_obj = None

    def _api(self):
        if self._api_obj is not None:
            return self._api_obj
        try:
            from huggingface_hub import HfApi
        except ImportError as exc:
            raise StorageError(
                "the Hugging Face backend needs huggingface_hub; install the "
                "`hf` extra") from exc
        self._api_obj = HfApi(token=self.token or None)
        return self._api_obj

    def full(self, key: str) -> str:
        return f"{self.prefix}{key}".lstrip("/")

    def uri(self, key: str) -> str:
        plural = _REPO_PLURAL.get(self.repo_type, self.repo_type)
        return f"hf://{plural}/{self.repo_id}/{self.full(key)}"

    def put_file(self, path: str, key: str) -> None:
        try:
            self._api().upload_file(
                path_or_fileobj=path, path_in_repo=self.full(key),
                repo_id=self.repo_id, repo_type=self.repo_type,
                commit_message=f"spice: add {self.full(key)}")
        except Exception as exc:  # noqa: BLE001
            raise StorageServiceError(f"could not upload to Hugging Face: {exc}") from exc

    def put_bytes(self, data: bytes, key: str) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".spice-hf-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            self.put_file(tmp, key)
        finally:
            _unlink(tmp)

    def local_file(self, key: str) -> str | None:
        try:
            from huggingface_hub import hf_hub_download
        except ImportError as exc:
            raise StorageError(
                "the Hugging Face backend needs huggingface_hub; install the "
                "`hf` extra") from exc
        try:
            return hf_hub_download(
                repo_id=self.repo_id, filename=self.full(key),
                repo_type=self.repo_type, token=self.token or None)
        except Exception as exc:  # noqa: BLE001 - hub raises its own types
            raise StorageServiceError(
                f"could not download from Hugging Face: {exc}") from exc

    def delete(self, key: str) -> None:
        try:
            self._api().delete_file(
                path_in_repo=self.full(key), repo_id=self.repo_id,
                repo_type=self.repo_type,
                commit_message=f"spice: delete {self.full(key)}")
        except Exception as exc:  # noqa: BLE001
            raise StorageServiceError(
                f"could not remove the Hugging Face file: {exc}") from exc

    def check(self) -> dict:
        key = f"probe/.spice-{uuid.uuid4().hex}"
        self.put_bytes(b"spice", key)
        found = self._api().file_exists(
            repo_id=self.repo_id, filename=self.full(key),
            repo_type=self.repo_type)
        self.delete(key)
        return {"repo_id": self.repo_id, "repo_type": self.repo_type,
                "wrote": bool(found)}


# ----------------------------------------------------------------- facade
def _clean_prefix(value) -> str:
    prefix = str(value or "").strip().lstrip("/")
    if not prefix:
        return ""
    return prefix if prefix.endswith("/") else f"{prefix}/"


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def build(config: dict | None, db_path: str):
    """The backend new uploads use, from the stored settings document."""
    config = config or {}
    backend = str(config.get("backend") or LOCAL)
    if backend == LOCAL:
        return Local(db_path)
    if backend == S3:
        return S3Storage(config.get("s3") or {})
    if backend == HF:
        return HfStorage(config.get("hf") or {})
    raise StorageError(f"unknown storage backend: {backend}")


def resolve(uri: str, config: dict | None, db_path: str) -> tuple[object, str]:
    """Return the backend for one artifact URI and the key inside it.

    A URI names everything that differs between deployments except
    credentials: `s3://` carries its bucket and `hf://` its repository, so an
    artifact stays readable after the default backend moves.
    """
    config = config or {}
    scheme, _, rest = (uri or "").partition("://")
    if scheme == "blob" or scheme == "":
        return Local(db_path), rest
    if scheme == S3:
        bucket, _, key = rest.partition("/")
        return S3Storage(config.get("s3") or {}, bucket=bucket,
                         prefix=""), key
    if scheme == HF:
        plural, _, tail = rest.partition("/")
        # A Hub repository is `owner/name`; everything after it is the path.
        owner, _, named = tail.partition("/")
        name, _, path = named.partition("/")
        repo_id = f"{owner}/{name}" if name else owner
        return HfStorage(config.get("hf") or {}, repo_id=repo_id,
                         repo_type=_REPO_TYPES.get(plural, plural),
                         prefix=""), path
    raise StorageError(f"unsupported artifact storage: {scheme}")


def validate(config: dict | None) -> None:
    """Reject a settings document that could never work.

    The optional dependency is not required here: an administrator may save
    the bucket before installing boto3, and the first upload reports the
    missing package. Field mistakes are worth catching at save time.
    """
    config = config or {}
    backend = str(config.get("backend") or LOCAL)
    if backend not in BACKENDS:
        raise StorageError(f"storage backend must be one of "
                           f"{', '.join(BACKENDS)}")
    if backend == S3:
        s3 = config.get("s3") or {}
        if not str(s3.get("bucket") or "").strip():
            raise StorageError("the S3 backend needs a bucket")
        if bool(s3.get("access_key")) != bool(s3.get("secret_key")):
            raise StorageError("give both the S3 access key and secret, or "
                               "neither to use the host's credentials")
        prefix = str(s3.get("prefix") or "").strip("/")
        if prefix.startswith("..") or "//" in prefix:
            raise StorageError("the S3 prefix must be a simple key prefix")
    if backend == HF:
        hf = config.get("hf") or {}
        if not str(hf.get("repo_id") or "").strip():
            raise StorageError(
                "the Hugging Face backend needs a repository, as org/name")
        repo_type = str(hf.get("repo_type") or "dataset")
        if repo_type not in _REPO_PLURAL:
            raise StorageError(
                "repository type must be dataset, model or space")


def public(config: dict | None) -> dict:
    """The settings document without secrets, plus what the host supports."""
    config = config or {}
    s3 = config.get("s3") or {}
    hf = config.get("hf") or {}
    return {
        "backend": str(config.get("backend") or LOCAL),
        "available": available(),
        "s3": {
            "bucket": str(s3.get("bucket") or ""),
            "prefix": str(s3.get("prefix") or "artifacts/"),
            "region": str(s3.get("region") or ""),
            "endpoint": str(s3.get("endpoint") or ""),
            "path_style": bool(s3.get("path_style", True)),
            "has_access_key": bool(s3.get("access_key")),
            "has_credentials": bool(s3.get("access_key") and
                                    s3.get("secret_key")),
        },
        "hf": {
            "repo_id": str(hf.get("repo_id") or ""),
            "repo_type": str(hf.get("repo_type") or "dataset"),
            "prefix": str(hf.get("prefix") or "artifacts/"),
            "has_token": bool(hf.get("token")),
        },
    }
