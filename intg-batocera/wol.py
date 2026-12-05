"""
Wake-on-LAN for the Batocera box.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import socket

from const import WOL_PORT


def send_magic_packet(mac: str, broadcast: str) -> None:
    """
    Send a Wake-on-LAN magic packet to a network card.

    The packet is six 0xFF bytes followed by the card's address sixteen times,
    sent as a UDP broadcast so it reaches a sleeping or powered-off machine.

    :param mac: the card's address, such as b0:41:6f:13:9f:35
    :param broadcast: the network's broadcast address, such as 192.168.50.255
    :raises ValueError: the address is not a valid network card address
    :raises OSError: the packet could not be sent
    """
    address = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(address) != 6:
        raise ValueError(f"Not a network card address: {mac!r}")

    packet = b"\xff" * 6 + address * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sender.sendto(packet, (broadcast, WOL_PORT))
