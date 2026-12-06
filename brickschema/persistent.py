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
from sqlalchemy import Row, text
import pickle
from . import namespaces as ns
from .graph import BrickBase, Graph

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


def _matches_pattern(triple, pattern):
    return all(
        pat is None or val == pat for val, pat in zip(triple, pattern, strict=True)
    )


class Changeset(Graph):
    def __init__(self, graph_name):
        super().__init__()
        self.name = URIRef(graph_name)
        self.uid = uuid.uuid4()
        self.additions = []
        self.deletions = []
        self._operations = []

    def add(self, *triples):
        """
        Add triples to the changeset
        """
        for triple in triples:
            assert len(triple) == 3
            if isinstance(triple[2], (list, tuple)):
                super().add(triple)
            else:
                self.additions.append(triple)
                self._operations.append(("add", triple))
                super().add(triple)

    def load_file(self, filename=None, source=None, format=None):
        g = Graph().load_file(filename=filename, source=source, format=format)
        self.add(*g.triples((None, None, None)))

        # propagate namespaces
        for pfx, namespace in g.namespace_manager.namespaces():
            self.bind(pfx, namespace)
        return self

    def remove(self, triple):
        self.deletions.append(triple)
        self._operations.append(("remove", triple))
        super().remove(triple)


class VersionedGraphCollection(ConjunctiveGraph, BrickBase):
    def __init__(self, uri: str, *args, brick_version: str = "1.5", **kwargs):
        """
        Create a versioned graph collection backed by a SQLite SQLAlchemy store.
        To create an in-memory store, use uri="sqlite://"
        """
        store = plugin.get("SQLAlchemy", Store)(identifier=URIRef("my_store"))
        # ConjunctiveGraph names its default graph with a fresh BNode, which
        # the SQL store hands back as a URIRef and which differs every time
        # the store is opened. A fixed name survives both.
        kwargs.setdefault("identifier", DATASET_DEFAULT_GRAPH_ID)
        super().__init__(store, *args, **kwargs)
        self._brick_version = brick_version
        self.open(uri, create=True)
        ns.bind_prefixes(self, brick_version=self._brick_version)
        self._precommit_hooks = {}
        self._postcommit_hooks = {}

        with self.conn() as conn:
            if conn.dialect.name != "sqlite":
                raise ValueError(
                    "VersionedGraphCollection requires a SQLite SQLAlchemy URL"
                )
            conn.execute(text("PRAGMA journal_mode=WAL;"))
            conn.execute(text(changeset_table_defn))
            conn.execute(text(changeset_table_idx))
            conn.execute(text(redo_table_defn))

    @property
    def latest_version(self):
        with self.conn() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, timestamp from changesets "
                    "ORDER BY timestamp DESC, rowid DESC LIMIT 1"
                )
            )
            res = rows.fetchone()
            return res._asdict() if res else None

    def version_before(self, ts: str) -> str:
        """Returns the version timestamp most immediately
        *before* the given iso8601-formatted timestamp"""
        with self.conn() as conn:
            rows = conn.execute(
                text(
                    "SELECT timestamp from changesets "
                    "WHERE timestamp < :ts "
                    "ORDER BY timestamp DESC LIMIT 1"
                ),
                {"ts": ts},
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
                raise ValueError("No changesets to undo")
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
                raise ValueError("No changesets to redo")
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
                rows = conn.execute(
                    text(
                        "SELECT id, graph, timestamp from changesets "
                        "GROUP BY id, graph, timestamp "
                        "ORDER BY timestamp DESC, MAX(rowid) DESC"
                    )
                )
            else:
                rows = conn.execute(
                    text(
                        "SELECT id, graph, timestamp from changesets "
                        "WHERE graph = :g "
                        "GROUP BY id, graph, timestamp "
                        "ORDER BY timestamp DESC, MAX(rowid) DESC"
                    ),
                    {"g": str(graph)},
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
            desired_additions = {}
            desired_deletions = {}
            for op, item in cs._operations:
                if op == "add":
                    desired_deletions.pop(item, None)
                    desired_additions[item] = None
                else:
                    for pending in [
                        t for t in desired_additions if _matches_pattern(t, item)
                    ]:
                        desired_additions.pop(pending, None)
                    for triple in graph.triples(item):
                        desired_deletions[triple] = None

            subjects = list(dict.fromkeys(s for s, _, _ in desired_additions))
            additions = desired_additions.copy()
            batch_size = self.store.max_terms_per_where
            for start in range(0, len(subjects), batch_size):
                batch = subjects[start : start + batch_size]
                for triple in graph.triples_choices((batch, None, None)):
                    additions.pop(triple, None)
            deletions = desired_deletions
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
            for pfx, namespace in cs.namespace_manager.namespaces():
                self.bind(pfx, namespace)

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
        changeset_id = None
        if timestamp is None:
            timestamp = datetime.now().isoformat()
        if isinstance(timestamp, Row):
            timestamp = timestamp._mapping
        if hasattr(timestamp, "keys"):
            changeset_id = timestamp.get("id")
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
            cutoff_rowid = None
            if changeset_id is not None:
                cutoff_rowid = conn.execute(
                    text("SELECT MAX(rowid) FROM changesets WHERE id = :id"),
                    {"id": str(changeset_id)},
                ).scalar()
            if cutoff_rowid is not None:
                rows = conn.execute(
                    text(
                        "SELECT * FROM changesets "
                        "WHERE (timestamp > :ts OR (timestamp = :ts AND rowid > :cutoff_rowid)) "
                        "AND (:graph IS NULL OR graph = :graph) "
                        "ORDER BY timestamp DESC, rowid DESC"
                    ),
                    {
                        "ts": timestamp,
                        "cutoff_rowid": cutoff_rowid,
                        "graph": graph,
                    },
                )
            else:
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
