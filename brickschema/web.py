"""
Brickschema web module. This embeds a Flask webserver which provides a local web server with:
- SPARQL interpreter + query result visualization
- buttons to perform inference

TODO:
- implement https://www.w3.org/TR/sparql11-protocol/ on /query
"""
import io
import logging
import pkgutil
from urllib.parse import urlparse

from flask import Flask, json, jsonify, request
from rdflib.plugins.sparql.results.jsonresults import JSONResultSerializer

from .inference import TagInferenceSession

logger = logging.getLogger(__name__)


class Server:
    def __init__(self, graph, ignore_prefixes=None):
        self.graph = graph
        self.ignore_prefixes = ignore_prefixes or []
        self.app = Flask(__name__, static_url_path="/static")

        self.app.route("/query", methods=["GET", "POST"])(self.query)
        self.app.route("/reason/<profile>", methods=["POST"])(self.apply_reasoning)
        self.app.route("/", methods=["GET"])(self.home)
        self.app.route("/bindings", methods=["GET"])(self.bindings)

    def query(self):
        if request.method == "GET":
            query = request.args.get("query")
        elif (
            request.method == "POST"
            and request.content_type == "application/x-www-form-urlencoded"
        ):
            query = request.form.get("query")
        elif (
            request.method == "POST"
            and request.content_type == "application/sparql-query"
        ):
            query = request.get_data()
        else:
            return jsonify({"error": "unsupported request method or content type"}), 415
        if not query:
            return jsonify({"error": "no query provided"}), 400
        logger.debug("SPARQL query: %s", query)
        results = self.graph.query(query)
        json_results = io.StringIO()
        JSONResultSerializer(results).serialize(json_results)
        return jsonify(json.loads(json_results.getvalue()))

    def home(self):
        return pkgutil.get_data(__name__, "web/index.html").decode()

    def bindings(self):
        return jsonify(
            {
                prefix: namespace
                for prefix, namespace in self.graph.namespaces()
                if prefix not in self.ignore_prefixes
            }
        )

    def apply_reasoning(self, profile):
        if profile == "shacl":
            self.graph.compile()
        elif profile == "tag":
            brick_version = getattr(self.graph, "_brick_version", "1.5")
            TagInferenceSession(
                load_brick=False, brick_version=brick_version
            ).expand(self.graph)
        else:
            self.graph.expand(profile)
        return jsonify(len(self.graph))

    def start(self, address="localhost:8080"):
        if "://" in address:
            parsed = urlparse(address)
            if not parsed.hostname or not parsed.port:
                raise ValueError(
                    f"Expected address as '<host>:<port>', got {address!r}"
                )
            host, port = parsed.hostname, parsed.port
        else:
            parts = address.split(":")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(
                    f"Expected address as '<host>:<port>', got {address!r}"
                )
            host, port = parts[0], int(parts[1])
        self.app.run(host=host, port=port)
