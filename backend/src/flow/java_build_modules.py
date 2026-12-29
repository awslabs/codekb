"""Build modules of Java sources, and which of them can run in one application.

A Spring application only runs the advice of aspects on its own classpath. A
repository can hold several applications (two Spring Boot apps sharing a core
module, say), each with its own aspect for the same annotation; an aspect of
one application never runs for the beans of another. The build files say which
code ends up together: a module's application classpath is the module plus
every in-repo module it depends on, transitively.

``read_build_modules`` maps each Java file to its build module (the nearest
ancestor directory with a ``pom.xml``, ``build.gradle`` or ``build.gradle.kts``)
and reads the in-repo dependencies between modules: Maven dependencies on the
artifactId of another in-repo module (including those inherited from an in-repo
parent POM and those declared in profiles; never ``dependencyManagement`` or
plugin dependencies), and Gradle ``project(':path')`` dependencies. Two files
may share an application when some in-repo module's dependency closure, the
module itself included, contains both of their modules.

The restriction only ever removes links, so every doubt lifts it: a file
outside any module, a build file that cannot be read (too large, not XML, a
DTD or entity declaration, a Maven reference whose artifactId is a ``${...}``
property and whose groupId may be that of an in-repo module, a Gradle
``project(...)`` reference that is not a literal path or resolves to no
module, a type-safe ``projects.`` accessor) or a repository whose build files
declare no in-repo dependency at all leaves every pair allowed.
"""

import os
import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

from ..core.logging_utils import get_logger

logger = get_logger(__name__)

_MAVEN = "pom.xml"
_GRADLE = ("build.gradle", "build.gradle.kts")
_SETTINGS = ("settings.gradle", "settings.gradle.kts")
_BUILD_FILES = (_MAVEN, *_GRADLE)
_MARKERS = (*_BUILD_FILES, *_SETTINGS)
_MAX_BUILD_FILE_BYTES = 1 << 20
_MAX_BUILD_FILES = 5000
# Output and tool directories, not walked unless they hold a build file themselves.
_SKIPPED_DIRS = frozenset({"node_modules", "target", "build", "out", "dist", "bin"})
# project(':a:b'), project(":a"), project(path: ':a'), project(path = ":a")
_GRADLE_PROJECT = re.compile(r"""\bproject\s*\(\s*(?:path\s*[:=]\s*)?["']([^"']+)["']""")
_GRADLE_PROJECT_CALL = re.compile(r"\bproject\s*\(")
_GRADLE_ACCESSOR = re.compile(r"\bprojects\.[A-Za-z_]")
_GRADLE_SHARED = re.compile(r"\b(?:subprojects|allprojects|configure)\b")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_GRADLE_CONFIGURATION = re.compile(
    r"(?:implementation|api|compileOnly|runtimeOnly|compile|runtime|annotationProcessor|kapt|ksp)$"
    r"|(?:Implementation|Api|CompileOnly|RuntimeOnly|Compile|Runtime|AnnotationProcessor|Kapt|Ksp)$"
)


class _Unreadable(Exception):
    """Build information that cannot be trusted: lift the restriction."""


class BuildModules:
    """Which Java files may end up in one application (see the module docstring)."""

    def __init__(
        self,
        module_of: Optional[Dict[str, str]] = None,
        dependents: Optional[Dict[str, FrozenSet[str]]] = None,
    ) -> None:
        self._module_of = module_of or {}
        # module -> the modules whose dependency closure contains it (itself included).
        # None: no restriction.
        self._dependents = dependents

    @property
    def restricted(self) -> bool:
        return self._dependents is not None

    def module_of(self, path: str) -> Optional[str]:
        return self._module_of.get(path)

    def may_share_application(self, path_a: str, path_b: str) -> bool:
        if self._dependents is None:
            return True
        a, b = self._module_of.get(path_a), self._module_of.get(path_b)
        if a is None or b is None or a == b:
            return True
        return bool(self._dependents.get(a, frozenset()) & self._dependents.get(b, frozenset()))


def read_build_modules(java_paths: Iterable[str]) -> BuildModules:
    """The build modules of ``java_paths`` and their in-repo dependencies."""
    paths = sorted({str(p) for p in java_paths})
    if not paths:
        return BuildModules()
    try:
        root = _build_root([Path(p).parent for p in paths])
        modules = _module_dirs(root)
        if len(modules) < 2:
            return BuildModules()
        module_of = {}
        for p in paths:
            module = _nearest_module(Path(p).parent, root, modules)
            if module is not None:
                module_of[p] = module
        depends = _dependencies(root, modules)
    except _Unreadable as exc:
        logger.debug(f"Build modules not used: {exc}")
        return BuildModules()
    except (OSError, ValueError) as exc:  # ValueError: relative and absolute paths mixed
        logger.debug(f"Build modules not used: {exc}")
        return BuildModules()
    if not any(depends.values()):
        return BuildModules()  # no in-repo dependency information
    dependents: Dict[str, Set[str]] = {m: set() for m in modules}
    for module in modules:
        for member in _closure(module, depends):
            dependents[member].add(module)
    return BuildModules(module_of, {m: frozenset(d) for m, d in dependents.items()})


def _build_root(dirs: List[Path]) -> Path:
    """The common directory of the sources; nothing above it is read.

    The analysed directory is not known here, so going up from the sources
    could read the build files of sibling checkouts. A build file just above
    the common directory means the build continues where it cannot be read
    (a parent POM, a root settings file): no restriction then.
    """
    root = Path(os.path.commonpath([str(d) for d in dirs]))
    if root.parent != root and _has_marker(root.parent):
        raise _Unreadable(f"the build of {root} continues in its parent directory")
    return root


def _has_marker(directory: Path) -> bool:
    return any((directory / name).is_file() for name in _MARKERS)


def _module_dirs(root: Path) -> Dict[str, str]:
    """Module directory -> its build file, for every build file under ``root``."""
    modules: Dict[str, str] = {}
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".")
            and (d not in _SKIPPED_DIRS or _has_build_file(os.path.join(current, d)))
        )
        build_file = next((name for name in _BUILD_FILES if name in filenames), None)
        if build_file is not None:
            modules[current] = os.path.join(current, build_file)
            if len(modules) > _MAX_BUILD_FILES:
                raise _Unreadable(f"more than {_MAX_BUILD_FILES} build files under {root}")
    return modules


def _has_build_file(directory: str) -> bool:
    return any(os.path.isfile(os.path.join(directory, name)) for name in _BUILD_FILES)


def _nearest_module(directory: Path, root: Path, modules: Dict[str, str]) -> Optional[str]:
    """The module of the files in ``directory``; None when the way up enters that
    module through a hidden or skipped directory right below it (an output or tool
    directory such as ``target/``, where a module may hide). A Java package
    directory of the same name deeper down does not count."""
    below: Optional[str] = None
    while True:
        if str(directory) in modules:
            if below is not None and (below.startswith(".") or below in _SKIPPED_DIRS):
                return None
            return str(directory)
        if directory == root or directory.parent == directory:
            return None
        below, directory = directory.name, directory.parent


def _dependencies(root: Path, modules: Dict[str, str]) -> Dict[str, Set[str]]:
    """Module -> the in-repo modules it depends on directly (inherited Maven ones included)."""
    poms: Dict[str, _Pom] = {}
    depends: Dict[str, Set[str]] = {m: set() for m in modules}
    shared: List[Tuple[str, Set[str]]] = []  # Gradle subprojects / allprojects / configure
    for module, build_file in modules.items():
        text = _read(build_file)
        if build_file.endswith(_MAVEN):
            poms[module] = _read_pom(text, build_file)
        else:
            targets = _gradle_targets(text, build_file, Path(module), root, modules)
            depends[module] |= targets
            if _GRADLE_SHARED.search(text):
                shared.append((module, targets))
    for directory, targets in shared:  # every project under that build file gets them
        for module in depends:
            if module == directory or module.startswith(directory + os.sep):
                depends[module] |= targets
    by_artifact: Dict[str, List[Tuple[str, Optional[str]]]] = {}  # -> [(module, groupId)]
    for module, pom in poms.items():
        by_artifact.setdefault(pom.artifact, []).append((module, pom.group))
    # Literal groupIds of the in-repo modules; None (unknown) when one is a property.
    groups: Optional[Set[str]] = {pom.group for pom in poms.values() if pom.group}
    if any("${" in group for group in groups):
        groups = None
    for module in poms:
        seen: Set[str] = set()
        current: Optional[str] = module
        while current is not None and current not in seen:  # the in-repo parent chain
            seen.add(current)
            where = modules[current]
            for group, artifact in poms[current].deps:
                depends[module] |= _in_repo(group, artifact, by_artifact, groups, where)
            parent_group, parent_artifact = poms[current].parent
            parents = (
                _in_repo(parent_group, parent_artifact, by_artifact, groups, where)
                if parent_artifact
                else set()
            )
            current = next(iter(parents)) if len(parents) == 1 else None
    for module in depends:
        depends[module].discard(module)
    return depends


def _in_repo(
    group: Optional[str],
    artifact: str,
    by_artifact: Dict[str, List[Tuple[str, Optional[str]]]],
    groups: Optional[Set[str]],
    where: str,
) -> Set[str]:
    """The in-repo modules a Maven reference names: by artifactId, and by
    groupId when both sides state one literally (a ``${...}`` groupId, such
    as the usual ``${project.groupId}``, is unknown and matches).

    A ``${...}`` artifactId could name any module, so it makes the build
    unreadable for scoping, unless its literal groupId is that of no in-repo
    module: then it is an external library (``scala-library_${scala.version}``).
    ``groups`` is None when an in-repo groupId is itself a property.
    """
    if "${" in artifact:
        if group is None or "${" in group or groups is None or group in groups:
            raise _Unreadable(f"{where}: artifactId {artifact!r} is a property")
        return set()
    return {
        module
        for module, module_group in by_artifact.get(artifact, ())
        if _same_group(group, module_group)
    }


def _same_group(a: Optional[str], b: Optional[str]) -> bool:
    """Different only when both groupIds are given literally and differ."""
    return a is None or b is None or "${" in a or "${" in b or a == b


def _read(build_file: str) -> str:
    if os.path.getsize(build_file) > _MAX_BUILD_FILE_BYTES:
        raise _Unreadable(f"{build_file} is larger than {_MAX_BUILD_FILE_BYTES} bytes")
    with open(build_file, "r", encoding="utf-8", errors="strict") as handle:
        try:
            return handle.read()
        except UnicodeDecodeError as exc:
            raise _Unreadable(f"{build_file}: {exc}") from exc


class _Pom(NamedTuple):
    artifact: str
    group: Optional[str]  # its own groupId, else the parent's
    parent: Tuple[Optional[str], Optional[str]]  # (groupId, artifactId) of <parent>
    deps: List[Tuple[Optional[str], str]]  # (groupId, artifactId), test scope left out


def _read_pom(text: str, build_file: str) -> _Pom:
    """The coordinates, parent and dependencies of a POM.

    Dependencies are those of the project and of its profiles, never
    ``dependencyManagement`` or plugin dependencies, and not ``test`` scoped:
    a test classpath is no application. POMs never need a DTD or entities, so
    a document declaring either is not parsed at all; ElementTree resolves no
    external entity in any case.
    """
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise _Unreadable(f"{build_file} declares a DTD or entities")
    try:
        project = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise _Unreadable(f"{build_file}: {exc}") from exc
    if _local(project.tag) != "project":
        raise _Unreadable(f"{build_file} is not a POM")
    artifact = _child_text(project, "artifactId")
    if not artifact or "${" in artifact:
        raise _Unreadable(f"{build_file} has no literal artifactId")
    parent = project.find("{*}parent")
    parent_coordinates = (
        (_child_text(parent, "groupId"), _child_text(parent, "artifactId"))
        if parent is not None
        else (None, None)
    )
    containers = [project] + [
        profile for profiles in project.findall("{*}profiles") for profile in profiles
    ]
    deps = [
        (_child_text(dependency, "groupId"), _child_text(dependency, "artifactId") or "")
        for container in containers
        for dependencies in container.findall("{*}dependencies")
        for dependency in dependencies.findall("{*}dependency")
        if _child_text(dependency, "scope") != "test"
    ]
    group = _child_text(project, "groupId") or parent_coordinates[0]
    return _Pom(artifact, group, parent_coordinates, deps)


def _gradle_targets(
    text: str, build_file: str, module: Path, root: Path, modules: Dict[str, str]
) -> Set[str]:
    """The in-repo modules a Gradle build file references with ``project(...)``."""
    if _GRADLE_ACCESSOR.search(text):
        raise _Unreadable(f"{build_file} uses type-safe project accessors")
    literal = {m.start() for m in _GRADLE_PROJECT.finditer(text)}
    if any(m.start() not in literal for m in _GRADLE_PROJECT_CALL.finditer(text)):
        raise _Unreadable(f"{build_file} has a project(...) reference that is not a literal path")
    settings_root = module
    while not any((settings_root / name).is_file() for name in _SETTINGS):
        if settings_root == root or settings_root.parent == settings_root:
            settings_root = root
            break
        settings_root = settings_root.parent
    targets: Set[str] = set()
    for match in _GRADLE_PROJECT.finditer(text):
        if _is_test_configuration(text[text.rfind("\n", 0, match.start()) + 1 : match.start()]):
            continue
        reference = match.group(1)
        segments = [s for s in reference.split(":") if s]
        if not segments:
            continue  # ':' is the root project
        directory = str(settings_root.joinpath(*segments))
        if directory in modules:
            targets.add(directory)
            continue
        by_name = [m for m in modules if os.path.basename(m) == segments[-1]]
        if len(by_name) != 1:
            raise _Unreadable(f"{build_file}: project reference {reference!r} not found")
        targets.add(by_name[0])
    return targets


def _is_test_configuration(line_before: str) -> bool:
    """True when the dependency configuration on the line is a test one
    (``testImplementation``, ``testRuntimeOnly``, ``integrationTestApi``, ...)."""
    names = [n for n in _IDENTIFIER.findall(line_before) if _GRADLE_CONFIGURATION.search(n)]
    return bool(names) and (names[-1].startswith("test") or "Test" in names[-1])


def _closure(module: str, depends: Dict[str, Set[str]]) -> Set[str]:
    closure, pending = {module}, [module]
    while pending:
        for dependency in depends.get(pending.pop(), ()):
            if dependency not in closure:
                closure.add(dependency)
                pending.append(dependency)
    return closure


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ElementTree.Element, name: str) -> Optional[str]:
    child = element.find("{*}" + name)
    return child.text.strip() if child is not None and child.text else None
