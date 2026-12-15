"""Compatibility imports for the shared CLU transport library."""

import _integration_path  # noqa: F401
from homeassistant_grenton.domain.api.tftp import (
    TftpError,
    read_tftp,
)

__all__ = ['TftpError', 'read_tftp']
