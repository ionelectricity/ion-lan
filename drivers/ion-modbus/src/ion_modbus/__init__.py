"""A Modbus TCP server for iON devices: the iON Smart Relay and the HANblue meter reader.

Each device is a Modbus unit. The server polls the devices over their LAN API
with ion-lan and answers every Modbus request from the latest reading. Run it
with ``ion-modbus CONFIG`` or ``python -m ion_modbus CONFIG``; the README has
the register map.
"""

from ._version import __version__

__all__ = ["__version__"]
