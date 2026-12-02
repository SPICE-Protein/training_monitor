# SPDX-License-Identifier: AGPL-3.0-or-later

"""Key exchange between the monitor and a Slurm login node."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import pytest

from spice_monitor.server import ssh

pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen"),
                                reason="ssh-keygen is not installed")


def keypair(tmp_path):
    private = tmp_path / "id_ed25519"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test",
         "-f", str(private)], check=True, capture_output=True)
    return private.read_text(), (tmp_path / "id_ed25519.pub").read_text()


class Proc:
    returncode = 0
    stdout = ""
    stderr = ""


def test_import_stores_the_private_key_and_derives_its_public_half(tmp_path):
    private, public = keypair(tmp_path)
    data = str(tmp_path / "data")

    derived = ssh.import_private_key(data, private)

    assert derived.split()[1] == public.split()[1]
    assert ssh.public_key(data).split()[1] == public.split()[1]
    assert ssh.origin(data) == "imported"


def test_import_rejects_a_public_key_that_does_not_match(tmp_path):
    private, _ = keypair(tmp_path)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    _, other = keypair(other_dir)

    with pytest.raises(ValueError, match="does not match"):
        ssh.import_private_key(str(tmp_path / "data"), private, other)


def test_install_appends_the_monitor_key_and_quotes_it(tmp_path, monkeypatch):
    data = str(tmp_path / "data")
    seen = {}

    def fake_run(host, data_dir, remote, **kwargs):
        seen["host"] = host
        seen["remote"] = remote
        return Proc(), ""

    monkeypatch.setattr(ssh, "_run_remote", fake_run)

    out = ssh.install_public_key("me@login", data)

    assert out["ok"] is True
    assert seen["host"] == "me@login"
    assert ssh.public_key(data).split()[1] in seen["remote"]
    assert "authorized_keys" in seen["remote"]


def test_fetch_reads_the_remote_key_into_the_monitor(tmp_path, monkeypatch):
    private, public = keypair(tmp_path)
    data = str(tmp_path / "data")

    remote = SimpleNamespace(returncode=0, stdout=private, stderr="")
    monkeypatch.setattr(ssh, "_run_remote", lambda *a, **k: (remote, ""))

    out = ssh.fetch_private_key("me@login", data, "~/.ssh/id_ed25519")

    assert out["ok"] is True
    assert ssh.origin(data) == "imported"
    assert ssh.public_key(data).split()[1] == public.split()[1]


def test_fetch_refuses_a_file_without_a_private_key(tmp_path, monkeypatch):
    data = str(tmp_path / "data")

    remote = SimpleNamespace(returncode=0, stdout="not a key", stderr="")
    monkeypatch.setattr(ssh, "_run_remote", lambda *a, **k: (remote, ""))

    out = ssh.fetch_private_key("me@login", data, "~/.ssh/id_ed25519")

    assert out["ok"] is False
    assert "did not contain a private key" in out["detail"]
