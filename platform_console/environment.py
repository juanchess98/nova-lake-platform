"""The environment the console shows (ADR-024): main (production), uat, dev, or a feature.

The choice is the person's, kept in a cookie and overridable with ``?env=`` on any page, so a link to a page in an
environment opens it there. Every page then reads that environment: its runs, its checks, its Nessie branch, its
lineage namespace, and its measures (a preview outside production). The environments come from
``governance/environments.yaml`` (a definition no service owns); a feature is accepted only when its Nessie branch
exists.
"""

from dataclasses import dataclass
from typing import Callable, Iterable, List, Mapping, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

from core.environments import Environment, load_environments, resolve

COOKIE = "novalake_env"
PARAMETER = "env"
COOKIE_MAX_AGE = 365 * 24 * 3600


@dataclass(frozen=True)
class Option:
    name: str
    description: str
    production: bool
    selected: bool


def production() -> Environment:
    return load_environments().production()


def choose(
    params: Mapping[str, str], cookies: Mapping[str, str], branches: Callable[[], Iterable[str]]
) -> Environment:
    """The environment of a request: ``?env=``, else the cookie, else production. An unknown name, or a feature
    whose Nessie branch does not exist, falls back to production."""
    requested = (params.get(PARAMETER) or cookies.get(COOKIE) or "").strip()
    if not requested:
        return production()
    try:
        environment = resolve(requested)
    except ValueError:
        return production()
    if environment.is_feature and environment.nessie_branch not in set(branches()):
        return production()
    return environment


def requested(params: Mapping[str, str]) -> Optional[str]:
    """The ``?env=`` of a request, when it has one."""
    value = (params.get(PARAMETER) or "").strip()
    return value or None


def options(current: Environment, branches: Iterable[str] = ()) -> List[Option]:
    """The selector's choices: the long-lived environments, then every feature (a Nessie branch named
    ``feature/<name>``), and the current feature even when its branch is not listed."""
    definition = load_environments()
    environments = list(definition.environments)
    features = sorted({name for name in branches if name.startswith(definition.feature_prefix)})
    if current.is_feature and current.name not in features:
        features.append(current.name)
    for name in features:
        try:
            environments.append(definition.feature(name))
        except ValueError:
            continue  # a branch named like a feature that is not a valid feature name
    return [
        Option(environment.name, environment.description, environment.is_production, environment.name == current.name)
        for environment in environments
    ]


def safe_next(target: str) -> str:
    """Where to go after choosing: a path on this console only (never another host)."""
    parts = urlsplit(target or "/")
    if parts.scheme or parts.netloc or not (parts.path or "/").startswith("/") or target.startswith("//"):
        return "/"
    path = parts.path or "/"
    # The page's own ?env= would override the choice just made.
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if key != PARAMETER])
    return path + (f"?{query}" if query else "")
