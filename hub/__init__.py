"""LAN control hub for UDP Control Protocol v2.1 (wire version 2).

The package exposes three layers:

* :mod:`hub.contract` -- the shared, stdlib-only contract implementation. This
  file is a verbatim copy of the one the reference agent runs; never edit it
  here first.
* :mod:`hub.control` -- authority, request lifecycle and snapshot. No I/O.
* :mod:`hub.runtime` / :mod:`hub.web` -- UDP and browser adapters.
"""

__all__ = ["__version__"]
__version__ = "2.0.0"
