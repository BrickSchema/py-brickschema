import asyncio
import logging

import BAC0
from rdflib import Literal, Namespace

from .graph import Graph
from .namespaces import BACNET, BRICK, REF, A

logger = logging.getLogger(__name__)
logging.getLogger("BAC0_Root.BAC0").propagate = False
logging.getLogger("BAC0_Root.BAC0").setLevel(logging.WARNING)

NET = Namespace("urn:bacnet-scan/")


def clean_name(name):
    return (
        str(name)
        .replace(" ", "_")
        .replace("-", "_")
        .replace(".", "_")
        .replace("/", "_")
    )


async def scan_async(
    ns: Namespace = NET,
    ip: str | None = None,
    global_broadcast: bool = False,
) -> Graph:
    """
    Asynchronously scan for BACnet devices on the provided network and return
    a Brick 1.5 Graph representing the discovered controllers and points.

    If ``ip`` is not provided, BAC0 binds using its default interface logic.
    ``ns`` sets the namespace used for the discovered device and point IRIs.
    """
    graph = Graph()

    # ping=False avoids spamming messages on the network
    client = BAC0.connect(ip=ip, ping=False)
    try:
        await client._discover(global_broadcast=global_broadcast)
        devices = await client._devices(_return_list=True)
        for dev in devices:
            logger.debug("Found BACnet device %s", dev)
            name, _vendor, deviceid, address, _network = dev
            dev_name = clean_name(name)
            controller_iri = ns[dev_name]
            device_identifier = f"device,{deviceid}"
            graph.add((controller_iri, A, BRICK.BACnet_Controller))
            graph.add(
                (
                    controller_iri,
                    REF.hasExternalReference,
                    [
                        (A, REF.BACnetReference),
                        (BACNET["device-identifier"], Literal(device_identifier)),
                        (BACNET["object-identifier"], Literal(device_identifier)),
                        (BACNET["object-type"], Literal("device")),
                        (BACNET["object-name"], Literal(str(name).strip())),
                    ],
                )
            )

            logger.info("Scanning BACnet device %s", dev)
            device = await BAC0.device(
                str(address),
                deviceid,
                client,
                history_size=0,
                segmentation_supported=False,
            )
            for point in device.points:
                logger.debug("Found BACnet point %s", point)
                props_obj = point.properties
                object_ident = props_obj.address
                object_type = str(props_obj.type or "")
                object_iri = ns[f"{dev_name}/{object_ident}"]
                graph.add((object_iri, A, BRICK.Point))
                graph.add((object_iri, BRICK.isPointOf, controller_iri))

                obj_ref_id = (
                    f"{object_type},{object_ident}"
                    if object_type
                    else str(object_ident)
                )
                ref_props = [
                    (A, REF.BACnetReference),
                    (BACNET["device-identifier"], Literal(device_identifier)),
                    (BACNET["object-identifier"], Literal(obj_ref_id)),
                ]
                if object_type:
                    ref_props.append((BACNET["object-type"], Literal(object_type)))
                point_name = (
                    str(props_obj.name).strip()
                    if props_obj.name is not None
                    else ""
                )
                if point_name:
                    ref_props.append((BACNET["object-name"], Literal(point_name)))
                point_desc = (
                    str(props_obj.description).strip()
                    if props_obj.description is not None
                    else ""
                )
                if point_desc:
                    ref_props.append((BACNET["description"], Literal(point_desc)))

                graph.add((object_iri, REF.hasExternalReference, ref_props))
    finally:
        await client._disconnect()

    return graph


def scan(
    ns: Namespace = NET,
    ip: str | None = None,
    global_broadcast: bool = False,
) -> Graph:
    """
    Scan for BACnet devices on the provided network. If no network is provided,
    use the default scan logic which scans all available interfaces. Provide a
    network by indicating the IP address that BAC0 should bind to.

    The optional ``ns`` parameter provides a namespace for the graph containing
    the scanned results.
    """
    return asyncio.run(
        scan_async(ns=ns, ip=ip, global_broadcast=global_broadcast)
    )
