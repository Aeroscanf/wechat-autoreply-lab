"""Experimental, local-only Windows WeChat auto-reply assistant.

The package deliberately separates message transport from reply policy so that
the Windows UI automation adapter can be replaced without changing business
rules.  It is not an official WeChat integration.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
