# SPDX-License-Identifier: AGPL-3.0-or-later

from types import SimpleNamespace

from spice_monitor.adapters.base import JobSpec
from spice_monitor.adapters.slurm import SlurmAdapter, map_state


def _fake_run(monkeypatch, replies):
    """Replace subprocess.run; `replies` is a list of (stdout, code) pairs."""
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        out, code = replies.pop(0)
        return SimpleNamespace(returncode=code, stdout=out, stderr="")

    monkeypatch.setattr("spice_monitor.adapters.slurm.subprocess.run", run)
    return calls


def test_push_submits_a_wrapped_command(monkeypatch):
    calls = _fake_run(monkeypatch, [("4242;gpu01\n", 0)])
    adapter = SlurmAdapter(command="python train.py --episodes 40",
                           cwd="/shared/lab", partition="gpu",
                           log_path="logs/%j.out")
    job_id = adapter.push(JobSpec(run_key="ep12"))

    assert job_id == "4242"
    argv = calls[0]
    assert argv[0] == "sbatch"
    assert "--wrap" in argv
    # The command stays one argv element, quoting is subprocess's job.
    assert argv[argv.index("--wrap") + 1] == "python train.py --episodes 40"
    assert argv[argv.index("--partition") + 1] == "gpu"
    assert argv[argv.index("--chdir") + 1] == "/shared/lab"
    assert argv[argv.index("--output") + 1] == "logs/%j.out"


def test_push_over_ssh_quotes_the_remote_command(monkeypatch):
    calls = _fake_run(monkeypatch, [("77;cluster\n", 0)])
    adapter = SlurmAdapter(command="run.sh", ssh_host="me@login")
    assert adapter.push(JobSpec()) == "77"
    argv = calls[0]
    assert argv[:2] == ["ssh", "me@login"]
    assert "--wrap run.sh" in argv[2]


def test_status_maps_sacct_states(monkeypatch):
    for raw, want in [("COMPLETED\nCOMPLETED\n", "complete"),
                      ("CANCELLED by 1000\n", "canceled"),
                      ("FAILED\n", "error"),
                      ("PENDING\n", "pending"),
                      ("OUT_OF_MEMORY\n", "error")]:
        calls = _fake_run(monkeypatch, [(raw, 0)])
        assert SlurmAdapter().status("1") == want, raw
        assert calls[0][0] == "sacct"


def test_status_falls_back_to_squeue(monkeypatch):
    calls = _fake_run(monkeypatch, [("", 1), ("RUNNING\n", 0)])
    assert SlurmAdapter().status("9") == "running"
    assert calls[1][0] == "squeue"


def test_cancel_uses_scancel(monkeypatch):
    calls = _fake_run(monkeypatch, [("", 0)])
    SlurmAdapter().cancel("42")
    assert calls[0] == ["scancel", "42"]


def test_output_copies_the_matching_files_into_the_session_dir(tmp_path):
    out = tmp_path / "out"
    (out / "checkpoints" / "posttrain").mkdir(parents=True)
    (out / "checkpoints" / "posttrain" / "latest.json").write_text("{}")
    (out / "checkpoints" / "posttrain" / "buffer.npz").write_text("skip me")
    adapter = SlurmAdapter(output_dir=str(out))

    dest = tmp_path / "dest"
    found = adapter.output(
        "1", r"(latest\.json|checkpoints/posttrain/(?!buffer\.npz))", str(dest))

    # Relative paths survive, so find_session_root can locate the checkpoint.
    assert found == [str(dest / "checkpoints" / "posttrain" / "latest.json")]
    assert (dest / "checkpoints" / "posttrain" / "latest.json").read_text() == "{}"
    assert not (dest / "checkpoints" / "posttrain" / "buffer.npz").exists()


def test_logs_follow_the_job_id(monkeypatch):
    calls = _fake_run(monkeypatch, [("epoch 40 done\n", 0)])
    adapter = SlurmAdapter(log_path="logs/%x-%j.out", job_name="lineage")
    assert adapter.logs("5") == "epoch 40 done\n"
    assert calls[0] == ["cat", "logs/lineage-5.out"]


def test_state_mapping_words():
    assert map_state("") == "unknown"
    assert map_state("NODE_FAIL") == "error"
    assert map_state("CANCELLED+") == "canceled"

def test_ssh_identity_is_passed_to_ssh(monkeypatch):
    calls = _fake_run(monkeypatch, [("7;gpu01\n", 0)])
    adapter = SlurmAdapter(command="run.sh", ssh_host="me@login",
                           ssh_identity="/keys/stm")
    assert adapter.push(JobSpec()) == "7"
    argv = calls[0]
    assert argv[:3] == ["ssh", "-i", "/keys/stm"]
    assert "--wrap run.sh" in argv[argv.index("me@login") + 1]


def test_registry_builds_a_slurm_adapter():
    from spice_monitor.adapters import registry
    adapter = registry.build("slurm", {"command": "python train.py",
                                       "partition": "gpu",
                                       "ssh_host": "me@login"})
    assert adapter.name == "slurm"
    assert adapter.partition == "gpu"
    assert adapter.ssh_host == "me@login"
