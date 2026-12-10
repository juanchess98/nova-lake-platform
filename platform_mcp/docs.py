"""The platform's documentation as a wiki (Module 11 phase 7): the Markdown pages of one code tree, read as they are.

The pages are ``README.md`` (first, "Getting started") and every ``*.md`` under ``docs/``. Their tree follows the
folders, as in the Azure DevOps project wiki: a folder's pages are the children of the page of the same name
(``docs/architecture.md`` and ``docs/architecture/``), and an optional ``.order`` file in a folder lists page names,
one per line, before the pages it does not list (by title, numbers by value: Module 3, 3.5, 10). A page's title is its first ``# `` heading.

Nothing here imports or runs the tree's code, and nothing writes: the tools read files of the tree they are given
(an environment's worktree, a feature's worktree, or the project checkout), refuse paths outside ``docs/`` and
``README.md``, and refuse pages and images over a size limit.
"""

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

DOCS_DIR = "docs"
ROOT_PAGES = ("README.md",)
ORDER_FILE = ".order"
PAGE_SUFFIX = ".md"
IMAGE_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".gif": "image/gif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
MAX_PAGE_BYTES = 1_000_000
MAX_IMAGE_BYTES = 4_000_000
SEARCH_LIMIT = 20
EXCERPT_CHARS = 220
FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Page:
    path: str  # relative to the tree, with forward slashes (docs/tools/dagster.md); None for a folder without a page
    title: str
    headings: List[str] = field(default_factory=list)
    children: List["Page"] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "title": self.title,
            "headings": self.headings,
            "children": [child.as_dict() for child in self.children],
        }


def _scan(text: str) -> Tuple[Optional[str], List[str]]:
    """The page's title (first ``# `` heading) and its ``## `` headings, outside fenced code."""
    title, headings, fenced = None, [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.startswith("# ") and title is None:
            title = line[2:].strip()
        elif line.startswith("## "):
            headings.append(line[3:].strip())
    return title, headings


def _sections(text: str) -> List[Tuple[str, str]]:
    """The page split at its ``#``, ``##``, and ``###`` headings: (heading, text of the section)."""
    sections: List[Tuple[str, List[str]]] = [("", [])]
    fenced = False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        heading = re.match(r"^#{1,3} (.+)$", line) if not fenced else None
        if heading:
            sections.append((heading.group(1).strip(), []))
        else:
            sections[-1][1].append(line)
    return [(heading, "\n".join(lines)) for heading, lines in sections]


def _plain(text: str) -> str:
    """Markdown as plain text, for excerpts: images and links keep their text; bold and italic stars, code marks, table pipes,
    and list and quote marks go."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*(?:[-*+>]|\d+\.)\s+", "", text)
    text = re.sub(r"(?m)^\s*\|?[\s:|-]*\|[\s:|-]*$", " ", text)  # table rules
    return re.sub(r"[*`]+", "", text).replace("|", " ")


def _order(folder: Path) -> List[str]:
    """The names listed in a folder's ``.order`` file (without ``.md``), in order."""
    file = folder / ORDER_FILE
    if not file.is_file():
        return []
    names = []
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        name = line.strip()
        if name and not name.startswith("#"):
            names.append(name[: -len(PAGE_SUFFIX)] if name.endswith(PAGE_SUFFIX) else name)
    return names


def natural_key(text: str) -> List[Any]:
    """Sort text as people read it: numbers by value ("Module 3" < "Module 3.5" < "Module 10"), letters without
    case."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", text.lower()) if part]


class DocTree:
    """The documentation of one code tree."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    # --- Paths ---------------------------------------------------------------------------------------------------

    def resolve(self, path: str) -> Tuple[Path, str]:
        """A page or image of the tree from its path (``docs/tools/dagster.md``): (file, kind). Refuses anything
        outside ``docs/`` and ``README.md``, other kinds of files, and paths that leave the tree."""
        text = (path or "").strip()
        if not text or "\\" in text or text.startswith("/") or ":" in text:
            raise ValueError(f"Use a path relative to the repository, such as docs/evolution.md (got {path!r}).")
        relative = PurePosixPath(text)
        if any(part in ("", ".", "..") for part in relative.parts):
            raise ValueError(f"The path {path!r} leaves the documentation.")
        if not (text in ROOT_PAGES or (relative.parts[0] == DOCS_DIR and len(relative.parts) > 1)):
            raise ValueError(f"Only README.md and files under docs/ are documentation (got {path!r}).")
        suffix = relative.suffix.lower()
        if suffix == PAGE_SUFFIX:
            kind = "page"
        elif suffix in IMAGE_TYPES:
            kind = "image"
        else:
            raise ValueError(f"Only Markdown pages and images ({', '.join(sorted(IMAGE_TYPES))}) are served (got {path!r}).")
        file = self.root.joinpath(*relative.parts)
        try:
            inside = file.resolve().is_relative_to(self.root.resolve())
        except OSError:
            inside = False
        if not inside:
            raise ValueError(f"The path {path!r} leaves the documentation.")
        if not file.is_file():
            raise ValueError(f"No page or image {path} in this tree.")
        return file, kind

    def _relative(self, file: Path) -> str:
        return file.relative_to(self.root).as_posix()

    # --- Tree ----------------------------------------------------------------------------------------------------

    def _page(self, file: Path) -> Page:
        title, headings = _scan(file.read_text(encoding="utf-8", errors="replace"))
        return Page(path=self._relative(file), title=title or file.stem, headings=headings)

    def _folder(self, folder: Path) -> List[Page]:
        pages = {item.stem: item for item in folder.glob(f"*{PAGE_SUFFIX}") if item.is_file()}
        folders = {item.name: item for item in folder.iterdir() if item.is_dir() and any(item.rglob(f"*{PAGE_SUFFIX}"))}
        nodes = {}
        for name in set(pages) | set(folders):
            node = self._page(pages[name]) if name in pages else Page(path=None, title=name)
            if name in folders:
                node.children = self._folder(folders[name])
            nodes[name] = node
        listed = [name for name in _order(folder) if name in nodes]
        rest = sorted((name for name in nodes if name not in listed), key=lambda name: natural_key(nodes[name].title))
        return [nodes[name] for name in listed + rest]

    def tree(self) -> List[Page]:
        """The pages in wiki order: the root pages, then ``docs/``."""
        roots = [self._page(self.root / name) for name in ROOT_PAGES if (self.root / name).is_file()]
        docs = self.root / DOCS_DIR
        return roots + (self._folder(docs) if docs.is_dir() else [])

    def pages(self) -> List[Page]:
        """Every page, in wiki order (folders without a page left out)."""
        found: List[Page] = []

        def walk(nodes: List[Page]) -> None:
            for node in nodes:
                if node.path:
                    found.append(node)
                walk(node.children)

        walk(self.tree())
        return found

    # --- Read ----------------------------------------------------------------------------------------------------

    def read(self, path: str) -> Dict[str, Any]:
        file, kind = self.resolve(path)
        size = file.stat().st_size
        limit = MAX_PAGE_BYTES if kind == "page" else MAX_IMAGE_BYTES
        if size > limit:
            raise ValueError(f"{path} is {size:,} bytes, over the limit of {limit:,} for a {kind}.")
        relative = self._relative(file)
        if kind == "image":
            return {
                "path": relative,
                "kind": "image",
                "media_type": IMAGE_TYPES[file.suffix.lower()],
                "bytes": size,
                "base64": base64.b64encode(file.read_bytes()).decode("ascii"),
            }
        text = file.read_text(encoding="utf-8", errors="replace")
        title, headings = _scan(text)
        return {
            "path": relative,
            "kind": "page",
            "title": title or file.stem,
            "headings": headings,
            "bytes": size,
            "text": text,
        }

    # --- Search --------------------------------------------------------------------------------------------------

    def search(self, query: str, limit: int = SEARCH_LIMIT) -> List[Dict[str, Any]]:
        """Pages that contain every word of the query, ranked by where the words are: a title that is the query,
        then the title, then a heading, then the text. Each match has the heading of the section where the words first appear, and an excerpt."""
        terms = [term for term in re.findall(r"[\w./-]+", (query or "").lower()) if term]
        if not terms:
            raise ValueError("Search for at least one word.")
        results = []
        for page in self.pages():
            file = self.root / page.path
            if file.stat().st_size > MAX_PAGE_BYTES:
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            if not all(term in text.lower() for term in terms):
                continue
            title_hits = sum(term in page.title.lower() for term in terms)
            sections = _sections(text)
            heading_hits = max((sum(term in heading.lower() for term in terms) for heading, _ in sections), default=0)
            exact = " ".join(re.findall(r"[\w./-]+", page.title.lower())) == " ".join(terms)
            score = 1000 * exact + 100 * title_hits + 10 * heading_hits + sum(text.lower().count(term) for term in terms)
            heading, excerpt = self._match(sections, terms)
            results.append({"path": page.path, "title": page.title, "heading": heading, "excerpt": excerpt, "score": score})
        results.sort(key=lambda result: (-result["score"], result["title"].lower()))
        return results[: max(1, min(int(limit), 100))]

    @staticmethod
    def _match(sections: List[Tuple[str, str]], terms: List[str]) -> Tuple[str, str]:
        """The section where the query matches best (most words in its heading and text), and an excerpt around the
        first word found in its text."""
        best, best_hits = sections[0], -1
        for section in sections:
            heading, body = section
            hits = sum(term in heading.lower() for term in terms) * 2 + sum(term in body.lower() for term in terms)
            if hits > best_hits:
                best, best_hits = section, hits
        heading, body = best
        flat = re.sub(r"\s+", " ", _plain(body)).strip()
        positions = [flat.lower().find(term) for term in terms if term in flat.lower()]
        start = max(0, min(positions) - EXCERPT_CHARS // 3) if positions else 0
        excerpt = flat[start : start + EXCERPT_CHARS].strip()
        if start > 0:
            excerpt = "…" + excerpt
        if start + EXCERPT_CHARS < len(flat):
            excerpt += "…"
        return heading, excerpt


# --- The tree's commit ---------------------------------------------------------------------------------------------


def _ref_commit(git_dir: Path, common_dir: Path, ref: str) -> Optional[str]:
    for base in (git_dir, common_dir):
        file = base / ref
        if file.is_file():
            return file.read_text(encoding="utf-8").strip() or None
    packed = common_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split(" ")
            if len(parts) == 2 and parts[1] == ref:
                return parts[0]
    return None


def tree_commit(root: Path, project_root: Path) -> Optional[str]:
    """The commit a tree is at, read from git's files (no git command: the containers have none). A worktree's
    ``.git`` file names its git directory with the host's path; inside a container, the same directory is found
    under the project's ``.git/worktrees``. None when it cannot be read."""
    marker = Path(root) / ".git"
    try:
        if marker.is_dir():
            git_dir = common_dir = marker
        elif marker.is_file():
            line = marker.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                return None
            named = Path(line[len("gitdir:"):].strip())
            git_dir = named if named.is_dir() else Path(project_root) / ".git" / "worktrees" / named.name
            common_file = git_dir / "commondir"
            common_dir = (git_dir / common_file.read_text(encoding="utf-8").strip()) if common_file.is_file() else git_dir
            if not common_dir.is_dir():
                common_dir = Path(project_root) / ".git"
        else:
            return None
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if head.startswith("ref:"):
        return _ref_commit(git_dir, common_dir, head[len("ref:"):].strip())
    return head or None
