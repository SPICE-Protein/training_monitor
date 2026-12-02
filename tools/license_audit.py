# SPDX-License-Identifier: AGPL-3.0-or-later
"""Walk the installed dependency graph and flag licenses the dual license forbids.

Run it in the environment that runs the server and, separately, in the one
that builds the front end (`bun install` then point `--node-modules` at
`frontend/node_modules`). Exit status 1 means at least one package is not
redistributable under AGPL-3.0-or-later plus a commercial license.

    python tools/license_audit.py
    python tools/license_audit.py --node-modules frontend/node_modules
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from importlib import metadata

# SPDX identifiers that can ship inside an AGPL project that is also offered
# commercially. Copyleft that is weaker than AGPL (LGPL, MPL) is allowed only
# when it is used as a library and its source is published; the list keeps the
# permissive set and treats everything else as needing a human decision.
ALLOWED = {
    "MIT", "MIT-0", "ISC", "BSD-2-Clause", "BSD-3-Clause", "0BSD",
    "Apache-2.0", "PSF-2.0", "Python-2.0", "Unlicense", "CC0-1.0",
    "Zlib", "BlueOak-1.0.0", "MPL-2.0", "LGPL-3.0-only", "LGPL-3.0-or-later",
}
# Packages whose metadata omits the license field. Each entry names the SPDX id
# found in the upstream repository's LICENSE file; check it there before
# adding another one.
OVERRIDES = {
    "claygl": "BSD-3-Clause",        # github.com/pissang/claygl LICENSE
    "svelte-toolbelt": "MIT",        # github.com/huntabyte/svelte-toolbelt LICENSE
}
DENIED = {
    "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "AGPL-3.0",
    "SSPL-1.0", "BUSL-1.1", "Elastic-2.0", "Commons-Clause",
}
TOKEN = re.compile(r"[A-Za-z0-9.+-]+")


def classify(value: str) -> tuple[str, list[str]]:
    """Return ("ok" | "denied" | "unknown", identifiers found)."""
    found = [tok for tok in TOKEN.findall(value or "") if tok in ALLOWED | DENIED]
    if any(tok in DENIED for tok in found):
        return "denied", found
    if found and all(tok in ALLOWED for tok in found):
        return "ok", found
    return "unknown", found


def python_graph() -> dict[str, tuple[str, str]]:
    """Every installed distribution reachable from this package's requirements."""
    from packaging.requirements import Requirement

    seen: dict[str, tuple[str, str]] = {}

    def relevant(requirement: str) -> str:
        parsed = Requirement(requirement)
        if parsed.marker is not None and not parsed.marker.evaluate():
            return ""
        return parsed.name

    def visit(name: str) -> None:
        key = name.lower().replace("_", "-")
        if key in seen:
            return
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            seen[key] = ("", "")
            return
        seen[key] = (dist.metadata.get("License-Expression")
                     or dist.metadata.get("License") or "", dist.version)
        for requirement in dist.requires or []:
            dep = relevant(requirement)
            if dep:
                visit(dep)

    for requirement in metadata.requires("spice-monitor") or []:
        dep = relevant(requirement)
        if dep:
            visit(dep)
    return {name: value for name, value in seen.items() if value[1]}


def node_graph(root: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    if not os.path.isdir(root):
        return out
    for entry in sorted(os.listdir(root)):
        path = os.path.join(root, entry)
        if entry.startswith(".") or not os.path.isdir(path):
            continue
        if entry.startswith("@"):
            for scoped in sorted(os.listdir(path)):
                manifest = os.path.join(path, scoped, "package.json")
                if os.path.isfile(manifest):
                    with open(manifest, encoding="utf-8") as f:
                        data = json.load(f)
                    license_value = data.get("license") or ""
                    if isinstance(license_value, dict):
                        license_value = license_value.get("type", "")
                    out[f"{entry}/{scoped}"] = (str(license_value),
                                                str(data.get("version", "")))
            continue
        manifest = os.path.join(path, "package.json")
        if os.path.isfile(manifest):
            with open(manifest, encoding="utf-8") as f:
                data = json.load(f)
            license_value = data.get("license") or ""
            if isinstance(license_value, dict):
                license_value = license_value.get("type", "")
            out[entry] = (str(license_value), str(data.get("version", "")))
    return out


def report(name: str, version: str, license_value: str) -> str:
    license_value = OVERRIDES.get(name, license_value)
    verdict, found = classify(license_value)
    if verdict == "ok":
        return ""
    label = ",".join(found) or (license_value.strip() or "no license field")
    return f"{verdict:8} {name} {version}  {label}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-modules", default="")
    args = parser.parse_args()

    bad = 0
    for kind, graph in (("python", python_graph()),
                        ("node", node_graph(args.node_modules))):
        if not graph:
            continue
        print(f"== {kind}")
        for name, (license_value, version) in sorted(graph.items()):
            line = report(name, version, license_value)
            if line:
                bad += 1
                print(line)
        print(f"   {len(graph)} packages")
    if bad:
        print(f"\n{bad} package(s) need a decision before release.")
        return 1
    print("\nAll declared dependencies are AGPL-compatible.")
    return 0


if __name__ == "__main__":
    sys.exit(main())