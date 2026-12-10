"""The console's wiki (Module 11 phase 7.2): documentation pages of the chosen environment, rendered from Markdown."""

import base64

import pytest

from core.config import PROJECT_ROOT
from platform_console import develop, links, wiki
from platform_mcp.docs import DocTree

REPOSITORY = "https://github.com/acme/nova"
PAGES = {"README.md", "docs/evolution.md", "docs/tools.md", "docs/tools/dagster.md", "docs/architecture/module_05.md"}


def render(text, page="docs/tools/dagster.md", branch="dev"):
    return wiki.render(text, page, PAGES, REPOSITORY, branch)


# --- Addresses ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("address, path", [
    ("", "README.md"),
    ("/", "README.md"),
    ("evolution", "docs/evolution.md"),
    ("tools/dagster", "docs/tools/dagster.md"),
    ("tools/dagster.md", "docs/tools/dagster.md"),
])
def test_a_wiki_address_is_a_documentation_file_and_back(address, path):
    assert wiki.doc_path(address) == path
    assert wiki.doc_path(wiki.page_href(path)[len(wiki.WIKI_ROOT):]) == path


def test_headings_get_anchors_as_on_github():
    assert wiki.slug("Good practices") == "good-practices"
    assert wiki.slug("ADR-013: Nessie Iceberg REST, Write-Audit-Publish, and DuckDB") == (
        "adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb"
    )
    assert wiki.slug("Module 3.5 - Agent-Ready Baseline") == "module-35---agent-ready-baseline"


# --- Rendering ---------------------------------------------------------------------------------------------------------


def test_raw_html_and_script_links_never_render():
    html = render("<script>alert(1)</script>\n\n<b>bold</b> [x](javascript:alert(1))\n").html
    assert "<script>" not in html and "&lt;script&gt;" in html and "<b>" not in html
    assert 'href="javascript' not in html


def test_tables_and_strikethrough_render_and_tables_scroll():
    html = render("| a | b |\n| --- | --- |\n| `x` | ~~old~~ |\n").html
    assert '<div class="wiki-table"><table>' in html and "<s>old</s>" in html and "</table></div>" in html


def test_the_table_of_contents_has_the_second_and_third_levels_with_unique_anchors():
    rendered = render("# Title\n\n## Usage\n\n### Steps\n\n## Usage\n\n#### Deep\n\n```\n## not a heading\n```\n")
    assert [(heading.level, heading.text, heading.anchor) for heading in rendered.toc] == [
        (2, "Usage", "usage"), (3, "Steps", "steps"), (2, "Usage", "usage-1"),
    ]
    assert '<h1 id="title">' in rendered.html and '<h2 id="usage-1">' in rendered.html


def test_links_to_pages_open_in_the_wiki_and_other_files_on_the_repository():
    rendered = render(
        "[up](../evolution.md#components) [same](#good-practices) [module](../architecture/module_05.md) "
        "[code](../../core/config.py) [folder](../../core/) [site](https://dagster.io) [root](/README.md)\n\n"
        "![platform](../diagrams/platform.svg)\n"
    )
    kinds = {raw: (target.kind, target.href) for raw, target in rendered.links}
    assert kinds["../evolution.md#components"] == ("page", "/wiki/evolution#components")
    assert kinds["#good-practices"] == ("anchor", "#good-practices")
    assert kinds["../architecture/module_05.md"] == ("page", "/wiki/architecture/module_05")
    assert kinds["../../core/config.py"] == ("repository", f"{REPOSITORY}/blob/dev/core/config.py")
    assert kinds["../../core/"] == ("repository", f"{REPOSITORY}/tree/dev/core")
    assert kinds["https://dagster.io"] == ("external", "https://dagster.io")
    assert kinds["/README.md"] == ("page", "/wiki")
    assert kinds["../diagrams/platform.svg"] == ("file", "/wiki-files/diagrams/platform.svg")
    assert 'src="/wiki-files/diagrams/platform.svg"' in rendered.html
    assert f'<a href="{REPOSITORY}/blob/dev/core/config.py" class="wiki-out">' in rendered.html


def test_repository_paths_in_code_spans_become_links_and_other_code_stays_code():
    rendered = render(
        "`docs/evolution.md` `core/config.py` `docs/architecture/` `CLAUDE.md` `docs/diagrams/platform.svg` "
        "`origin/main` `feature/<name>` `run-<id>` `semantic/model/cubes/*.yml` `novalake.silver.orders` "
        "`/opt/novalake` `http://x/y.py` [`core/jobs.py`](../../core/jobs.py)\n",
        branch="feature/x",
    )
    linked = {raw: target.href for raw, target in rendered.links}
    assert linked["docs/evolution.md"] == "/wiki/evolution"
    assert linked["core/config.py"] == f"{REPOSITORY}/blob/feature/x/core/config.py"
    assert linked["docs/architecture/"] == f"{REPOSITORY}/tree/feature/x/docs/architecture"
    assert linked["CLAUDE.md"] == f"{REPOSITORY}/blob/feature/x/CLAUDE.md"
    assert linked["docs/diagrams/platform.svg"] == "/wiki-files/diagrams/platform.svg"
    for code in ("origin/main", "feature/<name>", "run-<id>", "semantic/model/cubes/*.yml", "novalake.silver.orders",
                 "/opt/novalake", "http://x/y.py"):
        assert code not in linked, code
    assert '<a href="/wiki/evolution"><code>docs/evolution.md</code></a>' in rendered.html
    assert rendered.html.count("core/jobs.py</code></a>") == 1  # a code span already in a link is not linked again


def test_without_a_repository_url_other_files_stay_relative_and_code_stays_code():
    rendered = wiki.render("[code](../core/config.py) `core/config.py` `docs/evolution.md`", "docs/x.md", PAGES, None, "main")
    kinds = {raw: target.kind for raw, target in rendered.links}
    assert kinds == {"../core/config.py": "unresolved", "docs/evolution.md": "page"}


def test_repository_links_name_the_branch_and_quote_paths():
    assert links.repository_file(REPOSITORY + "/", "feature/x", "docs/a b.md") == f"{REPOSITORY}/blob/feature/x/docs/a%20b.md"
    assert links.repository_history(REPOSITORY, "main", "docs/tools/dagster.md") == f"{REPOSITORY}/commits/main/docs/tools/dagster.md"
    assert links.repository_file(None, "main", "x") is None and links.repository_history("", "main", "x") is None


# --- The page tree -----------------------------------------------------------------------------------------------------

LISTING = [
    {"path": "README.md", "title": "NovaLake", "headings": [], "children": []},
    {"path": "docs/tools.md", "title": "Tools", "headings": [], "children": [
        {"path": "docs/tools/dagster.md", "title": "Dagster", "headings": [], "children": []},
    ]},
    {"path": None, "title": "notes", "headings": [], "children": [
        {"path": "docs/notes/draft.md", "title": "Draft", "headings": [], "children": []},
    ]},
]


def test_the_tree_opens_the_way_to_the_current_page():
    nodes, trail = wiki.tree(LISTING, "docs/tools/dagster.md")
    tools = nodes[1]
    assert tools.open and not tools.current and tools.children[0].current
    assert [node.title for node in trail] == ["Tools"]
    assert nodes[2].href == "/wiki/notes" and not nodes[2].open  # a folder without a page has an address
    assert wiki.paths(LISTING) == ["README.md", "docs/tools.md", "docs/tools/dagster.md", "docs/notes/draft.md"]


def test_the_edit_link_opens_the_checkout_or_the_features_worktree():
    from core.environments import resolve

    environ = {develop.HOST_PROJECT_ENV_VAR: "C:\\nova", develop.HOST_ENVIRONMENTS_ENV_VAR: "C:\\envs"}
    dev = wiki.edit_tree({"tree": "worktree", "tree_directory": "dev"}, resolve("dev"))
    assert develop.host_root(dev, environ) == "C:\\nova"  # environment worktrees are never edited
    feature = wiki.edit_tree({"tree": "worktree", "tree_directory": "feature--xy"}, resolve("feature/xy"))
    assert develop.host_root(feature, environ) == "C:\\envs/feature--xy"
    missing = wiki.edit_tree({"tree": "checkout"}, resolve("feature/xy"))
    assert develop.host_root(missing, environ) == "C:\\nova"


# --- Every page of the documentation renders ---------------------------------------------------------------------------


def test_every_documentation_page_renders_and_its_links_resolve():
    tree = DocTree(PROJECT_ROOT)
    pages = [page.path for page in tree.pages()]
    assert pages[0] == "README.md" and "docs/decisions.md" in pages
    for path in pages:
        rendered = wiki.render(tree.read(path)["text"], path, pages, REPOSITORY, "main")
        assert "<script" not in rendered.html, path
        unresolved = [raw for raw, target in rendered.links if target.kind == "unresolved"]
        assert not unresolved, f"{path}: {unresolved}"
        images = [target.href for _, target in rendered.links if target.kind == "file"]
        for href in images:
            tree.read(wiki.DOCS_PREFIX + href[len(wiki.FILES_ROOT) + 1:])  # every image a page shows is served


# --- The pages ---------------------------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402


def write(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


class FakeRead:
    """The documentation tools over a temporary tree, one per environment name."""

    def __init__(self, roots, fail=False):
        self.roots = roots
        self.fail = fail
        self.calls = []

    def list_branches(self):
        return {"branches": [{"name": name} for name in ("main", "dev", "feature/xy")]}

    def _tree(self, env):
        if self.fail:
            raise ConnectionError("mcp unreachable")
        return DocTree(self.roots[env])

    def _source(self, env):
        tree = "worktree" if env in self.roots else "checkout"
        return {"environment": env, "tree": tree, "tree_directory": env.replace("/", "--"), "commit": "abcdef1234567890"}

    def list_docs(self, env="main"):
        self.calls.append(("list_docs", env))
        return {**self._source(env), "pages": [page.as_dict() for page in self._tree(env).tree()]}

    def read_doc(self, path, env="main"):
        self.calls.append(("read_doc", path, env))
        return {**self._source(env), **self._tree(env).read(path)}

    def search_docs(self, query, env="main", limit=20):
        self.calls.append(("search_docs", query, env))
        return {**self._source(env), "results": self._tree(env).search(query, limit)}


@pytest.fixture
def roots(tmp_path):
    main, dev = tmp_path / "main", tmp_path / "dev"
    for root, where in ((main, "main"), (dev, "dev")):
        write(root, "README.md", f"# NovaLake\n\nStart here on {where}.\n")
        write(root, "docs/tools.md", "# Tools\n\nSee [Dagster](tools/dagster.md).\n")
        write(root, "docs/tools/dagster.md", (
            f"# Dagster\n\n## Good practices\n\nReload the code location ({where}). Read `docs/tools.md`.\n\n"
            "![graph](../diagrams/graph.svg)\n"
        ))
        write(root, "docs/notes/draft.md", "# Draft\n")
        (root / "docs/diagrams").mkdir(parents=True, exist_ok=True)
        (root / "docs/diagrams/graph.svg").write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    return {"main": main, "dev": dev}


def client(read, monkeypatch, host=True):
    monkeypatch.setenv(develop.HOST_PROJECT_ENV_VAR, "C:\\nova" if host else "")
    return TestClient(create_app(read=read, check_services=lambda: [], operator=object()))


def test_the_wiki_opens_on_getting_started_with_the_tree(roots, monkeypatch):
    page = client(FakeRead(roots), monkeypatch).get("/wiki")
    assert page.status_code == 200
    assert "Start here on main." in page.text and 'aria-current="page">NovaLake</a>' in page.text
    assert 'href="/wiki/tools/dagster"' in page.text and 'href="/wiki/notes"' in page.text
    assert 'href="/wiki" aria-current="page">Wiki</a>' in page.text  # the rail's section


def test_a_page_reads_the_chosen_environment_with_its_source_and_links(roots, monkeypatch):
    read = FakeRead(roots)
    page = client(read, monkeypatch).get("/wiki/tools/dagster?env=dev")
    assert page.status_code == 200
    assert ("read_doc", "docs/tools/dagster.md", "dev") in read.calls
    assert "Reload the code location (dev)." in page.text
    assert '<h2 id="good-practices">' in page.text and 'href="#good-practices"' in page.text  # table of contents
    assert '<a href="/wiki/tools"><code>docs/tools.md</code></a>' in page.text
    assert 'src="/wiki-files/diagrams/graph.svg"' in page.text
    assert "abcdef12" in page.text and 'href="vscode://file/C:/nova/docs/tools/dagster.md:1"' in page.text
    assert 'href="/wiki">Wiki</a>' in page.text and 'href="/wiki/tools">Tools</a>' in page.text  # breadcrumb
    history = links.repository_history(links.repository_url(), "dev", "docs/tools/dagster.md")
    if history:
        assert f'href="{history}"' in page.text


def test_without_host_paths_there_is_no_edit_link(roots, monkeypatch):
    page = client(FakeRead(roots), monkeypatch, host=False).get("/wiki/tools/dagster")
    assert "vscode://" not in page.text and "run_job up" in page.text


def test_a_page_read_from_the_checkout_says_so(roots, monkeypatch):
    class Fallback(FakeRead):
        def _source(self, env):
            return {"environment": env, "tree": "checkout", "tree_directory": None, "commit": None,
                    "note": f"{env} has no worktree here; this is the project checkout's documentation."}

    page = client(Fallback(roots), monkeypatch).get("/wiki/tools/dagster")
    assert "from the project checkout" in page.text and "has no worktree here" in page.text


def test_a_folder_without_a_page_lists_its_pages_and_a_missing_page_is_404(roots, monkeypatch):
    app = client(FakeRead(roots), monkeypatch)
    folder = app.get("/wiki/notes")
    assert folder.status_code == 200 and 'href="/wiki/notes/draft"' in folder.text
    missing = app.get("/wiki/tools/nothing")
    assert missing.status_code == 404 and "No page or image docs/tools/nothing.md" in missing.text
    outside = app.get("/wiki/../core/config")
    assert outside.status_code == 404


def test_an_address_with_md_redirects_to_the_page(roots, monkeypatch):
    answer = client(FakeRead(roots), monkeypatch).get("/wiki/tools/dagster.md", follow_redirects=False)
    assert answer.status_code == 301 and answer.headers["location"] == "/wiki/tools/dagster"


def test_search_lists_pages_with_their_section(roots, monkeypatch):
    page = client(FakeRead(roots), monkeypatch).get("/wiki?q=reload+code")
    assert page.status_code == 200 and 'href="/wiki/tools/dagster#good-practices"' in page.text
    empty = client(FakeRead(roots), monkeypatch).get("/wiki?q=nothingmatches")
    assert "No page has every word" in empty.text


def test_the_palette_offers_wiki_pages(roots, monkeypatch):
    class WithTables(FakeRead):
        def list_datasets(self):
            return {"datasets": []}

        def list_metrics(self):
            return {"measures": []}

    text = client(WithTables(roots), monkeypatch).get("/panels/palette?q=dagster").text
    assert 'href="/wiki/tools/dagster"' in text and ">Wiki<" in text


def test_images_are_served_sandboxed_with_their_media_type(roots, monkeypatch):
    app = client(FakeRead(roots), monkeypatch)
    image = app.get("/wiki-files/diagrams/graph.svg")
    assert image.status_code == 200 and image.headers["content-type"].startswith("image/svg+xml")
    assert image.headers["content-security-policy"].startswith("sandbox")
    assert image.headers["x-content-type-options"] == "nosniff"
    assert image.content == base64.b64decode(base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'/>"))
    assert app.get("/wiki-files/tools/dagster.md").status_code == 404  # only images
    assert app.get("/wiki-files/diagrams/none.svg").status_code == 404


def test_a_tool_guide_shows_its_services_health_and_link(roots, monkeypatch):
    from platform_console import health

    def statuses():
        return [health.Status("dagster", "Dagster", "Orchestration", True, False, 12, "HTTP 200", "dagster"),
                health.Status("cube", "Cube", "Governed measures", False, False, 3000, "TimeoutError", None)]

    monkeypatch.setenv(develop.HOST_PROJECT_ENV_VAR, "")
    app = TestClient(create_app(read=FakeRead(roots), check_services=statuses, operator=object()))
    page = app.get("/wiki/tools/dagster")
    assert 'hx-get="/panels/wiki/service/dagster"' in page.text
    assert "hx-get=\"/panels/wiki/service" not in app.get("/wiki/tools").text  # only tool guides with a service
    panel = app.get("/panels/wiki/service/dagster").text
    assert "state-ok" in panel and "12 ms" in panel and f'href="{links.tool("dagster")}"' in panel
    down = app.get("/panels/wiki/service/cube").text
    assert "state-failed" in down and "TimeoutError" in down and "Open Cube" not in down


def test_the_wiki_says_when_the_read_tools_do_not_answer(roots, monkeypatch):
    page = client(FakeRead(roots, fail=True), monkeypatch).get("/wiki")
    assert page.status_code == 200 and "The MCP read tools did not answer" in page.text and "mcp unreachable" in page.text
