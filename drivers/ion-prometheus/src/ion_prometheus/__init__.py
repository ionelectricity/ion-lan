"""A Prometheus exporter for iON Smart Relays and HANblue meter readers on the local network.

It polls each device through the ion-lan package and serves the latest values
on /metrics. Run it with ``ion-prometheus CONFIG`` or ``python -m ion_prometheus CONFIG``.
"""

from ._version import __version__

__all__ = ["__version__"]
