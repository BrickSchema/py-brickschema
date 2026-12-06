import io
import pkgutil

import rdflib

from brickschema.graph import Graph
from brickschema.namespaces import OWL, RDF


def test_simplify(owlrl_inference_backend, tmp_path):
    g = Graph(load_brick=True)
    data = pkgutil.get_data(__name__, "data/test.ttl").decode()
    g.load_file(source=io.StringIO(data))

    g.expand("owlrl", simplify=False, backend=owlrl_inference_backend)
    g.serialize(str(tmp_path / "test.ttl"), format="ttl")
    before = len(g)
    assert len(list(g.subjects(RDF.type, OWL.Thing))) > 0

    g.simplify()

    assert len(g) < before
    assert list(g.subjects(RDF.type, OWL.Thing)) == []
    assert list(g.subjects(RDF.type, OWL.Nothing)) == []
    assert not any(a == b for a, b in g.subject_objects(OWL.sameAs))

    q = "SELECT ?type WHERE { bldg:VAV2-4.ZN_T a ?type }"
    rows = list(g.query(q))
    bnodes = [r[0] for r in rows if isinstance(r[0], rdflib.BNode)]
    assert len(bnodes) == 0
