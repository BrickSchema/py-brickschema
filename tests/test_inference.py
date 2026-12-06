import pytest
from brickschema.inference import (
    TagInferenceSession,
)
from brickschema.namespaces import RDF, RDFS, BRICK, TAG
from brickschema.graph import Graph, GraphCollection
from rdflib import Namespace, BNode, Literal, XSD
import io
import json
import pkgutil


def filter_bnodes(input_res):
    res = []
    for row in input_res:
        row = tuple(filter(lambda x: not isinstance(x, BNode), row))
        res.append(row)
    return list(filter(lambda x: len(x) > 0, res))


def test_tagset_inference(shacl_engine):

    g = Graph(load_brick=False)
    g.load_extension("shacl_tag_inference")
    data = pkgutil.get_data(__name__, "data/tags.ttl").decode()
    g.load_file(source=io.StringIO(data))
    g.compile(engine=shacl_engine)

    afs1 = g.query("SELECT ?x WHERE { ?x rdf:type brick:Air_Flow_Sensor }")
    assert len(afs1) == 1
    afsp1 = g.query("SELECT ?x WHERE { ?x rdf:type brick:Air_Flow_Setpoint }")
    assert len(afsp1) == 1
    mafs1 = g.query("SELECT ?x WHERE { ?x rdf:type brick:Max_Air_Flow_Setpoint_Limit }")
    assert len(mafs1) == 1


def test_lookup_tagset():
    session = TagInferenceSession(approximate=False)
    assert session is not None

    tagsets = session.lookup_tagset(
        ["AHU", "Air", "Equipment", "Handler", "Handling", "Unit"]
    )
    assert tagsets[0][0] == {"Air_Handling_Unit"}

    tagsets = session.lookup_tagset(["Air", "Flow", "Sensor", "Point"])
    assert tagsets[0][0] == {"Air_Flow_Sensor"}

    tagsets = session.lookup_tagset(["Air", "Flow", "Sensor", "Equipment"])
    assert len(tagsets) == 0

    tagsets = session.lookup_tagset(["Air", "Flow", "Setpoint", "Point"])
    assert tagsets[0][0] == {"Air_Flow_Setpoint"}

    tagsets = session.lookup_tagset(
        ["Air", "Flow", "Setpoint", "Limit", "Parameter", "Point"]
    )
    assert tagsets[0][0] == {"Air_Flow_Setpoint_Limit"}

    tagsets = session.lookup_tagset(
        ["Max", "Air", "Flow", "Setpoint", "Limit", "Parameter", "Point"]
    )
    assert tagsets[0][0] == {"Max_Air_Flow_Setpoint_Limit"}

    session_13 = TagInferenceSession(approximate=False, brick_version="1.3")
    assert session_13.lookup_tagset(["AHU", "Equipment"])[0][0] == {"AHU"}


def test_most_likely_tagsets():
    session = TagInferenceSession(approximate=True)
    assert session is not None

    tagset1 = ["AHU", "Air", "Handler", "Equipment"]
    inferred, leftover = session.most_likely_tagsets(tagset1)
    assert inferred == ["Air_Handling_Unit"]
    assert len(leftover) == 0

    tagset2 = ["Air", "Flow", "Sensor"]
    inferred, leftover = session.most_likely_tagsets(tagset2)
    assert inferred == ["Air_Flow_Sensor"]
    assert len(leftover) == 0

    tagset3 = ["Air", "Flow", "Sensor", "Equipment"]
    inferred, leftover = session.most_likely_tagsets(tagset3)
    assert inferred == ["Air_Flow_Sensor"]
    assert len(leftover) == 1

    tagset4 = ["Air", "Flow", "Setpoint"]
    inferred, leftover = session.most_likely_tagsets(tagset4, num=1)
    assert inferred == ["Air_Flow_Setpoint"]
    assert len(leftover) == 0

    tagset5 = ["Air", "Flow", "Setpoint", "Limit"]
    inferred, leftover = session.most_likely_tagsets(tagset5, num=1)
    assert inferred == ["Air_Flow_Setpoint_Limit"]
    assert len(leftover) == 0

    tagset6 = ["Max", "Air", "Flow", "Setpoint", "Limit"]
    inferred, leftover = session.most_likely_tagsets(tagset6, num=1)
    assert inferred == ["Max_Air_Flow_Setpoint_Limit"]
    assert len(leftover) == 0


def test_brick_inference(shacl_engine):
    g = Graph(load_brick=True)
    g.load_extension("shacl_tag_inference")

    data = pkgutil.get_data(__name__, "data/brick_inference_test.ttl").decode()
    g.load_file(source=io.StringIO(data))

    g.compile(engine=shacl_engine)

    r = g.query("SELECT ?x WHERE { ?x rdf:type brick:Air_Temperature_Sensor }")
    urls = set([str(row[0]) for row in r])
    real_sensors = set(
        [
            "http://example.com/mybuilding#sensor1",
            "http://example.com/mybuilding#sensor2",
            "http://example.com/mybuilding#sensor3",
        ]
    )
    assert urls == real_sensors


@pytest.mark.skip(
    "Haystack inference is currently broken. See https://github.com/gtfierro/Brick-Haystack-harmonization"
)
def test_haystack_inference():
    data = pkgutil.get_data(__name__, "data/carytown.json").decode()
    raw_model = json.loads(data)
    brick_model = Graph(load_brick=True).from_haystack(
        "http://example.org/carytown", raw_model
    )
    points = brick_model.query(
        """SELECT ?p WHERE {
        ?p rdf:type/rdfs:subClassOf* brick:Point
    }"""
    )
    assert len(points) == 17

    equips = brick_model.query(
        """SELECT ?e WHERE {
        ?e rdf:type/rdfs:subClassOf* brick:Equipment
    }"""
    )
    assert len(equips) == 4


def test_rdfs_inference_subclass():
    EX = Namespace("http://example.com/building#")
    graph = Graph(load_brick=True).from_triples(
        [(EX["a"], RDF.type, BRICK.Temperature_Sensor)]
    )
    graph.expand(profile="rdfs")

    res1 = graph.query(
        f"""SELECT ?type WHERE {{
        <{EX["a"]}> rdf:type ?type
    }}"""
    )

    expected = [
        BRICK.Point,
        BRICK.Class,
        BRICK.Entity,
        BRICK.Sensor,
        RDFS.Resource,
        BRICK.Temperature_Sensor,
    ]

    # filter out BNodes
    res = []
    for row in res1:
        row = tuple(filter(lambda x: not isinstance(x, BNode), row))
        res.append(row)
    res = list(filter(lambda x: len(x) > 0, res))

    assert len(res) == len(expected), f"Results were {res}"
    for expected_class in expected:
        assert (expected_class,) in res, f"{expected_class} not found in {res}"


def test_inference_tags(shacl_engine):
    EX = Namespace("http://example.com/building#")
    graph = Graph(load_brick=True).from_triples(
        [(EX["a"], RDF.type, BRICK.Air_Flow_Setpoint)]
    )
    graph.compile(engine=shacl_engine)

    res1 = graph.query(
        f"""SELECT ?type WHERE {{
        <{EX["a"]}> rdf:type ?type
    }}"""
    )

    expected = [
        BRICK.Air_Flow_Setpoint,
    ]
    # filter out BNodes
    res1 = filter_bnodes(res1)

    assert set(res1) == set(map(lambda x: (x,), expected))

    res2 = graph.query(
        f"""SELECT ?tag WHERE {{
        <{EX["a"]}> brick:hasTag ?tag
    }}"""
    )

    expected = [
        TAG.Point,
        TAG.Air,
        TAG.Flow,
        TAG.Setpoint,
    ]
    res2 = filter_bnodes(res2)

    assert set(res2) == set(map(lambda x: (x,), expected))


def _plain_string_duplicates(graph):
    """
    Triples whose object is a plain literal while the same triple with an
    explicit ^^xsd:string is also present: one term under RDF 1.1, two to rdflib.
    """
    return [
        (s, p, o)
        for s, p, o in graph.triples((None, None, None))
        if isinstance(o, Literal)
        and o.datatype is None
        and o.language is None
        and (s, p, Literal(o, datatype=XSD.string)) in graph
    ]


@pytest.mark.parametrize("graph_class", [Graph, GraphCollection])
def test_compile_adds_no_duplicates(graph_class):
    # Regression: shifty's N-Triples round-trip dropped ^^xsd:string from
    # Brick's sh:name/sh:description/rdf:first literals, so compile() added a
    # plain-literal copy of each one alongside the original. Only shifty
    # round-trips this way, and pyshacl takes minutes over all of Brick.
    shacl_engine = "shifty"
    g = graph_class(load_brick=True)
    data = pkgutil.get_data(__name__, "data/brick_inference_test.ttl").decode()
    g.parse(data=data, format="turtle")
    assert _plain_string_duplicates(g) == []

    before = len(g)
    g.compile(engine=shacl_engine)
    assert len(g) > before
    assert _plain_string_duplicates(g) == []

    size = len(g)
    g.compile(engine=shacl_engine)
    assert len(g) == size


def _graph_names(collection):
    return {c.identifier for c in collection.contexts()}


def test_inference_defaults():
    from brickschema.inference import VBISTagInferenceSession

    tis = TagInferenceSession(load_brick=False)
    assert tis.g._brick_version == "1.5"
    vbis = VBISTagInferenceSession(brick_version="1.2")
    assert vbis._graph._brick_version == "1.2"


def test_reasonable_session_reuse_handles_retractions():
    from brickschema.inference import OWLRLReasonableInferenceSession

    EX = Namespace("urn:ex#")
    session = OWLRLReasonableInferenceSession()
    g = Graph()
    g.add((EX.a, RDF.type, BRICK.Temperature_Sensor))
    g.add((BRICK.Temperature_Sensor, RDFS.subClassOf, BRICK.Sensor))

    session.expand(g)
    assert (EX.a, RDF.type, BRICK.Sensor) in g

    g.remove((EX.a, RDF.type, BRICK.Temperature_Sensor))
    g.remove((EX.a, RDF.type, BRICK.Sensor))
    session.expand(g)
    assert (EX.a, RDF.type, BRICK.Sensor) not in g


def test_compile_graph_collection_reads_named_graphs():
    # GraphCollection reads the union of its graphs, and compile() must add the
    # inferred triples to its default graph, not a fresh named one.
    EX = Namespace("urn:ex#")
    gc = GraphCollection(load_brick=True)
    gc.graph(EX["bldg"]).add((EX["a"], RDF.type, BRICK.Temperature_Sensor))
    graph_names = _graph_names(gc) | {gc.default_graph.identifier}

    gc.compile(engine="shifty")
    assert (EX["a"], BRICK.hasTag, TAG.Temperature) in gc.default_graph
    assert _graph_names(gc) <= graph_names


def test_compile_versioned_graph_collection():
    # As for GraphCollection, but on the SQL store.
    from brickschema.persistent import VersionedGraphCollection

    EX = Namespace("urn:ex#")
    vgc = VersionedGraphCollection("sqlite://")
    with vgc.new_changeset("urn:ex#bldg") as cs:
        cs.add((EX["a"], RDF.type, BRICK.Temperature_Sensor))
    graph_names = _graph_names(vgc) | {vgc.default_context.identifier}

    vgc.compile(extra_graphs=[Graph(load_brick=True)], engine="shifty")
    assert (EX["a"], BRICK.hasTag, TAG.Temperature) in vgc
    assert _graph_names(vgc) <= graph_names
