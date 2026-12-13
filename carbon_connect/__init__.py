"""Carbon Connect subsystem.

This package adds the local gateway, device registry, pairing flow, and
protocol definitions used by Carbon AI to reach companion devices.
"""

from .service import CarbonConnectService, get_service

__all__ = ["CarbonConnectService", "get_service"]
