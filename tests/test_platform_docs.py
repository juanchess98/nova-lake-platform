"""The documentation read tools (Module 11 phase 7): list_docs, read_doc, and search_docs over one code tree."""

import base64

import pytest

from platform_mcp import docs
from platform_mcp.docs import DocTree, tree_commit


def write(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


@pytest.fixture
def tree(tmp_path):
    write(tmp_path, "README.md", "# NovaLake\n\nStart here.\n")
    write(tmp_path, "docs/evolution.md", "# Evolution\n\n## Components\n\nSpark writes.\n")
    write(tmp_path, "docs/tools.md", "# Tools\n\nOne guide per tool.\n")
    write(tmp_path, "docs/tools/dagster.md", (
        "# Dagster\n\n## How to reach it\n\nhttp://dagster.novalake.localhost\n\n"
        "## Good practices\n\nReload the code location after main's worktree moves.\n\n"
        "```text\n## not a heading\n```\n"
    ))
    write(tmp_path, "docs/tools/nessie.md", "# Nessie\n\n## Good practices\n\nNever merge one environment into another.\n")
    write(tmp_path, "docs/tools/zeta.md", "no title here\n")
    write(tmp_path, "docs/tools/.order", "nessie\ndagster.md\nmissing\n")
    write(tmp_path, "docs/.order", "evolution\n")
    write(tmp_path, "docs/notes/draft.md", "# Draft\n")  # a folder without a page of its own
    (tmp_path / "docs/diagrams").mkdir()
    (tmp_path / "docs/diagrams/platform.svg").write_bytes(b"<svg/>")
    write(tmp_path, "docs/diagrams/source.d2", "a -> b")
    write(tmp_path, "core/config.py", "SECRET = 1\n")
    return DocTree(tmp_path)


def titles(nodes):
    return [(node.title, titles(node.children)) if node.children else node.title for node in nodes]


def test_the_tree_follows_folders_and_order_files(tree):
    assert titles(tree.tree()) == [
        "NovaLake",  # README.md first
        "Evolution",  # listed in docs/.order
        ("notes", ["Draft"]),  # then alphabetical; a folder without a page keeps its name
        ("Tools", ["Nessie", "Dagster", "zeta"]),  # docs/tools.md owns docs/tools/; .order first, then the rest
    ]
    dagster = next(page for page in tree.pages() if page.path == "docs/tools/dagster.md")
    assert dagster.headings == ["How to reach it", "Good practices"]  # fenced code is not a heading
    assert [page.path for page in tree.pages()][:2] == ["README.md", "docs/evolution.md"]
    assert all(page.path for page in tree.pages())  # folders without a page are not pages


def test_pages_no_order_file_lists_sort_by_title_with_numbers_by_value(tmp_path):
    for name, title in (("m_10", "Module 10 - Semantic Layer"), ("m_03_5", "Module 3.5 - Agent-Ready Baseline"),
                        ("m_03_c", "Module 3 - Catalog"), ("m_01", "Module 1 - Foundation"),
                        ("m_11_p6", "Module 11 Phase 6 - Environments"), ("m_11", "Module 11 - Console"),
                        ("m_02", "module 2 - Storage")):
        write(tmp_path, f"docs/{name}.md", f"# {title}\n")
    assert [page.title for page in DocTree(tmp_path).pages()] == [
        "Module 1 - Foundation", "module 2 - Storage", "Module 3 - Catalog", "Module 3.5 - Agent-Ready Baseline",
        "Module 10 - Semantic Layer", "Module 11 - Console", "Module 11 Phase 6 - Environments",
    ]


def test_a_page_is_read_as_markdown_and_an_image_as_base64(tree):
    page = tree.read("docs/tools/dagster.md")
    assert page["kind"] == "page" and page["title"] == "Dagster" and page["text"].startswith("# Dagster")
    assert tree.read("docs/tools/zeta.md")["title"] == "zeta"  # no heading: the file name
    image = tree.read("docs/diagrams/platform.svg")
    assert image["kind"] == "image" and image["media_type"] == "image/svg+xml"
    assert base64.b64decode(image["base64"]) == b"<svg/>"


@pytest.mark.parametrize("path, message", [
    ("core/config.py", "Only README.md and files under docs/"),
    ("docs/../core/config.py", "leaves the documentation"),
    ("../outside.md", "leaves the documentation"),
    ("/etc/passwd.md", "relative to the repository"),
    ("C:/x/docs/a.md", "relative to the repository"),
    ("docs\\tools\\dagster.md", "relative to the repository"),
    ("docs/diagrams/source.d2", "Only Markdown pages and images"),
    ("docs/tools/missing.md", "No page or image"),
    ("docs", "Only README.md and files under docs/"),
    ("", "relative to the repository"),
])
def test_paths_outside_the_documentation_are_refused(tree, path, message):
    with pytest.raises(ValueError, match=message):
        tree.read(path)


def test_a_link_that_leaves_the_tree_is_refused(tree, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.md").write_text("# Secret\n", encoding="utf-8")
    try:
        (tree.root / "docs/escape.md").symlink_to(outside / "secret.md")
    except OSError:
        pytest.skip("symbolic links need privileges on this host")
    with pytest.raises(ValueError, match="leaves the documentation"):
        tree.read("docs/escape.md")


def test_pages_and_images_over_the_limit_are_refused(tree, monkeypatch):
    monkeypatch.setattr(docs, "MAX_PAGE_BYTES", 10)
    monkeypatch.setattr(docs, "MAX_IMAGE_BYTES", 3)
    with pytest.raises(ValueError, match="over the limit"):
        tree.read("docs/tools/dagster.md")
    with pytest.raises(ValueError, match="over the limit"):
        tree.read("docs/diagrams/platform.svg")


def test_search_needs_every_word_and_ranks_titles_then_headings_then_text(tree):
    results = tree.search("good practices")
    assert [result["path"] for result in results] == ["docs/tools/dagster.md", "docs/tools/nessie.md"]
    assert results[0]["heading"] == "Good practices"
    assert tree.search("dagster")[0]["path"] == "docs/tools/dagster.md"  # the title outranks the text

    best = tree.search("never merge environment")[0]
    assert {key: best[key] for key in ("path", "title", "heading", "excerpt")} == {
        "path": "docs/tools/nessie.md",
        "title": "Nessie",
        "heading": "Good practices",
        "excerpt": "Never merge one environment into another.",
    }
    assert tree.search("environment nonexistentword") == []
    assert len(tree.search("the", limit=1)) <= 1
    with pytest.raises(ValueError, match="at least one word"):
        tree.search("  ")


def test_search_puts_the_page_titled_as_the_query_first(tmp_path):
    (tmp_path / "docs" / "tools").mkdir(parents=True)
    (tmp_path / "docs" / "module_04.md").write_text("# Module 4 - Orchestration (Dagster)\n\nDagster, Dagster, Dagster.\n")
    (tmp_path / "docs" / "tools" / "dagster.md").write_text("# Dagster\n\nThe orchestrator.\n")
    assert [result["path"] for result in docs.DocTree(tmp_path).search("Dagster")] == [
        "docs/tools/dagster.md", "docs/module_04.md"]


def test_search_excerpts_show_where_the_words_are(tree, tmp_path):
    write(tmp_path, "docs/long.md", "# Long\n\n## Section\n\n" + "filler " * 200 + "the needle is here " + "filler " * 200)
    result = tree.search("needle")[0]
    assert result["heading"] == "Section" and "needle" in result["excerpt"]
    assert result["excerpt"].startswith("…") and result["excerpt"].endswith("…")


# --- The tree's commit ------------------------------------------------------------------------------------------------

SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"


def test_a_checkout_commit_is_read_from_its_branch_or_packed_refs(tmp_path):
    write(tmp_path, ".git/HEAD", "ref: refs/heads/main\n")
    write(tmp_path, ".git/packed-refs", f"# pack-refs\n{SHA} refs/heads/main\n")
    assert tree_commit(tmp_path, tmp_path) == SHA
    write(tmp_path, ".git/refs/heads/main", OTHER + "\n")
    assert tree_commit(tmp_path, tmp_path) == OTHER


def test_a_worktree_commit_is_found_under_the_project_even_with_the_hosts_path(tmp_path):
    project, worktree = tmp_path / "project", tmp_path / "envs" / "main"
    write(project, ".git/worktrees/main/HEAD", SHA + "\n")  # a detached environment worktree
    write(project, ".git/worktrees/main/commondir", "../..\n")
    write(worktree, ".git", "gitdir: C:/Users/someone/project/.git/worktrees/main\n")  # the host's path
    assert tree_commit(worktree, project) == SHA

    feature = tmp_path / "envs" / "feature--x"
    write(project, ".git/worktrees/feature--x/HEAD", "ref: refs/heads/feature/x\n")
    write(project, ".git/worktrees/feature--x/commondir", "../..\n")
    write(project, ".git/refs/heads/feature/x", OTHER + "\n")
    write(feature, ".git", "gitdir: C:/Users/someone/project/.git/worktrees/feature--x\n")
    assert tree_commit(feature, project) == OTHER

    assert tree_commit(tmp_path / "nothing", project) is None


# --- The tools: which tree is read -------------------------------------------------------------------------------------


def make_tools():
    from platform_mcp.tools import PlatformTools

    return PlatformTools.__new__(PlatformTools)  # the documentation tools read files only


def test_an_environment_reads_its_worktree(tmp_path, monkeypatch):
    write(tmp_path, "dev/docs/evolution.md", "# Evolution on dev\n\nChanged on dev.\n")
    write(tmp_path, "feature--xy/docs/tools/dagster.md", "# Dagster in the feature\n")
    monkeypatch.setenv("NOVALAKE_ENVIRONMENTS", str(tmp_path))
    tools = make_tools()

    dev = tools.list_docs("dev")
    assert dev["environment"] == "dev" and dev["tree"] == "worktree" and dev["tree_directory"] == "dev"
    assert [page["title"] for page in dev["pages"]] == ["Evolution on dev"] and "note" not in dev
    assert tools.read_doc("docs/evolution.md", "dev")["text"].endswith("Changed on dev.\n")
    assert tools.search_docs("changed", "dev")["results"][0]["path"] == "docs/evolution.md"

    feature = tools.read_doc("docs/tools/dagster.md", "feature/xy")
    assert feature["environment"] == "feature/xy" and feature["title"] == "Dagster in the feature"


def test_an_environment_without_a_worktree_reads_the_checkout_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVALAKE_ENVIRONMENTS", str(tmp_path))
    result = make_tools().list_docs("uat")
    assert result["tree"] == "checkout" and result["tree_directory"] is None
    assert "no worktree" in result["note"]
    paths = [page["path"] for page in result["pages"]]
    assert paths[0] == "README.md" and "docs/evolution.md" in paths
    with pytest.raises(ValueError):
        make_tools().list_docs("nope")  # not an environment or a feature
