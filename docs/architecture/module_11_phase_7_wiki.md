# Module 11 Phase 7 - Platform Wiki in the Console (Plan)

Status: in progress. completed (2026-12-10). Phases 7.1 (read tools), 7.2 (wiki pages), 7.3 (tool guides), and 7.4 (framework and documentation) are done, and the Definition of Done passed (below). It needs no new ADR: it is a new console page and new read tools (L2 in `governance/framework.yaml`), recorded as an amendment to ADR-023 (see Framework below).

The platform's documentation lives in `docs/`, as Markdown, next to the code. It is complete but hard to use:

- what each tool is, how to reach it, and how to use it well is spread across module documents, ADRs, `docs/evolution.md`, and the conventions of `CLAUDE.md`;
- the good practices exist, but they are written as rules for coding agents and grouped by topic, not by tool;
- people read the platform in the console, and the documentation is not there.

Phase 7 makes the console a wiki, in the style of the Azure DevOps project wiki: a tree of pages, built from the Markdown files of the repository, read directly from them, on the chosen environment. It also adds what is missing: one guide per tool, with how to reach it, common tasks, good practices, and known problems.

```
docs/**/*.md, README.md          (the source: Markdown in git, reviewed in pull requests)
        │   read from the chosen environment's tree (worktree of main, uat, dev, or a feature)
        ▼
read tools: list_docs · read_doc · search_docs        (MCP server, read tier: agents read them too)
        │
        ▼
console /wiki: page tree · rendered page · table of contents · search · edit and history links
        + on a tool's guide: the service's health and its link through the gateway
```

## Goals

- **One source.** The wiki renders the Markdown files themselves. Nothing is copied or generated for it, so it cannot drift from the repository: a change to a page is a commit, reviewed in a pull request like code.
- **Per tool.** Every component of the platform has a short guide with the same sections, and the guides link to the ADRs, module documents, and conventions they summarize instead of repeating them.
- **Per environment.** Like every console page, the wiki reads the chosen environment: on `main`, the documentation of production; on a feature, the documentation being changed.
- **For people and agents.** The wiki reads through read tools, so agents read the same pages, guides included, through the MCP server.

Not goals:

- editing pages in the browser. The console changes the platform only through confirmed actions; a page changes with a commit. The wiki links to the editor and to the file's history instead.
- a second documentation site (MkDocs, Docusaurus, Backstage TechDocs). They would be another service to run and another build to keep current; the console already has the navigation, the design system, and the environment.
- diagrams drawn in the page (Mermaid). Diagrams stay D2 sources rendered to SVG (ADR-017), and pages show the SVGs.

## What Changes

| Area | Phase 6 | Phase 7 |
| --- | --- | --- |
| Where people read the documentation | GitHub or an editor | the console's wiki, on the chosen environment, and still GitHub and the editor |
| How a page is found | the README's documentation map | a page tree, a table of contents per page, full-text search, and the Ctrl+K palette |
| Guidance per tool | spread across module docs, ADRs, and `CLAUDE.md` | one guide per tool in `docs/tools/`, with fixed sections |
| What agents can read through the MCP server | platform state, contract, policy, sources | the same, and the documentation |
| Read tools | 18 | 21 (`list_docs`, `read_doc`, `search_docs`) |

## The Wiki

### Source and order

- **Pages:** every `*.md` file under `docs/`, and `README.md` as the first page ("Getting started"). Other files (`CLAUDE.md`, notebooks, code) are not pages; links to them open the file on the repository host.
- **Tree:** the folders of `docs/`. A page's title is its first `# ` heading; its children are the files of the folder of the same name, as in Azure DevOps (`docs/architecture.md` and `docs/architecture/`).
- **Order:** an optional `.order` file per folder lists page names, one per line, as in Azure DevOps. Pages it does not list follow in alphabetical order. The first `.order` (in `docs/`) puts the pages people start with first: Getting started, Evolution, Tools, Architecture, then the rest.
- **Images:** SVG, PNG, and GIF files under `docs/` are served for the pages that show them (`docs/diagrams`).

### Which tree is read

The same rule as the rest of the console (ADR-024): the chosen environment.

| Environment | Tree read | Edit link opens |
| --- | --- | --- |
| `main`, `uat`, `dev` | the environment's worktree (its published code and documentation) | the project checkout (environment worktrees are never edited) |
| a feature | the feature's worktree | the feature's worktree |
| any, when the worktree is missing | the project checkout, and the page says so | the project checkout |

### Rendering

- **Markdown:** CommonMark with GitHub tables and fenced code, through `markdown-it-py` (already installed in the platform image as a dependency of `rich`; phase 7.2 pins it). Raw HTML in a page is escaped, never rendered, so a page cannot run script in the console.
- **Links:**
  - a relative link to another page opens it in the wiki, on the same environment;
  - a link to an anchor scrolls to the heading;
  - a relative link to any other repository file opens it on the repository host (`repository_url` in `governance/environments.yaml`), at the environment's branch;
  - external links open the site.
- **Paths in code spans:** an inline code span that is exactly a path in the tree (`docs/evolution.md`, `core/config.py`) becomes a link by the same rules. The documentation names files in backticks far more often than it links them, so this makes most references navigable without editing the pages.
- **Headings** get anchors; the page's `##` and `###` headings make its table of contents. `docs/decisions.md` (24 ADRs, 1,400 lines) is the test case.
- **Design system:** the page uses only the console's components and tokens, on both themes, and on narrow screens the tree collapses.

### Page

`/wiki` opens Getting started; `/wiki/<path>` opens a page (`/wiki/tools/dagster`). Each page shows:

- the breadcrumb of its folders, and the environment and tree it was read from;
- the page tree, with the current page open;
- the rendered page, and its table of contents;
- **Edit** (the file in the person's editor, at the first line, with the host paths `run_job up` passes) and **History** (the file's commits on the repository host, on the environment's branch);
- on a tool guide (`docs/tools/<tool>.md`): a panel with that service's health and its link through the gateway, from the same facts as the home page.

Search (`/wiki?q=`) lists pages whose title, headings, or text match, with the heading of each match and a short excerpt. The Ctrl+K palette adds wiki pages after pages, tables, and measures.

## Read Tools

Three tools in `platform_mcp/tools.py`, in the read tier, each with `env` (default `main`) and the tree rule above:

| Tool | Returns |
| --- | --- |
| `list_docs(env)` | the page tree: each page's path, title, `##` headings, and order; the tree read (`worktree` or `checkout`) and its commit |
| `read_doc(path, env)` | one page's Markdown text, its title, and its `##` headings, and the tree's commit; or one image under `docs/` (base64, with its media type, up to a size limit) |
| `search_docs(query, env, limit)` | matching pages, ranked title over heading over text, with the heading and an excerpt of each match |

Guards: a path must resolve inside `docs/` (or be `README.md`), end in `.md` or an image extension, and not leave the tree through `..` or links. Pages and images over a size limit are refused with a message.

The console reads the documentation only through these tools (`ReadTier`), which keeps its rule: the only files it reads itself are the four definitions no service owns.

## Tool Guides

`docs/tools/` gets one page per component of the platform, an index (`docs/tools.md`), and a `.order`. Every guide has the same sections, in this order:

1. **What it is in NovaLake.** One paragraph: its role here, and since which module. It links to the row of the components table in `docs/evolution.md` and to its ADR instead of repeating them.
2. **How to reach it.** Its name through the gateway, its port on the host, its command line, and its credentials (where `.env` sets them, never the values).
3. **Common tasks.** The few things people do with it in this platform, each with the command or the console page.
4. **Good practices.** What to do and what never to do with it here. Each practice links to the rule it summarizes: a convention of `CLAUDE.md`, an ADR, or a change type of `governance/framework.yaml`. The guide summarizes; the rule stays where it is enforced.
5. **Known problems.** Symptoms seen on this platform, their cause, and the fix.
6. **References.** The ADR, the module document, and the tool's official documentation.

| Guide | Covers |
| --- | --- |
| `spark.md` | Spark 3.5, jobs and `spark_job`, the only writer, Spark SQL shell |
| `iceberg.md` | tables, snapshots, schema evolution, table properties (CDC offsets) |
| `nessie.md` | branches, environments, `run-*` branches, write-audit-publish, what never to merge |
| `minio.md` | buckets and table files, the console behind the gateway |
| `postgres.md` | the `ops` source, the services' databases, the host port |
| `kafka-debezium.md` | the CDC feed, the connector, pausing and resuming, retention |
| `dagster.md` | assets, checks, partitions by environment, runs, the `novalake_ops` location, reloading code locations |
| `duckdb.md` | read-only queries on any branch, `duck_query` |
| `marquez.md` | lineage per environment, namespaces |
| `cube.md` | governed measures, the REST and SQL APIs, reconciliation |
| `superset.md` | reference dashboards, exporting after a change, certified metrics only |
| `gateway.md` | Caddy, the names under `novalake.localhost`, health of the routes |
| `console.md` | pages, environments, actions, the ops server on the host, the wiki itself |
| `mcp.md` | the read tier, connecting a client, the branch-write tier and agent workspaces |
| `jupyterlab.md` | the `lab` profile, notebooks for exploration only |
| `evaluations.md` | the agent evaluation suites and when to run them |

## Phases

### Phase 7.1 - Read tools

`list_docs`, `read_doc`, and `search_docs`, with the tree rule, the path guards, and the size limits. Tests: each tool on a temporary tree (order files, missing worktree, traversal refused, image served, search ranking), and the read-only tool registry.

Result (2026-12-09): done. `platform_mcp/docs.py` reads the tree without importing or running its code, and the three tools are registered in the read tier (21 tools) and in the console's `ReadTier`. A tree's commit is read from git's files, since the containers have no git: a worktree's `.git` file names its git directory with the host's path, found inside a container under the project's `.git/worktrees`. A page's own last commit is left to the History link (7.2), which shows the file's commits on the repository host. Limits: 1 MB per page (`docs/decisions.md` is 125 kB) and 4 MB per image. Tests: `tests/test_platform_docs.py`.

### Phase 7.2 - Wiki pages

`/wiki` and `/wiki/<path>` in the console: tree, rendering, link and code-span rewriting, images, table of contents, edit and history links (deep link formats only in `platform_console/links.py`), search, and the palette. Pin `markdown-it-py`. Tests: rendering (escaped HTML, tables, anchors, every kind of link), the environment rule, a page per environment and per tree, the service-down state, and the visual checks on both themes and on a narrow screen. Every existing page of `docs/` must render.

Result (2026-12-09): done. `platform_console/wiki.py` renders the pages and rewrites their links; `/wiki`, `/wiki/<path>`, and `/wiki-files/<path>` serve them, and the Ctrl+K palette lists wiki pages. Every page of `docs/` renders, and every link and repository path in a code span resolves (`tests/test_platform_console_wiki.py`, which renders them all). Code spans link only paths with a file extension or a trailing `/`, so git refs (`origin/main`, `feature/x`) stay code. Tables and diagrams take the page's full width, and text keeps a measure of about 72 characters; diagrams keep a light ground in the dark theme (`--figure`), since they are drawn for a light page. Images are served with `Content-Security-Policy: sandbox`. Checked in the browser on both themes, at 1440 px and on a phone (375 px, no horizontal overflow), on `main` and on a feature (Edit opens the feature's worktree). The top bar's search stays for tables and measures; the wiki has its own search box.

### Phase 7.3 - Tool guides

The sixteen guides, the index, and the `.order` files. The health panel on tool guides. Tests:

- every component of the components table in `docs/evolution.md` and every gateway route of `core.config.GATEWAY_ROUTES` has a guide;
- every guide has the six sections, in order;
- every relative link and path in a code span, in every page of `docs/`, resolves (this will find and fix broken references in older pages).

Result (2026-12-09): done. Sixteen guides in `docs/tools/`, the index `docs/tools.md`, and `.order` files for `docs/` (evolution, tools, architecture, then the rest) and `docs/tools/`. Every good practice names the rule it summarizes, and a test checks it. Specifications (the contract, the registry) map to no guide: `docs/framework.md` explains them. The guides of the nine services that the console checks show the service's health and its link through the gateway, in a panel loaded after the page (`GUIDE_SERVICES` in `platform_console/wiki.py`). The reference test found five broken references in older pages (a warehouse folder that is an S3 prefix, an untitled notebook, two shortened paths, and the then-missing `docs/tools`), and they are fixed. It also checks every link to a heading, in the same page or another. Tests: `tests/test_tool_guides.py`. An environment's wiki shows the guides after their promotion and that environment's next run, as any page.

### Phase 7.4 - Framework and documentation

ADR-023 amendment (the wiki, its read tools, and `markdown-it-py`), `CLAUDE.md` (layout, the wiki and the guides, the convention that a change to a tool updates its guide), the Module 11 architecture document, `docs/evolution.md`, the roadmap, and the README's documentation map pointing to the wiki. Then the Definition of Done.

Result (2026-12-09): done. ADR-023 has the amendment "The Platform Wiki". The framework's `documentation` item asks that a change to a tool update its guide, and `new_technology` lists `docs/tools/` among what changes together; both name `tests/test_tool_guides.py`. `CLAUDE.md`, the Module 11 document, `docs/evolution.md`, the roadmap, and the README's documentation map describe the wiki, and the platform diagram counts 21 read tools and shows the wiki on the console. The Definition of Done needs the guides on `main`, so it runs after this phase's pull request is merged.

## Definition of Done

A demo through the console:

1. Open the wiki on `main`, find the Dagster guide from the tree and from Ctrl+K, and follow its links to the ADR and to the convention it summarizes. The guide shows Dagster's health and opens Dagster through the gateway.
2. Search for "write-audit-publish" and open the result at its heading.
3. Create a feature from the console, change a guide in its worktree from the page's **Edit** link, and commit. The wiki on the feature shows the change; the wiki on `main` does not.
4. Promote the feature to `main` through pull requests and runs, as in phase 6. After `main`'s worktree moves, the wiki on `main` shows the change.
5. An agent connected to the MCP server finds the same guide with `search_docs` and reads it with `read_doc`.

The CI tests pass, and every page of `docs/` renders with no broken links.

Result (2026-12-09 and 2026-12-10): passed, through the console.

- Before the demo, `dev` and `uat` were fast-forwarded to `main` (they had no commits of their own), since features start from `dev` and the guides were only on `main`. `main`'s run 169cfbf1 moved its worktree to the merge of this phase.
- **1.** On `main`, the Dagster guide opened from the tree and from Ctrl+K, showed Dagster up with a link through the gateway, and its links led to the heading of ADR-012 and to `CLAUDE.md`. In the palette the guide came after "Module 4 - … (Dagster)"; search now ranks a page whose title is the query first.
- **2.** The search for "write-audit-publish" opened ADR-013 at its heading.
- **3.** The feature `feature/dagster-guide` was created from the console, its guide's Edit link opened the feature's worktree, and a commit there added a known problem to the Dagster guide (reload the `novalake_ops` location after starting its server). The wiki on the feature showed it; the wiki on `main` did not.
- **4.** The feature ran (c7ab6341) and was promoted to `dev` (#48, run 89cfbb16), `uat` (#49, run 1ada9daa), and `main` (#50, run 2c09c24f), each promotion opened from the console after the source's run passed and merged by a person. After `main`'s run moved its worktree, the wiki on `main` showed the change. Every run published.
- **5.** An MCP client on the server found the Dagster guide with `search_docs` and read it with `read_doc` on `main`, at the worktree's commit, before and after the change.

## Risks

- **Pages that render on GitHub and not in the wiki** (HTML blocks, GitHub-only syntax). Mitigation: the phase 7.2 test renders every page; the few that use raw HTML change to Markdown.
- **Guides that drift from the rules they summarize.** Mitigation: each practice links to its rule instead of restating it in full, and the coverage and link tests fail when a tool or a rule moves.
- **Large pages** (`docs/decisions.md`). Mitigation: the table of contents and anchors; the tools return a page whole, with a size limit well above it.
- **Script in pages or images.** Mitigation: raw HTML is escaped; images are served with their media type and a `Content-Security-Policy: sandbox` header, so an SVG opened directly runs no script.
