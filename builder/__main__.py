# SPDX-License-Identifier: Apache-2.0
"""`python3 -m IAC.builder` -- the builder, on loopback."""
import sys

from .server import main

sys.exit(main())
