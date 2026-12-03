# SPDX-License-Identifier: AGPL-3.0-or-later

"""Table shapes the SPICE preset knows how to normalise."""


def dedup_pathb(header: list[str], rows: list[list[str]]) -> list[list[str]]:
    """One candidate per (episode, mutation); a re-logged candidate keeps the
    later row. Without the tag column an episode is as far as the key goes, so
    a row too short to carry a mutation is kept under a positional key."""
    if not header or "ep" not in header or "mutations" not in header:
        return rows
    ie, im = header.index("ep"), header.index("mutations")
    seen: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        if len(row) > max(ie, im):
            seen[(row[ie], row[im])] = row
        else:
            seen[(str(len(seen)), "")] = row
    return list(seen.values())
