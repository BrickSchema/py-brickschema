import json

import pytest
from rdflib import Graph
from rdflib import RDF, URIRef
from typer.testing import CliRunner

from brickschema.brickify.main import app
from brickschema.namespaces import BRICK

runner = CliRunner()


def test_rac(tmp_path):
    output = tmp_path / "rac.brick.ttl"
    result = runner.invoke(
        app,
        [
            "tests/data/brickify/RAC/rac.xls",
            "--input-type",
            "rac",
            "--output",
            str(output),
        ],
        input="\n",
    )
    assert result.exit_code == 0, result.output
    assert output.exists()


@pytest.mark.parametrize("custom_config", [False, True])
def test_haystack_ttl(tmp_path, monkeypatch, custom_config):
    source = tmp_path / "building.ttl"
    source.write_text(
        """
        @prefix ex: <urn:example:> .
        @prefix phIoT: <https://project-haystack.org/def/phIoT/3.9.10#> .
        ex:ahu a phIoT:ahu .
        ex:vav a ex:localVav ; phIoT:equipRef ex:ahu .
        """
    )
    output = tmp_path / "brick.ttl"
    parse = Graph.parse

    def parse_with_local_definitions(graph, source=None, **kwargs):
        if source == "https://project-haystack.org/download/defs.ttl":
            return parse(
                graph,
                data="""
                <urn:example:localVav>
                <https://project-haystack.org/def/ph/3.9.10#is>
                <https://project-haystack.org/def/phIoT/3.9.10#vav> .
                """,
                **kwargs,
            )
        return parse(graph, source, **kwargs)

    monkeypatch.setattr(Graph, "parse", parse_with_local_definitions)
    config_args = []
    if custom_config:
        config = tmp_path / "config.json"
        config.write_text(
            json.dumps(
                {
                    "namespace_prefixes": {
                        "brick": str(BRICK),
                        "ph": "https://project-haystack.org/def/ph/3.9.10#",
                    },
                    "operations": [{"data": "<urn:example:vav> a brick:VAV ."}],
                }
            )
        )
        config_args = ["--config", str(config)]
    result = runner.invoke(
        app,
        [
            str(source),
            "--input-type",
            "haystack-v4",
            "--output",
            str(output),
            *config_args,
        ],
    )
    assert result.exit_code == 0, result.exception
    assert (URIRef("urn:example:vav"), RDF.type, BRICK.VAV) in Graph().parse(output)


def test_jinja2(tmp_path):
    output = tmp_path / "jinja2.brick.ttl"
    result = runner.invoke(
        app,
        [
            "tests/data/brickify/jinja2/sheet.csv",
            "--input-type",
            "csv",
            "--config",
            "tests/data/brickify/jinja2/template.yml",
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert output.exists()


def test_rdf(tmp_path):
    output = tmp_path / "rdf.brick.ttl"
    result = runner.invoke(
        app,
        [
            "tests/data/brickify/rdf/input.ttl",
            "--input-type",
            "rdf",
            "--config",
            "tests/data/brickify/rdf/template.yml",
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert output.exists()


def test_tsv(tmp_path):
    output = tmp_path / "tsv.brick.ttl"
    result = runner.invoke(
        app,
        [
            "tests/data/brickify/tsv/sheet.tsv",
            "--input-type",
            "tsv",
            "--config",
            "tests/data/brickify/tsv/template.yml",
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert output.exists()


def test_minify_graph():
    from brickschema.brickify.util import minify_graph

    g = Graph()
    g.add((URIRef("urn:ex#s1"), RDF.type, BRICK.Temperature_Sensor))
    g.add((URIRef("urn:ex#s1"), RDF.type, BRICK.Sensor))
    minify_graph(g, "brickschema/ontologies/1.5/Brick.ttl")
    assert (URIRef("urn:ex#s1"), RDF.type, BRICK.Temperature_Sensor) in g
    assert (URIRef("urn:ex#s1"), RDF.type, BRICK.Sensor) not in g
