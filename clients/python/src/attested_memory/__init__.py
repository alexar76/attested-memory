"""Python client for Attested Memory — verifiable memory for AI agents."""

__version__ = "0.4.0"

from .actor import Actor  # noqa: E402
from .client import AttestedMemoryError, Client, IntegrityError, check_integrity, content_hash  # noqa: E402
from .provenance import verify_lineage  # noqa: E402

__all__ = ["Actor", "AttestedMemoryError", "Client", "IntegrityError", "check_integrity", "content_hash",
           "verify_lineage", "__version__"]
