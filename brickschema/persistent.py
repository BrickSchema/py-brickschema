from datetime import datetime
import logging
import uuid
import time
from contextlib import contextmanager
from rdflib import ConjunctiveGraph, Dataset
from rdflib.graph import DATASET_DEFAULT_GRAPH_ID
from rdflib import plugin, URIRef
from rdflib.store import Store
from rdflib_sqlalchemy import registerplugins
from sqlalchemy import text, Row
import pickle
from .graph import Graph, BrickBase

registerplugins()
logger = logging.getLogger(__name__)

changeset_table_defn = """CREATE TABLE IF NOT EXISTS changesets (
    id TEXT,
    timestamp TIMESTAMP NOT NULL,
    graph TEXT NOT NULL,
    is_insertion BOOLEAN NOT NULL,
    triple BLOB NOT NULL
);"""
changeset_table_idx = """CREATE INDEX IF NOT EXISTS changesets_idx
                        ON changesets (graph, timestamp);"""
redo_table_defn = """CREATE TABLE IF NOT EXISTS redos (
    id TEXT,
    timestamp TIMESTAMP NOT NULL,
    graph TEXT NOT NULL,
    is_insertion BOOLEAN NOT NULL,
    triple BLOB NOT NULL
);"""

_remove_params = ["_delay_init", "brick_version", "load_brick", "load_brick_nightly"]


class PersistentGraph(Graph):
    def __init__(self, uri: str, *args, **kwargs):
        store = plugin.get("SQLAlchemy", Store)(
            identifier="brickschema_persistent_graph"
        )
        kwargs.update({"_delay_init": True})
        super().__init__(store, *args, **kwargs)

        kwargs.update({"create": True})
        for k in _remove_params:
            kwargs.pop(k, None)
        super().open(uri, **kwargs)
        self.uri = uri
        super()._graph_init()


class Changeset(Graph):
    def __init__(self, graph_name):
        super().__init__()
        self.name = URIRef(graph_name)
        self.uid = uuid.uuid4()
        self.additions = []
        self.deletions = []

    def add(self, triple):
        """
        Add a triple to the changeset
        """
        self.additions.append(triple)
        super().add(triple)

    def load_file(self, filename):
        g = Graph()
        g.parse(filename, format="turtle")
        self.additions.extend(g.triples((None, None, None)))
        self += g

        # propagate namespaces
        for pfx, ns in g.namespace_manager.namespaces():
            self.bind(pfx, ns)

    def remove(self, triple):
        self.deletions.append(triple)
        super().remove(triple)


class VersionedGraphCollection(ConjunctiveGraph, BrickBase):
    def __init__(self, uri: str, *args, **kwargs):
        """
        To create an in-memory store, use uri="sqlite://"
        """
        store = plugin.get("SQLAlchemy", Store)(identifier=URIRef("my_store"))
        # ConjunctiveGraph names its default graph with a fresh BNode, which
        # the SQL store hands back as a URIRef and which differs every time
        # the store is opened. A fixed name survives both.
        kwargs.setdefault("identifier", DATASET_DEFAULT_GRAPH_ID)
        super().__init__(store, *args, **kwargs)
        self.open(uri, create=True)
        self._precommit_hooks = {}
        self._postcommit_hooks = {}

        with self.conn() as conn:
            conn.execute(text("PRAGMA journal_mode=WAL;"))
            conn.execute(text(changeset_table_defn))
            conn.execute(text(changeset_table_idx))
            conn.execute(text(redo_table_defn))

    @property
    def latest_version(self):
        with self.conn() as conn:
            rows = conn.execute(text(
                "SELECT id, timestamp from changesets "
                "ORDER BY timestamp DESC, rowid DESC LIMIT 1"
            ))
            res = rows.fetchone()
            return res._asdict() if res else None

    def version_before(self, ts: str) -> str:
        """Returns the version timestamp most immediately
        *before* the given iso8601-formatted timestamp"""
        with self.conn() as conn:
            rows = conn.execute(text(
                "SELECT timestamp from changesets "
                "WHERE timestamp < :ts "
                "ORDER BY timestamp DESC LIMIT 1"),
                                {"ts": ts}
            )
            res = rows.fetchone()
            return res[0] if res else None

    def __len__(self):
        # need to override __len__ because the rdflib-sqlalchemy
        # backend doesn't support .count() for recent versions of
        # SQLAlchemy
        return len(list(self.triples((None, None, None))))

    def undo(self):
        """Undo the most recent changeset."""
        with self._history_transaction(write=True) as conn:
            latest = self.latest_version
            if latest is None:
                raise Exception("No changesets to undo")
            changeset_id = latest["id"]
            logger.info(f"Undoing changeset {changeset_id}")
            rows = conn.execute(
                text("SELECT * FROM changesets WHERE id = :id ORDER BY rowid DESC"),
                {"id": changeset_id},
            )
            self._replay_changeset(self, rows.mappings(), undo=True)
            conn.execute(
                text("INSERT INTO redos SELECT * FROM changesets WHERE id = :id ORDER BY rowid"),
                {"id": changeset_id},
            )
            conn.execute(text("DELETE FROM changesets WHERE id = :id").bindparams(id=changeset_id))

    def redo(self):
        """
        Redoes the most recent changeset.
        """
        with self._history_transaction(write=True) as conn:
            changeset_id = conn.execute(
                text("SELECT id FROM redos ORDER BY rowid DESC LIMIT 1")
            ).scalar()
            if changeset_id is None:
                raise Exception("No changesets to redo")
            logger.info(f"Redoing changeset {changeset_id}")
            rows = conn.execute(
                text("SELECT * FROM redos WHERE id = :id ORDER BY rowid"),
                {"id": changeset_id},
            )
            self._replay_changeset(self, rows.mappings(), undo=False)
            conn.execute(
                text("INSERT INTO changesets SELECT * FROM redos WHERE id = :id ORDER BY rowid"),
                {"id": changeset_id},
            )
            conn.execute(text("DELETE FROM redos WHERE id = :id").bindparams(id=changeset_id))

    @staticmethod
    def _replay_changeset(collection, rows, *, undo):
        for row in rows:
            triple = pickle.loads(row["triple"])
            graph = collection.get_context(URIRef(row["graph"]))
            if bool(row["is_insertion"]) == undo:
                graph.add(triple)
            else:
                graph.remove(triple)

    def versions(self, graph=None):
        """
        Return a list of all versions of the provided graph; defaults
        to the union of all graphs
        """
        with self.conn() as conn:
            if graph is None:
                rows = conn.execute(text(
                    "SELECT DISTINCT id, graph, timestamp from changesets "
                    "ORDER BY timestamp DESC"
                    ))
            else:
                rows = conn.execute(text(
                    "SELECT DISTINCT id, graph, timestamp from changesets "
                    "WHERE graph = :g ORDER BY timestamp DESC").bindparams(g=graph)
                )
            return list(rows)

    def add_precommit_hook(self, hook):
        self._precommit_hooks[hook.__name__] = hook

    def add_postcommit_hook(self, hook):
        self._postcommit_hooks[hook.__name__] = hook

    @property
    def conn(self):
        # Every store operation inside this block, graph reads and writes
        # included, shares its connection and transaction.
        return self.store.transaction

    @contextmanager
    def _history_transaction(self, *, write=False):
        with self.conn() as conn:
            # SQLite otherwise defers the transaction until the first write.
            if not conn.connection.driver_connection.in_transaction:
                conn.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    @contextmanager
    def new_changeset(self, graph_name, ts=None):
        if not isinstance(graph_name, URIRef):
            graph_name = URIRef(graph_name)
        insert_changeset = text(
            "INSERT INTO changesets VALUES (:uid, :ts, :graph, :deletion, :triple)"
        )
        with self._history_transaction(write=True) as conn:
            transaction_start = time.time()
            cs = Changeset(graph_name)
            yield cs
            if ts is None:
                ts = datetime.now().isoformat()
            graph = self.get_context(graph_name)
            requested_additions = dict.fromkeys(cs.additions)
            subjects = list(dict.fromkeys(s for s, _, _ in requested_additions))
            additions = requested_additions.copy()
            batch_size = self.store.max_terms_per_where
            for start in range(0, len(subjects), batch_size):
                batch = subjects[start : start + batch_size]
                for triple in graph.triples_choices((batch, None, None)):
                    additions.pop(triple, None)
            deletions = dict.fromkeys(
                triple
                for pattern in cs.deletions
                for triple in graph.triples(pattern)
                if triple not in requested_additions
            )
            # The changeset is a forward delta; it is logged as the backward
            # delta that undoes it, so deletions are logged as insertions and
            # additions as deletions.
            rows = [
                {
                    "uid": str(cs.uid),
                    "ts": ts,
                    "graph": str(graph_name),
                    "deletion": deletion,
                    "triple": pickle.dumps(triple),
                }
                for triples, deletion in ((deletions, True), (additions, False))
                for triple in triples
            ]
            if rows:
                conn.execute(insert_changeset, rows)
                conn.execute(text("DELETE FROM redos"))

            self.store.removeN([(s, p, o, graph) for s, p, o in deletions])
            self.store.addN((s, p, o, graph) for s, p, o in additions)
            for pfx, ns in cs.namespace_manager.namespaces():
                self.bind(pfx, ns)

            # take care of precommit hooks
            transaction_end = time.time()
            for hook in self._precommit_hooks.values():
                hook(self)
            logger.debug(
                "Committing %d additions and %d removals to %s after %s seconds",
                len(additions),
                len(deletions),
                graph_name,
                transaction_end - transaction_start,
            )
        for hook in self._postcommit_hooks.values():
            hook(self)

    def latest(self, graph):
        return self.get_context(graph)

    def graph_at(self, timestamp=None, graph=None):
        """Return a copy of a named graph or of the union at a given time."""
        g = Graph()
        if timestamp is None:
            timestamp = datetime.now().isoformat()
        if isinstance(timestamp, Row):
            timestamp = timestamp._mapping
        if hasattr(timestamp, "keys"):
            timestamp = timestamp["timestamp"]

        logger.debug("Reconstructing graph %s at %s", graph, timestamp)
        snapshot = Dataset(default_union=True)
        with self._history_transaction() as conn:
            for prefix, namespace in self.namespaces():
                g.bind(prefix, namespace)
            snapshot.addN(
                (s, p, o, context.identifier)
                for s, p, o, context in self.quads((None, None, None, graph))
            )
            rows = conn.execute(
                text(
                    "SELECT * FROM changesets WHERE timestamp > :ts "
                    "AND (:graph IS NULL OR graph = :graph) "
                    "ORDER BY timestamp DESC, rowid DESC"
                ),
                {"ts": timestamp, "graph": graph},
            )
            self._replay_changeset(snapshot, rows.mappings(), undo=True)
        g += snapshot.triples((None, None, None))
        return g
