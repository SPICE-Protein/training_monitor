<p align="center">
  <img src="frontend/static/favicon.svg" width="64" alt="SPICE Training Monitor">
</p>

<h1 align="center">SPICE Training Monitor</h1>

<p align="center">
  <strong>Self-hosted experiment tracking and experiment-level control for labs with scattered compute.</strong>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/GUIDE.md">Guide</a> ·
  <a href="docs/API.md">API</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="#license">License</a>
</p>

<p align="center">
  <a href="LICENSE"><img alt="AGPL-3.0-or-later" src="https://img.shields.io/badge/license-AGPL--3.0--or--later-38e0a6"></a>
  <a href="pyproject.toml"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB"></a>
  <img alt="SQLite" src="https://img.shields.io/badge/storage-SQLite-003B57">
</p>

![SPICE Training Monitor dashboard](docs/assets/dashboard.png)

SPICE Training Monitor (STM) is a single-process, self-hosted control plane for training runs. Point it at a TensorBoard or VisualDL logdir, or a directory of CSVs, and it starts tracking without an SDK or a code change. When a run ends, it can place the next session on Kaggle, a local process or Slurm, decide what to run from a flow or run DAG, and keep the lab's projects, members, alerts and board in the same place.

One run can be a language-model fine-tune, a diffusion job, a protein design lineage or a physics sweep. A project profile decides the source, session driver, default flows and dashboard it starts with; `generic` works with any trainer, and a SPICE post-train preset ships built in.

> [!NOTE]
> STM is pre-1.0. The feature set below is implemented in the current tree, but the HTTP API and database schema may still change between minor releases.

## Why this exists

Start with the files a trainer already writes: TensorBoard events, VisualDL records, CSVs, a `run.json`. STM reads them in place, then keeps going into execution.

- **Zero-code ingestion.** TensorBoard event files, VisualDL records and CSV directories are read in place. The training process needs no package, no token and no network call.
- **One process, one file.** FastAPI, the watchers, the executor and the schedulers run in one process over SQLite in WAL mode. Media and artifacts are content-addressed files beside the database by default; artifact uploads can move to an S3-compatible bucket or a Hugging Face repository. There is no Postgres, Redis or queue to operate.
- **Tracking continues into execution.** A project can place and run its next session on Kaggle, a workstation or Slurm, then choose the next step from the session's output.
- **Built for a lab.** Organisations, projects, run-level shares, OIDC, SCIM, audit, alerts and a project board are in the same build.
- **Open formats, open source.** TensorBoard, VisualDL, MLflow, W&B and SwanLab imports, a documented HTTP API and MCP tools. AGPL-3.0-or-later, with a commercial license for closed deployments.

## What you get

| Area | Capabilities |
| --- | --- |
| **Track** | CSV-directory watcher, TensorBoard event watcher, VisualDL log watcher, stdlib client, Lightning/HuggingFace/Keras/Paddle callbacks, TensorBoard/VisualDL/MLflow/W&B/SwanLab imports |
| **Visualize** | Per-project panels for lines, scatter, histograms, 3D metric clouds, heatmaps, tables, log tails, images, audio, video, HTML, 3D meshes and molecular structures; the same layout can run as a wall display |
| **Compare and share** | Multi-run compare with smoothing, log scale, zoom, baseline and URL state; reports with frozen snapshots, public links and standalone HTML export; run-level read grants |
| **Execute** | Kaggle, Google Colab, local and Slurm adapters, managed multi-account Kaggle and Colab logins, administrator-uploaded adapters, placement by cost/capacity/queue/budget, unattended refill, heartbeat/NaN/divergence health checks with optional auto-cancel |
| **Progress** | Flows after `session.done`, `session.failed`, `run.finished` or a health finding; run DAGs over run/session/eval/state nodes; grid, random and Bayesian sweeps with early stop, live pruning, successive halving and Optuna/Ray/external suggesters |
| **Govern** | Organisation and project roles, scoped API tokens, OIDC, SCIM 2.0, audit trail, alerts to webhook/email/Slack/Discord/Teams/Telegram/ntfy/Gotify/Feishu/DingTalk/WeCom, project board |
| **Assets** | Per-project file workspace with folder upload, Git-backed repository sync, browsing, zip download, logdir selection and in-place imports; dataset versions with exact file manifests and diffs; artifact versions with sha256, aliases, lifecycle stages, promotion gates, lineage and cross-project links |
| **LLM** | OpenTelemetry-style spans, trace roll-up, human scores, command judges and evaluation sets |
| **Deploy** | One process and one SQLite file; systemd, Docker and an offline bundle for air-gapped hosts |

## Screenshots

<table>
<tr>
<td width="50%"><img src="docs/assets/run.png" alt="Run detail with metric tabs, log tail and artifact lineage"><br>
<sub><b>Run detail.</b> Metric tabs, annotations, log tail and the artifacts a run consumed and produced.</sub></td>
<td width="50%"><img src="docs/assets/compare.png" alt="Compare four runs against a baseline"><br>
<sub><b>Compare.</b> Four runs against a baseline, with smoothing, zoom, log scale and the view kept in the URL.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/assets/flow.png" alt="Flow editor with a run-finished trigger and condition"><br>
<sub><b>Flows.</b> A trigger, a condition and two actions decide what the next session should do.</sub></td>
<td width="50%"><img src="docs/assets/board.png" alt="Five-column project board"><br>
<sub><b>Board.</b> The lab's work sits next to the runs it refers to.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/assets/files.png" alt="Per-project file workspace"><br>
<sub><b>Files.</b> Upload a logdir or CSV directory from the browser, then point the watcher at it.</sub></td>
<td width="50%"><img src="docs/assets/registry.png" alt="Artifact registry with versions and producer runs"><br>
<sub><b>Registry.</b> Versioned checkpoints, reports and samples with the run that produced each one.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/assets/runs.png" alt="Run table"><br>
<sub><b>Runs.</b> Summary columns follow the fields each project actually publishes.</sub></td>
<td width="50%"><img src="docs/assets/wall.png" alt="Wall display"><br>
<sub><b>Wall.</b> Any project layout can run full-screen on a lab monitor.</sub></td>
</tr>
</table>

## Quick start

### Docker

```bash
docker build -t spice-monitor .
docker run -d --name stm \
  -p 8080:8080 \
  -v stm-data:/data \
  -v /path/to/tensorboard:/logs:ro \
  spice-monitor

docker exec -u 10001 -it stm spice-monitor user create \
  --email you@example.org --name You --admin
```

Open <http://localhost:8080>. The first account comes from the CLI; after that, invite people from **Settings → Admin**. Point a project at `/logs` for TensorBoard events, or mount a CSV directory the same way.

Images are published to GHCR from `main` as `edge`, and from `v*` tags as versioned images. See [`.github/workflows/docker.yml`](.github/workflows/docker.yml) for the exact tags.

### From source

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[lua]'

cd frontend
bun install
bun run build
cd ..

spice-monitor user create --email you@example.org --name You --admin
spice-monitor org create --slug lab --name Lab --owner you@example.org
spice-monitor project create --org lab --slug exp --name Experiments \
  --config '{"source": {"type": "event-dir", "dir": "/data/tensorboard"}}'

spice-monitor serve --port 8080 --frontend frontend/build
```

Python 3.11 or newer is required. Bun is only needed to build the dashboard; the server never runs Node. `SPICE_MONITOR_DB` moves the SQLite file, which defaults to `./var/monitor.db`, and `SPICE_MONITOR_ARTIFACT_MAX_BYTES` optionally caps artifact uploads (unlimited by default). `spice-monitor serve` also starts the directory watchers and the ingest routes.

## Connect your training

| Channel | Training-code change | What it carries |
| --- | --- | --- |
| TensorBoard logdir | none | scalars, hparams and `run.json` metadata |
| VisualDL logdir | none | scalars and hparams from `vdlrecords.*.log` |
| CSV directory | none | metrics and arbitrary tables |
| Python client | two lines | remote metrics, media, artifacts and datasets |
| Framework callbacks | one line | Lightning, HuggingFace, Keras and Paddle |
| One-shot imports | none | TensorBoard, VisualDL, MLflow, W&B and SwanLab exports, uploaded through the project's Files page |
| HTTP or MCP | none | every API operation, including agent access |

A project source is ordinary JSON:

```json
{"source": {"type": "event-dir", "dir": "/data/tensorboard"}}
```

If the logs live on another machine, upload them from the project's **Files** page first, or connect a Git repository and let the monitor clone the code, configs and small data instead. Each project gets a private workspace under `var/projects/<project id>/files`; use **Watch this folder** to point the existing watcher at a checkout or an upload. The same page imports TensorBoard, VisualDL, W&B, MLflow and SwanLab exports directly from the workspace. Paths are workspace-relative and symbolic links are refused, so a project cannot read outside its own tree. Git pulls are fast-forward only and large data stays in the dataset or artifact registry.

For a trainer that writes neither format, the stdlib client is enough:

```python
import spice_track

run = spice_track.init(
    server="https://monitor.example.org",
    token="spice_...",
    project="<project id>",
    run="run-a",
    config={"lr": 3e-4},
)
run.log(step=1, loss=0.81, accuracy=0.70)
run.finish()
```

The client spools points locally and posts them from a background thread, so a temporarily unreachable server does not block training. There is also an installable `training_monitor_client` with sync and async APIs, and framework callbacks that wrap the same client. Details for every channel are in the [guide](docs/GUIDE.md#sources).

## How it works

```text
TensorBoard logdir ─┐
VisualDL logdir ────┤
CSV directory ──────┤
HTTP ingest ────────┼──▶ sources ──▶ FastAPI ──▶ SQLite + sha256 blobs
run.json ───────────┘                    │
                                         ├──▶ SvelteKit dashboard
                                         ├──▶ executor ──▶ Kaggle / local / Slurm
                                         ├──▶ flows and run DAGs
                                         └──▶ REST / MCP
```

One process owns the watchers, the API, the executor and the schedulers. SQLite runs in WAL mode; media and artifacts are content-addressed files beside the database. The dashboard is static and is served by the same process. The database is one file, and backing up the data directory carries the SQLite database, the blobs, each project's uploaded workspace and the monitor's SSH key.

STM runs one lab per instance. If you need many independent tenants, run one instance per tenant.

## Beyond the dashboard

The same project can place and run the next session, then decide what to do with the result.

- **Adapters.** Kaggle kernels, Google Colab runtimes, local processes and Slurm jobs are built in. Colab sessions grab a runtime through the official API, upload a tarball and run the command in a kernel; the runtime is released after outputs are collected. An administrator can upload another adapter as a single Python file; it is imported into the server process, so treat it as trusted code.
- **Placement.** A project lists candidates with capacity, queue, cost and session limit. The API ranks the ones that can take a session within budget, and refuses rather than silently falling back when nothing fits.
- **Refill.** An opted-in project keeps its queue moving without someone at the keyboard. A failed or canceled job waits for a person instead of being retried on a timer.
- **Flows.** A flow runs on `session.done`, `session.failed`, `run.finished` or `manual`, evaluates conditions and Lua steps, and returns one decision. The executor applies it once. Runs can be dry-run and replayed against saved context.
- **Run DAGs.** A run DAG lays out run, session, eval, state, condition, merge and note nodes. It supports retries, cancellation and restart recovery. There is deliberately no arbitrary shell or Python node.
- **Sweeps.** Grid, random and built-in Bayesian search; early stop, live pruning and successive halving; Optuna, Ray Tune and external commands through a project-owned suggester.
- **Artifact storage.** Local disk by default; an S3-compatible bucket or Hugging Face repository otherwise. S3 uploads are signed so a checkpoint goes straight from the training client or browser to the bucket, and other backends take 16 MiB chunks, so either way a request limit in front of the monitor does not cap the file size. Every URI keeps the backend it was written to.

A placement block is small enough to keep in project config:

```json
{"placements": [
  {"adapter": "kaggle", "label": "kaggle-free", "capacity": 2, "queue": 4, "max_hours": 10.5},
  {"adapter": "slurm", "label": "lab-gpu", "cost_per_hour": 1.5, "capacity": 4, "max_hours": 24}
]}
```

The full rules for adapters, refill, flows, DAGs and sweeps are in the [guide](docs/GUIDE.md#execution).

## Built for a lab

| Area | What you get |
| --- | --- |
| **Access** | Organisation and project roles, run-level read grants, API tokens scoped to `read`, `write`, `ingest` or `exec`, optional project binding |
| **Identity** | OIDC login and SCIM 2.0 users and groups |
| **Audit** | Login, token, organisation, project, membership and SCIM changes recorded in the same transaction as the change |
| **Alerts** | Webhook, email, Slack, Discord, Microsoft Teams, Telegram, ntfy, Gotify, Feishu, DingTalk and WeCom, with every attempt recorded |
| **Work** | Five-column project board with assignees and run links |
| **Reports** | Frozen snapshots, public read-only links and standalone HTML export that opens offline and prints to PDF |
| **Assets** | Dataset versions with exact manifests; artifact versions with sha256, aliases, lifecycle stages with metric/eval promotion gates, lineage and cross-project references |
| **LLM** | Span ingestion, trace roll-up, human scores, command judges and evaluation sets |

The access model is conservative. A request the caller may not see gets 404 rather than 403, so project ids cannot be probed. Accounts are invitation-only after the first administrator, and API tokens are shown once and stored as sha256.

## Deployment

Self-hosted is the default. A single instance is one process and one `var/` directory.

- **systemd.** `deploy/install.sh` installs to `/root/spice_monitor` and runs on `127.0.0.1:8080` under the included unit.
- **Docker.** The `Dockerfile` builds a multi-stage image; the app runs as UID 10001 and `/data` holds the database and blobs.
- **Offline.** `deploy/make_offline_bundle.sh` builds a tarball with the frontend, the monitor wheel and every dependency wheel, plus an installer that uses `pip --no-index`.
- **TLS.** Put Caddy or another reverse proxy in front; `deploy/Caddyfile` is a starting point.
- **Backup.** Copy `var/` or the Docker `/data` volume. It contains the SQLite database, the content-addressed blobs and the monitor's SSH key.

There is no built-in HA. Run one instance per lab and back up the data directory.

## Documentation

| Document | Contents |
| --- | --- |
| [Guide](docs/GUIDE.md) | Sources, dashboard, execution, flows, run DAGs, sweeps, assets, governance and operations |
| [API](docs/API.md) | HTTP routes, auth scopes, ingest and raw-body rules |
| [Deployment](deploy/) | systemd unit, installer, Caddyfile and offline bundle |

## Development

```bash
uv sync --all-extras
uv run pytest -q

cd frontend
bun install
bun run dev
```

The backend is FastAPI, SQLAlchemy async and SQLite. The frontend is SvelteKit, Tailwind, Svelte Flow and ECharts, with Mol* and three.js loaded on demand. The test suite covers the watchers, auth, flows, executor, DAG state machine, sweeps, imports, OIDC/SCIM and the HTTP surface. The frontend smoke test is described in the [guide](docs/GUIDE.md#tests).

## Contributing

Issues and pull requests are welcome. Read [CLA.md](CLA.md) before your first PR; signatures are recorded in [CLA-SIGNATURES.md](CLA-SIGNATURES.md). For a commercial license, open an issue in this repository.

## License

The code is **AGPL-3.0-or-later**. Running a modified copy as a network service counts as distribution under section 13, so the users of that service are entitled to the source you are running.

A **commercial license** is available for embedding STM in a closed product, shipping a modified build without publishing changes, or buying with support and indemnity. It covers the same code and features as the AGPL build.

Contributions need the [CLA](CLA.md) so the project can offer the commercial license. You keep copyright in your work. The names **SPICE Training Monitor**, **STM** and the logo are covered by [TRADEMARKS.md](TRADEMARKS.md), not by either license.
