# SPDX-License-Identifier: AGPL-3.0-or-later

from spice_monitor.client import spice_track


def test_mime_for_keeps_molecules_and_meshes_apart():
    # The 3D panel routes on these types: chemical/* goes to Mol*,
    # model/* and application/ply go to the mesh viewer.
    assert spice_track.mime_for("design.pdb") == "chemical/x-pdb"
    assert spice_track.mime_for("state.CIF") == "chemical/x-cif"
    assert spice_track.mime_for("mesh.glb") == "model/gltf-binary"
    assert spice_track.mime_for("scene.gltf") == "model/gltf+json"
    assert spice_track.mime_for("part.obj") == "model/obj"
    assert spice_track.mime_for("part.stl") == "model/stl"
    assert spice_track.mime_for("cloud.ply") == "application/ply"


def test_mime_for_falls_back_to_the_os_table():
    assert spice_track.mime_for("figure.png") == "image/png"
    assert spice_track.mime_for("notes.unknownext").endswith("octet-stream")