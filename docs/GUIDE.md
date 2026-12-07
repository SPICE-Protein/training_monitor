# SPICE Training Monitor guide

The [README](../README.md) covers the product, quick start and deployment. This guide covers every source, dashboard, execution backend, workflow and governance feature.

## Contents

- [Sources](#sources)
  - [CSV directory](#csv-directory)
  - [TensorBoard logdir](#tensorboard-logdir)
  - [VisualDL logdir](#visualdl-logdir)
  - [Python client](#python-client)
  - [Framework callbacks](#framework-callbacks)
  - [Workspace files](#workspace-files)
  - [One-shot imports](#one-shot-imports)
  - [3D and molecular media](#3d-and-molecular-media)
  - [Profiles](#profiles)
  - [SPICE post-train preset](#spice-post-train-preset)
  - [Agents and MCP](#agents-and-mcp)
- [Dashboard](#dashboard)
  - [Panels and presets](#panels-and-presets)
  - [Comparing runs](#comparing-runs)
  - [Reports and share links](#reports-and-share-links)
  - [Project board](#project-board)
- [Execution](#execution)
  - [Adapters](#adapters)
  - [The monitor's SSH key](#the-monitors-ssh-key)
  - [Unattended refill](#unattended-refill)
  - [Placement](#placement)
  - [Run health](#run-health)
- [Workflows](#workflows)
  - [Flows](#flows)
  - [Run DAGs](#run-dags)
  - [Sweeps](#sweeps)
- [Assets](#assets)
  - [Datasets](#datasets)
  - [Artifacts and registry](#artifacts-and-registry)
- [LLM traces](#llm-traces)
- [Governance](#governance)
  - [Access model](#access-model)
  - [Single sign-on and SCIM](#single-sign-on-and-scim)
  - [Audit](#audit)
  - [Alerts](#alerts)
- [Operations](#operations)
  - [Layout](#layout)
  - [Tests](#tests)
  - [Deployment](#deployment)
  - [Offline install](#offline-install)

## Sources

A project chooses one source in `config.source`. The watchers run in the server process on the same 15 second loop unless `serve` is given another interval. A source reads files the trainer already writes; it never asks the trainer to change.

### CSV directory

Point a project at a folder where each subfolder is one run:

```text
/data/experiments/
  run-a/
    metrics.csv
    samples.csv
    train.log
    run.json          optional
  run-b/
    metrics.csv
```

```json
{"source": {"type": "csv-dir", "dir": "/data/experiments"}}
```

`metrics.csv` is a wide table: a step column named `step`, `ep`, `epoch`, `iteration`, `iter` or `global_step`, then one column per metric.

```csv
step,loss,accuracy,lr
0,2.30,0.09,0.001
500,1.42,0.38,0.001
```

A long `step,key,value` table also works. Blank cells and text columns are skipped, and a step that appears twice is kept as two attempts, so a retry does not overwrite the first measurement. Other CSVs are stored as tables under their file stem, which is what the table and heatmap panels read. `run.json` may carry `{"name": ..., "state": ..., "summary": {...}}`; without it the state is running while files keep changing and idle after fifteen quiet minutes. The watcher reads from the last byte offset of each file, so appending is enough.

### TensorBoard logdir

If the trainer already writes TensorBoard events, point a project at the logdir and leave the training code alone:

```json
{"source": {"type": "event-dir", "dir": "/data/tensorboard"}}
```

The rules are the ones TensorBoard uses. The nearest folder that contains an `events.out.tfevents.*` file is one run, and every event file in that folder belongs to it, so a restart that begins a second file does not split the run. A folder named `rank0`, `rank1` and so on is folded into its parent, which keeps a DDP job as one run; set `"merge_ranks": false` to keep ranks apart.

```text
/data/tensorboard/
  run-a/
    events.out.tfevents.1700000000.host
    run.json                optional
  run-b/
    rank0/events.out.tfevents.…
    rank1/events.out.tfevents.…
```

Each file keeps a byte offset. A record is consumed only after its length CRC and payload CRC both check out, so a file caught halfway through a write is retried on the next scan instead of losing or duplicating a point. A bad CRC stops that file at its last good record and reports the path; the rest of the files still import. `run.json` may carry `{"name", "state", "config", "summary", "external_id", "notes", "tags"}`; hparams written by the hparams plugin are merged into the run config.

Scalars come from `simple_value` (tf1) or a float or double scalar tensor (tf2). Histograms, images and audio are skipped. The watcher runs on the same 15 second loop as the other sources, and reads only the bytes appended since the last scan.

### VisualDL logdir

VisualDL is PaddlePaddle's logger. A job that writes it, directly with `LogWriter` or through `paddle.callbacks.VisualDL`, can be tracked without changing the training code:

```json
{"source": {"type": "visualdl-dir", "dir": "/data/visualdl"}}
```

The layout follows the writer: the nearest folder that contains a `vdlrecords.*.log` file is one run, every such file in that folder belongs to it, `rankN` folders fold into their parent, and `run.json` is honoured the same way as for TensorBoard. A VisualDL record is an 8 byte little-endian length followed by a `Record` protobuf and no checksum, so a short tail is a write in progress and is retried on the next scan. `Value.id` is the step and `Value.timestamp` is in milliseconds. `add_scalars` records are stored as `<main_tag>_<sub_tag>`, the label VisualDL itself shows; `meta_data` supplies the run name when `run.json` has none, and `add_hparams` records merge into the run config. Images, audio, histograms and curves are skipped.

### Python client

```python
import spice_track

run = spice_track.init(server="https://monitor.example.org",
                       token="spice_...", project="<project id>",
                       run="run-a", config={"lr": 3e-4})
run.log(step=1, loss=0.81, accuracy=0.7)
run.log_image("figure", "samples.png", step=1)
run.log_model("mesh.glb", step=1)
run.finish()
```

Points spool to a local file and post from a background thread. If the server is unreachable nothing blocks and nothing is lost; the spool is retried on the next flush. Create the token from the project page or the tokens page; an ingest token can write and cannot read.

`log_image` posts one file as the raw request body, so the client stays stdlib-only. Bytes are stored once by sha256 next to the database and the row keeps the key and step, which is what the media panel and the run page show. Files are not spooled: a failed upload loses that file and nothing else.

`init` records provenance in the run config: the git commit, branch and dirty flag of the working directory, the host, platform and Python version, the launch command, and torch's version, CUDA build and GPU names when torch is installed. Secret-looking command flags (`--token`, `--api-key=...`) are redacted before the command is stored. The run page shows a Provenance card, and the compare view warns when the selected runs span different commits or include a dirty tree. Pass `capture_provenance=False`, or put your own `provenance` object in `config`, when the automatic capture is not what you want.

`training_monitor_client` is the same client as an installable package, for hosts that can take a dependency. It lives in its own repository next to this one. It uses httpx, exposes a sync `Run` and an awaitable `AsyncRun`, keeps the same JSONL spool and retry policy, and carries the three framework callbacks. `spice_track.py` stays for kernels that can only copy one file into the working directory; it is generated from the package by `tools/bundle.py` in the client repository, so there is one wire format, spool and retry policy rather than two drifting copies. Regenerate it after changing those modules, and use `tools/bundle.py --check <path>` to fail a release when the checked-in file is stale.

```bash
pip install -e ../training_monitor_client
```

```python
import training_monitor_client as tm

with tm.init(project="<project id>", run="run-a",
             config={"lr": 3e-4}, tags=["baseline"]) as run:
    run.log(step=1, loss=0.81)

run = await tm.init_async(project="<project id>", run="run-b")
```

The context manager finishes the run, marking a raised exception as `failed`. `run.pending` is the number of points still waiting for the server; `finish()` returns `True` once nothing is left to replay. The client registers `tags` with the run, and omitting `config` or `tags` on a re-registration keeps what is already stored. Points carry client-assigned ids, so a batch the client retries after a lost response is stored once rather than becoming a second attempt at the same step.

### Framework callbacks

`spice_monitor.client.framework` turns a run into a callback for a framework you already use. Each factory imports its framework at call time, so the monitor does not depend on any of them.

```python
from spice_monitor.client import framework

trainer = pl.Trainer(logger=framework.lightning_logger(run))
trainer = transformers.Trainer(..., callbacks=[framework.hf_callback(run)])
model.fit(..., callbacks=[framework.keras_callback(run)])
model.fit(..., callbacks=[framework.paddle_callback(run)])
```

Metrics arrive through `on_log`, `log_metrics` or each epoch end, whichever the framework offers, filtered to finite numbers. The Paddle callback writes `train/<metric>` at each batch end and `eval/<metric>` at evaluation end, the same tags Paddle's own VisualDL callback uses. Hyperparameters merge into the run config at `fit` time, after `init` already created the run. Training end closes the run.

### Workspace files

A project's **Files** page is a file manager for logs that do not sit on the monitor host. Each project owns `var/projects/<project id>/files` beside the database. Upload individual files, a whole folder, or drop files onto the page; a browser folder picker keeps the relative tree, so `run/rank0/events.out.tfevents.1` arrives at the same path. Files can be renamed, deleted, downloaded, or downloaded as a zip, and a file that already exists is only replaced when **Replace** is checked.

Instead of uploading a tree, the same page clones a Git repository into the workspace. The new-project wizard has the same optional fields. Give an `https://` URL for a public repository or an `ssh://` or `git@host:path` URL for a private one; the monitor shows its public key, which you add as a read-only deploy key on the repository. The checkout is depth 1 on one branch, with submodules and LFS content disabled, and is capped at 1 GiB and 200,000 files. A later sync is fast-forward only and refuses to run when the checkout has local changes, so the file manager never silently loses an edit. The `.git` directory is hidden from the browser. A project has one repository; **Forget** removes the link and keeps the files, and each sync is audited as `project.git.sync`. Large checkpoints and datasets do not belong in Git: keep them in the dataset or artifact registry, which records where the bytes live.

Two actions connect the workspace to tracking. **Watch this folder** writes the absolute folder path into the project source (`event-dir`, `visualdl-dir`, `csv-dir` or `spice-state`) and the regular watcher picks it up on its next scan. **Import from this path** runs the TensorBoard, VisualDL, W&B, MLflow or SwanLab importer against the folder or file without copying it again.

Paths are relative to the workspace and resolved on the server. `..` and absolute paths are refused, and a symbolic link anywhere in the path is rejected rather than followed, so a project manager cannot use the manager to read or delete files outside the project. Uploads stream to a temporary file in the destination directory and are renamed into place after they pass the size check. A file is capped at 2 GiB and a batch at 4 GiB. All workspace routes require project `manage` rights and write to the audit trail.

### One-shot imports

Finished runs can be imported without going through a watcher.

```bash
spice-monitor import tensorboard --project exp --run run-a --path /data/runs/run-a/tb
```

The TensorBoard reader is stdlib only: it walks TFRecord framing and the few protobuf fields that carry scalars (`simple_value` from tf1 and a float scalar tensor from tf2). Histograms, images and audio are skipped. Points already in the database are skipped, so running the import twice does not inflate a series. The settings page has the same import behind a form, restricted to project managers because it reads a path on the host.

VisualDL logs use the same watcher parser and the same one-shot form:

```bash
spice-monitor import visualdl --project exp --run run-a --path /data/runs/run-a/vdl
```

A directory is walked for `vdlrecords.*.log` files, and points already in the database are skipped.

MLflow runs come in as JSON (`{"runs": [...]}`, a single run object, or a bare list) or as a file-store directory (`mlruns/<experiment>/<run_id>/` with `meta.yaml`, `params/`, `metrics/` and `tags/`). Metrics may be a list of `{key, value, step, timestamp}` records, a mapping of tag to its latest value, or a mapping of tag to `{step: value}`. Parameters are converted from MLflow's strings to numbers and booleans where they parse, tags and the MLflow run id go into the run config, and re-importing skips what is already stored.

```bash
spice-monitor import mlflow --project exp --path ./mlruns --prefix old-
```

W&B exports come as a run directory (`wandb-summary.json`, `wandb-history.jsonl`, `config.json` or `config.yaml`) or as a JSON file with a `runs` list. Summary values land at their recorded step, history rows become a series, and the W&B config becomes the run config. SwanLab exports come as a CSV per run (a step column plus metric columns), a directory of those CSVs, or a JSON file with a runs list whose metrics are either a list or a map. Both importers skip a run that already has the same key, so a repeated import is a no-op.

```bash
spice-monitor import wandb --project exp --path ./wandb/run-20260101_120000-abcd
spice-monitor import swanlab --project exp --path ./swanlab-export
```

### 3D and molecular media

A model output can be a protein structure or a mesh, and the panel routes on the media type rather than on the project.

- `run.log_structure("design_ep1.pdb")` labels the file `chemical/x-pdb` or `chemical/x-cif`. The panel renders it in Mol*, which reads PDB and mmCIF and gives you rotate, zoom and the usual molecular representations.
- `run.log_model("decoded.glb")` labels it `model/gltf-binary`, `model/gltf+json`, `model/obj`, `model/stl` or `application/ply`. The panel loads it with three.js and frames the bounding sphere, with OrbitControls for rotation.

The `model3d` panel takes a media key and an optional `format` of `auto`, `molecule` or `mesh`. `auto` uses the media type, which is the right answer unless a trainer labels files badly. A separate `cloud3d` panel plots metrics in space and never parses a file: three metric keys for the axes and an optional fourth to colour points, drawn with ECharts GL. The run page's media tab previews the same assets inline, in the viewer its media type names.

## Profiles

A project's `kind` selects a profile. The profile decides which source reads the project's files, which session driver owns its state, which flows a new project starts with, and how the dashboard labels progress. `GET /api/v1/profiles` returns those descriptors and `GET /api/v1/sources` returns every source type, including the ones a profile contributes. The wizard and the settings page read both, so a new profile does not need a frontend change.

`generic` is the default: CSV directory or TensorBoard logdir, step-based sessions and no state directory. `spice-posttrain` is the built-in preset described below. A profile is a module under `spice_monitor/profiles/`; it registers its source and session driver, then declares its defaults.

### The generic session driver

A queue entry is a run key. The budget is `max_steps`. A session that ends `complete` is applied, and progress comes from the run summary the trainer publishes, usually through the session heartbeat. A completed session that reports no step count counts as the whole target, so a one-shot training script does not run forty times. There is no state directory to merge, so a generic job works with any adapter that can push a command and collect its output.

### SPICE post-train preset

A project created with the `spice-posttrain` profile and this config scans the SPICE build directory every 15 seconds:

```json
{"source": {"type": "spice-state", "build_dir": "/root/spice_posttrain/build/kaggle_posttrain"},
 "adapter": "none"}
```

The profile's driver treats a queue entry as a protein tag and the budget as episodes. The watcher reads `state/runs/posttrain/<tag>/{metrics,coverage,pathb_candidates}.csv`, follows the supervisor log for the queue order, and builds the summary the SPICE layout reads. A finished session's `checkpoints/posttrain` tree is merged back into the state directory with the regression guard described under Execution. The ingest path, flows and dashboard are the same as for any other project.

`tools/patrol.py` is a read-only health check that goes through the API instead of a shell. It reads the project's runs and the supervisor log, then reports the current session and how long it has run against its budget, the harvests and failures of the last day, and how much of the queue is done. With `--ssh root@host` it also checks RAM, disk, `spice-monitor.service` and the supervisor process on the training box. Exit 0 means every check passed, 1 means something needs a human, and 2 means the monitor could not be read, so the script can stand in a cron job:

```bash
SPICE_MONITOR_URL=http://monitor.example.org:8080 \
SPICE_MONITOR_TOKEN=spice_... \
python tools/patrol.py --project posttrain --ssh root@training.example.org
```

### Agents and MCP

The same API is exposed as MCP tools on stdio, so a desktop agent can read a run, tail the supervisor log or start an executor job without a shell on either box. The server is a client of the HTTP API, so token scopes, project membership and the audit trail apply to every call, and a read-only token can only list and read.

Install the extra and run the server:

```bash
pip install -e '.[mcp]'
SPICE_MONITOR_URL=http://monitor.example.org:8080 \
SPICE_MONITOR_TOKEN=spice_... \
SPICE_MONITOR_PROJECT=posttrain \
spice-monitor mcp
```

A client registers it like any other stdio server; Claude Desktop and most MCP clients take the same shape:

```json
{"mcpServers": {"spice-monitor": {
  "command": "/root/spice_monitor/.venv/bin/spice-monitor",
  "args": ["mcp"],
  "env": {"SPICE_MONITOR_URL": "http://monitor.example.org:8080",
          "SPICE_MONITOR_TOKEN": "spice_...",
          "SPICE_MONITOR_PROJECT": "posttrain"}}}}
```

`SPICE_MONITOR_PROJECT` fills in the project argument for tools that take one. Every tool accepts a project by slug or id, and `health` is the cheap first call: it counts run states and reads the last kernel heartbeat and session number from the supervisor log.

| Tool | Scope | What it does |
| --- | --- | --- |
| `list_projects` | read | Projects the token can see, with id, slug, name and kind |
| `list_runs` | read | Runs in a project, newest first, with decoded summary; filter by state |
| `get_run` | read | Every column of one run plus its metric keys |
| `get_metrics` | read | Metric series for a run, downsampled server-side |
| `tail_log` | read | Supervisor or train log tail, optionally for one tag |
| `health` | read | Run-state counts, last heartbeat and current session |
| `list_jobs` | read | Executor jobs recorded for a project |
| `start_job` | exec | Queue run keys through the project's adapter |
| `cancel_job` | exec | Cancel one executor job |

The tools the token lacks a scope for still appear in the list and fail with the API's 403, which is easier to debug than a tool that silently disappears.

## Dashboard

### Panels and presets

A new project starts with summary numbers, a line chart of its first metrics, the run list and a log tail. Creating a project with kind `spice-posttrain` seeds a different layout: Q curves, survivors, environment lines, the coverage heatmap and the candidate table. Both are ordinary layouts you can edit afterwards, and any layout can be opened as `/wall/<project>`.

The wall follows the run in `?run=`: give a run id or key and its panels read that run, otherwise the project's most recently updated run is used. `?runs=id1,id2` overlays extra runs on the line panels, so a wall can pin one run and compare it with others. The Wall button on the project page carries the run that is selected there.

Panels you can add, resize and save per project include summary numbers, lines, scatter, histogram, 3D metric cloud, grid heatmap, tables, log tail, images, audio, video, HTML, 3D models, molecular structures and an alert lane. The same layout serves as a wall display.

Panels fall back to what the run actually has. A line panel with no keys plots the run's first metrics, the summary panel reads the run summary, a table panel with no kind shows the first table, and a heatmap uses the first two columns. That is why one layout works for two unrelated projects.

![Run detail with metric tabs](assets/run.png)

### Comparing runs

`/p/<project>/compare` plots one metric across any set of runs. Pick runs on the left, pick the metric, and the view keeps smoothing, log scale, zoom, the baseline and the run selection in the URL, so the link you copy is the view a colleague sees.

The table under the chart reads each run at the same metric: last step, last value, best value, and the change against the baseline as a percentage. A run from another project never appears, even if its id is in the URL.

Data comes from one request, `GET /api/v1/projects/{pid}/series?runs=…&keys=…&max_points=…`, which returns the chosen runs with their series already downsampled. Without `runs` it returns the 20 most recently updated runs in the project.

### Reports and share links

A report is a titled panel layout with a data snapshot. Create one from the project's dashboard layout, pick the runs it should cover, add notes, and edit the title as the story changes. Editing a report never touches the runs or the dashboard.

Publishing freezes the numbers the panels were showing into the report document and hands back a read-only link. The link keeps showing that snapshot after the runs move on, so a sign-off stays reproducible. Publish again to replace the link; unpublish to revoke it at once. The share page renders the same panels without a login, and figures are served through the report token, limited to media attached to a run in the snapshot.

Links can carry a lifetime in days. The server stores only the link's sha256, so it cannot look a lost link up; publish again to get a new one.

`GET .../reports/{rid}/export` and the share page's export link return one standalone HTML file: frozen numbers, inline SVG line and scatter charts, tables, and uploaded images embedded as data URIs. The file has no script and no fetch back to the server, so it opens offline and prints to PDF from the browser. Public exports use the published snapshot and need no login.

### Project board

Every project has a board at `/p/<project>/board`: Backlog, Ready, Doing, Review and Done. Drag a card to another column or another place in the same column; the order inside a column is stored as a fractional position, so a drop between two cards needs one update and no renumbering. A card carries a title, notes, a priority (P1–P3), an optional assignee from the org and an optional run. It is ordinary project data, readable by viewers, writable by editors and members.

## Execution

### Adapters

Set `adapter` to `kaggle`, `colab`, `local`, `slurm` or `none` and fill `exec:`:

```json
{"adapter": "kaggle",
 "exec": {"kernel_id": "owner/spice-posttrain",
          "state_dataset": "owner/spice-posttrain-state",
          "max_hours": 10.5}}
```

The wizard renders whatever `GET /api/v1/exec/adapters` returns, so a new platform only needs a class in `spice_monitor/adapters/` and an entry in the registry schema. `slurm` submits with `sbatch --wrap`, reads state through `sacct` (falling back to `squeue`), tails the file named by `log_path` (`%j` is the job id) and cancels with `scancel`. Leave `ssh_host` empty when the monitor runs on the login node or a shared filesystem; set it to drive the controller from another machine.

Admin → Execution adapters takes one `.py` file and registers it for every project. The file declares a `META` dict (name, label, description, fields in the same shape the built-in adapters use) and an `Adapter` class with `push`, `status`, `output`, `logs` and `cancel`. The server compiles the file, imports it and refuses anything that does not load, so a broken upload never reaches the adapter list. The file lives in `<data dir>/plugins/adapters/` and is imported into the server process with its privileges; treat it as code the administrator would run themselves, not a sandbox.

### Compute accounts

Settings → Compute keeps platform logins for the executor and allows several per provider. Kaggle accepts three forms: **Sign in** runs an OAuth authorization-code flow with PKCE and asks for the verification code Kaggle shows in the browser; **API token** takes the raw `KGAT_…` value from Kaggle → Settings → API; **kaggle.json** takes the legacy username and key pair. The OAuth login stores a refresh token, so the monitor renews access tokens without another sign-in. Colab uses its official API at `colaboratory.googleapis.com`: the credential is a Google OAuth refresh token with the `colaboratory` scope, together with a Google Cloud project that has the Colab API enabled and is sent as the quota project. **Google sign-in** uses the public OAuth client shipped by the official `google-colab-cli` and a one-shot loopback listener on the monitor host, so there is no OAuth client to create and the page finishes by itself when the browser returns; if the browser cannot reach that port (a remote monitor or a container whose port is not published), the code is in the address bar and can be pasted. The CLI's remote copy-paste landing page is not used because Google now answers it with `redirect_uri_mismatch`. **ADC file** imports an `authorized_user` file from `gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory` or any saved google-auth token JSON, and is the headless path. Service-account keys are refused because Colab assigns runtimes to people, not services. Every account has a Check button: for Kaggle it asks who the credential belongs to, and for Colab it refreshes the token and reads `/v1beta/subscription` and `/v1beta/runtimespecs`, so the list shows the tier (`free`, `Pro`, `Pro+`) and the accelerators that account may create.

An account lives in `<data dir>/compute/<id>/`. Kaggle gets a real `HOME` there (`home/.kaggle`), because `kagglesdk` reads `~/.kaggle/credentials.json` through `HOME` and ignores `KAGGLE_CONFIG_DIR` for OAuth. Credential files are written atomically with mode 600 in a 0700 directory, and deleting the account deletes the directory. No route returns a secret.

A project chooses an account with `"account": "<id or label>"` in its `exec` block, or in a placement's `exec`. Empty means the provider's default, shown with a star. With no account at all, the Kaggle adapter keeps reading the server's own `~/.kaggle`, so an existing deployment upgrades without moving anything.

### Google Colab runtimes

`"adapter": "colab"` drives the official runtime API instead of a notebook. A session picks one of the account's eligible `runtimespecs`, creates a runtime with `runtimes.create`, waits for the long-running operation, packs the project (the Git workspace build directory unless `upload_dir` says otherwise), uploads the tarball through the runtime's Jupyter contents API and starts the command in a detached process from a kernel cell. From then on the adapter reads a small JSON status file through the kernel, tails the remote log, downloads matching output files and cancels with a signal to the process group.

```json
{"adapter": "colab",
 "exec": {"account": "colab-pro",
          "accelerator": "auto", "shape": "highmem",
          "command": "python train.py --steps $SPICE_MAX_STEPS",
          "setup": "pip install -r requirements.txt",
          "output_dir": "runs", "output_pattern": "*.json"}}
```

`auto` tries every GPU the account may create, L4 before T4, and never picks CPU; `shape` narrows the spec to standard or highmem, and `CPU` or `TPU` must be named explicitly. `grab_minutes` (15 by default) bounds capacity retries: when no runtime appears in that window the session is refused, and a flow's retry can try again later. Free accounts usually see only T4 and CPU.

The upload is one base64 JSON request, so `max_upload_mb` (64 MiB) is a real cap rather than a formality; raise it only for a runtime that accepts the larger body. Datasets that do not belong in the repository should be fetched by the command from storage the runtime can reach.

Colab has no disk that survives a runtime reset. The upload and outputs live under `/content/_spice/<run>` and vanish with the runtime, so the adapter downloads outputs before releasing it. `setup` and `command` run in the same shell, which makes `pip install` visible to the command but not to a later runtime. The adapter deletes the runtime after collecting output, or immediately if the upload or the start cell fails, so a broken configuration does not leave a machine running; `keep_runtime` skips that for debugging. A server restart adopts the session from its external id (`<runtime>|<kernel>|<run dir>`) and reads the same status file. The runtime proxy token lasts an hour and the adapter re-reads `runtimes.get` when it is close to expiry, so a long session survives token rotation.

Placed through `placements`, a Colab candidate advertises the `push`, `status`, `output`, `logs` and `cancel` capabilities, so an admission rule that asks for those can route to it.

### The monitor's SSH key

Slurm projects with an `ssh_host` log in with a dedicated ed25519 key under `<data dir>/ssh/`, not the operator's key. Admin → Cluster SSH key shows the public half, says whether it was generated here or imported from a cluster, and offers two ways to make the login node trust the monitor.

**Install the monitor key.** Paste the host as `user@login-host`, then press Install monitor key. The server appends the public half to `~/.ssh/authorized_keys` on the remote user, with `grep -qxF` so running it twice does not stack duplicates. This is the usual path when the login node starts without a key you can reach.

**Fetch the key from the login node.** When the cluster already has a keypair and you would rather reuse it, give the remote path (default `~/.ssh/id_ed25519`) and press Fetch private key. The server reads the file over ssh, validates it with `ssh-keygen -y`, and stores it as the monitor key with the public half derived from it. An encrypted key is rejected instead of being stored unusable.

Both directions accept a one-off private key or password for the first contact, because a fresh monitor has no credential the cluster trusts yet. The one-off private key is written to a short-lived file under `<data dir>/ssh/`, the password reaches ssh through `SSH_ASKPASS` in the environment rather than argv, and both are deleted when the request ends. A pasted key can also be imported directly, with an optional public half that is checked against the private one.

Use Test login afterwards, which runs `ssh -i <key> -o BatchMode=yes <host> true`. Creating a Slurm project in the wizard checks the same thing before it continues, so a wrong host or an uninstalled key is caught before the first session. The private key never leaves the host; backing up `var/` carries it.

One job at a time. The executor pushes a session, polls until terminal, collects its output, then asks the project's profile driver what that output means. A job spec uses `targets` for the queue and `max_steps` for the per-target budget; `queue` and `max_episodes` are the older names and still work.

The SPICE driver writes `state/job.json`, versions the state dataset, downloads the session output and merges it. `merge_harvest` refuses a harvest whose `next_episode` is not ahead of the state on disk, and keeps the old `buffer.npz` when the harvest does not carry one. The generic driver has no state directory: a completed session is applied as-is. Kaggle credentials come from the account named in `exec.account`, then the provider default, then the host's own `~/.kaggle` (see [Compute accounts](#compute-accounts)).

Sessions run from the project page (or `spice-monitor exec`). A crashed session raises the `failures` counter the flow sees.

### Unattended refill

A project that should keep training without someone at the keyboard opts in with a `refill` block:

```json
{"adapter": "kaggle",
 "exec": {"kernel_id": "owner/spice-posttrain",
          "kernel_dir": "/root/spice_posttrain/kaggle_posttrain/kernel_v3",
          "state_dataset": "owner/spice-posttrain-state",
          "env_manifest": "/root/spice_posttrain/configs/posttrain_env.json"},
 "refill": {"enabled": true, "targets": ["run-a", "run-b"],
            "max_steps": 20, "max_hours": 10.5}}
```

`env_manifest` is optional. When it names a JSON file keyed by run, the executor merges that run's environment into the session payload, so a lineage keeps the conditions it was trained under. The SPICE driver narrows the manifest to pH, temperature and ionic strength; the generic driver passes the whole object.

The server checks opted-in projects once a minute. When no job is queued or running and the last one ended `done`, it starts a job for the unfinished part of the queue. `targets` is optional; `queue` is its older name. Without either, the project's runs are used in creation order. A run counts as finished when its summary says complete, its step count reached `max_steps`, or its state is `done`. Targets a flow blacklisted are carried into the next job and skipped.

A job that ended `failed`, `stopped` or `canceled` waits for a person. Retrying it on a timer would hide the reason and, on a remote kernel, could push a second session beside one that is still running. A restart follows the same rule. The server adopts a session the old process left running, waits for it and harvests it instead of submitting another, and skips runs that already reached their step budget. Session progress is written to the job row, so a deploy does not restart the queue from zero.

### Placement

Progression and placement are separate. The flow or run DAG decides what happens after a harvest; placement decides which backend runs it. A project lists candidates in `config.placements`:

```json
{"placements": [
  {"adapter": "kaggle", "label": "kaggle-free", "capacity": 2, "queue": 4, "max_hours": 10.5},
  {"adapter": "slurm", "label": "lab-gpu", "cost_per_hour": 1.5, "capacity": 4, "max_hours": 24}
]}
```

`GET /api/v1/projects/{pid}/placements?hours=4` returns every candidate with its estimate and whether it is eligible, cheapest queue-adjusted option first. `POST .../placements/choose` takes a capability list, a session length and an optional budget, and returns one choice or 409 when nothing fits. A project with no `placements` block falls back to its single adapter, and the watch-only adapter is never chosen. When a project does list candidates, both an exec job and a run DAG session node resolve one before building the adapter; if none is eligible the job or node is refused instead of silently using the default hardware.

### Run health

The executor only sees session boundaries, so a process that is alive but no longer learning looks healthy until someone opens the dashboard. The server checks each running run once a minute and raises at most one finding per kind:

| Kind | Default rule | What it means |
|---|---|---|
| `stalled` | no heartbeat for 30 minutes | the trainer stopped reporting but the job still says running |
| `nan` | the last 3 loss points are not finite | the loss went NaN or infinite |
| `diverged` | latest loss is 4× the run minimum, after 20 points | training is climbing away from its best value |

The metric defaults to the first key containing `loss`; name one explicitly with `health.metric`. Detection reads only the newest rows of that series, so a long run costs the same as a short one. A project opts out with `"health": {"enabled": false}` and tunes the thresholds in the same block:

```json
{"health": {"stale_minutes": 20, "nan_streak": 4, "loss_factor": 6,
            "min_points": 50, "metric": "train/loss",
            "auto_cancel": ["stalled"]}}
```

A finding is raised once, not every minute. It resolves when the next check no longer sees it and alerts again only if it recurs; a finished or stopped run cannot keep a finding open. Each new finding writes an annotation and alerts the global channels, unless a flow with a matching trigger (`run.stalled`, `run.diverged`, `run.nan`) exists, in which case the flow owns the message and its own annotations and notifications are applied. A health-triggered flow records a flow run like any other, but its decision is not executed.

`auto_cancel` is off by default. When it names a kind (or is `true`), the active job is canceled, but only if this run is in that job's queue: one bad run must not stop a healthy sibling. `GET /api/v1/runs/{rid}/health` returns the findings, and the run page shows the open ones above the tabs.

## Workflows

### Flows

A flow is `{nodes, edges}` and runs on one trigger: `session.done`, `session.failed`, `run.finished`, `run.stalled`, `run.diverged`, `run.nan`, `manual`. `harvest.done` is the older name for `session.done` and still matches.

| Node | What it does |
| --- | --- |
| trigger | The single entry point |
| condition | Boolean expression over `ctx`, branches on `true`/`false` |
| lua | `function main(ctx)` returns `{port, action, patch, reason}` |
| action | continue, next_target, retry, stop, patch_spec, annotate, notify, blacklist |
| merge | Joins branches |
| note | Comment, never executed |

`next_target` moves to the next queued run; `next_protein` is its older name and still works. The context carries both `next_step`/`max_steps` and the older `next_ep`/`max_episodes` names.

Conditions are parsed with `ast` and walked against a whitelist (no `eval`, no attribute access into Python types). Lua runs with `os`, `io`, `package`, `debug`, `load*`, `dofile` and `require` removed, and an instruction budget that stops runaway loops. It is isolation for scripts written by the people who run the monitor, not a hostile-code sandbox.

The flow never touches the world. It returns a decision, the executor applies it once. A flow that raises, times out or returns nothing falls back to the built-in policy (continue until max steps, retry a failed session).

The dry-run dialog runs the saved flow against a context you type in and shows the port each node took.

![Flow editor with a harvest trigger, condition and two actions](assets/flow.png)

### Run DAGs

A run DAG lays out long-running work and the steps that wait on it: this session, then that evaluation, then a state merge if the numbers hold. It is a second document type with its own execution record; the two share the editor, the expression language and the project's permissions.

| Node | What it does |
| --- | --- |
| run | Create or find a tracked run. Succeeds as soon as the row exists. |
| session | Run the executor over a list of targets and wait for the job to finish. |
| eval | Read a run's latest metrics and test an expression. |
| state | Merge a session output directory into the project state, when the profile has one. Saved graphs that call it `harvest` still run. |
| condition | Branch on an expression, on `true` and `false` ports. |
| merge | Join branches. |
| note | Comment, never executed. |

There is no arbitrary script or shell node. A DAG that can run anything is a workflow engine, and that is a different product.

Execution rules:

- Nodes run in dependency order, one at a time. A graph usually drives one adapter and one state directory, so parallel branches would race.
- A condition activates only the port it chose. A failed node kills its outgoing edges, and a node whose every incoming edge is dead is skipped. An unreachable branch does not leave the graph waiting.
- `retries` on a node reruns it before the failure stands. The attempt count is kept.
- Cancel sets the graph run to `canceled`, stops the session it is blocked on, and cancels the remaining pending nodes after the current node returns.
- A graph run stores a snapshot of the document it started with, so editing the graph does not change a run that is under way.
- Restart recovery is part of startup: a run left `running` is picked up again. Terminal nodes are not repeated. A session node left holding a job that is no longer terminal fails with a reason instead of submitting a second training session.

```bash
spice-monitor graph run --project exp --doc graph.json
spice-monitor graph runs --project exp
spice-monitor graph resume --project exp --id <graph run id>
```

The same calls exist over HTTP: `POST /api/v1/projects/{pid}/graphs/{gid}/run`, `GET /api/v1/projects/{pid}/graph-runs`, `GET /api/v1/graph-runs/{id}`, `POST /api/v1/graph-runs/{id}/actions` with `cancel` or `resume`. One execution per graph at a time; a second start returns 409.

### Sweeps

A sweep expands its search space once, at creation. Grid trials follow declaration order; random trials are a seeded sample; both are deterministic for the same input. The expansion is capped at 500 trials, so a large grid needs an explicit budget instead of silently running a subset.

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "lr-batch", "method": "grid", "params": {"lr": [0.001, 0.0005], "batch": [32, 64]}}' \
  "https://monitor.example/api/v1/projects/$PID/sweeps"
```

Trials move through `pending`, `claimed`, `running`, `complete`, `failed` and `canceled`. Claiming is atomic, so two workers never take the same trial. A finished trial can name the run that came out of it, which is how the sweep page links parameters to curves. The project's Sweeps page creates, claims, completes, reopens and deletes sweeps.

#### Built-in Bayesian search

`method: "bayes"` keeps the search inside the monitor. It needs an objective, which the monitor reads from the summary of the run each finished trial produced:

```json
{"name": "lr-bayes", "method": "bayes",
 "params": {"lr": [0.0001, 0.003], "batch": [16, 128], "optimizer": ["adamw", "muon"]},
 "budget": 20,
 "objective": {"metric": "val_loss", "goal": "min"}}
```

Expanding the sweep writes five random trials (or the budget, when it is smaller). After that, `POST /api/v1/sweeps/{sid}/next` fits a Gaussian process over the finished trials and appends one trial at the point of highest expected improvement. Ranges are sampled as continuous intervals, booleans as 0 or 1, and category lists by index. The budget is the final size. Once the trial count reaches it, `next` returns 409. Repeat the call as trials finish. The Sweeps page has a Suggest next button for this.

#### Early stop

Any method can carry an objective and an `early_stop` rule:

```json
{"name": "lr-stall", "method": "random",
 "params": {"lr": [1e-5, 3e-3], "batch": [16, 128]},
 "budget": 30,
 "objective": {"metric": "val_loss", "goal": "min"},
 "early_stop": {"patience": 5, "min_delta": 0.001, "target": 0.42}}
```

After each completed trial the monitor reads the metric from the trial's run summary. When the best value has not improved by `min_delta` for `patience` scored trials, or when it reaches `target` (at most when minimising, at least when maximising), the sweep state becomes `stopped` and every pending trial is canceled with a note saying why. A claimed or running trial is left to finish. Reopening any trial returns the sweep to `open`, so a stop can be undone. A sweep without `early_stop` behaves as before.

#### Pruning a running trial

Early stop closes the sweep; pruning stops one losing trial and lets the rest continue. Add a `pruning` rule beside the objective:

```json
{"name": "lr-live", "method": "random",
 "params": {"lr": [1e-5, 3e-3], "batch": [16, 128]},
 "budget": 30,
 "objective": {"metric": "val_loss", "goal": "min"},
 "pruning": {"min_trials": 3, "min_delta": 0.01}}
```

Every heartbeat updates the run's summary. When that run belongs to a claimed or running trial, the monitor compares the live value with the median of finished trials. Once at least `min_trials` have a score, a value worse than the median by more than `min_delta` cancels the trial with a note, puts the same reason on the executor job, and the runner cancels its session on the next poll instead of retrying. A trial that is still in the lead keeps running. The sweep stays `open`; only the pruned trial stops.

#### Successive halving

A halving sweep runs every trial at a small budget first and grows only the survivors:

```json
{"name": "lr-halve", "method": "random",
 "params": {"lr": [1e-5, 3e-3], "batch": [16, 128]},
 "budget": 12,
 "objective": {"metric": "val_loss", "goal": "min"},
 "halving": {"factor": 3, "rounds": 3, "start_resource": 5, "scale": 3}}
```

The creation budget is the size of round 0: each trial is queued with `resource: 5` and `rung: 0`. When every trial on a rung is terminal, the best third of the scored ones is queued again with the same parameters at three times the budget; round 1 runs at 15, round 2 at 45. A launched trial writes its rung's resource over the caller's `max_steps`, which the SPICE preset measures in episodes. The sweep closes after the last declared round or as soon as no trial survives. A slow session holds its rung and delays promotion rather than being skipped. Halving does not combine with `early_stop` or `pruning`, because both compare one objective across trials at different budgets.

#### External suggesters

A sweep with method `optuna`, `ray` or `external` names a command instead of a parameter table. The monitor runs that command, writes `{"params": {...}, "history": [...], "count": n, "seed": s}` to its stdin, and reads a JSON list of parameter objects from stdout. The command can wrap Optuna, Ray Tune or a lab script; it must return exactly the declared keys with scalar values, and it has 30 seconds per suggestion. Invalid output or a timeout rejects the sweep instead of storing half a trial.

```json
{"name": "optuna-lr", "method": "optuna",
 "params": {"lr": [0.0005, 0.001, 0.002], "batch": [32, 64]},
 "budget": 12,
 "command": "python tools/suggest_lr.py"}
```

#### Admission and backoff

`projects.config.policy` limits how much the executor may start at once:

```json
{"policy": {"max_concurrent": 1, "max_sessions_per_hour": 4,
            "max_sessions_per_day": 30, "backoff_base_s": 60,
            "backoff_max_s": 3600}}
```

`POST /api/v1/projects/{pid}/policy/admit` returns `allowed`, the reason when it refuses, and `retry_after` seconds. `backoff_seconds(failures)` doubles from the base and stops at the maximum. The executor calls the same admission check before each session, excluding its own job row, and sleeps for the backoff delay before a retry.

#### Replaying a decision

Every flow run stores the context it saw and the decision it produced. `GET /api/v1/flow-runs/{run_id}` returns both. `POST /api/v1/flow-runs/{run_id}/replay` runs the saved flow against the saved context, normalises both decisions to canonical JSON and reports whether they match, which is how an edit to a flow is checked against history.

## Assets

### Datasets

A dataset is a name plus exact file manifests. A version records `{path, sha256, size}` for every file and is identified by a digest over the sorted rows, so registering the same contents twice returns the existing version. Register from a training job:

```python
run.log_dataset("pretrain-corpus", "/data/pfde/corpus", note="added 12 families")
```

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"manifest": [{"path": "a.pdb", "sha256": "…", "size": 1204}]}' \
  "https://monitor.example/api/v1/projects/$PID/datasets/$DID/versions"
```

The project's Datasets page lists versions and diffs any two of them. A diff is computed from the manifests alone (`added`, `removed`, `changed`), so it is exact and costs nothing regardless of dataset size. Bytes stay where the data already lives; the registry records what was consumed.

### Artifacts and registry

Artifacts are versioned names inside a project: `encoder` v1, v2, v3. The bytes may live on any storage. Register one from the tracking client, the registry page, or with a project token.

```python
run.log_artifact("corpus", uri="s3://lab/corpus/v4", kind="dataset", role="input")
run.log_artifact("encoder", "checkpoints/ep12.pt", kind="model")   # uploads the bytes
```

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/octet-stream" \
  --data-binary @ep12.pt \
  "https://monitor.example/api/v1/projects/$PID/artifacts/upload?name=encoder&kind=model&run=entry12"
```

The upload body is streamed to a temporary file and hashed while it arrives, so memory stays flat and a checkpoint of any size is allowed by default. An operator who wants a disk guard sets `SPICE_MONITOR_ARTIFACT_MAX_BYTES` to a positive byte count; the client also scales its read timeout with the file size, so a large upload is not cut off and retried.

By default the bytes join the content-addressed blob store next to the database, keyed by sha256, so registering the same file twice stores one copy. Admin → Artifact storage can move new uploads to an S3-compatible bucket (AWS, Cloudflare R2, MinIO) or a Hugging Face repository. The local backend needs no configuration and remains the default; the other two need the `s3` or `hf` extra installed and are shown as unavailable until then. Each backend has a Test action that writes, reads and removes a probe object, so a wrong bucket or token fails on the settings page rather than on the first training run.

The artifact URI records where its bytes are: `blob://<sha>`, `s3://<bucket>/<key>` or `hf://<datasets|models|spaces>/<org>/<repo>/<path>`. Reads follow the URI, not the current default, so switching backends leaves every earlier version reachable, and an S3 URI keeps the bucket it was written to. `GET /api/v1/projects/{pid}/artifacts/{aid}/download` streams local and Hugging Face bytes and redirects S3 downloads to a short-lived signed URL; the registry page links to it.

S3 also removes the proxy limit from uploads. `POST .../artifacts/presign` returns a signed PUT plus a URI; the tracking client and the registry page use it when the backend supports it, upload directly to the bucket, then register the returned URI. The bucket needs a CORS rule allowing PUT from the monitor's origin for browser uploads.

Without a signing backend, uploads are chunked instead. `POST .../artifacts/uploads` opens a session and names a 16 MiB chunk; `PUT .../uploads/{id}?offset=N` appends one piece, and `POST .../uploads/{id}/finish` hashes the assembled file, sends it to the active backend and registers the artifact. A chunk larger than the limit is refused, a mismatched offset returns 409 with the bytes already received, and a failed chunk write is truncated back to its start so the same offset can be retried. Sessions that are never finished are swept after a day. `GET .../artifacts/storage` reports whether direct upload is available and the chunk size.

The tracking client asks that route once per artifact: with `direct` it goes straight to the bucket and never sends the bytes through the monitor; otherwise it uses the chunked route, and only an older server without either endpoint falls back to one request. The registry page follows the same order in the browser.

Each artifact links to the runs that consumed or produced it. The lineage view walks those links in both directions: producing run, its other inputs, the runs that produced those, up to a depth and node budget.

Aliases are moving labels scoped to one artifact name: `PUT .../artifacts/{aid}/aliases/best` points `best` at that version, and setting it again on another version moves the label. `GET .../aliases/model/best` resolves it. Aliases live in their own table, so deleting a version removes the labels that pointed at it.

Stages describe where a version stands in its lifecycle: `candidate`, `staging`, `production` or `archived`. A new version has no stage until someone moves it with `POST /api/v1/projects/{pid}/artifacts/{aid}/promote` or the **Stage** action on the registry page. Promotion can carry a gate, so `production` means a number was met, not only that a button was clicked. A metric gate reads the producing run's summary, a score gate reads a finished LLM eval run, and both can be combined:

```json
{"stage": "production", "metric": "accuracy", "minimum": 0.92,
 "eval_run": "<eval run id>", "min_score": 0.8, "note": "beats v3"}
```

A failed gate returns 409 and leaves the stage unchanged. The registry page filters by stage, shows it beside every version, and records each promotion in the audit trail.

A version from another project can be linked to a run here, so a shared corpus lives once and every consumer records it as an input. Link it from the consuming project's side with `POST /api/v1/projects/{pid}/artifacts/{aid}/links` and `role: input`; the caller needs read access to the artifact's project, and claiming it as an output needs write access there. Readers who cannot see the other project get the run without that artifact and cannot open its lineage.

The run page shows the inputs and outputs recorded against it. The registry page filters by name and kind, shows every version with its links, and deletes an entry without touching the runs.

## LLM traces

A caller posts spans in the shape every exporter already produces:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"spans": [{"trace_id": "t1", "span_id": "s1", "name": "answer",
                  "model": "claude", "started_at": 100, "ended_at": 102,
                  "input_tokens": 30, "output_tokens": 10, "cost": 0.002}]}' \
  "https://monitor.example/api/v1/projects/$PID/llm/spans"
```

A resend of the same `(trace_id, span_id)` updates the span rather than duplicating it, so a streaming exporter can fill in the end time when the call finishes. `GET /api/v1/projects/{pid}/llm/traces` rolls spans up by trace: duration, input and output tokens, cost, worst status, models, score count and average. `POST .../llm/traces/{trace_id}/scores` attaches a human score to the trace or to one span. The project's LLM traces page lists traces, shows the span table and adds scores.

A judge is a command in `projects.config.judge`. `POST .../llm/traces/{trace_id}/judge` writes `{"rubric": ..., "trace_id": ..., "spans": [...]}` to that command's stdin and reads verdicts back:

```json
{"judge": {"command": "python tools/judge.py", "timeout_s": 90,
           "rubric": "did the answer cite a source that supports it?"}}
```

```json
[{"span_id": "s1", "score": 0.8, "comment": "cited one source twice"}]
```

One verdict object is also accepted. Each verdict with a finite numeric score becomes an `LlmScore` row, so a judged trace reports an average next to human scores. An empty `span_id` scores the trace as a whole; post `{"span_id": "s1"}` to judge one span instead. A missing command, a timeout, bad JSON or a non-numeric score returns 400 and stores nothing, so a broken judge cannot pollute the table. The command decides which model to call; the monitor only moves data.

An eval set is a named, fixed list of items: `POST /api/v1/projects/{pid}/llm/eval-sets` with `{"name": "smoke", "items": [{"input": ..., "expected": ..., "meta": {...}}]}`. `POST /api/v1/llm/eval-sets/{sid}/runs` calls `config.eval.command` once per item, sends `{rubric, set, item}` on stdin and stores the `{output, score, comment}` it prints. A run keeps the item count, the scored count, the mean score and, when a threshold is passed, the pass rate. Three consecutive failures stop the run; the error stays with the partial results. Sets are fixed at creation and a run is a snapshot, so editing a set later never rewrites old results.

## Governance

### Access model

Organisations have owners, admins and members. A project can grant `viewer` or `editor` to someone outside the org; that row overrides the org role for that project. API tokens carry scopes (`read`, `write`, `ingest`, `exec`) and can be bound to one project. A request the caller may not see gets 404, so a caller cannot probe for project ids.

A run can also be shared with one account by email: `POST /api/v1/runs/{rid}/shares` stores a read-only grant, `GET .../shares` lists the recipients and `DELETE .../shares/{user_id}` revokes one. Both writes land in the audit log as `run.share` and `run.unshare`. The recipient sees the run under Shared with me on the home page and can read its series, tables, media and notes without joining the project. The grant stops there. Writes, exec, the project's run list and its artifacts still follow project membership, and the run page marks itself as shared so the missing project link is not a dead end.

Passwords use `hashlib.scrypt`; sessions are HttpOnly cookies with the secret hashed in the database; tokens are stored as `sha256` and shown once.

Accounts are invitation-only. The first administrator comes from the CLI (`user create --admin`); after that an administrator opens Settings → Admin, issues a single-use code, and the recipient redeems it at `/register`. A code can be bound to one email address and to an expiry date; only its `sha256` and a short prefix are stored, so a lost code is revoked and reissued rather than looked up. Anyone signed in edits their own name, email and password from Settings → Account. Changing the email or the password asks for the current password, and a new password signs out every other device while keeping the current one.

Settings → Admin also renames the lab. The organisation name appears at the top of the sidebar, so the first thing the team sees is their own lab rather than the product name. The slug is identity and does not move.

### Single sign-on and SCIM

Four environment variables turn on OIDC:

```text
SPICE_OIDC_ISSUER=https://idp.example
SPICE_OIDC_CLIENT_ID=spice-monitor
SPICE_OIDC_CLIENT_SECRET=...
SPICE_OIDC_REDIRECT_URI=https://monitor.example/api/v1/auth/oidc/callback
```

`GET /api/v1/auth/oidc/status` tells the login page whether to show the button. `GET /api/v1/auth/oidc/start` mints a single-use state and returns the provider URL. The callback trades the code for an ID token, reads the email and name, creates the account on first login and issues the same session cookie a password login issues. A user disabled in the monitor is refused, and a provider that marks the email unverified is refused.

SCIM uses one bearer token, `SPICE_SCIM_TOKEN`. When it is unset, `/scim/v2` answers 404. Users support `GET` with `userName` or `active` filters and `startIndex`/`count` paging, `POST`, `PUT`, `PATCH` (active, userName, displayName, password) and `DELETE`, which deactivates and drops sessions and API tokens. Groups map to organisations and their members; a group that still owns projects returns 409 rather than orphaning them. Every SCIM change writes an audit row.

### Audit

Login successes and failures, logout, registration, token creation and revocation, organisation and project creation, renames, archives and member changes, plus SCIM user and group changes, are recorded in `audit`, in the same transaction as the change. Administrators read the trail at `GET /api/v1/admin/audit?action=project.` and on the Admin page. A rolled-back action leaves no event.

### Alerts

Alert channels are server-wide. An administrator adds them once in Admin → Alert channels, choosing from webhook, email, Slack, Discord, Microsoft Teams, Telegram, ntfy, Gotify, Feishu, DingTalk and WeCom. From then on a flow only decides that an alert is due. Every `notify` decision sends one message to every configured channel, in the order the channels were added.

Email needs the relay in Admin → Email: host, port, STARTTLS, SSL or no security, username, password and the from address. The password stays on the host and is never returned by the API. Each channel has a Test button, and the project settings page lists the configured channel names and can send a project test alert to all of them.

Every attempt is written to `notifications` with `sent` or `failed` and the error, which is what the alert lane panel and the project settings page show. A dead channel never stops a session, and the remaining channels still deliver.

Direct destinations (`https://…`, `slack:…`, `discord:…`, `telegram:…`) still work for a one-off `notify.send()` call from Python, but flows do not need them.

## Operations

### Layout

```text
spice_monitor/
  store/          SQLAlchemy models and async queries, metrics, downsampling, sweeps, LLM spans, audit
  auth/           passwords, sessions, tokens, OIDC, rbac
  sources/        csv-dir, TensorBoard, VisualDL and SPICE watchers, TensorBoard/VisualDL/MLflow/W&B/SwanLab import
  adapters/       kaggle, local, slurm, registry
  exec/           executor, placement, admission policy, suggester, state store, flow and run DAG runtimes
  server/         FastAPI app, API routes, SCIM, panels
  client/         spice_track.py, framework.py (Lightning/HF/Keras callbacks)
frontend/         SvelteKit + Tailwind + Svelte Flow + ECharts, Mol* and three.js on demand
deploy/           systemd unit, install script, optional Caddyfile
tools/            event fixtures and offline helpers
tests/            store, watchers, auth, SSO, SCIM, flow, executor, API
```

### Tests

```bash
uv sync --all-extras
uv run pytest -q
```

The client package lives in its own repository with its own suite. Its contract test runs against this app when `spice_monitor` is installed in the same environment.

The suite covers the rerun rule in both watchers, byte offsets and partial lines, scrypt and token handling, role overrides, run-level read grants and their limits, expression and Lua sandboxing, the default flows, the stale-checkpoint guard, the executor loop against a fake adapter, media types for the 3D viewers, the run DAG state machine, artifact versions, aliases, lifecycle stages and promotion gates, cross-project links, Git workspace clone, fast-forward and dirty-checkout refusal, dataset versions, run health thresholds and their dedup, provenance capture and secret redaction, report snapshots and their standalone HTML export, placement ranking and budget refusal, sweep expansion, claiming, Bayesian suggestions to the budget, early stop on a stalled or met objective, live pruning against the finished median, successive-halving promotion to a larger budget, external suggesters and executor linkage, admission quotas and backoff, audit writes and their administrator-only read, VisualDL record parsing and imports, MLflow, W&B and SwanLab imports, LLM trace roll-up, human scoring, command judges and evaluation sets, OIDC login with a fake provider, SCIM user and group provisioning, flow replay, and the HTTP surface through FastAPI's test client. Event parsing is tested twice: against hand-built TFRecord bytes and against event files written by PyTorch, Lightning and a HuggingFace Trainer (checked in under `tests/fixtures/tensorboard`, regenerated by `tools/make_event_fixtures.py`). VisualDL parsing follows the same rule, with a log written by `visualdl.LogWriter` under `tests/fixtures/visualdl` and regenerated by `tools/make_visualdl_fixture.py`. Lua tests skip when `lupa` is not installed.

The built front end can be walked in a headless browser, which fails on any console or page error and writes screenshots to `build/debug`:

```bash
cd frontend
SMOKE_BASE=http://127.0.0.1:8099 SMOKE_EMAIL=you@example.org \
  SMOKE_PASSWORD=... SMOKE_PROJECT=exp SMOKE_RUN=<run id> bun run smoke
```

It needs a server that already has one project with one run. `SMOKE_RUN` picks which run the dashboard opens. `SMOKE_BROWSER` points at a Chromium binary and defaults to Microsoft Edge on macOS.

### Deployment

`deploy/install.sh` installs to `/root/spice_monitor` and runs it under systemd on `127.0.0.1:8080`. For a host with no network, `deploy/make_offline_bundle.sh` builds a tarball whose `install.sh` uses only the bundled wheels. Expose it through a reverse proxy with a certificate, or keep it on a private network. The database is a single SQLite file in `var/`; back that up and the rest is rebuildable.

The repository `Dockerfile` builds the Docker image. The app runs as UID 10001 and the entrypoint fixes ownership of a freshly mounted `/data` volume before dropping privileges. The image is built for `linux/amd64` in CI because the first deployment target is GCP `e2`; add an `arm64` platform if local Apple Silicon builds are needed. The image installs `git` and `openssh-client`, which back the workspace sync and the monitor's SSH identity; a host install or an air-gapped bundle needs those packages available separately.

`deploy/Caddyfile` is a starting point for TLS and a reverse proxy. The service binds `127.0.0.1` by default, so keep it behind the proxy rather than exposing it directly.

### Offline install

`deploy/make_offline_bundle.sh` produces a tarball with the frontend build, the monitor wheel and every dependency wheel, plus an `install.sh` that installs with `pip --no-index`. It uses the existing `frontend/build`, or runs `bun run build` when bun is present, so the target host needs no network and no Node.
