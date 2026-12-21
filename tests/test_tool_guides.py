"""The tool guides of the wiki (Module 11 phase 7.3): one guide per tool in docs/tools/, with the same sections, and
every reference in the documentation resolving to a file, a page, or a heading that exists."""

import re

import pytest

from core.config import GATEWAY_ROUTES, PROJECT_ROOT
from platform_console import health, wiki
from platform_mcp.docs import DocTree

TOOLS_DIR = PROJECT_ROOT / "docs" / "tools"
SECTIONS = ["What it is in NovaLake", "How to reach it", "Common tasks", "Good practices", "Known problems", "References"]

# Each component of the components table in docs/evolution.md, and the guide that covers it. Specifications (the
# contract, the registry, the semantic model, the environments) are documented by docs/framework.md and the module
# documents; they are files, not tools. A new component fails test_every_component_has_a_guide until it is added here.
COMPONENT_GUIDES = {
    "Data contract (`metadata/datasets.yaml`)": None,
    "Pipeline registry (`core/pipeline.py`)": None,
    "Semantic model (`semantic/model`)": "cube.md",
    "Environments (`governance/environments.yaml`)": "console.md",
    "Dagster": "dagster.md",
    "`novalake_ops` code location (host)": "dagster.md",
    "Health, incidents, and alerts": "mcp.md",
    "Spark 3.5": "spark.md",
    "DuckDB": "duckdb.md",
    "Apache Iceberg": "iceberg.md",
    "Project Nessie (Iceberg REST)": "nessie.md",
    "MinIO": "minio.md",
    "PostgreSQL": "postgres.md",
    "Debezium + Kafka (KRaft)": "kafka-debezium.md",
    "OpenLineage + Marquez": "marquez.md",
    "Cube": "cube.md",
    "Apache Superset": "superset.md",
    "Gateway (Caddy)": "gateway.md",
    "NovaLake Console": "console.md",
    "NovaLake MCP server": "mcp.md",
    "Branch-write MCP server (`novalake_write`) and agent workspaces": "mcp.md",
    "Agent evaluations (`evals/`)": "evaluations.md",
    "pytest, ruff, GitHub Actions, `CLAUDE.md`": None,
}
ROUTE_GUIDES = {
    "console": "console.md", "dagster": "dagster.md", "lineage": "marquez.md", "bi": "superset.md",
    "storage": "minio.md", "catalog": "nessie.md", "spark": "spark.md", "lab": "jupyterlab.md",
}


def components():
    text = (PROJECT_ROOT / "docs" / "evolution.md").read_text(encoding="utf-8")
    table = text.split("### Components", 1)[1].split("### ", 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("| ") and not line.startswith("| Layer") and "---" not in line]
    return [row.split("|")[2].strip() for row in rows]


def guides():
    return sorted(path.name for path in TOOLS_DIR.glob("*.md"))


def test_every_component_has_a_guide():
    assert components() == list(COMPONENT_GUIDES), "a component changed: map it to its guide in COMPONENT_GUIDES"
    for component, guide in COMPONENT_GUIDES.items():
        assert guide is None or (TOOLS_DIR / guide).is_file(), f"{component}: docs/tools/{guide} is missing"


def test_every_gateway_route_and_service_has_a_guide():
    assert set(ROUTE_GUIDES) == set(GATEWAY_ROUTES)
    for route, guide in ROUTE_GUIDES.items():
        assert (TOOLS_DIR / guide).is_file(), f"route {route}: docs/tools/{guide} is missing"
    assert {service.key for service in health.SERVICES} == set(wiki.GUIDE_SERVICES.values())
    for path in wiki.GUIDE_SERVICES:
        assert (PROJECT_ROOT / path).is_file(), path


def test_every_guide_is_in_the_index_and_has_the_six_sections_in_order():
    index = (PROJECT_ROOT / "docs" / "tools.md").read_text(encoding="utf-8")
    order = (TOOLS_DIR / ".order").read_text(encoding="utf-8").split()
    assert sorted(name + ".md" for name in order) == guides()
    for name in guides():
        text = (TOOLS_DIR / name).read_text(encoding="utf-8")
        assert f"(tools/{name})" in index, f"docs/tools.md does not link {name}"
        title, headings = text.splitlines()[0], re.findall(r"(?m)^## (.+)$", text)
        assert title.startswith("# "), name
        assert headings == SECTIONS, f"{name}: {headings}"
        practices = text.split("## Good practices", 1)[1].split("## Known problems", 1)[0]
        bullets = [line for line in practices.splitlines() if line.startswith("- ")]
        assert bullets, f"{name}: no good practices"
        for bullet in bullets:  # each practice names the rule it summarizes
            assert re.search(r"\]\(\.\./|CLAUDE\.md|ADR-\d{3}|framework\.yaml", bullet), f"{name}: {bullet[:80]}"


# --- Every reference resolves ------------------------------------------------------------------------------------------

REPOSITORY = "https://example.test/repo"


def rendered_pages():
    tree = DocTree(PROJECT_ROOT)
    pages = [page.path for page in tree.pages()]
    for path in pages:
        text = tree.read(path)["text"]
        yield path, text, wiki.render(text, path, pages, REPOSITORY, "main")


def anchors(path):
    text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
    return {heading.anchor for heading in wiki.render(text, path, [], None, "main").toc} | {
        wiki.slug(line.lstrip("#").strip()) for line in text.splitlines() if re.match(r"^#{1,6} ", line)
    }


@pytest.mark.parametrize("path, text, rendered", list(rendered_pages()), ids=lambda value: value if isinstance(value, str) and value.endswith(".md") else "")
def test_every_reference_in_the_documentation_exists(path, text, rendered):
    own = anchors(path)
    for raw, target in rendered.links:
        if target.kind == "repository":
            prefix = f"{REPOSITORY}/"
            repo_path = target.href[len(prefix):].split("/", 2)[2].split("#")[0]  # blob|tree/main/<path>
            assert (PROJECT_ROOT / repo_path).exists(), f"{path}: {raw} -> {repo_path} does not exist"
        elif target.kind == "page" and "#" in target.href:
            page = wiki.doc_path(target.href.split("#")[0][len(wiki.WIKI_ROOT):])
            anchor = target.href.split("#", 1)[1]
            assert anchor in anchors(page), f"{path}: {raw} -> no heading #{anchor} in {page}"
        elif target.kind == "anchor":
            assert raw[1:] in own, f"{path}: no heading {raw}"
        elif target.kind == "unresolved":
            pytest.fail(f"{path}: {raw} does not resolve")
