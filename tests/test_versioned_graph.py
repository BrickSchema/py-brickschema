import pytest
from brickschema.persistent import VersionedGraphCollection
from brickschema.namespaces import BRICK, A
from rdflib import Namespace


def test_versioned_graph():
    g = VersionedGraphCollection("sqlite://")
    EX = Namespace("urn:ex#")
    g.bind("ex", EX)
    assert len(g) == 0
    with g.new_changeset("abc") as cs:
        cs.add((EX["a"], A, BRICK.Sensor))
    assert len(g) == 1
    with g.new_changeset("abc") as cs:
        cs.add((EX["b"], A, BRICK.Sensor))
    assert len(g) == 2
    g.undo()
    assert len(g) == 1
    g.redo()
    assert len(g) == 2


def test_versioned_graph_at():
    g = VersionedGraphCollection("sqlite://")
    EX = Namespace("urn:ex#")
    g.bind("ex", EX)
    assert len(g) == 0
    with g.new_changeset("abc") as cs:
        cs.add((EX["a"], A, BRICK.Sensor))
    assert len(g) == 1
    _tmp = g.graph_at(g.latest_version["timestamp"])
    assert len(_tmp) == 1
    with g.new_changeset("abc") as cs:
        cs.add((EX["b"], A, BRICK.Sensor))
    _tmp = g.graph_at(g.latest_version["timestamp"])
    assert len(_tmp) == 2

    assert len(g) == 2
    g.undo()
    assert len(g) == 1
    g.redo()
    assert len(g) == 2


def test_failed_changeset_is_reverted(monkeypatch):
    g = VersionedGraphCollection("sqlite://")
    EX = Namespace("urn:ex#")
    with g.new_changeset("abc") as cs:
        cs.add((EX["a"], A, BRICK.Sensor))
    before = g.latest_version

    def failing_add(quads):
        raise RuntimeError("store write failed")

    monkeypatch.setattr(g.store, "addN", failing_add)
    with pytest.raises(RuntimeError):
        with g.new_changeset("abc") as cs:
            cs.remove((EX["a"], A, BRICK.Sensor))
            cs.add((EX["b"], A, BRICK.Sensor))

    # the graph and the changeset log are both as they were
    assert set(g.triples((None, None, None))) == {(EX["a"], A, BRICK.Sensor)}
    assert g.latest_version == before


def test_undo_redo_named_graphs():
    collection = VersionedGraphCollection("sqlite://")
    first = collection.get_context("urn:first")
    second = collection.get_context("urn:second")
    shared = (Namespace("urn:ex:").sensor, A, BRICK.Sensor)
    timestamp = "2026-01-01T00:00:00"

    with collection.new_changeset(first.identifier, ts=timestamp) as changeset:
        changeset.add(shared)
    with collection.new_changeset(second.identifier, ts=timestamp) as changeset:
        changeset.add(shared)
    with collection.new_changeset(first.identifier) as changeset:
        changeset.add(shared)

    collection.undo()
    assert shared in first
    assert shared not in second
    collection.undo()
    assert shared not in collection
    collection.redo()
    assert shared in first
    assert shared not in second
    collection.redo()
    assert shared in first
    assert shared in second

    with collection.new_changeset(first.identifier) as changeset:
        changeset.remove((shared[0], None, None))
    assert shared not in first
    assert shared in second
    assert shared in collection.graph_at(
        collection.versions(first.identifier)[-1], first.identifier
    )
    collection.undo()
    assert shared in first

    with collection.new_changeset(second.identifier) as changeset:
        changeset.add((shared[0], A, BRICK.Point))
    with pytest.raises(Exception, match="No changesets to redo"):
        collection.redo()


def test_union_snapshot_preserves_triples_shared_by_named_graphs():
    collection = VersionedGraphCollection("sqlite://")
    shared = (Namespace("urn:ex:").sensor, A, BRICK.Sensor)
    with collection.new_changeset("urn:first") as changeset:
        changeset.add(shared)
    first_version = collection.latest_version
    with collection.new_changeset("urn:second") as changeset:
        changeset.add(shared)

    assert shared in collection.graph_at(first_version)
    assert shared not in collection.graph_at(first_version, "urn:second")


def test_same_changeset_add_remove_and_shared_timestamp_snapshot(tmp_path):
    EX = Namespace("urn:ex#")
    vgc = VersionedGraphCollection("sqlite://")
    t1 = (EX.a, A, BRICK.Sensor)
    t2 = (EX.b, A, BRICK.Sensor)

    # Add then remove a new triple in the same changeset -> no-op
    with vgc.new_changeset("urn:g") as cs:
        cs.add(t1)
        cs.remove(t1)
    assert t1 not in vgc

    # Add then remove an existing triple in the same changeset -> deleted
    with vgc.new_changeset("urn:g") as cs:
        cs.add(t1)
    assert t1 in vgc
    with vgc.new_changeset("urn:g") as cs:
        cs.add(t1)
        cs.remove(t1)
    assert t1 not in vgc

    # Remove then add an existing triple in the same changeset -> stays present
    with vgc.new_changeset("urn:g") as cs:
        cs.add(t1)
    with vgc.new_changeset("urn:g") as cs:
        cs.remove(t1)
        cs.add(t1)
    assert t1 in vgc

    # Snapshot at v1 when v1 and v2 share a timestamp
    vgc2 = VersionedGraphCollection("sqlite://")
    ts = "2026-01-01T00:00:00"
    with vgc2.new_changeset("urn:g1", ts=ts) as cs:
        cs.add(t1)
    v1 = vgc2.latest_version
    with vgc2.new_changeset("urn:g2", ts=ts) as cs:
        cs.add(t2)
    snap = vgc2.graph_at(v1)
    assert t1 in snap
    assert t2 not in snap

    # Blank-node shorthand and non-turtle load_file in Changeset + BrickBase methods
    xml_path = tmp_path / "sample.xml"
    xml_path.write_text(
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="urn:ex#xml_sensor">'
        '<rdf:type rdf:resource="https://brickschema.org/schema/Brick#Sensor"/>'
        "</rdf:Description></rdf:RDF>"
    )
    with vgc2.new_changeset("urn:g3") as cs:
        cs.add((EX.room, BRICK.area, [(BRICK.value, Namespace("urn:v:")["10"])]))
        cs.load_file(str(xml_path))
    assert (EX.xml_sensor, A, BRICK.Sensor) in vgc2
    assert "223p" in vgc2.get_extensions()
    vgc2.expand("owlrl")
