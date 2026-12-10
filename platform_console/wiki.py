"""The platform wiki (Module 11 phase 7.2): the documentation pages of the chosen environment, rendered.

The pages come from the read tools ``list_docs`` and ``read_doc`` (``README.md`` and ``docs/``, in the environment's
tree); nothing is copied or generated. Markdown is rendered with ``markdown-it-py`` (CommonMark, GitHub tables and
strikethrough). Raw HTML in a page is escaped, never rendered, and markdown-it refuses ``javascript:`` and similar
links, so a page cannot run script in the console.

Links are rewritten so the wiki can be walked like the repository:

- a relative link to a page opens it in the wiki (``tools/dagster.md#good-practices`` -> ``/wiki/tools/dagster#...``);
- a relative link to an image under ``docs/`` is served by the wiki (``/wiki-files/...``);
- a relative link to any other repository file opens it on the repository host, at the environment's branch;
- an inline code span that is a repository path (``core/config.py``, ``docs/evolution.md``) becomes a link by the
  same rules: the documentation names files in backticks far more often than it links them.

Headings get anchors as on GitHub (``## Good practices`` -> ``#good-practices``), and a page's ``##`` and ``###``
headings make its table of contents.
"""

import posixpath
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

from platform_console import links

WIKI_ROOT = "/wiki"
FILES_ROOT = "/wiki-files"
HOME_PAGE = "README.md"
DOCS_PREFIX = "docs/"
PAGE_SUFFIX = ".md"
IMAGE_SUFFIXES = (".svg", ".png", ".gif", ".jpg", ".jpeg")
SEARCH_LIMIT = 30
PALETTE_LIMIT = 5
# The tool guides (phase 7.3) whose page shows the service's health and its link through the gateway: the guide's
# file and the key of its service in platform_console.health.SERVICES.
GUIDE_SERVICES = {
    "docs/tools/dagster.md": "dagster",
    "docs/tools/marquez.md": "marquez",
    "docs/tools/nessie.md": "nessie",
    "docs/tools/minio.md": "minio",
    "docs/tools/spark.md": "spark",
    "docs/tools/kafka-debezium.md": "kafka-connect",
    "docs/tools/cube.md": "cube",
    "docs/tools/superset.md": "superset",
    "docs/tools/jupyterlab.md": "lab",
}
# A repository path in a code span: relative, segments of safe characters, a file with an extension or a folder ending
# in "/". Git refs (origin/main, feature/x), placeholders (run-<id>), globs, and URLs do not match.
PATH_PATTERN = re.compile(r"^(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:\.[A-Za-z0-9]+|/)$")
ROOT_FILES = frozenset({"README.md", "CLAUDE.md", ".env.example", ".mcp.json"})
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


# --- Paths -------------------------------------------------------------------------------------------------------------


def doc_path(wiki_path: str) -> str:
    """The file of a wiki address: ``""`` -> ``README.md``, ``tools/dagster`` -> ``docs/tools/dagster.md``."""
    wiki_path = wiki_path.strip("/")
    if not wiki_path:
        return HOME_PAGE
    if wiki_path.endswith(PAGE_SUFFIX):
        wiki_path = wiki_path[: -len(PAGE_SUFFIX)]
    return f"{DOCS_PREFIX}{wiki_path}{PAGE_SUFFIX}"


def page_href(path: str, anchor: str = "") -> str:
    """The wiki address of a page file (the inverse of ``doc_path``), with an optional anchor."""
    if path == HOME_PAGE:
        href = WIKI_ROOT
    else:
        inner = path[len(DOCS_PREFIX):] if path.startswith(DOCS_PREFIX) else path
        href = f"{WIKI_ROOT}/{inner[: -len(PAGE_SUFFIX)] if inner.endswith(PAGE_SUFFIX) else inner}"
    return f"{href}#{anchor}" if anchor else href


def file_href(path: str) -> str:
    """The wiki address of an image under ``docs/``."""
    return f"{FILES_ROOT}/{path[len(DOCS_PREFIX):]}"


def is_image(path: str) -> bool:
    return path.lower().endswith(IMAGE_SUFFIXES)


def slug(text: str) -> str:
    """A heading's anchor, as GitHub makes it: lowercase, punctuation dropped, spaces to dashes."""
    text = unicodedata.normalize("NFKC", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


@dataclass(frozen=True)
class Target:
    """Where a link of a page leads: the wiki (a page or an image), the repository host, or nowhere known."""

    href: str
    kind: str  # "page", "file", "repository", "external", "anchor", "unresolved"


class LinkResolver:
    """Resolves the links of one page: relative to the page's folder, or (code spans) to the repository root."""

    def __init__(self, page: str, pages: Set[str], repository: Optional[str], branch: str) -> None:
        self.page = page
        self.pages = pages
        self.repository = repository
        self.branch = branch

    def _repository(self, path: str, folder: bool) -> Target:
        url = links.repository_file(self.repository, self.branch, path, folder=folder)
        return Target(url, "repository") if url else Target(path, "unresolved")

    def resolve(self, path: str, anchor: str = "", folder: bool = False) -> Target:
        """A repository path (``docs/tools/dagster.md``, ``core/``) as a link."""
        if path in self.pages:
            return Target(page_href(path, anchor), "page")
        if path.startswith(DOCS_PREFIX) and is_image(path):
            return Target(file_href(path), "file")
        target = self._repository(path, folder)
        if anchor and target.kind == "repository":
            return Target(f"{target.href}#{anchor}", "repository")
        return target

    def link(self, href: str) -> Target:
        """A Markdown link's destination."""
        if not href or SCHEME.match(href) or href.startswith("//"):
            return Target(href, "external")
        if href.startswith("#"):
            return Target(href, "anchor")
        parts = urlsplit(href)
        if parts.query:
            return Target(href, "unresolved")
        raw = parts.path
        folder = raw.endswith("/")
        base = "" if raw.startswith("/") else posixpath.dirname(self.page)
        path = posixpath.normpath(posixpath.join(base, raw.lstrip("/")))
        if path in (".", "") or path.startswith(".."):
            return Target(href, "unresolved")
        return self.resolve(path, parts.fragment, folder)

    def code(self, text: str) -> Optional[Target]:
        """A code span's link, when the span is a repository path; None when it is not a path."""
        text = text.strip()
        if text.startswith("./"):
            text = text[2:]
        if not (text in ROOT_FILES or ("/" in text and PATH_PATTERN.match(text))):
            return None
        folder = text.endswith("/")
        target = self.resolve(text.rstrip("/"), folder=folder)
        return target if target.kind != "unresolved" else None


# --- Rendering ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    anchor: str


@dataclass
class Rendered:
    html: str
    toc: List[Heading] = field(default_factory=list)
    links: List[Tuple[str, Target]] = field(default_factory=list)  # every rewritten link, for tests and checks


def _markdown() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False, "typographer": False}).enable(["table", "strikethrough"])


MARKDOWN = _markdown()


def _text(token: Token) -> str:
    return "".join(child.content for child in (token.children or []) if child.type in ("text", "code_inline"))


def _link_tokens(href: str, inner: Token, kind: str) -> List[Token]:
    opening = Token("link_open", "a", 1, attrs={"href": href})
    if kind in ("repository", "external"):
        opening.attrSet("class", "wiki-out")
    return [opening, inner, Token("link_close", "a", -1)]


def render(text: str, page: str, pages: Iterable[str], repository: Optional[str], branch: str) -> Rendered:
    """A page's HTML, its table of contents (``##`` and ``###``), and the links it rewrote."""
    resolver = LinkResolver(page, set(pages), repository, branch)
    tokens = MARKDOWN.parse(text)
    toc: List[Heading] = []
    rewritten: List[Tuple[str, Target]] = []
    used: Dict[str, int] = {}

    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            title = _text(tokens[index + 1])
            anchor = slug(title) or "section"
            count = used.get(anchor, 0)
            used[anchor] = count + 1
            if count:
                anchor = f"{anchor}-{count}"
            token.attrSet("id", anchor)
            level = int(token.tag[1])
            if level in (2, 3):
                toc.append(Heading(level, title, anchor))
        if token.type != "inline" or not token.children:
            continue
        children: List[Token] = []
        inside_link = False
        for child in token.children:
            if child.type == "link_open":
                inside_link = True
                href = child.attrGet("href") or ""
                target = resolver.link(href)
                rewritten.append((href, target))
                child.attrSet("href", target.href)
                if target.kind in ("repository", "external"):
                    child.attrSet("class", "wiki-out")
            elif child.type == "link_close":
                inside_link = False
            elif child.type == "image":
                source = child.attrGet("src") or ""
                target = resolver.link(source)
                rewritten.append((source, target))
                if target.kind == "file":
                    child.attrSet("src", target.href)
                child.attrSet("loading", "lazy")
            elif child.type == "code_inline" and not inside_link:
                target = resolver.code(child.content)
                if target is not None:
                    rewritten.append((child.content, target))
                    children.extend(_link_tokens(target.href, child, target.kind))
                    continue
            children.append(child)
        token.children = children

    html = MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})
    html = html.replace("<table>", '<div class="wiki-table"><table>').replace("</table>", "</table></div>")
    return Rendered(html=html, toc=toc, links=rewritten)


# --- The page tree -----------------------------------------------------------------------------------------------------


@dataclass
class Node:
    title: str
    path: Optional[str]  # the page's file; None for a folder without a page
    href: str
    children: List["Node"] = field(default_factory=list)
    current: bool = False
    open: bool = False


def _folder_href(parent_href: str, title: str) -> str:
    return f"{parent_href.rstrip('/')}/{title}" if parent_href != WIKI_ROOT else f"{WIKI_ROOT}/{title}"


def tree(pages: List[Dict[str, Any]], current: str) -> Tuple[List[Node], List[Node]]:
    """The navigation tree with the current page marked and its ancestors open, and the trail of ancestors (for the
    breadcrumb). ``current`` is a page file, or a folder's wiki address for a folder without a page."""
    trail: List[Node] = []

    def build(items: List[Dict[str, Any]], parent_href: str, ancestors: List[Node]) -> List[Node]:
        nodes = []
        for item in items:
            href = page_href(item["path"]) if item.get("path") else _folder_href(parent_href, item["title"])
            node = Node(title=item["title"], path=item.get("path"), href=href)
            node.children = build(item.get("children", []), href, ancestors + [node])
            if (item.get("path") and item["path"] == current) or (not item.get("path") and href == current):
                node.current = node.open = True
                trail.extend(ancestors)
                for ancestor in ancestors:
                    ancestor.open = True
            nodes.append(node)
        return nodes

    roots = build(pages, WIKI_ROOT, [])
    return roots, trail


def paths(pages: List[Dict[str, Any]]) -> List[str]:
    """Every page file of a ``list_docs`` tree."""
    found: List[str] = []
    for item in pages:
        if item.get("path"):
            found.append(item["path"])
        found.extend(paths(item.get("children", [])))
    return found


def find_folder(nodes: List[Node], href: str) -> Optional[Node]:
    for node in nodes:
        if node.href == href:
            return node
        found = find_folder(node.children, href)
        if found:
            return found
    return None


# --- Where the page comes from -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    environment: str
    tree: str  # "worktree" or "checkout"
    commit: Optional[str]
    note: Optional[str]
    edit: Optional[str]  # the file in the person's editor
    history: Optional[str]  # the file's commits on the repository host
    repository: Optional[str]  # the file on the repository host


def source(answer: Dict[str, Any], path: str, environment: Any, host_root: Optional[str]) -> Source:
    """Where a page was read, and its edit and history links. Edit opens the project checkout, or a feature's
    worktree: environment worktrees are never edited (ADR-024)."""
    repository = links.repository_url()
    return Source(
        environment=answer.get("environment", environment.name),
        tree=answer.get("tree", "checkout"),
        commit=answer.get("commit"),
        note=answer.get("note"),
        edit=links.editor(f"{host_root}/{path}") if host_root else None,
        history=links.repository_history(repository, environment.git_branch, path),
        repository=links.repository_file(repository, environment.git_branch, path),
    )


def edit_tree(answer: Dict[str, Any], environment: Any) -> Dict[str, Any]:
    """The tree the Edit link opens, in the shape ``develop.host_root`` reads: a feature's worktree when the page was
    read from it, the project checkout otherwise."""
    if environment.is_feature and answer.get("tree") == "worktree":
        return {"tree": "feature_worktree", "tree_directory": answer.get("tree_directory")}
    return {"tree": "checkout"}
