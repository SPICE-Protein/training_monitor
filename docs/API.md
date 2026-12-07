# HTTP API

All routes live under `/api/v1` unless noted. Authentication is a session cookie or `Authorization: Bearer <token>`. A token carries `read`, `write`, `ingest` and/or `exec` scopes and can be bound to one project.

Mutations must send `Content-Type: application/json`, `multipart/form-data` or a Bearer token; any other form post is rejected with 415. Media upload is a raw body, so it always rides a Bearer token. Artifact upload is the one raw-body path a session cookie may use; it skips only the content-type check, not the permission check, and `SameSite=Lax` keeps a cross-site form from carrying the cookie. Workspace file uploads are multipart and take the session cookie like any other mutation.

A request the caller may not see returns 404 rather than 403.

## Auth

```text
POST /api/v1/auth/login | /register | /logout
GET/PATCH /auth/me
GET  /api/v1/auth/oidc/status | /oidc/start | /oidc/callback
GET  /api/v1/auth/tokens
POST /auth/tokens
DELETE /auth/tokens/{id}
```

## Administration

```text
GET  /api/v1/admin/invites
POST /admin/invites
DELETE /admin/invites/{id}
GET  /api/v1/admin/users
GET  /api/v1/admin/audit                     administrator trail; filter by action or user
GET  /api/v1/admin/adapters
POST /admin/adapters
DELETE /admin/adapters/{name}
GET  /api/v1/admin/ssh                      public half, path and origin
POST /admin/ssh/rotate
POST /admin/ssh/test
POST /admin/ssh/import                      store a private key generated on a cluster
POST /admin/ssh/install                     append the monitor key to a login node
POST /admin/ssh/fetch                       copy a login node key into the monitor
GET  /api/v1/admin/alerts
POST /admin/alerts
PUT/DELETE /admin/alerts/{id}
POST /api/v1/admin/alerts/{id}/test
GET/PUT /api/v1/admin/smtp
POST /admin/smtp/test
GET/PUT /api/v1/admin/storage                artifact backend; secrets never returned
POST /admin/storage/test                     write/read/remove a probe object
GET  /api/v1/admin/compute/accounts          provider logins; never their secrets
POST /admin/compute/accounts                 {provider, credentials, kind?, quota_project?, label?, check?}
PATCH/DELETE /admin/compute/accounts/{id}
POST /admin/compute/accounts/{id}/check
POST /api/v1/admin/compute/{provider}/login  start OAuth; returns {state, url}; Colab takes {quota_project}
GET  /admin/compute/{provider}/login/{state} Colab listener status: pending, ready, error or manual
POST /admin/compute/{provider}/login/{state} {code?, quota_project?, label?}
```

## Profiles and sources

```text
GET  /api/v1/profiles                       project kinds, labels, source types and defaults
GET  /api/v1/sources                        every source type and its fields
```

A profile decides a project's source type, session driver, default flows, dashboard layout and run-page cards. `generic` and `spice-posttrain` ship built in.

## Organisations and projects

```text
GET  /api/v1/orgs
POST /orgs
PATCH /orgs/{id}
      /orgs/{id}/members
GET  /api/v1/projects
POST /projects
GET/PATCH/DELETE /projects/{pid}
GET  /api/v1/projects/{pid}/runs
POST /projects/{pid}/runs
GET/POST /projects/{pid}/tasks
PATCH/DELETE /projects/{pid}/tasks/{id}
```

## Project files

Every project has a private workspace beside the database (`var/projects/<pid>/files`). Paths in this API are relative to that workspace; `..`, absolute paths and symbolic links are rejected.

```text
GET    /api/v1/projects/{pid}/files?path=runs/run-a     list a folder
POST   /projects/{pid}/files/upload                     multipart: files[] + paths[], overwrite
POST   /projects/{pid}/files/folder                     {path, name}
POST   /projects/{pid}/files/rename                     {path, name}
DELETE /projects/{pid}/files?path=...                   file or tree
GET    /projects/{pid}/files/download?path=...          one file
GET    /projects/{pid}/files/archive?path=...           folder or file as zip
POST   /projects/{pid}/files/source                     {path, type}: point the watcher at a folder
POST   /projects/{pid}/files/import                     {path, importer, run, prefix}

GET    /api/v1/projects/{pid}/git                       repository, sync state and public key
POST   /projects/{pid}/git/sync                         {url, branch, directory}: clone or fast-forward
DELETE /projects/{pid}/git                             forget the link, keep the files
```

Upload takes one or more `files` parts and a matching `paths` field per file. A browser folder picker sends paths such as `run/rank0/events.out.tfevents.1`, so the tree is recreated as one request. Existing files return 409 unless `overwrite=true`. A file is capped at 2 GiB and one batch at 4 GiB. The response is `{files, count, bytes}`.

`files/source` sets the folder field of the chosen source type (the first required field, `dir` or `build_dir`) to the absolute workspace path, so the existing watcher and settings form keep working without knowing where the data directory is. `files/import` runs the TensorBoard, VisualDL, W&B, MLflow or SwanLab importer against a workspace path; `run` is required for TensorBoard and VisualDL.

A Git sync returns 202 before the clone finishes; poll `GET .../git` until the state is `ready` or `failed`. Only one sync runs per project. The clone uses the monitor's SSH key for `ssh://` and `git@host:path` URLs and works anonymously over `https://`; credentials in a URL are refused. A checkout is depth 1, one branch, no submodules, LFS content skipped, and limited to 1 GiB and 200,000 files. A pull is fast-forward only and refuses a checkout with local changes.

## Runs and ingest

```text
POST /api/v1/projects/{pid}/ingest/metrics | /ingest/heartbeat | /ingest/session | /ingest/media
GET  /api/v1/runs/{rid}
GET  /runs/{rid}/metrics | /tables | /tables/{kind} | /media | /annotations
GET/POST /api/v1/runs/{rid}/shares           read grants
DELETE /shares/{user_id}
GET  /api/v1/runs/{rid}/artifacts            inputs and outputs recorded for the run
GET  /api/v1/runs/{rid}/health               open or all health findings
GET  /api/v1/projects/{pid}/series           several runs at once, for the compare view
GET  /api/v1/media/{id}
GET  /api/v1/projects/{pid}/logs
```

`POST /projects/{pid}/runs` takes `{key, name?, config?, tags?, state?}`. Omitted `config` and `tags` leave the saved values alone, so a client can register a run before it knows its hyperparameters or labels; send `{}` or `[]` to clear one explicitly.

Each metric point may carry an `id`. Two posts with the same id for a run store the point once, so a client can safely retry a batch whose response was lost. Points without an id keep the older behaviour: a repeated `(key, step)` becomes a new attempt.

`ingest/session` is the progress a running remote session posts before its output can be collected: `{target, step, metrics: {...}}`. The older SPICE payload `{tag, ep, q_mean, ...}` maps onto the same run. It takes the token as `X-Auth-Token` or a Bearer header.

`GET /runs/{rid}/metrics` takes `keys` and `max_points`. The server caps
`max_points` at 4000 and returns at most 16 series; without `keys` it uses the
first 16 metric names.

## Artifacts, aliases and datasets

```text
GET/POST /api/v1/projects/{pid}/artifacts    versions; /upload takes raw bytes
GET  /api/v1/projects/{pid}/artifacts/storage        backend and direct-upload support
POST /projects/{pid}/artifacts/presign              signed PUT for S3 backends
POST /projects/{pid}/artifacts/uploads              start a chunked upload
PUT  /projects/{pid}/artifacts/uploads/{uid}?offset= append one chunk
GET/DELETE /projects/{pid}/artifacts/uploads/{uid}   progress or abandon
POST /projects/{pid}/artifacts/uploads/{uid}/finish  hash, store and register
GET  /api/v1/projects/{pid}/artifacts/{aid}/download bytes, or a redirect to S3
GET  /api/v1/projects/{pid}/artifacts/{aid}/lineage
POST /projects/{pid}/artifacts/{aid}/promote          stage, optional metric/eval gate
POST/DELETE /projects/{pid}/artifacts/{aid}/links
PUT/DELETE /projects/{pid}/artifacts/{aid}/aliases/{alias}
GET  /api/v1/projects/{pid}/aliases/{name}/{alias}   resolves a moving label

GET/POST /api/v1/projects/{pid}/datasets
GET/DELETE /datasets/{did}
POST /projects/{pid}/datasets/{did}/versions
GET  .../versions/{version}
GET  /projects/{pid}/datasets/{did}/diff?old=&new=
```

## Placement, policy and execution

```text
GET  /api/v1/projects/{pid}/placements       ranked execution candidates
POST /projects/{pid}/placements/choose
GET  /api/v1/projects/{pid}/policy
POST /projects/{pid}/policy/admit
GET  /api/v1/exec/adapters
GET  /api/v1/projects/{pid}/exec/jobs
POST /exec/jobs                             {spec: {targets, max_steps, max_hours, ...}}
```

## Sweeps

```text
GET/POST /api/v1/projects/{pid}/sweeps
GET/DELETE /sweeps/{sid}
POST /api/v1/sweeps/{sid}/claim
POST /sweeps/{sid}/trials/{tid}
POST /api/v1/sweeps/{sid}/next               bayes only: append one trial
POST /api/v1/sweeps/{sid}/trials/{tid}/launch
```

## Imports

```text
POST /api/v1/projects/{pid}/import/tensorboard | /import/visualdl | /import/mlflow | /import/wandb | /import/swanlab
```

## LLM traces and evaluations

```text
POST /api/v1/projects/{pid}/llm/spans
GET  /api/v1/projects/{pid}/llm/traces
GET  /llm/traces/{trace_id}
POST /api/v1/projects/{pid}/llm/traces/{trace_id}/scores | /judge
GET/POST /api/v1/projects/{pid}/llm/eval-sets
GET/DELETE /api/v1/llm/eval-sets/{sid}
POST /api/v1/llm/eval-sets/{sid}/runs
```

## Flows and run DAGs

```text
GET  /api/v1/flows/nodes
GET/POST /projects/{pid}/flows
GET/PUT/DELETE /projects/{pid}/flows/{id}
POST /flows/{id}/dry-run
GET  /api/v1/flow-runs/{run_id}
POST /flow-runs/{run_id}/replay

GET  /api/v1/graphs/nodes
GET/POST /projects/{pid}/graphs
GET/PUT/DELETE /projects/{pid}/graphs/{gid}
POST /projects/{pid}/graphs/{gid}/run
GET  /projects/{pid}/graph-runs
GET  /graph-runs/{id}
POST /graph-runs/{id}/actions                 cancel | resume
```

## Panels, layouts and reports

```text
GET  /api/v1/panels
GET  /panels/presets
GET/PUT /projects/{pid}/layouts/{name}
GET  /api/v1/projects/{pid}/notifications
POST /notifications/test
GET  /api/v1/alerts/channels
GET  /alerts/configured

GET/POST /api/v1/projects/{pid}/reports
GET/PUT/DELETE /reports/{rid}
GET  /projects/{pid}/reports/{rid}/preview
GET  /projects/{pid}/reports/{rid}/export     standalone HTML, offline
POST /projects/{pid}/reports/{rid}/publish | /unpublish
GET  /api/v1/public/reports/{token}           anonymous, snapshot only
GET  /api/v1/public/reports/{token}/export
GET  /api/v1/public/reports/{token}/media/{id}
```

## SCIM

```text
/scim/v2/Users | /Groups                      bearer SPICE_SCIM_TOKEN, not /api/v1
```
