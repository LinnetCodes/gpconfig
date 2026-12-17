"""GPConfigManager - Central configuration manager for gpconfig."""

import os
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, List, Optional, Type, TypeVar, Union

import yaml

if TYPE_CHECKING:
    from gpconfig.config import GPConfig

from gpconfig._yaml import load_yaml
from gpconfig.configurable import GPConfigurable, GPConfigurableContext
from gpconfig.exceptions import (
    ConfigFolderError,
    ConfigNotFoundError,
    ConfigurableConstructionError,
    ConfigValidationError,
    IllegalPathError,
    RegistrationError,
)

T = TypeVar("T", bound="GPConfig")


class GPConfigFolder:
    """Represent a subfolder in the config folder hierarchy.

    This class provides convenient access to configs within a specific folder.

    Attributes:
        path: Relative path from cfg_folder (dot notation, e.g., "llm.providers").
    """

    def __init__(self, manager: "GPConfigManager", relative_path: str):
        """Initialize GPConfigFolder.

        Args:
            manager: The GPConfigManager instance.
            relative_path: Relative path from cfg_folder using dot notation.
        """
        self._manager = manager
        self._relative_path = relative_path

    @property
    def path(self) -> str:
        """Get the relative path of this folder."""
        return self._relative_path

    def __repr__(self) -> str:
        """Concise representation for debugging."""
        return f"GPConfigFolder(relative_path={self._relative_path!r})"

    def get_config(
        self, path: str, config_cls: Optional[Type[T]] = None
    ) -> Union[T, Any]:
        """Get a config object or value from this folder.

        Args:
            path: Config path relative to this folder (e.g., "api" or "nested.config").
            config_cls: Optional GPConfig subclass to use for loading.

        Returns:
            GPConfig instance, GPConfigFolder, or config value.
        """
        full_path = f"{self._relative_path}.{path}" if self._relative_path else path
        return self._manager.get_config(full_path, config_cls)

    def get_object(self, path: str) -> Any:
        """Get a configurable object instance from this folder.

        Args:
            path: Config path relative to this folder.

        Returns:
            A new instance of the configured GPConfigurable subclass.
        """
        full_path = f"{self._relative_path}.{path}" if self._relative_path else path
        return self._manager.get_object(full_path)

    def list_configs(self) -> List[str]:
        """List all config objects in this folder.

        Returns:
            List of object names (config names and subfolder names).
        """
        return self._manager.list_configs(self._relative_path)


class GPConfigManager:
    """Central manager for configuration management.

    This class handles initialization, config folder resolution, and provides
    access to configuration data.

    Attributes:
        project_name: Name of the project using gpconfig.
        cfg_folder: Path to the resolved configuration folder.
        global_env: Dictionary containing global environment configuration.

    Config Folder Search Rules:
        1. Explicit parameter - cfg_folder argument if provided
        2. Environment variable - {PROJECT_NAME}_CFG_PATH (uppercase)
        3. User home subfolder - ~/.{project_name}/

    A valid config folder must contain global_env.yaml, and no `.yaml` stem
    or subdirectory name anywhere inside it may contain '.' (such names are
    unaddressable by dot-notation; use '@' for literal dots in config names).
    """

    # Class-level registry: cfg_class_name -> GPConfig subclass
    _config_classes: dict[str, Type[Any]] = {}
    # Class-level registry: configurable class name -> GPConfigurable subclass
    _configurable_classes: dict[str, type[GPConfigurable]] = {}

    def __init__(self, project_name: str, cfg_folder: Optional[Path | str] = None):
        """Initialize GPConfigManager.

        Args:
            project_name: Name of the project.
            cfg_folder: Optional explicit path to config folder.
                       If not provided, will search using the resolution rules.

        Raises:
            ConfigFolderError: If config folder doesn't exist, lacks
                global_env.yaml, contains a top-level subdirectory whose
                name equals project_name (which the optional project-name path
                prefix would shadow), or contains a `.yaml` stem / subdirectory
                name with '.' anywhere in the tree (unaddressable by
                dot-notation).
        """
        self._project_name = project_name
        self._cfg_folder = self._resolve_cfg_folder(project_name, cfg_folder)
        self._check_project_name_collision()
        self._global_env = self._load_global_env()
        self._config_cache: dict[str, Any] = {}
        self._folder_cache: dict[str, GPConfigFolder] = {}

    @property
    def project_name(self) -> str:
        """Get the project name."""
        return self._project_name

    @property
    def cfg_folder(self) -> Path:
        """Get the config folder path."""
        return self._cfg_folder

    @property
    def global_env(self) -> MappingProxyType[str, Any]:
        """Get the global environment configuration (read-only view).

        Returns a MappingProxyType view of the internal dict. Reads are fully
        supported; item assignment/deletion (e.g. `mgr.global_env[k] = v`,
        `del mgr.global_env[k]`) raise TypeError, and mutating methods like
        `.pop()`/`.update()` are absent (AttributeError on access). Callers
        needing a mutable copy should do `dict(mgr.global_env)`.
        """
        return MappingProxyType(self._global_env)

    def __repr__(self) -> str:
        """Concise representation for debugging."""
        return (
            f"GPConfigManager(project_name={self._project_name!r}, "
            f"cfg_folder={self._cfg_folder!r})"
        )

    def _resolve_cfg_folder(
        self, project_name: str, cfg_folder: Optional[Path | str]
    ) -> Path:
        """Resolve the config folder using search rules.

        Args:
            project_name: Name of the project.
            cfg_folder: Optional explicit path to config folder.

        Returns:
            Resolved Path to config folder.

        Raises:
            ConfigFolderError: If no valid config folder can be found.
        """
        # Rule 1: Explicit parameter
        if cfg_folder is not None:
            cfg_path = Path(cfg_folder).resolve()
            self._validate_cfg_folder(cfg_path, "explicit parameter")
            return cfg_path

        # Rule 2: Environment variable
        env_var_name = f"{project_name.upper()}_CFG_PATH"

        env_path = os.environ.get(env_var_name)
        if env_path:
            cfg_path = Path(env_path).resolve()
            self._validate_cfg_folder(cfg_path, f"environment variable {env_var_name}")
            return cfg_path

        # Rule 3: User home subfolder
        home_path = Path.home() / f".{project_name}"
        if home_path.exists():
            cfg_path = home_path.resolve()
            self._validate_cfg_folder(cfg_path, f"home folder {home_path}")
            return cfg_path

        # No valid folder found
        raise ConfigFolderError(
            f"Could not find valid config folder for project '{project_name}'. "
            f"Searched: explicit parameter, environment variable {env_var_name}, "
            f"and home folder {home_path}"
        )

    def _validate_cfg_folder(self, cfg_path: Path, source: str) -> None:
        """Validate that the config folder is valid.

        A valid config folder must:
        - Exist as a directory
        - Contain global_env.yaml
        - Contain no `.yaml` stem or subdirectory name with '.' (recursive)

        Args:
            cfg_path: Path to validate.
            source: Description of where the path came from (for error messages).

        Raises:
            ConfigFolderError: If the folder is invalid.
        """
        if not cfg_path.exists():
            raise ConfigFolderError(
                f"Config folder does not exist: {cfg_path} (from {source})"
            )

        if not cfg_path.is_dir():
            raise ConfigFolderError(
                f"Config folder path is not a directory: {cfg_path} (from {source})"
            )

        global_env_path = cfg_path / "global_env.yaml"
        if not global_env_path.exists():
            raise ConfigFolderError(
                f"Config folder must contain global_env.yaml: {cfg_path} (from {source})"
            )

        self._validate_addressable_names(cfg_path)

    def _validate_addressable_names(self, cfg_path: Path) -> None:
        """Reject '.yaml' stems and directory names containing '.' in the tree.

        Dot-notation addresses configs by splitting on '.', so a `.yaml` stem
        or directory name containing '.' is listed by list_configs() yet can
        never be addressed (e.g. `domain_name.com.yaml` is listed as
        'domain_name.com', but get_config('domain_name.com') looks for
        `domain_name/com.yaml`). A one-time recursive scan at construction
        turns that semi-consistent state into a fail-fast error. Literal dots
        in a config name should be written '@' — a character dot-notation
        passes through unchanged.

        The cfg_folder's own name is not checked (only entries inside it);
        non-'.yaml' files are ignored (the manager never lists them).

        Args:
            cfg_path: Root of the config tree to scan.

        Raises:
            ConfigFolderError: If any '.yaml' stem or any subdirectory name
                in the tree contains '.'.
        """
        for dirpath, dirnames, filenames in os.walk(cfg_path):
            for dirname in dirnames:
                if "." in dirname:
                    rel = (Path(dirpath) / dirname).relative_to(cfg_path).as_posix()
                    raise ConfigFolderError(
                        f"config subdirectory name contains '.' (unaddressable "
                        f"by dot-notation): {rel} -- rename it without '.' "
                        f"(a '.' in a name may be written '@', which "
                        f"dot-notation passes through)"
                    )
            for filename in filenames:
                file_path = Path(dirpath) / filename
                if file_path.suffix == ".yaml" and "." in file_path.stem:
                    rel_path = file_path.relative_to(cfg_path)
                    suggested = rel_path.with_name(
                        file_path.stem.replace(".", "@") + file_path.suffix
                    )
                    raise ConfigFolderError(
                        f"config filename contains '.' (unaddressable by "
                        f"dot-notation): {rel_path.as_posix()} -- write it as "
                        f"{suggested.as_posix()} ('@' stands for '.' in the "
                        f"config name)"
                    )

    def _load_global_env(self) -> dict[str, Any]:
        """Load global_env.yaml into a dictionary.

        Returns:
            Dictionary with global environment configuration.
            Returns empty dict if file is empty or contains only comments.
        """
        global_env_path = self._cfg_folder / "global_env.yaml"
        return self._load_yaml_dict(global_env_path, str(global_env_path))

    def _check_project_name_collision(self) -> None:
        """Raise ConfigFolderError if a top-level subdir of cfg_folder equals project_name.

        The optional project_name path prefix (e.g. get_config("myapp.x")) would
        shadow a same-named subdirectory, making that subdirectory unreachable
        via dot-notation. Fail early at construction rather than silently
        producing ambiguous path resolution.

        Only the first path segment matters, so this scans one level deep. Empty
        subdirectories also trigger (strict fail-early). cfg_folder's own name
        being equal to project_name does NOT trigger (that is cfg_folder's own
        name, not a child).

        Raises:
            ConfigFolderError: If cfg_folder contains a child directory whose
                name equals project_name (empty or not).
        """
        for child in self._cfg_folder.iterdir():
            if child.is_dir() and child.name == self._project_name:
                raise ConfigFolderError(
                    f"Config subdirectory '{self._project_name}/' inside "
                    f"cfg_folder collides with project_name; the optional "
                    f"project-name path prefix would shadow it. Rename the "
                    f"subdirectory so it does not equal project_name "
                    f"('{self._project_name}')."
                )

    def _load_yaml_dict(self, file_path: Path, path_for_error: str) -> dict[str, Any]:
        """Load a YAML file and validate it returns a dict.

        Args:
            file_path: Path to the YAML file to load.
            path_for_error: The dotted config path or str(file_path) to embed
                            in raised exceptions (for caller context).

        Returns:
            The loaded dict (empty dict if the YAML is empty/comments-only).

        Raises:
            ConfigNotFoundError: If the file does not exist or cannot be opened
                                 (e.g. deleted between exists() check and open).
            ConfigValidationError: If YAML parsing fails, a mapping contains
                duplicate explicit keys, or the top-level YAML value is not a
                dict (e.g. a list or scalar).
        """
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                raw_data = load_yaml(f)
        except FileNotFoundError as e:
            raise ConfigNotFoundError(
                path_for_error, f"File vanished during read: {file_path}"
            ) from e
        except yaml.YAMLError as e:
            # Syntax/parse errors (scanner, parser, composer). When loaded from
            # a file object, PyYAML embeds the file path, line, and column in
            # str(e) (e.g. 'in "...cfg.yaml", line 3, column 5'), so wrapping it
            # as ConfigValidationError surfaces the full location context. The
            # path_for_error (dotted config name) is carried on the exception.
            raise ConfigValidationError(path_for_error, e) from e
        if raw_data is None:
            return {}
        if not isinstance(raw_data, dict):
            raise ConfigValidationError(
                path_for_error,
                TypeError(
                    f"Top-level YAML in {file_path} must be a mapping, "
                    f"got {type(raw_data).__name__}"
                ),
            )
        return raw_data

    def _normalize_path(self, path: str) -> list[str]:
        """Split a dot-notation config path into parts, stripping the optional
        project_name prefix.

        Args:
            path: Dot-notation config path (e.g. "svc" or "myapp.svc.port").

        Returns:
            List of path parts with the project_name prefix removed if present.

        Raises:
            IllegalPathError: If the path is empty, consists only of dots, has
                empty segments (leading/trailing/consecutive dots), or contains
                literal '/' or '\\' characters.
        """
        if not path:
            raise IllegalPathError(path, "empty path")
        if "/" in path or "\\" in path:
            raise IllegalPathError(
                path, "path contains literal '/' or '\\' (use dot notation)"
            )
        parts = path.split(".")
        if any(part == "" for part in parts):
            # Distinguish leading/trailing/consecutive/pure-dots for a helpful message.
            if all(part == "" for part in parts):
                raise IllegalPathError(path, "path consists only of dots")
            if parts[0] == "":
                raise IllegalPathError(path, "path has leading dot (empty first segment)")
            if parts[-1] == "":
                raise IllegalPathError(path, "path has trailing dot (empty last segment)")
            raise IllegalPathError(
                path, "path contains empty segment (consecutive dots)"
            )
        # Strip optional project_name prefix.
        if parts[0] == self._project_name:
            parts = parts[1:]
        return parts

    @classmethod
    def _resolve_save_folder(
        cls,
        folder_str: str,
        from_path_arg: bool,
        cfg_folder: Path,
    ) -> Path:
        """Validate and normalize a save destination folder path.

        Used by save() to resolve both the caller-supplied `path` argument and
        config.default_cfg_path through identical rules: both are folder paths
        (file-system style, '/' or '\\\\' separated), and the saved file is always
        named {config.name}.yaml inside this folder.

        Args:
            folder_str: The folder path string. May be empty (means cfg_folder
                        root). Both '/' and '\\\\' are accepted as separators.
            from_path_arg: True if folder_str came from the caller-supplied `path`
                           argument; False if from default_cfg_path. Used only for
                           error-message context.
            cfg_folder: The base config folder to resolve relative to.

        Returns:
            The resolved folder Path (cfg_folder itself if folder_str is empty,
            otherwise cfg_folder / <normalized segments>).

        Raises:
            IllegalPathError: If folder_str contains '.' (rejects cfg_path style,
                              '.yaml' suffix, '..' traversal, leading/trailing
                              dots, hidden dirs), or contains empty segments.
        """
        if not folder_str:
            return cfg_folder

        # Cross-OS: normalise backslashes to forward slashes (Path handles '/' on all platforms)
        normalized = folder_str.replace("\\", "/").strip("/")

        # Single rule: no '.' allowed. This rejects cfg_path style (a.b), .yaml
        # suffix, .. traversal, leading/trailing dots, hidden dirs — in one check.
        if "." in normalized:
            source = "`path` argument" if from_path_arg else "default_cfg_path"
            raise IllegalPathError(
                folder_str,
                f"save destination {source} must not contain '.'; "
                f"it is a folder path (file-system style, '/' or '\\\\' separated), "
                f"not a cfg_path or file name. Got: {folder_str!r}",
            )

        # Reject empty segments (e.g. "a//b")
        segments = normalized.split("/")
        if any(seg == "" for seg in segments):
            raise IllegalPathError(
                folder_str, "folder path contains empty segment"
            )

        return cfg_folder / Path(*segments)

    def _assert_within_cfg_folder(self, file_path: Path, path_for_error: str) -> None:
        """Raise IllegalPathError if file_path resolves outside cfg_folder.

        Args:
            file_path: The resolved file path to check.
            path_for_error: The original dotted path string (for error context).

        Raises:
            IllegalPathError: If file_path resolves to a location outside
                              cfg_folder (path traversal defence-in-depth).
        """
        resolved = file_path.resolve()
        cfg_root = self._cfg_folder.resolve()
        if resolved != cfg_root and cfg_root not in resolved.parents:
            raise IllegalPathError(
                path_for_error, f"path escapes cfg_folder: {file_path}"
            )

    def _parse_path(self, path: str) -> tuple[Path, Optional[str]]:
        """
        Parse a config path into (file_path, optional_key).

        Args:
            path: Config path string

        Returns:
            Tuple of (yaml_file_path, optional_key_path)

        Raises:
            ConfigNotFoundError: If the path cannot be resolved
        """
        from gpconfig.exceptions import ConfigNotFoundError

        parts = self._normalize_path(path)

        if not parts:
            raise ConfigNotFoundError(path, "Empty config path")

        # Handle global_env specially
        if parts[0] == "global_env":
            if len(parts) == 1:
                raise ConfigNotFoundError(
                    path, "global_env requires a key path (e.g., 'global_env.debug')"
                )
            return (self._cfg_folder / "global_env.yaml", ".".join(parts[1:]))

        # Try to find the config file by progressively treating
        # trailing parts as keys if file not found
        for i in range(len(parts), 0, -1):
            folder_parts = parts[: i - 1]
            file_part = parts[i - 1]
            key_parts = parts[i:]

            candidate_path = self._cfg_folder
            for fp in folder_parts:
                candidate_path = candidate_path / fp

            yaml_path = candidate_path / f"{file_part}.yaml"
            if yaml_path.exists():
                self._assert_within_cfg_folder(yaml_path, path)
                return (yaml_path, ".".join(key_parts) if key_parts else None)

        raise ConfigNotFoundError(path)

    def _canonical_config_path(self, path: str) -> str:
        """Return the canonical dotted path of a resolved YAML file."""
        file_path, _ = self._parse_path(path)
        relative_path = file_path.relative_to(self._cfg_folder).with_suffix("")
        return ".".join(relative_path.parts)

    def _check_folder_exists(self, path: str) -> tuple[bool, Path]:
        """Check if a folder exists at the given path.

        Args:
            path: Config path (dot notation).

        Returns:
            Tuple of (exists, full_path).
        """
        parts = self._normalize_path(path)

        if not parts:
            return (False, Path())

        folder_path = self._cfg_folder
        for part in parts:
            folder_path = folder_path / part

        return (folder_path.is_dir(), folder_path)

    def _get_or_create_folder(self, path: str) -> GPConfigFolder:
        """Get or create a cached GPConfigFolder for the given path.

        Args:
            path: Config path (dot notation), optionally prefixed with project name.

        Returns:
            A cached GPConfigFolder instance for the path.
        """
        # Normalize path
        parts = self._normalize_path(path)
        normalized_path = ".".join(parts)

        if normalized_path not in self._folder_cache:
            self._folder_cache[normalized_path] = GPConfigFolder(self, normalized_path)

        return self._folder_cache[normalized_path]

    def get_config(
        self,
        path: str,
        config_cls: Optional[Type[T]] = None,
        *,
        _force_file: bool = False,
    ) -> Union[T, Any]:
        """
        Get a config object, folder, or a specific config value.

        Args:
            path: Config path (e.g., "cfg_name" or "cfg_class.cfg_name" or "cfg.path.key")
            config_cls: Optional GPConfig subclass to use for loading.
                       If not provided, will try to auto-detect from cfg_class_name in the file.

        Returns:
            - GPConfigFolder if path points to a folder (and no config_cls, or no file exists)
            - GPConfig instance if path points to a config file
            - Config value if path points to a specific key
            - Raw dict if no config class applies (no config_cls given and no
              usable cfg_class_name in the file). A file whose declared
              cfg_class_name is not registered yet yields a dict that is
              deliberately NOT cached; the next read after registration
              promotes it to a GPConfig instance.

        Raises:
            ConfigNotFoundError: If the path doesn't exist
            ConfigValidationError: If the config fails validation
        """
        from pydantic import ValidationError

        # First check if folder exists
        folder_exists, folder_path = self._check_folder_exists(path)

        # Try to parse as file path
        try:
            file_path, key = self._parse_path(path)
            file_exists = file_path.exists()
        except ConfigNotFoundError:
            file_path = None
            key = None
            file_exists = False

        # Determine what to return based on existence and config_cls
        if file_exists and folder_exists:
            # Both exist: config_cls or _force_file determines priority
            if config_cls is not None or _force_file:
                # File priority
                pass  # Continue with file loading below
            else:
                # Folder priority
                return self._get_or_create_folder(path)
        elif folder_exists and not file_exists:
            # Only folder exists
            return self._get_or_create_folder(path)
        elif not file_exists and not folder_exists:
            # Neither exists
            raise ConfigNotFoundError(path)

        # File loading logic (existing code). Reaching here implies
        # file_exists is True (every other existence combination returned
        # or raised above), so file_path was parsed and is not None.
        assert file_path is not None

        # Generate cache key
        cache_key = str(file_path)

        # Handle global_env key access
        if file_path.name == "global_env.yaml" and key:
            return self._get_nested_value(self._global_env, key, path)

        # Load or retrieve cached value.
        #
        # The cache is populated for ALL access modes (full-object and key-path)
        # so subsequent calls don't re-read disk. The cache stores heterogeneous
        # values: a GPConfig instance (when a config_cls is known/registered) or
        # the raw dict (when no config class applies). Key resolution below
        # handles both. One state is deliberately NOT cached: a file that
        # declares cfg_class_name whose class is not registered (yet) — that
        # raw dict is a timing-dependent degraded state, not a final one, and
        # freezing it would keep serving a dict even after the class is
        # registered (e.g. by importing the owning library). See
        # dev_docs/gpconfig-cached-raw-dict-before-class-registration.md.
        pending: Optional[dict[str, Any]] = None
        if cache_key not in self._config_cache:
            raw_data = self._load_yaml_dict(file_path, path)

            # Auto-detect config class from cfg_class_name if not provided.
            if config_cls is None:
                cfg_class_name = raw_data.get("cfg_class_name")
                if cfg_class_name and cfg_class_name in self._config_classes:
                    config_cls = self._config_classes[cfg_class_name]

            if config_cls is None:
                if raw_data.get("cfg_class_name"):
                    # Declared class not registered (yet): serve the raw dict
                    # for this call but leave the cache untouched, so the next
                    # read — once the class is registered — re-reads and
                    # promotes it to a GPConfig instance.
                    pending = raw_data
                else:
                    # No config class found or declared - cache the raw dict.
                    self._config_cache[cache_key] = raw_data
            else:
                try:
                    # Remove cfg_class_name from data before passing to config
                    # class since it's a ClassVar, not an instance field.
                    data_for_config = {
                        k: v for k, v in raw_data.items() if k != "cfg_class_name"
                    }
                    self._config_cache[cache_key] = self._load_config(
                        file_path, config_cls, data_for_config
                    )
                except ValidationError as e:
                    # Pydantic errors name the offending field and describe the
                    # problem, but have no knowledge of the source file. Wrap so
                    # the message carries the dotted config path (.path), the
                    # on-disk file path, and Pydantic's field-level detail. The
                    # original ValidationError is preserved as __cause__ and on
                    # .original_error for programmatic access.
                    raise ConfigValidationError(
                        path,
                        ValueError(
                            f"Pydantic validation failed in {file_path}:\n{e}"
                        ),
                    ) from e

        cached = pending if pending is not None else self._config_cache[cache_key]

        # Resolve the key (if any) against the cached value. A cached dict is
        # used directly; a cached config object is dumped to its dict form.
        if key:
            source = cached if isinstance(cached, dict) else cached.model_dump()
            return self._get_nested_value(source, key, path)

        return cached

    def _load_config(
        self, file_path: Path, config_cls: Type[T], data: Optional[dict[str, Any]] = None
    ) -> T:
        """Load a config from a YAML file.

        Args:
            file_path: Path to the YAML file.
            config_cls: The GPConfig subclass to instantiate.
            data: Optional pre-loaded data dict. If None, will load from file.

        Returns:
            Configured GPConfig instance.
        """
        if data is None:
            data = self._load_yaml_dict(file_path, str(file_path))

        # Inject the file stem as name before construction only for subclasses
        # that redeclare `name` as a required business field (e.g. gpmq
        # SubscriberConfig): validation runs during construction, before the
        # post-construction backfill below could supply it, so a minimal file
        # without a name key would otherwise be unloadable. Classes that
        # inherit the optional base default keep a neutral payload — `name`
        # is loader-assigned metadata there, and pushing it through the
        # payload would trip before-validators that gate runtime metadata
        # keys (see dev_docs/gpconfig-narrow-name-injection.md). For files
        # that already carry a name key the injection is a no-op, and the
        # backfill still enforces the name-equals-stem convention either way.
        if "name" not in data and config_cls.model_fields["name"].is_required():
            data["name"] = file_path.stem

        config = config_cls(**data)
        config.name = file_path.stem
        config.cfg_file_path = file_path
        return config

    def _get_nested_value(self, data: dict[str, Any], key_path: str, full_path: str) -> Any:
        """Get a nested value from a dict using dot notation."""
        keys = key_path.split(".")
        current = data

        for key in keys:
            if not isinstance(current, dict) or key not in current:
                raise ConfigNotFoundError(
                    full_path, f"Key '{key}' not found in path '{full_path}'"
                )
            current = current[key]

        return current

    @classmethod
    def register_config_class(cls, config_cls: Type[Any]) -> None:
        """Register a config class by its cfg_class_name.

        This method registers config classes that don't configure specific objects,
        or can be called independently before register_configurable_class.

        Registration is idempotent for the *same* class: re-registering a class
        under an existing cfg_class_name is a silent no-op. Registering a
        *different* class under an already-used cfg_class_name raises
        RegistrationError.

        Args:
            config_cls: The GPConfig subclass to register.

        Raises:
            RegistrationError: If cfg_class_name is already registered to a
                different class.
        """
        cfg_class_name = config_cls.cfg_class_name
        if cfg_class_name in cls._config_classes:
            # Idempotent: allow re-registration of same class
            if cls._config_classes[cfg_class_name] is config_cls:
                return
            raise RegistrationError(
                f"Config class name '{cfg_class_name}' is already registered "
                f"with a different class"
            )
        cls._config_classes[cfg_class_name] = config_cls

    @classmethod
    def register_configurable_class(
        cls,
        configurable_cls: type[GPConfigurable],
    ) -> None:
        """Register a GPConfigurable subclass by its class name.

        Registration is idempotent for the *same* class: re-registering a class
        whose __name__ is already in the registry is a silent no-op. Registering
        a *different* class that shares an already-used __name__ raises
        RegistrationError.

        Args:
            configurable_cls: The GPConfigurable subclass to register.

        Raises:
            RegistrationError: If configurable_cls is not a GPConfigurable
                subclass, or if a different class has the same __name__.
        """
        if not isinstance(configurable_cls, type) or not issubclass(
            configurable_cls, GPConfigurable
        ):
            raise RegistrationError(
                "Configurable class must be a GPConfigurable subclass, "
                f"got {configurable_cls!r}"
            )

        class_name = configurable_cls.__name__
        if class_name in cls._configurable_classes:
            if cls._configurable_classes[class_name] is configurable_cls:
                return
            raise RegistrationError(
                f"Configurable class name '{class_name}' is already registered "
                "with a different class"
            )
        cls._configurable_classes[class_name] = configurable_cls

    @classmethod
    def reset_registries(cls) -> None:
        """Clear both class-level registries.

        Removes all registered config classes and configurable classes.
        Primarily intended for use in test teardown to isolate tests that
        register classes. The registries are process-global class state by
        design (see class docstring); this method provides a clean public
        entry point for resetting them.
        """
        cls._config_classes.clear()
        cls._configurable_classes.clear()

    def get_object(self, path: str) -> Any:
        """Get a configurable object instance from a config path.

        This method:
        1. Loads the config using get_config (auto-detects class from cfg_class_name)
        2. Reads configured_class_name from the config instance
        3. Looks up the configurable class in _configurable_classes
        4. Constructs the instance via from_config() with a GPConfigurableContext
           (no caching; a fresh instance is returned each call)

        Args:
            path: Config path (e.g., "database" or "services.api").

        Returns:
            A new instance of the configured GPConfigurable subclass.

        Raises:
            RegistrationError: If the configured_class_name is missing or not registered.
            ConfigNotFoundError: If the config path doesn't exist.
            ConfigurableConstructionError: If from_config() returns an object that is
                not an instance of the registered configurable class.
        """
        # Load the config (will auto-detect class from cfg_class_name)
        # Use _force_file=True to ensure we get file even when folder exists
        config = self.get_config(path, _force_file=True)

        # If config is a dict, we can still proceed if it has configured_class_name
        if isinstance(config, dict):
            class_name = config.get("configured_class_name")
            if not class_name:
                raise RegistrationError(
                    f"Config at path '{path}' was loaded as dict (no registered config class). "
                    f"Use register_config_class() first, or add 'configured_class_name' to the config."
                )
        else:
            # Get the configured_class_name from the config instance
            class_name = config.configured_class_name

            if not class_name:
                raise RegistrationError(
                    f"Config at path '{path}' has no configured_class_name. "
                    f"Add 'configured_class_name' to the config file."
                )

        if class_name not in self._configurable_classes:
            raise RegistrationError(
                f"Configured class '{class_name}' not registered for config at '{path}'. "
                f"Use register_configurable_class() to register it."
            )

        configurable_cls = self._configurable_classes[class_name]
        canonical_path = self._canonical_config_path(path)
        context = GPConfigurableContext(manager=self, path=canonical_path)
        result = configurable_cls.from_config(config, context=context)

        if not isinstance(result, configurable_cls):
            raise ConfigurableConstructionError(
                canonical_path,
                configurable_cls,
                type(result),
            )

        return result

    def invalidate_cache(self, path: Optional[str] = None) -> None:
        """Invalidate the config cache.

        The cache is a snapshot tied to this manager instance's lifetime: once a
        config file is loaded, subsequent get_config calls return the cached value
        without re-reading disk. Use this method when a config file has been
        modified externally (manual edit, another process/tool writing the file)
        and the change must be visible to the running manager.

        Args:
            path: Optional dotted config path whose file should be invalidated.
                  If None, clears the entire cache.

        Raises:
            IllegalPathError: If `path` is malformed (propagated from path
                normalization). Well-formed paths that don't resolve to a known
                file are silently ignored.
        """
        if path is None:
            self._config_cache.clear()
        else:
            # Resolve the path to a file_path the same way get_config does,
            # then drop that file's cache entry.
            try:
                file_path, _ = self._parse_path(path)
                self._config_cache.pop(str(file_path), None)
            except ConfigNotFoundError:
                # Path doesn't resolve to a known file — nothing to invalidate.
                pass

    def list_configs(self, path: str = "") -> list[str]:
        """List all config objects in a folder.

        This method returns names of YAML config files and subfolders,
        excluding global_env.yaml.

        Args:
            path: Optional folder path relative to cfg_folder.
                  Empty string means root folder.

        Returns:
            List of object names (config names without .yaml extension, and folder names).

        Raises:
            ConfigNotFoundError: If the folder doesn't exist.
        """
        if path == "":
            folder_path = self._cfg_folder
        else:
            exists, folder_path = self._check_folder_exists(path)
            if not exists:
                raise ConfigNotFoundError(path, f"Folder '{path}' does not exist")

        items = []
        for item in folder_path.iterdir():
            # Skip global_env.yaml
            if item.name == "global_env.yaml":
                continue

            if item.is_file() and item.suffix == ".yaml":
                # Add config name without extension
                items.append(item.stem)
            elif item.is_dir():
                # Add folder name
                items.append(item.name)

        return sorted(items)

    def save(self, config: "GPConfig", path: Optional[str] = None) -> None:
        """Save a GPConfig instance to a config file.

        The destination file path is assembled as:
            cfg_folder / <folder> / {config.name}.yaml

        where <folder> is the `path` argument if provided, otherwise
        config.default_cfg_path. Both are **folder paths** (file-system style,
        '/' or '\\\\' separated), NOT file paths — the file is always named after
        config.name. Cross-OS: both '/' and '\\\\' are accepted as separators
        (normalised internally); '/' is recommended for portability.

        Args:
            config: The GPConfig instance to save.
            path: Optional folder path relative to cfg_folder (file-system style,
                  e.g. "cache/redis" or "database"). Must NOT contain '.' (this
                  rejects cfg_path style, '.yaml' suffixes, '..' traversal). The
                  folder need not exist; it is created on save. If None, uses
                  config.default_cfg_path.

        Raises:
            TypeError: If config is not a GPConfig instance.
            ConfigReadonlyError: If config.readonly is True.
            ValueError: If config.name is empty.
            IllegalPathError: If path (or default_cfg_path) contains '.', or has
                              empty segments.
        """
        from gpconfig.config import GPConfig
        from gpconfig.exceptions import ConfigReadonlyError

        if not isinstance(config, GPConfig):
            raise TypeError(f"Expected GPConfig instance, got {type(config).__name__}")

        if config.readonly:
            raise ConfigReadonlyError(config.name or "unnamed")

        if not config.name:
            raise ValueError(
                "Config must have a non-empty 'name' attribute to be saved"
            )

        # Unified path resolution: `path` (if given) and `default_cfg_path` are
        # semantically identical — both are folder paths (file-system style).
        folder_str = path if path is not None else (config.default_cfg_path or "")
        folder = self._resolve_save_folder(folder_str, path is not None, self._cfg_folder)
        file_path = folder / f"{config.name}.yaml"

        # Defence-in-depth: ensure the resolved file stays inside cfg_folder
        self._assert_within_cfg_folder(file_path, path if path is not None else config.name)

        # Create parent directories if needed (folder may not exist yet)
        file_path.parent.mkdir(parents=True, exist_ok=True)

        config.cfg_file_path = file_path
        config.save()

        cache_key = str(file_path)
        self._config_cache[cache_key] = config

    @classmethod
    def make_new_project_config_folder(
        cls,
        project_name: str,
        cfgs: List["GPConfig"],
        global_env: Optional[dict[str, Any]] = None,
        cfg_folder_path: Optional[str | Path] = None,
    ) -> Path:
        """Create a new project configuration folder with initial configs.

        Args:
            project_name: Name of the project.
            cfgs: List of GPConfig instances to save. Each must have a non-empty 'name'.
            global_env: Optional dictionary for global_env.yaml content.
            cfg_folder_path: Optional explicit path for the config folder.

        Returns:
            Path to the created configuration folder.

        Raises:
            ConfigFolderError: If the config folder already exists.
            TypeError: If any config in cfgs is not a GPConfig instance.
            ValueError: If any config in cfgs has an empty 'name'.
            ConfigReadonlyError: If any config in cfgs has readonly=True.
            IllegalPathError: If any config's default_cfg_path contains '.' or
                has empty segments.
        """
        from gpconfig.config import GPConfig
        from gpconfig.exceptions import ConfigReadonlyError

        # Resolve folder path
        if cfg_folder_path is not None:
            folder_path = Path(cfg_folder_path).resolve()
        else:
            # Try environment variable
            env_var_name = f"{project_name.upper()}_CFG_PATH"
            env_path = os.environ.get(env_var_name)
            if env_path:
                folder_path = Path(env_path).resolve()
            else:
                # Fallback to home directory
                folder_path = Path.home() / f".{project_name}"

        # Check if folder already exists
        if folder_path.exists():
            raise ConfigFolderError(f"Config folder already exists: {folder_path}")

        # Create folder
        folder_path.mkdir(parents=True, exist_ok=False)

        # Create global_env.yaml
        global_env_path = folder_path / "global_env.yaml"
        with open(global_env_path, "w", encoding="utf-8") as f:
            yaml.dump(global_env or {}, f, default_flow_style=False, allow_unicode=True)

        # Validate and save configs
        for config in cfgs:
            if not isinstance(config, GPConfig):
                raise TypeError(
                    f"Expected GPConfig instance, got {type(config).__name__}"
                )

            if not config.name:
                raise ValueError(
                    f"Config of type '{type(config).__name__}' has empty 'name' attribute. "
                    "All configs must have a non-empty 'name' to be saved."
                )

            if config.readonly:
                raise ConfigReadonlyError(config.name)

            # Determine file path from default_cfg_path + name. default_cfg_path
            # is resolved as a folder (file-system style) via _resolve_save_folder
            # — the same rules as save(), so the '.' validation applies here too.
            folder = cls._resolve_save_folder(
                config.default_cfg_path or "", from_path_arg=False, cfg_folder=folder_path
            )
            file_path = folder / f"{config.name}.yaml"

            # Create subdirectories if needed
            file_path.parent.mkdir(parents=True, exist_ok=True)

            # Set file path and save
            config.cfg_file_path = file_path
            config.save()

        return folder_path
