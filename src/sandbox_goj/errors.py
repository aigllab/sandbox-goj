"""Standalone errors for the Go Judge sandbox package."""


class SandboxError(Exception):
    """Base exception for all sandbox client and scheduler errors."""

    code = "sandbox_error"


class AuthenticationError(SandboxError):
    """Raised when the sandbox rejects credentials or lacks required authorization."""

    code = "authentication_error"


class ProtocolError(SandboxError):
    """Raised when the sandbox returns malformed or unexpected protocol data."""

    code = "protocol_error"


class CapacityError(SandboxError):
    """Raised when the scheduler queue is full and cannot accept more tasks."""

    code = "capacity_error"
