from types import SimpleNamespace

import pytest
from rdflib import Literal, Namespace

from brickschema import Graph, bacnet, merge, shacl
from brickschema.namespaces import BACNET, BRICK, REF, A
from brickschema.orm import Equipment, Location, SQLORM
from brickschema.web import Server


def test_shacl_pyshacl_zero_iterations():
    inferred = shacl.infer(
        Graph(), engine="pyshacl", min_iterations=0, max_iterations=0
    )
    assert len(inferred) == 0


def test_orm_sqlorm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    EX = Namespace("urn:ex#")
    g = Graph(load_brick=True)
    g.add((EX.vav1, A, BRICK.VAV))
    g.add((EX.s1, A, BRICK.Temperature_Sensor))
    g.add((EX.vav1, BRICK.hasPoint, EX.s1))
    g.add((EX.z1, A, BRICK.HVAC_Zone))
    g.add((EX.vav1, BRICK.hasLocation, EX.z1))

    orm = SQLORM(g)
    assert (tmp_path / "brick_orm.db").exists()
    assert len(orm.session.query(Equipment).all()) == 1
    assert len(orm.session.query(Location).filter(Location.type == BRICK.HVAC_Zone).all()) == 1


def test_web_server_routes_and_start():
    EX = Namespace("urn:ex#")
    for profile in ["shacl", "tag", "vbis", "rdfs", "owlrl"]:
        g = Graph(load_brick=True)
        g.add((EX.s1, A, BRICK.Temperature_Sensor))
        g.add((EX.s2, BRICK.hasTag, Namespace("https://brickschema.org/schema/BrickTag#").Temperature))
        srv = Server(g)
        client = srv.app.test_client()

        assert client.get("/").status_code == 200
        assert client.get("/bindings").status_code == 200
        resp = client.post(f"/reason/{profile}")
        assert resp.status_code == 200, f"/reason/{profile} failed"

    with pytest.raises(ValueError):
        Server(Graph()).start("not-an-address")


def test_bacnet_scan_async_mocked(monkeypatch):
    class FakePoint:
        def __init__(self):
            self.properties = SimpleNamespace(
                address=1,
                type="analog-input",
                name="Zone Temp",
                description=None,
                units_state="degreesFahrenheit",
            )

    class FakeDevice:
        def __init__(self):
            self.points = [FakePoint()]

    class FakeClient:
        async def _discover(self, global_broadcast=False):
            return None

        async def _devices(self, _return_list=False):
            return [("AHU 1", "Acme", 123, "192.168.1.10", {0})]

        async def _disconnect(self):
            return None

    async def fake_device(address, deviceid, client, **kwargs):
        return FakeDevice()

    monkeypatch.setattr(bacnet.BAC0, "connect", lambda **kwargs: FakeClient())
    monkeypatch.setattr(bacnet.BAC0, "device", fake_device)

    EX = Namespace("urn:scan/")
    g = bacnet.scan(ns=EX)

    assert (EX.AHU_1, A, BRICK.BACnet_Controller) in g
    assert (EX["AHU_1/1"], A, BRICK.Point) in g
    assert (EX["AHU_1/1"], BRICK.isPointOf, EX.AHU_1) in g
    assert (None, A, REF.BACnetReference) in g
    assert (None, BACNET["device-identifier"], Literal("device,123")) in g
    assert (None, BACNET["object-identifier"], Literal("analog-input,1")) in g


def test_merge_dedupe3_fast_path():
    EX = Namespace("urn:ex#")
    g1 = Graph()
    g1.add((EX.vav1, A, BRICK.VAV))
    g2 = Graph()
    g2.add((EX.vav_one, A, BRICK.VAV))

    merged = merge.merge_type_cluster(g1, g2, EX)
    assert len(list(merged.subjects(A, BRICK.VAV))) == 1
