"""
The `graph` module provides a wrapper class + convenience methods for
building and querying a Brick graph
"""
import io
from warnings import warn
import pkgutil
import rdflib
import owlrl
import logging
from pathlib import Path
from typing import List, Optional

from . import namespaces as ns
from . import shacl
from .inference import (
    HaystackInferenceSession,
    OWLRLNaiveInferenceSession,
    OWLRLReasonableInferenceSession,
    TagInferenceSession,
    VBISTagInferenceSession,
)

logger = logging.getLogger(__name__)


def _reopen(data):
    """Wraps already-read file contents in a fresh file-like object."""
    return io.BytesIO(data) if isinstance(data, bytes) else io.StringIO(data)


class BrickBase(rdflib.Graph):
    def _load_packaged_turtle(self, load, resource, **kwargs):
        path = f"ontologies/{self._brick_version}/{resource}"
        data = pkgutil.get_data(__name__, path)
        if data is None:
            raise FileNotFoundError(
                f"Packaged resource {path!r} not found for Brick {self._brick_version}"
            )
        load(source=io.StringIO(data.decode()), format="turtle", **kwargs)

    def _extension_resource(self, extension_name):
        extension_dir = (
            Path(__file__).parent / "ontologies" / self._brick_version / "extensions"
        )
        prefixed = f"brick_extension_{extension_name}.ttl"
        if (extension_dir / prefixed).is_file():
            return f"extensions/{prefixed}"
        plain = f"{extension_name}.ttl"
        if (extension_dir / plain).is_file():
            return f"extensions/{plain}"
        return f"extensions/{prefixed}"

    def rebuild_tag_lookup(self, brick_file=None):
        """
        Rebuilds the internal tag lookup dictionary used for Brick tag->class inference.
        This is broken out as its own method because it is potentially an expensive operation.
        """
        self._tagbackend = TagInferenceSession(
            rebuild_tag_lookup=True,
            brick_version=self._brick_version,
            brick_file=brick_file,
            approximate=False,
        )

    def to_networkx(self):
        """
        Exports the graph as a NetworkX DiGraph. Edge labels are stored in the 'name' attribute
        Returns:
            graph (networkx.DiGraph): networkx object representing this graph
        """
        try:
            import networkx as nx
        except ImportError as e:
            warn("Could not import NetworkX. Need 'networkx' option during install.")
            raise e
        g = nx.DiGraph()
        for (s, p, o) in self.triples((None, None, None)):
            g.add_edge(s, o, name=p)
        return g

    def get_most_specific_class(self, classlist: List[rdflib.URIRef]):
        """
        Given a list of classes (rdflib.URIRefs), return the 'most specific' classes
        This is a subset of the provided list, containing classes that are not subclasses
        of anything else in the list. Uses the class definitions in the graph to perform
        this task

        Args:
            classlist (list of rdflib.URIRef): list of classes

        Returns:
            classlist (list of rdflib.URIRef): list of specific classes
        """

        candidates = set(classlist)
        subclass_path = (ns.RDFS.subClassOf | ns.OWL.equivalentClass) * "+"
        equivalent_path = (ns.OWL.equivalentClass | ns.BRICK.aliasOf) * "+"
        specific = []
        for c in classlist:
            subclasses = set(self.subjects(subclass_path, c))
            narrower = (subclasses & candidates) - {c}
            equiv = set(self.objects(c, equivalent_path)) | set(
                self.subjects(equivalent_path, c)
            )
            if not narrower or narrower.issubset(equiv):
                specific.append(c)

        return specific

    def validate(
        self,
        extra_graphs: Optional[List[rdflib.Graph]] = None,
        engine: Optional[str] = None,
        min_iterations=1,
        max_iterations=10,
    ):
        """
        Validates the graph against the shapes embedded within it, plus any
        shapes in 'extra_graphs'. Does not modify the graph.

        Args:
          extra_graphs (list of rdflib.Graph or brickschema.graph.Graph): extra shape
                and ontology definitions to validate against
          engine (str): the SHACL engine to use. Options are 'shifty', 'topquadrant',
                and 'pyshacl'. Defaults to the first of those that is installed.
          min_iterations (int): minimum rule passes; 'pyshacl' and 'topquadrant' only.
          max_iterations (int): maximum rule passes; 'pyshacl' and 'topquadrant' only.

        Returns:
          (conforms, resultsGraph, resultsText)
        """
        return shacl.validate(
            self,
            extra_graphs,
            engine=engine,
            min_iterations=min_iterations,
            max_iterations=max_iterations,
        )

    def serve(self, address="127.0.0.1:8080", ignore_prefixes=None):
        """
        Start web server offering SPARQL queries and 1-click reasoning capabilities

        Args:
          address (str): <host>:<port> of the web server
          ignore_prefixes (list[str]): list of prefixes not to be added to the query editor's namespace bindings.
        """
        try:
            from . import web
        except ImportError as e:
            raise ImportError(
                "Using the webserver requires the 'web' option:\n\n\tpip install brickschema[web]"
            ) from e
        srv = web.Server(self, ignore_prefixes=ignore_prefixes or [])
        srv.start(address)

    def get_extensions(self):
        """
        Returns a list of Brick extensions

        This currently just lists the extensions already loaded into brickschema,
        but may in the future pull a list of extensions off of an online resolver
        """
        extension_path = (
            Path(__file__).parent / "ontologies" / self._brick_version / "extensions"
        )
        prefix = "brick_extension_"
        extensions = []
        for p in extension_path.glob("*.ttl"):
            name = p.name[: -len(".ttl")]
            if name.startswith(prefix):
                name = name[len(prefix) :]
            extensions.append(name)
        return sorted(extensions)

    def get_alignments(self):
        """
        Returns a list of Brick alignments

        This currently just lists the alignments already loaded into brickschema,
        but may in the future pull a list of alignments off of an online resolver
        """
        alignment_path = (
            Path(__file__).parent / "ontologies" / self._brick_version / "alignments"
        )
        return sorted(
            p.name[len("Brick-") : -len("-alignment.ttl")]
            for p in alignment_path.glob("Brick-*-alignment.ttl")
        )

    def compile(
        self,
        extra_graphs: Optional[List[rdflib.Graph]] = None,
        engine=None,
        min_iterations=1,
        max_iterations=10,
    ):
        """
        Compiles the graph by applying SHACL-AF rules, adding the inferred triples
        to the graph in place. This includes tag inference if the tag inference
        rules are loaded into the graph.

        Possible engines are:
        - 'shifty': default. Rust SHACL-AF engine; requires 'pyshifty'.
        - 'topquadrant': TopQuadrant's SHACL-AF implementation; requires 'brick-tq-shacl'.
        - 'pyshacl': pure-Python implementation; always available.

        Args:
            extra_graphs (list[Graph]): graphs containing extra ontological definitions.
                These are used to drive inference but are *not* added to this graph.
            engine (str): which SHACL engine to use. Defaults to the first of
                'shifty', 'topquadrant', 'pyshacl' that is installed.
            min_iterations (int): minimum rule passes; 'pyshacl' and 'topquadrant' only.
            max_iterations (int): maximum rule passes; 'pyshacl' and 'topquadrant' only.

        Returns:
            self (Graph): this graph, with the inferred triples added
        """
        shacl.infer_in_place(
            self,
            extra_graphs,
            engine=engine,
            min_iterations=min_iterations,
            max_iterations=max_iterations,
        )
        return self

    def expand(
        self,
        profile,
        backend=None,
        simplify=True,
    ):
        """
        Expands the current graph with the inferred triples under the given entailment regime
        and with the given backend. Possible profiles are:
        - 'rdfs': runs RDFS rules
        - 'owlrl': runs full OWLRL reasoning
        - 'vbis': adds VBIS tags

        Possible backends for the 'owlrl' profile are:
        - 'reasonable': default; the Rust OWL 2 RL reasoner from the 'reasonable' package
        - 'owlrl': the pure-Python OWL 2 RL implementation from the 'owlrl' package

        To perform more than one kind of inference in sequence, use '+' to join the profiles:

            import brickschema
            g = brickschema.Graph()
            g.expand(profile='rdfs+owlrl') # performs RDFS inference, then OWLRL inference


        # TODO: currently nothing is cached between expansions
        """
        if "+" in profile:
            for prf in profile.split("+"):
                self.expand(
                    prf,
                    backend=backend,
                    simplify=simplify,
                )
            return self

        if profile == "brick":
            return self.expand("owlrl", backend=backend, simplify=simplify)
        elif profile == "rdfs":
            owlrl.DeductiveClosure(owlrl.RDFS_Semantics).expand(self)
        elif profile == "owlrl":
            if backend is None:
                backend = "reasonable"
            if backend == "reasonable":
                OWLRLReasonableInferenceSession().expand(self)
            elif backend == "owlrl":
                OWLRLNaiveInferenceSession().expand(self)
            else:
                raise ValueError(
                    f"Unknown owlrl backend {backend!r}. Choose 'reasonable' or 'owlrl'."
                )
        elif profile == "vbis":
            VBISTagInferenceSession(brick_version=self._brick_version).expand(self)
        else:
            raise ValueError(f"Invalid profile {profile!r}")

        if simplify:
            self.simplify()
        return self

    def simplify(self):
        """
        Removes redundant and axiomatic triples and other detritus that is produced as a side effect of reasoning.
        Simplification consists of the following steps:
        - remove all "a owl:Thing", "a owl:Nothing" triples
        - remove all "a <blank node" triples
        - remove all "X owl:sameAs X" triples
        - remove generalized-RDF triples with literal subjects
        """
        for entity, etype in list(self.subject_objects(ns.RDF.type)):
            if etype in [ns.OWL.Thing, ns.OWL.Nothing]:
                self.remove((entity, ns.A, etype))
            elif isinstance(etype, rdflib.BNode):
                self.remove((entity, ns.A, etype))

        for a, b in list(self.subject_objects(ns.OWL.sameAs)):
            if a == b:
                self.remove((a, ns.OWL.sameAs, b))

        for s, p, o in list(self.triples((None, None, None))):
            if isinstance(s, rdflib.Literal):
                self.remove((s, p, o))


class GraphCollection(rdflib.Dataset, BrickBase):
    def __init__(
        self,
        *args,
        load_brick=False,
        load_brick_nightly=False,
        brick_version="1.5",
        **kwargs,
    ):
        """Wrapper class and convenience methods for handling Brick models
        and graphs. Accepts the same arguments as RDFlib.Graph

        Args:
            load_brick (bool): if True, loads packaged Brick ontology
                into graph
            load_brick_nightly (bool): if True, loads latest nightly Brick build
                into graph (requires internet connection)
            brick_version (string): the MAJOR.MINOR version of the Brick ontology
                to load into the graph. Only takes effect for the load_brick argument

        Returns:
            A GraphCollection object
        """
        kwargs.update({"default_union": True})
        super().__init__(*args, **kwargs)
        self._brick_version = brick_version
        self._load_brick = load_brick
        self._load_brick_nightly = load_brick_nightly
        self._graph_init()

    def __iter__(self):
        """Iterates over all quads in the store"""
        for (s, p, o, _) in self.quads((None, None, None, None)):
            yield (s, p, o)

    def load_graph(
        self,
        filename: str | None = None,
        source: io.IOBase | None = None,
        format: str | None = None,
        graph: rdflib.Graph | None = None,
        graph_name: rdflib.URIRef | None = None,
    ):
        """
        Imports the triples contained in the indicated file (or graph) into the graph.
        Names the graph using any owl:Ontology declaration found in the file
        or using the 'graph_name' argument if it is provided

        Args:
            filename (str): relative or absolute path to the file
            source (file): file-like object
            graph (brickschema.Graph): graph to load into the collection
            graph_name (rdflib.URIRef): name of the graph (defaults to owl:Ontology instance or 'default')

        Return:
            parsed (rdflib.Graph): the graph loaded from parsing the input
        """
        if graph is None:
            graph = Graph().load_file(filename=filename, source=source, format=format)
        if graph_name is None:
            try:
                graph_name = next(graph.subjects(rdflib.RDF.type, ns.OWL.Ontology))
            except StopIteration:
                warn(
                    f"No owl:Ontology found in graph {filename or source}. Using default graph"
                )
                graph_name = rdflib.graph.DATASET_DEFAULT_GRAPH_ID
        else:
            graph_name = rdflib.URIRef(graph_name)
        g = self.graph(graph_name)
        for (s, p, o) in graph.triples((None, None, None)):
            g.add((s, p, o))
        return g

    def remove_graph(self, graph_name):
        """
        Removes the named graph from the graph store

        Args:
            graph_name (str): name of the graph to remove
        """
        super().remove_graph(graph_name)

    def _graph_init(self):
        """
        Initializes the graph by downloading or loading from local cache the requested
        versions of the Brick ontology.
        """
        ns.bind_prefixes(self, brick_version=self._brick_version)

        if self._load_brick_nightly:
            self.load_graph(
                filename="https://github.com/BrickSchema/Brick/releases/download/nightly/Brick.ttl",
                format="turtle",
                graph_name="https://brickschema.org/schema/Brick#",
            )
        elif self._load_brick:
            self._load_packaged_turtle(
                self.load_graph,
                "Brick.ttl",
                graph_name="https://brickschema.org/schema/Brick#",
            )

        self._tagbackend = None

    @property
    def graph_names(self):
        """
        Returns a list of the names of the graphs in the graph store

        Returns:
            list: list of graph names
        """
        return [g.identifier for g in self.graphs()]

    def load_alignment(self, alignment_name):
        """
        Loads the given alignment into the current graph by name.
        Use get_alignments() to get a list of alignments
        """
        self._load_packaged_turtle(
            self.load_graph, f"alignments/Brick-{alignment_name}-alignment.ttl"
        )

    def load_extension(self, extension_name):
        """
        Loads the given extension into the current graph by name.
        Use get_extensions() to get a list of extensions
        """
        self._load_packaged_turtle(
            self.load_graph, self._extension_resource(extension_name)
        )

    def contexts(self, triple=None):
        """Iterate over all contexts in the graph

        If triple is specified, iterate over all contexts the triple is in.
        """
        for context in self.store.contexts(triple):
            if isinstance(context, rdflib.Graph):
                # TODO: One of these should never happen and probably
                # should raise an exception rather than smoothing over
                # the weirdness - see #225
                yield context
            else:
                yield self.get_context(context)


class Graph(BrickBase):
    def __init__(
        self,
        *args,
        load_brick=False,
        load_brick_nightly=False,
        brick_version="1.5",
        _delay_init=False,
        **kwargs,
    ):
        """Wrapper class and convenience methods for handling Brick models
        and graphs. Accepts the same arguments as RDFlib.Graph

        Args:
            load_brick (bool): if True, loads packaged Brick ontology
                into graph
            load_brick_nightly (bool): if True, loads latest nightly Brick build
                into graph (requires internet connection)
            brick_version (string): the MAJOR.MINOR version of the Brick ontology
                to load into the graph. Only takes effect for the load_brick argument
            _delay_init (bool): if True, the graph will not call internal initialization logic.
                You should not need to touch this.

        Returns:
            A Graph object
        """
        super().__init__(*args, **kwargs)
        self._brick_version = brick_version
        self._load_brick = load_brick
        self._load_brick_nightly = load_brick_nightly
        if not _delay_init:
            self._graph_init()

    def _graph_init(self):
        """
        Initializes the graph by downloading or loading from local cache the requested
        versions of the Brick ontology. If Graph() is initialized Using Graph.open() as
        part of an external store will also call this method automatically
        """
        ns.bind_prefixes(self, brick_version=self._brick_version)

        if self._load_brick_nightly:
            self.load_file(
                "https://github.com/BrickSchema/Brick/releases/download/nightly/Brick.ttl",
                format="turtle",
            )
        elif self._load_brick:
            self._load_packaged_turtle(self.load_file, "Brick.ttl")

        self._tagbackend = None

    def load_file(self, filename=None, source=None, format=None):
        """
        Imports the triples contained in the indicated file into the default graph.

        Args:
            filename (str): relative or absolute path to the file
            source (file): file-like object
        """
        if filename is not None:
            fmt = format if format else rdflib.util.guess_format(filename)
            self.parse(filename, format=fmt)
        elif source is not None:
            # rdflib closes the stream when a parse fails, so read it once and
            # hand each attempt its own buffer over the same bytes. Otherwise
            # every format after the first fails with "I/O operation on closed
            # file" rather than with a real parse error.
            data = source.read()
            formats = [format, "ttl", "n3", "xml"] if format else ["ttl", "n3", "xml"]
            errors = []
            for fmt in formats:
                try:
                    self.parse(source=_reopen(data), format=fmt)
                    return self
                except Exception as e:
                    errors.append(f"{fmt}: {e}")
            raise ValueError(
                "could not parse source as any of "
                f"{', '.join(formats)}:\n  " + "\n  ".join(errors)
            )
        else:
            raise ValueError(
                "Must provide either a filename or file-like source to load_file"
            )
        return self

    def add(self, *triples):
        """
        Adds triples to the graph. Triples should be 3-tuples of rdflib.Nodes.

        If the object of a triple is a list/tuple of length-2 lists/tuples,
        then this method will substitute a blank node as the object of the original
        triple, add the new triples, and add as many triples as length-2 items in the
        list with the blank node as the subject and the item[0] and item[1] as the predicate
        and object, respectively.

        For example, calling add((X, Y, [(A,B), (C,D)])) produces the following triples::

            X Y _b1 .
            _b1 A B .
            _b1 C D .

        or, in turtle::

            X Y [
              A B ;
              C D ;
            ] .

        Otherwise, acts the same as rdflib.Graph.add
        """
        for triple in triples:
            assert len(triple) == 3
            obj = triple[2]
            if isinstance(obj, (list, tuple)):
                for suffix in obj:
                    assert len(suffix) == 2
                bnode = rdflib.BNode()
                self.add((triple[0], triple[1], bnode))
                for (nested_pred, nested_obj) in obj:
                    self.add((bnode, nested_pred, nested_obj))
            else:
                super().add(triple)

    @property
    def nodes(self):
        """
        Returns all nodes in the graph

        Returns:
            nodes (list of rdflib.URIRef): nodes in the graph
        """
        return self.all_nodes()

    def from_haystack(self, namespace, model):
        """
        Adds to the graph the Brick triples inferred from the given Haystack model.
        The model should be a Python dictionary produced from the Haystack JSON export

        Args:
            model (dict): a Haystack model
        """
        sess = HaystackInferenceSession(namespace)
        self.add(*sess.infer_model(model))
        return self

    def from_triples(self, triples):
        """
        Creates a graph from the given list of triples

        Args:
            triples (list of rdflib.Node): triples to add to the graph
        """
        self.add(*triples)
        return self

    def load_alignment(self, alignment_name):
        """
        Loads the given alignment into the current graph by name.
        Use get_alignments() to get a list of alignments
        """
        self._load_packaged_turtle(
            self.load_file, f"alignments/Brick-{alignment_name}-alignment.ttl"
        )

    def load_extension(self, extension_name):
        """
        Loads the given extension into the current graph by name.
        Use get_extensions() to get a list of extensions
        """
        self._load_packaged_turtle(
            self.load_file, self._extension_resource(extension_name)
        )
