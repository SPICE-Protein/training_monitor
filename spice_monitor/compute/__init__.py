# SPDX-License-Identifier: AGPL-3.0-or-later

"""Provider logins the executor can use.

An account is a row in `compute_accounts` plus a directory of provider-shaped
credential files under the data directory. Keeping the secrets out of SQLite
matches how both providers already work on a laptop (`~/.kaggle` and a
browser profile) and keeps a multi-megabyte cookie jar out of every query.
"""
