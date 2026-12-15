# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""The collaborative Workspace: staged edits, review, access requests, backups.

`service` is the Workspace itself, its web routes and its page; `stage` is the
staging engine for one directory. A host says who it is once, with
`service.declare_host(...)`, and everything else follows from its config.
"""
