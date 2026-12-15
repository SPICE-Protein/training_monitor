# SPDX-License-Identifier: AGPL-3.0-or-later

"""Request bodies shared by the v1 routes."""
from __future__ import annotations

from pydantic import BaseModel, Field


# ------------------------------------------------------------------ models
class LoginIn(BaseModel):
    email: str
    password: str


class RegisterIn(BaseModel):
    code: str
    email: str
    name: str = ""
    password: str


class InviteIn(BaseModel):
    email: str | None = None
    note: str = ""
    ttl_days: int | None = 7


class ProfileIn(BaseModel):
    name: str | None = None
    email: str | None = None
    current_password: str | None = None
    new_password: str | None = None


class TokenIn(BaseModel):
    name: str = ""
    scopes: list[str] = Field(default_factory=lambda: ["read"])
    project_id: str | None = None
    ttl_days: int | None = None


class OrgIn(BaseModel):
    slug: str
    name: str


class OrgPatch(BaseModel):
    name: str | None = None


class MemberIn(BaseModel):
    email: str
    role: str = "member"


class ProjectIn(BaseModel):
    org_id: str
    slug: str
    name: str
    description: str = ""
    kind: str = "generic"
    config: dict = Field(default_factory=dict)


class JudgeIn(BaseModel):
    span_id: str = ""


class EvalSetIn(BaseModel):
    name: str
    description: str = ""
    items: list[dict] = Field(default_factory=list)


class EvalRunIn(BaseModel):
    limit: int = 50
    threshold: float | None = None


class ProjectPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    config: dict | None = None
    archived: bool | None = None


class AdapterUploadIn(BaseModel):
    filename: str
    source: str


class SshTestIn(BaseModel):
    host: str


class SshImportIn(BaseModel):
    private_key: str
    public_key: str = ""


class SshExchangeIn(BaseModel):
    host: str
    identity: str = ""
    password: str = ""
    remote_path: str = "~/.ssh/id_ed25519"


class SmtpIn(BaseModel):
    host: str = ""
    port: int = 587
    security: str = "starttls"
    user: str = ""
    sender: str = ""
    # None keeps the saved password, "" clears it.
    password: str | None = None


class SmtpTestIn(BaseModel):
    to: str


class ComputeAccountIn(BaseModel):
    provider: str
    label: str = ""
    credentials: str = ""
    # `auto` detects a KGAT_ token, kaggle.json or a saved OAuth bundle.
    kind: str = "auto"
    # Colab refuses user credentials without a Google Cloud quota project.
    quota_project: str = ""
    is_default: bool = False
    check: bool = True


class ComputeAccountPatch(BaseModel):
    label: str | None = None
    is_default: bool | None = None


class ComputeLoginStart(BaseModel):
    quota_project: str = ""


class ComputeLoginFinish(BaseModel):
    code: str = ""
    label: str = ""
    quota_project: str = ""
    is_default: bool = False


class TaskIn(BaseModel):
    title: str
    body: str = ""
    status: str = "backlog"
    priority: int = 2
    assignee_id: str | None = None
    run_id: str | None = None


class TaskPatch(BaseModel):
    title: str | None = None
    body: str | None = None
    status: str | None = None
    priority: int | None = None
    assignee_id: str | None = None
    run_id: str | None = None
    position: float | None = None


class RunIn(BaseModel):
    key: str
    name: str | None = None
    # None keeps the config a previous session recorded; an explicit dict
    # replaces it. A client that registers a run before it has hyperparameters
    # must not wipe the ones the harvest or an earlier attempt wrote.
    config: dict | None = None
    state: str = "running"
    # None keeps saved tags, so a heartbeat-style re-registration does not
    # clear the labels a person set. An empty list clears them.
    tags: list[str] | None = None


class Point(BaseModel):
    key: str
    step: float
    value: float | None = None
    attempt: int | None = None
    wall: float | None = None
    # Client-assigned, unique per persisted point. A retried batch reuses its
    # ids, which is how ingest stays idempotent when a response is lost.
    id: str = ""


class MetricsIn(BaseModel):
    points: list[Point]


class HeartbeatIn(BaseModel):
    run: str
    data: dict = Field(default_factory=dict)
    state: str | None = None


class ProgressIn(BaseModel):
    run: str
    name: str
    current: float = 0.0
    total: float | None = None
    label: str = ""
    unit: str = ""
    status: str = "running"
    detail: str = ""
    ts: float | None = None


class SessionBeatIn(BaseModel):
    """Progress a running session posts before its output can be collected.

    A remote kernel exposes nothing until it ends, so a training loop sends
    one small JSON per step. `target`/`step`/`max_steps`/`metrics` are the
    generic shape; `tag`/`ep`/`max_episodes` and the named metric fields are
    the older SPICE payload and still map onto the same run.
    """

    tag: str = ""
    target: str = ""
    ep: int = 0
    step: int = 0
    max_episodes: int = 0
    max_steps: int = 0
    metrics: dict[str, float] = Field(default_factory=dict)
    q_mean: float | None = None
    q_site_mean: float | None = None
    fit_best: float | None = None
    fit_mean: float | None = None
    n_survivors: int | None = None
    steps_mean: float | None = None
    env: list[float | None] | None = None
    site_gate: bool | None = None
    ts: float | None = None


class IngestIn(BaseModel):
    run: str
    points: list[Point]


class LogLineIn(BaseModel):
    seq: int = 0
    ts: float | None = None
    stream: str = "stdout"
    level: str = "INFO"
    msg: str = ""


class LogIngestIn(BaseModel):
    run: str
    lines: list[LogLineIn] = Field(default_factory=list)


class RefillPatchIn(BaseModel):
    enabled: bool | None = None
    targets: list[str] | None = None
    max_steps: int | None = None
    max_hours: float | None = None


class ShareIn(BaseModel):
    email: str


class FlowIn(BaseModel):
    name: str
    doc: dict


class LayoutIn(BaseModel):
    doc: dict


class DryRunIn(BaseModel):
    ctx: dict = Field(default_factory=dict)


class JobIn(BaseModel):
    spec: dict
    flow_id: str | None = None


class PlacementIn(BaseModel):
    need: list[str] = Field(default_factory=list)
    hours: float = 0.0
    budget: float | None = None


class PolicyIn(BaseModel):
    failures: int = 0


class ActionIn(BaseModel):
    action: str


class NotifyIn(BaseModel):
    # Kept so older clients still post a body; channels are server-wide now.
    target: str = ""
    text: str = ""


class ImportIn(BaseModel):
    run: str
    path: str


class MlflowIn(BaseModel):
    path: str
    prefix: str = ""


class FileFolderIn(BaseModel):
    path: str = ""
    name: str


class FileRenameIn(BaseModel):
    path: str
    name: str


class FileSourceIn(BaseModel):
    path: str = ""
    type: str = "event-dir"


class FileImportIn(BaseModel):
    path: str
    importer: str = "tensorboard"
    run: str = ""
    prefix: str = ""


class ArtifactIn(BaseModel):
    name: str
    kind: str = "file"
    uri: str = ""
    sha256: str | None = None
    size: int | None = None
    meta: dict = Field(default_factory=dict)
    version: int | None = None
    run: str = ""
    role: str = "output"


class GitSyncIn(BaseModel):
    url: str
    branch: str = ""
    directory: str = ""


class ArtifactPromoteIn(BaseModel):
    stage: str
    note: str = ""
    metric: str = ""
    minimum: float | None = None
    maximum: float | None = None
    eval_run: str = ""
    min_score: float | None = None


class ArtifactLinkIn(BaseModel):
    run: str
    role: str = "output"


class ArtifactPresignIn(BaseModel):
    filename: str = ""
    mime: str = ""


class ArtifactUploadStartIn(BaseModel):
    filename: str = ""
    mime: str = ""
    size: int | None = None


class StorageS3In(BaseModel):
    bucket: str = ""
    prefix: str = "artifacts/"
    region: str = ""
    endpoint: str = ""
    access_key: str = ""
    # None keeps the stored secret; an empty string clears it.
    secret_key: str | None = None
    path_style: bool = True


class StorageHfIn(BaseModel):
    repo_id: str = ""
    repo_type: str = "dataset"
    prefix: str = "artifacts/"
    token: str | None = None


class StorageIn(BaseModel):
    backend: str = "local"
    s3: StorageS3In = Field(default_factory=StorageS3In)
    hf: StorageHfIn = Field(default_factory=StorageHfIn)


class ReportIn(BaseModel):
    name: str = "report"
    title: str = ""
    doc: dict = Field(default_factory=dict)


class PublishIn(BaseModel):
    expires_days: float | None = None


class DatasetIn(BaseModel):
    name: str
    description: str = ""


class DatasetVersionIn(BaseModel):
    manifest: list[dict] = Field(default_factory=list)
    note: str = ""
    external_uri: str = ""
    stats: dict = Field(default_factory=dict)
    total_files: int | None = None
    total_bytes: int | None = None


class SweepIn(BaseModel):
    name: str
    method: str = "grid"
    params: dict = Field(default_factory=dict)
    budget: int | None = None
    seed: int = 0
    command: str = ""
    # A metric name, or {"metric": "val_loss", "goal": "min"}. Required by
    # the built-in bayes method, which reads it from finished trials' runs.
    objective: str | dict | None = None
    # {"patience": 5, "min_delta": 0, "target": 0.9}: cancel pending trials
    # once the best objective stalls or reaches the target.
    early_stop: dict | None = None
    # {"min_trials": 2, "min_delta": 0}: cancel a running trial whose live
    # objective trails the median of finished trials by more than min_delta.
    pruning: dict | None = None
    # {"factor": 3, "rounds": 3, "start_resource": 5, "scale": 3}: successive
    # halving; each round promotes the best third to a larger budget.
    halving: dict | None = None


class ClaimIn(BaseModel):
    worker: str = ""


class SweepTrialIn(BaseModel):
    state: str
    run: str = ""
    job: str = ""
    note: str | None = None


class SweepLaunchIn(BaseModel):
    spec: dict = Field(default_factory=dict)
    flow_id: str | None = None


class LlmIngestIn(BaseModel):
    spans: list[dict]
    run: str = ""


class LlmScoreIn(BaseModel):
    score: float
    span_id: str = ""
    comment: str = ""


