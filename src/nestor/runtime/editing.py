"""Editing the configuration file from the admin: the file the command line reads stays the only truth.

- The document is read and written with a round-trip YAML library: comments and order survive, and the
  file can still be edited by hand.
- Forms are generated from the pydantic models: the core sections, and every installed plugin's
  settings by family and kind, so a third-party plugin gets its form for free.
- Secret fields never reach the file: a value typed in a form goes to the vault, the YAML gets
  `${secret:<name>}`; a blank field keeps what is there. A secret is a `SecretStr` (optional or not),
  or each value of a `dict[str, SecretStr]` (HTTP headers): such a map is masked, kept and replaced
  key by key.
- An edit is validated before it is written (references resolved, models validated, Nestor built
  without starting); every write keeps the previous file in `<data_dir>/config-history/`.
"""

import io
import re
import types
import typing
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, get_args, get_origin

from pydantic import BaseModel, SecretStr, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from nestor.core import ModelType, NestorError, utc_now
from nestor.modules.journal import Journal
from nestor.modules.system import ConfigChanged
from nestor.runtime.config import (
    LANGUAGE_MODEL,
    AdminConfig,
    AgentConfig,
    AlertsConfig,
    ConfigError,
    IceConfig,
    InitiativeConfig,
    MemoryConfig,
    ModelPrices,
    NestorConfig,
    PersonaConfig,
    PersonConfig,
    PricesConfig,
    ProblemCode,
    UpdatesConfig,
    references,
    substitute,
)
from nestor.runtime.plugins import Family, Registry
from nestor.runtime.secrets import ConfigSecrets, preview

HISTORY = "config-history"
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")  # what a vault name cannot hold (a header key may)
type Path_ = tuple[str | int, ...]


class Shape(StrEnum):
    ONE = "one"  # one component, or none when optional (the home)
    LIST = "list"  # components in order (channels)
    NAMED = "named"  # components under names the household chooses, that other keys refer to (models)


@dataclass(frozen=True, slots=True)
class Slot:
    """Where adapters plug into the configuration: a key of the file, a family of plugins."""

    key: str
    family: Family
    shape: Shape
    required: bool
    picks: tuple[str, ...] = ("kind",)  # the keys of an entry that pick its plugin, whose values make its id
    holds: tuple[str, ...] = ()  # the other keys of an entry the configuration reads, not its plugin's settings

    def plugin(self, entry: Mapping[str, Any]) -> str:
        """The id of the plugin an entry picks (`Plugin.id`): `telegram`, `elevenlabs-speech`."""
        return "-".join(str(entry.get(key)) for key in self.picks)


SLOTS = (
    Slot("models", Family.MODEL, Shape.NAMED, required=True, picks=("provider", "type"), holds=("fallback", "price")),
    Slot("channels", Family.CHANNEL, Shape.LIST, required=True),
    Slot("executors", Family.EXECUTOR, Shape.LIST, required=False),
    Slot("tools", Family.TOOLS, Shape.LIST, required=False),
    Slot("inbound", Family.INBOUND, Shape.LIST, required=False),
    Slot("home", Family.HOME, Shape.ONE, required=False),
    Slot("connectors", Family.CONNECTOR, Shape.LIST, required=False),
)
SECTIONS: Mapping[str, Any] = {
    "persona": PersonaConfig,
    "household": PersonConfig,  # a list of them
    "agent": AgentConfig,
    "alerts": AlertsConfig,
    "memory": MemoryConfig,
    "initiative": InitiativeConfig,
    "admin": AdminConfig,
    "updates": UpdatesConfig,
    "prices": PricesConfig,
    "ice": IceConfig,
}


class Suggest(StrEnum):
    """What a map's keys or values may be picked from in a form (`suggest_keys`, `suggest_values` of a field)."""

    PEOPLE = "people"  # the household's person ids
    RESIDENTS = "residents"  # the people the home system knows (its person entities)


class SecretShape(StrEnum):
    VALUE = "value"  # one secret: `SecretStr`, or `SecretStr | None`
    MAP = "map"  # a mapping whose every value is a secret: `dict[str, SecretStr]`


def secret_fields(model: type[BaseModel], prefix: Path_ = ()) -> dict[Path_, SecretShape]:
    """The paths of a settings model's secrets and their shape, nested models included."""
    found: dict[Path_, SecretShape] = {}
    for name, info in model.model_fields.items():
        annotation = info.annotation
        options = get_args(annotation) if get_origin(annotation) in (typing.Union, types.UnionType) else (annotation,)
        for option in options:
            if option is SecretStr:
                found[(*prefix, name)] = SecretShape.VALUE
            elif get_origin(option) in (dict, Mapping) and get_args(option)[1:] == (SecretStr,):
                found[(*prefix, name)] = SecretShape.MAP
            elif isinstance(option, type) and issubclass(option, BaseModel):
                found |= secret_fields(option, (*prefix, name))
    return found


def _secret(node: Any) -> bool:
    """A write-only string in a JSON Schema (`SecretStr`), possibly optional (`anyOf` with null)."""
    if not isinstance(node, dict):
        return False
    if node.get("format") == "password" or node.get("writeOnly") is True:
        return True
    return any(_secret(option) for option in node.get("anyOf") or ())


def _secret_values(node: Any) -> bool:
    """A map whose values are secrets (`dict[str, SecretStr]`), possibly optional."""
    if not isinstance(node, dict):
        return False
    return _secret(node.get("additionalProperties")) or any(_secret_values(o) for o in node.get("anyOf") or ())


def _variant_key(option: dict[str, Any]) -> str | None:
    """How a form tells an option apart: `default` for unset, the value of a constant, a nested model's name."""
    if option.get("type") == "null":
        return "default"
    if "const" in option:
        return str(option["const"]).lower()
    if ref := option.get("$ref"):
        return str(ref).rsplit("/", 1)[-1].lower()
    return None


def _variants(prop: dict[str, Any], title_id: str) -> list[dict[str, Any]] | None:
    """The forms a setting takes when it is one of several (`McpSettings | Literal[False] | None`), each with its
    message ids (`<title id>-<key>`); `None` for a single form, or for options a form cannot tell apart."""
    options = [o for o in prop.get("anyOf") or () if isinstance(o, dict)]
    keys = [_variant_key(o) for o in options]
    if len([k for k in keys if k != "default"]) < 2 or None in keys:
        return None
    return [{"key": key, "title_id": f"{title_id}-{key}", "help_id": f"{title_id}-{key}-help"} for key in keys]


def annotate(schema: dict[str, Any], scope: str, advanced: Iterable[str] = ()) -> dict[str, Any]:
    """Adds `x-nestor` to every property: its title and help message ids (`config-<scope>-<field>`,
    `…-help`), whether it is `secret` (a `SecretStr`, optional or not) or holds `secret_values` (a map
    whose every value is one), advanced, its group, the named slot whose names it takes (`reference`),
    the type of model it takes (`model_type`), the brands it names (`brands`: a host suffix or a value),
    and the forms it may take when it is one of several (`variants`, in the order of its `anyOf`). A nested model
    that names its `messages` (a plugin's settings embedded elsewhere) keeps those ids wherever it appears."""

    def walk(node: Any, group: str) -> None:
        if isinstance(node, dict):
            for name, prop in (node.get("properties") or {}).items():
                if isinstance(prop, dict):
                    prop["x-nestor"] = {
                        "field": name,
                        "title_id": f"config-{group}-{name}",
                        "help_id": f"config-{group}-{name}-help",
                        "fallback_title_id": f"config-field-{name}",
                        "secret": _secret(prop),
                        "secret_values": _secret_values(prop),
                        "advanced": bool(prop.pop("advanced", False)) or name in advanced,
                        "group": group,
                        "reference": prop.pop("reference", None),
                        "model_type": prop.pop("model_type", None),  # the type of model a reference takes
                        "brands": prop.pop("brands", None),
                        "suggest_keys": prop.pop("suggest_keys", None),
                        "suggest_values": prop.pop("suggest_values", None),
                        "variants": _variants(prop, f"config-{group}-{name}"),
                    }
            for key, child in node.items():
                if key == "$defs" and isinstance(child, dict):
                    for definition, nested in child.items():  # a shared model keeps its own words
                        walk(nested, nested.pop("messages", None) or f"{scope}-{definition.lower()}")
                elif key != "properties" and isinstance(child, dict | list):
                    walk(child, group)
        elif isinstance(node, list):
            for child in node:
                walk(child, group)

    schema.pop("messages", None)  # the plugin's own: its scope already
    walk(schema, scope)
    return schema


class ConfigSchema:
    """JSON Schemas of the configuration: core sections, and plugins' settings by slot and kind."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def sections(self) -> dict[str, Any]:
        sections = {name: annotate(model.model_json_schema(), name) for name, model in SECTIONS.items()}
        data_dir = NestorConfig.model_json_schema()["properties"]["data_dir"]
        sections["data_dir"] = annotate({"type": "object", "properties": {"data_dir": data_dir}}, "core")
        return sections

    def slots(self) -> dict[str, Any]:
        return {
            slot.key: {
                "family": slot.family.value,
                "shape": slot.shape.value,
                "required": slot.required,
                "picks": list(slot.picks),
                "kinds": {kind: self.kind(slot, kind) for kind in self.registry.ids(slot.family)},
                # what each plugin of the model slot serves: forms group them and offer each role its type
                "model_types": {
                    kind: served.value
                    for kind in self.registry.ids(slot.family)
                    if (served := self.registry.get(slot.family, kind).model_type) is not None
                },
            }
            for slot in SLOTS
        }

    def kind(self, slot: Slot, kind: str) -> dict[str, Any]:
        """A plugin's settings as a slot holds them: with what picks it (its `kind`, or a model's `provider` and
        `type`), a `name` in a list, where it tells one apart from the others, and a language model's `fallback`."""
        plugin = self.registry.get(slot.family, kind)
        schema = plugin.settings.model_json_schema()
        schema.setdefault("properties", {})
        values = {"kind": plugin.kind, "provider": plugin.kind, "type": plugin.model_type}
        name = {"name": {"type": "string", "description": "the instance's name; the kind by default"}}
        fallback = {"fallback": {"type": "string", **LANGUAGE_MODEL}}  # answers when it fails
        price = {"price": {"$ref": "#/$defs/ModelPrices", "advanced": True}}  # when its provider does not say
        if slot.family is Family.MODEL:
            schema.setdefault("$defs", {})["ModelPrices"] = ModelPrices.model_json_schema()
        schema["properties"] = {
            **{key: {"const": values[key], "type": "string"} for key in slot.picks},
            **(name if slot.shape is Shape.LIST else {}),
            **schema["properties"],
            **(fallback if plugin.model_type is ModelType.LANGUAGE else {}),
            **(price if slot.family is Family.MODEL else {}),
        }
        schema["required"] = [*slot.picks, *schema.get("required", [])]
        return annotate(schema, f"{slot.family.value}-{kind}")

    def secrets_of(self, document: Mapping[str, Any]) -> dict[Path_, str]:
        """Every secret the document sets, with the vault name a typed value is kept under; a map of
        secrets gives one per key (`tools.home.headers.X-Api-Key`)."""
        found: dict[Path_, str] = {}
        for name, section in SECTIONS.items():
            if isinstance(settings := document.get(name), dict):
                found |= _secrets(section, settings, (name,), [name])
        for slot, index, entry in entries(document):
            try:
                model = self.registry.get(slot.family, slot.plugin(entry)).settings
            except NestorError:
                continue
            where: Path_ = (slot.key,) if slot.shape is Shape.ONE else (slot.key, index)
            label = {
                Shape.ONE: [slot.key],
                Shape.LIST: [slot.key, str(entry.get("name") or slot.plugin(entry))],
                Shape.NAMED: [slot.key, str(index)],
            }[slot.shape]
            found |= _secrets(model, entry, where, label)
        return found


def _secrets(model: type[BaseModel], settings: Mapping[str, Any], where: Path_, label: list[str]) -> dict[Path_, str]:
    """The secrets `settings` (of `model`, at `where` in the document) set, each with its vault name under `label`."""
    found: dict[Path_, str] = {}
    for path, shape in secret_fields(model).items():
        value = _get(settings, path)
        name = ".".join([*label, *map(str, path)])
        if shape is SecretShape.VALUE and value is not None:
            found[(*where, *path)] = name
        elif shape is SecretShape.MAP and isinstance(value, dict):
            for key in value:
                found[(*where, *path, key)] = f"{name}.{_UNSAFE.sub('_', str(key))}"
    return found


def entries(document: Mapping[str, Any]) -> list[tuple[Slot, int | str, Mapping[str, Any]]]:
    """Every component the document plugs in: its slot, where in it (a position, a name, or 0 for a
    single one), its settings."""
    found: list[tuple[Slot, int | str, Mapping[str, Any]]] = []
    for slot in SLOTS:
        value = document.get(slot.key)
        match slot.shape, value:
            case Shape.LIST, list():
                items: list[tuple[int | str, Any]] = list(enumerate(value))
            case Shape.NAMED, dict():
                items = list(value.items())
            case Shape.ONE, dict():
                items = [(0, value)]
            case _:
                items = []
        found += [(slot, where, item) for where, item in items if isinstance(item, dict)]
    return found


def _get(node: Any, path: Path_) -> Any:
    for step in path:
        if (isinstance(node, dict) and step in node) or (
            isinstance(node, list) and isinstance(step, int) and 0 <= step < len(node)
        ):
            node = node[step]
        else:
            return None
    return node


def _set(node: Any, path: Path_, value: Any) -> None:
    for step in path[:-1]:
        node = node[step]
    if value is None and isinstance(node, dict):
        node.pop(path[-1], None)
    else:
        node[path[-1]] = value


def dotted(path: Path_) -> str:
    return ".".join(str(p) for p in path)


def plain(node: Any) -> Any:
    """A round-trip YAML node as plain JSON data."""
    if isinstance(node, dict):
        return {str(k): plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [plain(v) for v in node]
    if isinstance(node, datetime | Path):
        return str(node)
    return node


def merge(old: Any, new: Any) -> Any:
    """`new` laid over `old`, keeping `old`'s comments and order wherever the structure stays."""
    if isinstance(old, CommentedMap) and isinstance(new, dict):
        for key in [k for k in old if k not in new]:
            del old[key]
        for key, value in new.items():
            old[key] = merge(old[key], value) if key in old else value
        return old
    if isinstance(old, CommentedSeq) and isinstance(new, list):
        for index, value in enumerate(new):
            if index < len(old):
                old[index] = merge(old[index], value)
            else:
                old.append(value)
        del old[len(new) :]
        return old
    return new


@dataclass(frozen=True, slots=True)
class Problem:
    """Why an edit cannot be written: where (a path of the document), what (`code`), and the detail."""

    path: Path_
    code: ProblemCode
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Change:
    path: str
    before: Any = None  # None for a secret: only that it changed is said
    after: Any = None
    secret: bool = False


@dataclass(frozen=True, slots=True)
class Diff:
    added: list[Change] = field(default_factory=list)
    removed: list[Change] = field(default_factory=list)
    changed: list[Change] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return [c.path for c in (*self.added, *self.removed, *self.changed)]


@dataclass(frozen=True, slots=True)
class Outcome:
    problems: list[Problem]
    diff: Diff


class EditRefused(NestorError):
    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("; ".join(f"{dotted(p.path) or '(document)'}: {p.code} {p.detail}" for p in problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    id: str
    at: datetime
    size: int


class ConfigEditor:
    """The configuration file of a running instance, edited in place.

    `build` checks a configuration the way the runtime would build it (`Nestor` without starting); the
    caller passes it, so this module needs no runtime assembly of its own.
    """

    def __init__(
        self,
        path: Path,
        *,
        registry: Registry,
        environ: Mapping[str, str],
        data_dir: Path,
        journal: Journal,
        secrets: ConfigSecrets | None,
        build: Callable[[NestorConfig], object],
    ) -> None:
        self.path, self.registry, self.environ, self.data_dir = path, registry, dict(environ), data_dir
        self.journal, self.secrets, self._build = journal, secrets, build
        self.schema = ConfigSchema(registry)
        self._yaml = YAML()
        self._yaml.preserve_quotes = True
        self._yaml.width = 4096  # never fold a long line the person wrote on one
        self._yaml.indent(mapping=2, sequence=4, offset=2)  # `  - item`, as `nestor init` writes it

    # -- reading ---------------------------------------------------------------------------------------

    def document(self) -> CommentedMap:
        return self._yaml.load(self.path.read_text())

    def masked(self, document: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The document for a form: references as written, literal secrets as `{set, preview}`."""
        shown = plain(document if document is not None else self.document())
        for path in self.schema.secrets_of(shown):
            value = _get(shown, path)
            if isinstance(value, str) and "${" not in value:
                _set(shown, path, {"set": True, "preview": preview(value)})
        return shown

    def used_secrets(self, document: Mapping[str, Any] | None = None) -> dict[str, list[str]]:
        """Secret name → the paths of the document that refer to it."""
        used: dict[str, list[str]] = {}
        for path, name, secret in references(plain(document if document is not None else self.document())):
            if secret:
                used.setdefault(name, []).append(dotted(path))
        return used

    # -- checking and writing --------------------------------------------------------------------------------

    async def preview(self, edited: Mapping[str, Any]) -> Outcome:
        document, pending = self._prepared(edited)
        return Outcome(await self._problems(document, pending), self._diff(document, pending))

    async def write(self, edited: Mapping[str, Any], *, by: str, restored: str | None = None) -> Diff:
        document, pending = self._prepared(edited)
        if problems := await self._problems(document, pending):
            raise EditRefused(problems)
        diff = self._diff(document, pending)
        for name, value in pending.items():
            assert self.secrets is not None  # a typed secret is refused without a vault
            await self.secrets.set(name, value, by=by)
        current = self.document()
        self._keep(self.path.read_text())
        merged = merge(current, document)
        buffer = io.StringIO()
        self._yaml.dump(merged, buffer)
        self.path.write_text(buffer.getvalue())
        await self.journal.publish(
            ConfigChanged(source="config", by=by, changed_paths=tuple(diff.paths), restored=restored)
        )
        return diff

    def _prepared(self, edited: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """The edited document as it would be written (typed secrets replaced by references), and the
        secrets to put in the vault."""
        document = plain(edited)
        current = plain(self.document())
        current_secrets = {name: path for path, name in self.schema.secrets_of(current).items()}
        pending: dict[str, str] = {}
        for path, name in self.schema.secrets_of(document).items():
            value = _get(document, path)
            if isinstance(value, dict):
                typed = value.get("value") if isinstance(value.get("value"), str) else ""
                if typed:
                    pending[name] = typed
                    _set(document, path, f"${{secret:{name}}}")
                else:  # `{set, preview}` echoed back, or a blank field: what is there stays
                    kept = current_secrets.get(name)
                    _set(document, path, _get(current, kept) if kept else None)
            elif isinstance(value, str) and "${" not in value:
                pending[name] = value
                _set(document, path, f"${{secret:{name}}}")
        return document, pending

    async def _problems(self, document: Mapping[str, Any], pending: Mapping[str, str]) -> list[Problem]:
        problems: list[Problem] = []
        values: dict[str, str] = dict(pending)
        for path, name, secret in references(document):
            if not secret:
                if name not in self.environ:
                    problems.append(Problem(path, ProblemCode.REFERENCE, name))
                continue
            if name in values:
                continue
            found = await self.secrets.value(name) if self.secrets else None
            if found is None:
                problems.append(Problem(path, ProblemCode.SECRET, name))
            else:
                values[name] = found
        if problems:
            return problems
        resolved = substitute(document, self.environ, values.get)
        try:
            config = NestorConfig.model_validate(resolved)
        except ValidationError as error:
            return [Problem(tuple(e["loc"]), _code(e["type"]), e["msg"]) for e in error.errors()]
        for slot, index, entry in entries(resolved):
            where: Path_ = (slot.key,) if slot.shape is Shape.ONE else (slot.key, index)
            try:
                plugin = self.registry.get(slot.family, slot.plugin(entry))
            except NestorError:
                problems.append(Problem((*where, slot.picks[0]), ProblemCode.UNKNOWN_KIND, slot.plugin(entry)))
                continue
            own = (*slot.picks, *slot.holds, *(("name",) if slot.shape is Shape.LIST else ()))
            settings = {k: v for k, v in entry.items() if k not in own}
            try:
                plugin.settings.model_validate(settings)
            except ValidationError as error:
                problems += [Problem((*where, *e["loc"]), _code(e["type"]), e["msg"]) for e in error.errors()]
        if problems:
            return problems
        try:
            self._build(config)
        except ConfigError as error:
            return [Problem(error.path, error.code, error.detail)]
        except NestorError as error:
            return [Problem((), ProblemCode.INVALID, str(error))]
        return []

    def _diff(self, document: Mapping[str, Any], pending: Mapping[str, str]) -> Diff:
        before, after = _flat(plain(self.document())), _flat(dict(document))
        secret = {dotted(p) for p in self.schema.secrets_of(document)} | {
            dotted(p) for p in self.schema.secrets_of(plain(self.document()))
        }
        changed_secrets = {dotted(p) for p, name in self.schema.secrets_of(document).items() if name in pending}
        diff = Diff()
        for path in sorted(after.keys() - before.keys()):
            diff.added.append(Change(path, None, None if path in secret else after[path], secret=path in secret))
        for path in sorted(before.keys() - after.keys()):
            diff.removed.append(Change(path, None if path in secret else before[path], None, secret=path in secret))
        for path in sorted(before.keys() & after.keys()):
            if before[path] != after[path] or path in changed_secrets:
                hidden = path in secret
                diff.changed.append(
                    Change(path, None if hidden else before[path], None if hidden else after[path], hidden)
                )
        return diff

    # -- history ---------------------------------------------------------------------------------------------

    @property
    def history_dir(self) -> Path:
        return self.data_dir / HISTORY

    def _keep(self, text: str) -> None:
        self.history_dir.mkdir(parents=True, exist_ok=True)
        stamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        (self.history_dir / f"{stamp}.yaml").write_text(text)

    def history(self) -> list[HistoryEntry]:
        if not self.history_dir.is_dir():
            return []
        files = sorted(self.history_dir.glob("*.yaml"), reverse=True)
        return [HistoryEntry(f.stem, _stamp(f.stem), f.stat().st_size) for f in files]

    def old(self, entry_id: str) -> CommentedMap | None:
        found = (
            next((f for f in self.history_dir.glob("*.yaml") if f.stem == entry_id), None)
            if (self.history_dir.is_dir())
            else None
        )
        return self._yaml.load(found.read_text()) if found else None


def _flat(node: Any, path: str = "") -> dict[str, Any]:
    if isinstance(node, dict):
        return {
            k: v for key, child in node.items() for k, v in _flat(child, f"{path}.{key}" if path else str(key)).items()
        }
    if isinstance(node, list):
        return {
            k: v for i, child in enumerate(node) for k, v in _flat(child, f"{path}.{i}" if path else str(i)).items()
        }
    return {path: node}


def _stamp(entry_id: str) -> datetime:
    return datetime.strptime(entry_id, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=utc_now().tzinfo)


_CODES = {"missing": ProblemCode.MISSING, "extra_forbidden": ProblemCode.EXTRA}


def _code(kind: str) -> ProblemCode:
    return _CODES.get(kind, ProblemCode.INVALID)
