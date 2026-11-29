"""Loading (docs/contracts.md §8.2), errors (§8.5) and the declaration idiom
(§8.1): a typed settings base class.
"""
from __future__ import annotations

import copy
import os
import sys
import types
import typing
from dataclasses import dataclass
from typing import Any, ClassVar, Mapping, TextIO

from . import _agent
from ._core import Invalid, TYPES, coerce, parse_dotenv, variable_name

# ---------------------------------------------------------------- errors (§8.5)

AGENT_UNAVAILABLE = "agent_unavailable"
NOT_SIGNED_IN = "not_signed_in"
FORBIDDEN = "forbidden"
NOT_FOUND = "not_found"
VERSION_MISMATCH = "version_mismatch"
SERVER_UNREACHABLE = "server_unreachable"
AGENT_ERROR = "agent_error"
INVALID_SETTINGS = "invalid_settings"


class SettingsError(Exception):
    """Settings could not be loaded.

    `code` is one of agent_unavailable, not_signed_in, forbidden, not_found,
    version_mismatch, server_unreachable, agent_error, invalid_settings. For
    invalid_settings, `missing` and `invalid` hold the variable names, sorted.
    The message says what to do and never contains a value.
    """

    def __init__(self, code: str, message: str, missing: typing.Sequence[str] = (),
                 invalid: typing.Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.missing = list(missing)
        self.invalid = list(invalid)


def _clip(text: Any, limit: int = 200) -> str:
    """Agent-supplied text for a message: one line, printable, bounded."""
    if not isinstance(text, str):
        return ""
    text = "".join(c if c.isprintable() else " " for c in text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _unavailable(agent: _agent.Agent | None, reason: str) -> SettingsError:
    if agent is not None and agent.sock is None:
        return SettingsError(AGENT_UNAVAILABLE, (
            f"esr: cannot reach the esr agent at {agent.address} (ESR_AGENT_URL): {reason}. "
            "On the host, run `esr login` and then `esr link`, and put the ESR_AGENT_URL and ESR_AGENT_TOKEN it "
            "prints into the container's environment. For tests and CI without an agent, set ESR_OFFLINE=1."))
    where = f" at {agent.address}" if agent is not None else ""
    return SettingsError(AGENT_UNAVAILABLE, (
        f"esr: cannot reach the esr agent{where}: {reason}. "
        "Run `esr login` to start it and sign in, then start the app again. In a deployment, start the app with "
        "`esr run -- <command>`. For tests and CI without an agent, set ESR_OFFLINE=1."))


def _agent_failure(decl: "Declaration", agent: _agent.Agent, status: int, body: Any) -> SettingsError:
    err = body.get("error") if isinstance(body, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    message = _clip(err.get("message")) if isinstance(err, dict) else ""
    if not isinstance(code, str):
        code = None
    p, v = decl.project, decl.version
    if status != 200:
        if code == "not_signed_in":
            return SettingsError(NOT_SIGNED_IN, "esr: the esr agent is not signed in. Run `esr login`, then start the app again.")
        if code == "session_expired":
            return SettingsError(NOT_SIGNED_IN, "esr: your esr session has expired. Run `esr login`, then start the app again.")
        if code == "forbidden":
            env = _environment(agent)
            where = f'environment "{env}"' if env else "the agent's current environment (see `esr status`)"
            return SettingsError(FORBIDDEN, (
                f'esr: no access to project "{p}", version "{v}" in {where}. Ask an admin of your organisation for '
                "access to this project and environment, or switch to an environment you may use with "
                "`esr env use <name>`."))
        if code == "not_found":
            return SettingsError(NOT_FOUND, (
                f'esr: project "{p}" or its version "{v}" does not exist (or you may not see it). Check project and '
                "version in the settings declaration in the code, and the organisation in `esr status`."))
        if code == "version_mismatch":
            return SettingsError(VERSION_MISMATCH, (
                f'esr: the deployment token is not for project "{p}", version "{v}" (or not for this environment). '
                "Use the token of this deployment (ESR_TOKEN), or fix project and version in the settings declaration."))
        if code == "server_unreachable":
            return SettingsError(SERVER_UNREACHABLE, (
                "esr: the esr agent cannot reach the env-plane server and has no values it may serve. Check the "
                "network connection and start the app again."))
    if status == 200:
        detail, hint = "the answer is not a valid resolve response", "Update esr with `esr update` and try again."
    else:
        detail = message
        if code == "invalid_link_token":
            hint = ("Check ESR_AGENT_TOKEN: the link token dies with the agent's session; run `esr link` on the host "
                    "to get the current one.")
        elif code == "bad_request":
            hint = "The agent did not understand the request (internal error): update esr with `esr update`."
        else:
            hint = "Update esr with `esr update` and try again."
    shown = f'"{_clip(code, 60)}"' if code else "none"
    return SettingsError(AGENT_ERROR, (
        f"esr: unexpected answer from the esr agent at {agent.address} (status {status}, code {shown})"
        + (f": {detail}" if detail else "") + f". {hint}"))


def _environment(agent: _agent.Agent) -> str:
    """The agent's current environment, for the `forbidden` message."""
    try:
        status, body = agent.request("GET", "/v1/status", response_timeout=_agent.REPORT_TIMEOUT)
    except (_agent.ConnectError, _agent.ProtocolError):
        return ""
    if status == 200 and isinstance(body, dict):
        return _clip(body.get("environment"), 100)
    return ""


def _invalid_settings(decl: "Declaration", missing: list[str], invalid: dict[str, str],
                      user_values: typing.Collection[str]) -> SettingsError:
    lines = [f'esr: the settings of project "{decl.project}", version "{decl.version}" cannot be loaded.']
    own = [n for n in missing if n in user_values]
    plain = [n for n in missing if n not in user_values]
    if plain:
        lines.append("  missing: " + ", ".join(plain))
    if own:
        lines.append("  missing, your own value is needed: " + ", ".join(own))
    if invalid:
        lines.append("  invalid: " + ", ".join(f"{n} (expected {invalid[n]})" for n in sorted(invalid)))
    if plain:
        lines.append("Missing values: set them in env-plane for this project, version and environment, "
                     "or locally in .env or the process environment.")
    if own:
        lines.append("User-specific secrets: every user must set their own value in env-plane (or locally in .env).")
    if invalid:
        lines.append("Invalid values: correct them where they are set (the process environment, .env or env-plane).")
    return SettingsError(INVALID_SETTINGS, "\n".join(lines), missing, sorted(invalid))


# ---------------------------------------------------------------- declaration

_MISSING: Any = object()


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str
    variable: str
    default: Any = _MISSING

    @property
    def has_default(self) -> bool:
        return self.default is not _MISSING


@dataclass(frozen=True)
class Declaration:
    project: str
    version: str
    fields: tuple[FieldSpec, ...]
    env_file: str | None = None


# ---------------------------------------------------------------- loading (§8.2)

def _warn(stderr: TextIO, line: str) -> None:
    try:
        stderr.write(line + "\n")
        stderr.flush()
    except (OSError, ValueError):
        pass


def _read_dotenv(decl: Declaration, environ: Mapping[str, str], cwd: str | None, stderr: TextIO) -> dict[str, str]:
    path = environ.get("ESR_ENV_FILE")
    if path is None:
        path = decl.env_file if decl.env_file is not None else ".env"
    if path == "":
        return {}
    if cwd is not None:
        path = os.path.join(cwd, path)
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        _warn(stderr, f"esr: warning: .env file {path} could not be read and was ignored")
        return {}
    values, invalid = parse_dotenv(text)
    for n in invalid:
        _warn(stderr, f"esr: warning: .env line {n} is not valid and was ignored")
    return values


def load(decl: Declaration, environ: Mapping[str, str] | None = None, *, stderr: TextIO | None = None,
         cwd: str | None = None) -> dict[str, Any]:
    """Load the declared fields; returns the values by field name or raises
    SettingsError. `environ`, `stderr` and `cwd` default to the process's."""
    if environ is None:
        environ = os.environ
    if stderr is None:
        stderr = sys.stderr

    # 1. The agent, unless ESR_OFFLINE is exactly "1". Any failure stops here.
    agent: _agent.Agent | None = None
    agent_values: dict[str, tuple[str, str]] = {}  # name -> (value, kind)
    user_values: frozenset[str] = frozenset()
    if environ.get("ESR_OFFLINE") != "1":
        try:
            agent = _agent.find_agent(environ)
            status, body = agent.request("POST", "/v1/resolve", {"project": decl.project, "version": decl.version})
        except _agent.ConnectError as e:
            raise _unavailable(agent, e.reason) from None
        except _agent.ProtocolError as e:
            raise SettingsError(AGENT_ERROR, (
                f"esr: no usable answer from the esr agent at {agent.address if agent else '?'} (status none, code "
                f"none): {e.reason}. Check `esr status`; update esr with `esr update` if this persists.")) from None
        parsed = _parse_resolve(body) if status == 200 else None
        if parsed is None:
            raise _agent_failure(decl, agent, status, body)
        agent_values, user_values = parsed

    # 2. The .env file.
    dotenv = _read_dotenv(decl, environ, cwd, stderr)

    # 3.–5. First source that has the variable; coerce; collect every problem.
    values: dict[str, Any] = {}
    missing: set[str] = set()
    invalid: dict[str, str] = {}
    overrides: dict[str, str] = {}  # variable -> "the environment" | ".env"
    for f in decl.fields:
        var = f.variable
        if var in environ:
            raw, source = environ[var], "the environment"
        elif var in dotenv:
            raw, source = dotenv[var], ".env"
        elif var in agent_values:
            raw, source = agent_values[var][0], ""
        elif f.has_default:
            values[f.name] = copy.deepcopy(f.default)
            continue
        else:
            missing.add(var)
            continue
        if source and var in agent_values:
            agent_value, kind = agent_values[var]
            if kind in ("secret", "provider_token") and agent_value != raw:
                overrides[var] = source
        try:
            values[f.name] = coerce(f.type, raw)
        except Invalid:
            invalid[var] = f.type
    if missing or invalid:
        raise _invalid_settings(decl, sorted(missing), invalid, user_values)

    # 6. Secret overrides: warn and report names. Never a value.
    if overrides:
        names = sorted(overrides)
        for name in names:
            _warn(stderr, f"esr: warning: secret {name} is overridden by {overrides[name]}")
        if agent is not None:
            try:
                agent.request("POST", "/v1/overrides", {"project": decl.project, "version": decl.version, "fields": names},
                              response_timeout=_agent.REPORT_TIMEOUT)
            except (_agent.ConnectError, _agent.ProtocolError):
                pass  # best effort
    return values


def _parse_resolve(body: Any) -> tuple[dict[str, tuple[str, str]], frozenset[str]] | None:
    """The values of a LocalResolveResponse, or None if it is malformed."""
    if not isinstance(body, dict) or not isinstance(body.get("values"), list):
        return None
    out: dict[str, tuple[str, str]] = {}
    for v in body["values"]:
        if not isinstance(v, dict):
            return None
        name, value, kind = v.get("name"), v.get("value"), v.get("kind")
        if not (isinstance(name, str) and isinstance(value, str) and isinstance(kind, str)):
            return None
        out[name] = (value, kind)
    user = body.get("missing_user_values")
    if user is None:
        user = []
    if not isinstance(user, list) or not all(isinstance(x, str) for x in user):
        return None
    return out, frozenset(user)


# ---------------------------------------------------------------- the idiom

Json = Any
"""Annotation for a field holding any JSON value: `flags: Json`."""


class _Field:
    __slots__ = ("default", "variable")

    def __init__(self, default: Any, variable: str | None) -> None:
        self.default = default
        self.variable = variable


def field(*, default: Any = _MISSING, variable: str | None = None) -> Any:
    """Field options: an explicit variable name and/or a default.

        token: str = field(variable="SERVICE_TOKEN")
        retries: int = field(default=3, variable="HTTP_RETRIES")
    """
    if variable is not None and (not isinstance(variable, str) or variable == ""):
        raise TypeError("esr: field(variable=...) must be a non-empty string")
    return _Field(default, variable)


_SCALARS: dict[Any, str] = {str: "str", int: "int", float: "float", bool: "bool"}
_NONE = type(None)


def _type_name(annotation: Any) -> str | None:
    origin = typing.get_origin(annotation)
    if origin is typing.Union or origin is types.UnionType:  # Optional[T] is T
        args = [a for a in typing.get_args(annotation) if a is not _NONE]
        if len(args) != 1:
            return None
        return _type_name(args[0])
    if annotation in _SCALARS:
        return _SCALARS[annotation]
    if annotation is list:
        return "list[str]"
    if origin is list:
        (arg,) = typing.get_args(annotation) or (str,)
        return "list[" + _SCALARS[arg] + "]" if arg in _SCALARS else "json"
    if annotation is Any or annotation is object or annotation is dict or origin is dict:
        return "json"
    return None


def _declare(cls: type, project: str, version: str, env_file: str | None) -> Declaration:
    try:
        hints = typing.get_type_hints(cls)
    except Exception as e:  # unresolvable forward reference
        raise TypeError(f"esr: cannot read the annotations of {cls.__name__}: {e}") from None
    fields: list[FieldSpec] = []
    for name, annotation in hints.items():
        if name.startswith("_") or typing.get_origin(annotation) is ClassVar or annotation is ClassVar:
            continue
        typ = _type_name(annotation)
        if typ is None:
            raise TypeError(
                f"esr: field {cls.__name__}.{name} has an unsupported type; use str, int, float, bool, "
                "list[str|int|float|bool] or esr.Json (dict, Any)")
        assert typ in TYPES
        attr = _MISSING
        for klass in cls.__mro__:
            if name in klass.__dict__:
                attr = klass.__dict__[name]
                break
        default, variable = attr, None
        if isinstance(attr, _Field):
            default, variable = attr.default, attr.variable
        fields.append(FieldSpec(name, typ, variable or variable_name(name), default))
    return Declaration(project, version, tuple(fields), env_file)


class BaseSettings:
    """Base class of a settings declaration.

        class Settings(BaseSettings, project="shop", version="main"):
            database_url: str
            debug: bool = False
            hosts: list[str] = []
            token: str = field(variable="SERVICE_TOKEN")

        settings = Settings()   # loads once; raises SettingsError

    Project and version are constants in the code; the environment never is.
    `env_file="path"` names another .env file than `.env` in the working
    directory (ESR_ENV_FILE still wins). Instances are read-only and their
    repr shows field names only.
    """

    __esr_declaration__: ClassVar[Declaration | None] = None

    def __init_subclass__(cls, *, project: str | None = None, version: str | None = None,
                          env_file: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        parent = cls.__esr_declaration__
        if project is None and parent is not None:
            project = parent.project
        if version is None and parent is not None:
            version = parent.version
        if env_file is None and parent is not None:
            env_file = parent.env_file
        if not isinstance(project, str) or not project or not isinstance(version, str) or not version:
            raise TypeError(
                f'esr: {cls.__name__} must name its project and version: '
                f'class {cls.__name__}(BaseSettings, project="…", version="…")')
        cls.__esr_declaration__ = _declare(cls, project, version, env_file)

    def __init__(self) -> None:
        decl = type(self).__esr_declaration__
        if decl is None:
            raise TypeError("esr: BaseSettings must be subclassed with project= and version=")
        for name, value in load(decl).items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("esr: settings are read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("esr: settings are read-only")

    def __repr__(self) -> str:
        decl = type(self).__esr_declaration__
        assert decl is not None
        names = ", ".join(f.name for f in decl.fields)
        return f"<{type(self).__name__} project={decl.project!r} version={decl.version!r} fields: {names}>"
