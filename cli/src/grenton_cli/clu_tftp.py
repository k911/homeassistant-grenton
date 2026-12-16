"""Compatibility imports for the shared CLU transport library."""

from grenton_cli._protocol.domain.api.tftp import (
    TftpError,
    read_tftp,
)

__all__ = ['TftpError', 'read_tftp']
