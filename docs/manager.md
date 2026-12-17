# GPConfigManager Class

`GPConfigManager` is the core class for configuration management, responsible for config folder parsing, config loading, class registration, and object creation.

## Import

```python
from gpconfig import GPConfigManager
```

## Class Definition

```python
class GPConfigManager:
    # Class-level registries
    _config_classes: dict[str, Type[Any]] = {}
    _configurable_classes: dict[str, type[GPConfigurable]] = {}

    def __init__(self, project_name: str, cfg_folder: Optional[Path | str] = None):
        """Initialize the configuration manager"""
```

## Initialization

### Constructor Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `project_name` | `str` | Project name, used for environment variables and directory naming |
| `cfg_folder` | `Path \| str \| None` | Optional config folder path |

### Config Folder Search Rules

The config folder is searched in this order:

1. **Explicit parameter** - `cfg_folder` parameter
2. **Environment variable** - `{PROJECT_NAME}_CFG_PATH` (uppercase)
3. **User directory** - `~/.{project_name}/`

### Examples

```python
from pathlib import Path
from gpconfig import GPConfigManager

# Option 1: Explicitly specify path
manager = GPConfigManager("myapp", cfg_folder=Path("/etc/myapp"))

# Option 2: Use environment variable MYAPP_CFG_PATH
# export MYAPP_CFG_PATH=/path/to/configs
manager = GPConfigManager("myapp")

# Option 3: Use user directory
# Config folder: ~/.myapp/
manager = GPConfigManager("myapp")
```

### Config Folder Requirements

A valid config folder must:
- Exist and be a directory
- Contain a `global_env.yaml` file
- Contain no `.yaml` stem or subdirectory name with `.` anywhere in the tree (recursive)

```
myapp/
├── global_env.yaml    # Required
├── database.yaml
└── llm/
    └── openai.yaml
```

Violating these requirements raises `ConfigFolderError` at construction (see **Constructor Raises** below).

> **Constraint: project_name must not collide with a config subdirectory name.**
>
> If `cfg_folder` contains a top-level subdirectory whose name equals
> `project_name`, `GPConfigManager.__init__` raises `ConfigFolderError`. This is
> because the optional `project_name` path prefix (e.g. `get_config("myapp.x")`)
> would shadow that subdirectory, making it unreachable via dot-notation. The
> check runs once at construction (scanning one level deep; empty subdirectories
> also trigger it). Rename either the project or the subdirectory if you hit
> this.

> **Naming rule: `.` separates path segments — write literal dots in names as `@`.**
>
> Dot-notation uses `.` as the hierarchy separator (`gpdc.core_domain` →
> `gpdc/core_domain.yaml`). A `.yaml` file whose stem contains `.` (e.g.
> `domain_name.com.yaml`) would be listed by `list_configs()` yet never
> addressable — `get_config("domain_name.com")` looks for
> `domain_name/com.yaml`. The same applies to subdirectory names containing
> `.`. Since v0.5.0, `GPConfigManager.__init__` recursively rejects such names
> with `ConfigFolderError` (the error message suggests the `@` spelling).
>
> To use a name that contains a `.` (typically an internet domain, e.g.
> `domain_name.com`), write every `.` in the **file name** as `@`:
>
> | Config name | File on disk | Address |
> |-------------|--------------|---------|
> | `domain_name.com` | `gpdc/domain_name@com.yaml` | `gpdc.domain_name@com` |
>
> `@` is an ordinary pass-through character at the addressing layer (chosen for
> its internet-address connotation, `user@host`), so `domain_name@com.yaml`
> works today without any special handling. The mapping is injective as long as
> `@` is not a legal character in the consumer's own name grammar.
>
> **For consumer libraries:** gpconfig's `config.name` always returns the raw
> file stem (`domain_name@com`) — no translation. If your library needs names
> with real dots, implement "escape on addressing, restore after loading"
> client-side (escape `.` → `@` before calling `get_config`/`get_object`,
> restore `@` → `.` when consuming `config.name`).

**Constructor Raises:**

`__init__` raises `ConfigFolderError` if any of these conditions hold:

| Trigger | Detail |
|---------|--------|
| No valid folder found | None of the three search locations (explicit parameter, `{PROJECT_NAME}_CFG_PATH`, `~/.{project_name}/`) yields a valid config folder. |
| Folder doesn't exist | The resolved path does not exist on disk. |
| Path is not a directory | The resolved path exists but is a file, not a directory. |
| Missing `global_env.yaml` | The folder exists and is a directory but has no `global_env.yaml` file. |
| Project-name collision | A top-level subdirectory of `cfg_folder` shares the `project_name` (see the constraint above). |
| Dotted names in the tree | Any `.yaml` stem or subdirectory name inside `cfg_folder` contains `.` (unaddressable by dot-notation; write `@` instead — see the naming rule above). |

## Properties

### project_name

Get the project name.

```python
manager = GPConfigManager("myapp")
print(manager.project_name)  # "myapp"
```

### cfg_folder

Get the full path to the config folder.

```python
print(manager.cfg_folder)  # Path("/path/to/configs")
```

### global_env

Get the global environment config as a **read-only** `MappingProxyType` view (not a mutable `dict`).

```python
# global_env.yaml content:
# version: "1.0.0"
# debug: true

print(manager.global_env["version"])  # "1.0.0"
print(manager.global_env["debug"])    # True
```

**Read-only — mutation is rejected.** The returned view protects the manager's internal state and aligns with the cache's snapshot model (see [Config Caching and Invalidation](#config-caching-and-invalidation)). Any attempt to mutate it raises:

```python
manager.global_env["new_key"] = "value"  # TypeError: 'mappingproxy' object does not support item assignment
del manager.global_env["debug"]          # TypeError: 'mappingproxy' object does not support item deletion
manager.global_env.pop("debug")          # AttributeError: 'mappingproxy' object has no attribute 'pop'
manager.global_env.update({"x": 1})      # AttributeError: 'mappingproxy' object has no attribute 'update'
```

Item operations (`[k] = v`, `del`) raise `TypeError`; absent mutating methods (`.pop()`, `.update()`) raise `AttributeError`.

For a mutable copy, materialise it into a plain dict:

```python
env = dict(manager.global_env)  # a plain dict you can freely modify
env["new_key"] = "value"
```

## Class Methods

### register_config_class()

Register a config class (without configurable object mapping).

```python
@classmethod
def register_config_class(cls, config_cls: Type[Any]) -> None:
    """Register a config class by its cfg_class_name."""
```

**Example:**

```python
from typing import ClassVar
from gpconfig import GPConfig, GPConfigManager

class AppConfig(GPConfig):
    cfg_class_name: ClassVar[str] = "AppConfig"
    debug: bool = False

# Register config class
GPConfigManager.register_config_class(AppConfig)

# Now can auto-detect and load
manager = GPConfigManager("myapp")
config = manager.get_config("app")  # Automatically uses AppConfig class
```

**Idempotency:** Re-registering the *same* class under an existing `cfg_class_name` is a silent no-op. Registering a *different* class under an already-used `cfg_class_name` raises `RegistrationError`.

**Raises:**

| Exception | Trigger Condition |
|-----------|-------------------|
| `RegistrationError` | `cfg_class_name` is already registered to a *different* class. |

### register_configurable_class()

Register a configurable object class. Just pass the configurable class itself, the system will look it up by class name.

```python
@classmethod
def register_configurable_class(
    cls,
    configurable_cls: type[GPConfigurable]
) -> None:
    """Register a configurable class by its class name."""
```

**Example:**

```python
from typing import ClassVar
from gpconfig import GPConfig, GPConfigurable, GPConfigManager

class DatabaseConfig(GPConfig):
    cfg_class_name: ClassVar[str] = "DatabaseConfig"
    host: str
    port: int = 5432

class Database(GPConfigurable):
    def __init__(self, config: DatabaseConfig) -> None:
        super().__init__(config)
        self.host = config.host
        self.port = config.port

# Register config class
GPConfigManager.register_config_class(DatabaseConfig)

# Register configurable class (just pass the class itself)
GPConfigManager.register_configurable_class(Database)
```

**YAML config file:**

```yaml
# database.yaml
cfg_class_name: "DatabaseConfig"
configured_class_name: "Database"
host: localhost
port: 5432
```

When calling `get_object("database")`, the system will:
1. Load config, read `cfg_class_name` and `configured_class_name`
2. Look up the corresponding class in `_configurable_classes` by `configured_class_name`
3. Create an object instance using the found class

**Idempotency:** Re-registering the *same* class is a silent no-op. Registering a *different* class that shares an already-used `__name__` raises `RegistrationError`.

**Raises:**

| Exception | Trigger Condition |
|-----------|-------------------|
| `RegistrationError` | `configurable_cls` is not a `GPConfigurable` subclass, or its `__name__` is already registered to a different class. |

### make_new_project_config_folder()

Create a new project configuration folder.

```python
@classmethod
def make_new_project_config_folder(
    cls,
    project_name: str,
    cfgs: List["GPConfig"],
    global_env: Optional[dict] = None,
    cfg_folder_path: Optional[str | Path] = None,
) -> Path:
    """Create a new project configuration folder with initial configs."""
```

**Parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `project_name` | `str` | Project name |
| `cfgs` | `List[GPConfig]` | List of GPConfig instances, each must have `name` |
| `global_env` | `dict \| None` | Content for global_env.yaml |
| `cfg_folder_path` | `str \| Path \| None` | Optional config folder path |

**Returns:** Created config folder path

**Example:**

```python
from typing import ClassVar
from gpconfig import GPConfig, GPConfigManager

class DatabaseConfig(GPConfig):
    cfg_class_name: ClassVar[str] = "DatabaseConfig"
    host: str = "localhost"
    port: int = 5432

class CacheConfig(GPConfig):
    cfg_class_name: ClassVar[str] = "CacheConfig"
    default_cfg_path: ClassVar[str] = "cache"
    host: str = "localhost"
    port: int = 6379

# Create config instances
db_config = DatabaseConfig()
db_config.name = "database"

cache_config = CacheConfig()
cache_config.name = "redis"

# Create project config folder
folder = GPConfigManager.make_new_project_config_folder(
    project_name="myapp",
    cfgs=[db_config, cache_config],
    global_env={"version": "1.0.0", "debug": True}
)

# Result:
# ~/.myapp/
# ├── global_env.yaml
# ├── database.yaml
# └── cache/
#     └── redis.yaml
```

**Path Resolution Rules:**

1. Explicit parameter `cfg_folder_path`
2. Environment variable `{PROJECT_NAME}_CFG_PATH`
3. User home directory `~/.{project_name}/`

**Exceptions:**

| Exception | Trigger Condition |
|-----------|-------------------|
| `ConfigFolderError` | Config folder already exists |
| `TypeError` | Any item in `cfgs` is not a `GPConfig` instance |
| `ValueError` | Any config in `cfgs` has an empty `name` (the file is named after `config.name`, so an empty name has no valid target) |
| `ConfigReadonlyError` | Any config in `cfgs` has `readonly=True` |
| `IllegalPathError` | Any config's `default_cfg_path` contains `.` or has empty segments |

## Instance Methods

### get_config()

Get a config object or config value.

```python
def get_config(
    self,
    path: str,
    config_cls: Optional[Type[T]] = None
) -> Union[T, Any]:
    """Get a config object or a specific config value."""
```

**Parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `path` | `str` | Config path, supports dot notation |
| `config_cls` | `Type[T] \| None` | Optional config class |

**Returns:**
- If the path resolves to a folder and no `config_cls` is given, returns a `GPConfigFolder` for that subfolder (folder priority — see [Folder/file name collision](#folderfile-name-collision) below).
- If `config_cls` is specified or auto-detected, returns a config object instance
- If path points to a specific key, returns that key's value
- Otherwise returns the raw dictionary

> **Loading behaviour — `name` injection:** every YAML key in the file (after the `cfg_class_name` ClassVar is stripped) is passed to the config class constructor, which records it as "explicitly set" (`model_fields_set`). `name` is dual-role: on the load side it is derived metadata (always the file stem — `save()` never writes it), on the save side it is an input (the file is named `{config.name}.yaml`). For classes that do not redeclare `name` as required (the base default `name: str = ""` or a redeclared optional default), the loader keeps the constructor payload neutral — `name` is assigned *after* construction, so before-validators can safely reject runtime metadata keys in the payload. Only when a subclass redeclares `name` as a **required** business field (no default) does the loader inject the file stem before construction, so such classes can load minimal files that omit it (the injected name lands in `model_fields_set` exactly like an explicit YAML key). After construction, `config.name` is always overwritten with the file stem: the file name is the single source of truth for `name`, regardless of any explicit `name` key in the YAML.

#### Folder/file name collision

When both a folder and a `.yaml` file share the same name (e.g. `services/` and `services.yaml`), the default behaviour is **folder priority** — `get_config` returns a `GPConfigFolder`. There are two ways to force the file to win:

- **`get_config(path, config_cls)`** — passing a `config_cls` signals "I want a config object, not a folder", so the file is loaded.
- **`get_object(path)`** — always reads the `.yaml` file even when a same-named folder exists, because it needs the config's `configured_class_name` to construct an instance. This is done via a private keyword-only parameter on `get_config` (`_force_file`). It is an internal implementation detail — **not part of the public API and not intended for user code**; the only supported way to force file resolution is passing `config_cls`.

**Raises:**
- `IllegalPathError` if the path is malformed or escapes `cfg_folder`.
- `ConfigNotFoundError` if a well-formed path does not resolve to an existing file or key.
- `ConfigValidationError` if the YAML file has a syntax error, contains duplicate explicit keys in one mapping, has a non-dict top level, or fails Pydantic validation. Duplicate-key diagnostics include the key, on-disk file path, and first/repeated line and column; the underlying YAML error is preserved on both `.original_error` and `.__cause__`.

**Examples:**

```python
# Read values from global_env
debug = manager.get_config("global_env.debug")
version = manager.get_config("global_env.version")

# Read entire config file (auto-detect class)
config = manager.get_config("database")

# Read config file (specify class)
config = manager.get_config("database", DatabaseConfig)

# Read nested config
config = manager.get_config("llm.openai", LLMConfig)

# Read specific value from config
host = manager.get_config("database.host")
model = manager.get_config("llm.anthropic.model")
```

### get_object()

Get a configurable object instance from a config path. The system reads the class name from the config instance's `configured_class_name` field and looks it up in the registry.

```python
def get_object(self, path: str) -> Any:
    """Get a configurable object instance from a config path."""
```

**Example:**

```python
# Register config class and configurable class
GPConfigManager.register_config_class(DatabaseConfig)
GPConfigManager.register_configurable_class(Database)

# Create object - config file needs configured_class_name: "Database"
db = manager.get_object("database")
print(db.host)  # Value from config

# Nested config
llm = manager.get_object("llm.openai")
```

**Config file example:**

```yaml
# database.yaml
cfg_class_name: "DatabaseConfig"
configured_class_name: "Database"  # Must set this to use get_object()
host: localhost
port: 5432
```

**Note:**
- Each call creates a new instance
- Config file must contain `configured_class_name` field
- The class corresponding to `configured_class_name` must be registered via `register_configurable_class()`

Internally, `get_object()` builds a `GPConfigurableContext(manager=self, path=<canonical>)`
— where `<canonical>` is the source YAML's dotted path with the `.yaml` suffix and any
project-name prefix stripped — and invokes
`configurable_cls.from_config(config, context=context)` **exactly once**. The return
value is validated against the registered class; a non-matching type raises
`ConfigurableConstructionError`. The default `from_config()` simply calls
`cls(config)`, so standard subclasses need no changes. To customize construction —
for example, to load related configs from the same tree — see
[Context-Aware Construction](configurable.md#context-aware-construction).

When a folder and a same-named `.yaml` file both exist, `get_object` always reads the file (it needs `configured_class_name` to build an instance). See [Folder/file name collision](#folderfile-name-collision) under `get_config` for the resolution rules.

**Raises:**

| Exception | Trigger Condition |
|-----------|-------------------|
| `ConfigNotFoundError` | `path` does not resolve to an existing config file. |
| `RegistrationError` | The config has no `configured_class_name`; or it was loaded as a raw dict (no registered config class); or the class named by `configured_class_name` is not registered via `register_configurable_class()`. |
| `ConfigurableConstructionError` | `from_config()` returns an object that is not an instance of the registered configurable class. |

### list_configs()

List all config objects in a folder.

```python
def list_configs(self, path: str = "") -> list[str]:
    """List all config objects in a folder."""
```

**Examples:**

```python
# List root directory
items = manager.list_configs()
# ['cache', 'database', 'llm']  (sorted)

# List subdirectory
llm_items = manager.list_configs("llm")
# ['anthropic', 'openai']

# Use dot notation
llm_items = manager.list_configs("services.llm")
# ['anthropic', 'openai']
```

### save()

Save a config to a file.

> ⚠️ **Plaintext storage — encrypt sensitive data yourself.**
>
> `gpconfig` writes all configuration values to YAML files **in plaintext**, including fields like passwords, API keys, and tokens. The library intentionally does **not** provide encryption, masking, or `SecretStr` handling — this is by design, since relying on a YAML config library for secret protection is not a substitute for a proper secrets-management layer.
>
> If you need to store sensitive values:
> - **Encrypt them yourself** before placing them in config files (e.g. with a key from a secrets manager, environment variable, or KMS), and decrypt in your application code after `gpconfig` loads them.
> - Or keep secrets **out of config files entirely** and inject them via environment variables or a dedicated secrets store.
>
> Restrict file permissions on your `cfg_folder` as a baseline defense, but do not treat plaintext config files as a secure secret store.

```python
def save(self, config: "GPConfig", path: Optional[str] = None) -> None:
    """Save a GPConfig instance to a config file."""
```

**Parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `config` | `GPConfig` | Config instance to save |
| `path` | `str \| None` | Optional relative folder path (file-system style, `/` or `\` separated). The file is always named `{config.name}.yaml` inside this folder. Must not contain `.`. |

**Raises:**
- `TypeError` if `config` is not a `GPConfig` instance.
- `ConfigReadonlyError` if the config has `readonly=True`.
- `ValueError` if `config.name` is empty (the file is named after `config.name`, so an empty name has no valid target).
- `IllegalPathError` if the path is malformed or escapes `cfg_folder` (e.g. contains `.`, including cfg_path style, `.yaml` suffix, or `..` traversal).

**Examples:**

```python
# Get and modify config
config = manager.get_config("database", DatabaseConfig)
config.port = 5433

# Save (using original path)
manager.save(config)

# Save to a new folder (file-system style; '.' is rejected)
# manager.save(config, "backups/database.yaml")  # IllegalPathError: folder must not contain '.'
manager.save(config, "backups/db_backups")       # OK -> backups/db_backups/{config.name}.yaml

# Save new config
new_config = DatabaseConfig(
    host="localhost",
    username="admin",
    password="secret",
    database="test"
)
new_config.name = "test"
manager.save(new_config)  # Save to default_cfg_path/test.yaml
```

**Note:** the saved file contains only **explicitly set** fields — constructor kwargs, post-construction attribute assignments, or keys present in the YAML the config was loaded from. Fields left at class defaults are omitted, so the file is an override document that never bakes stale defaults into the config tree (full semantics under [`GPConfig.save()`](gpconfig.md#save)).

### invalidate_cache()

Invalidate the in-memory config cache, forcing the next `get_config` call to re-read from disk.

```python
def invalidate_cache(self, path: Optional[str] = None) -> None:
    """Invalidate the config cache."""
```

**Parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `path` | `str \| None` | Optional dotted config path whose file should be invalidated. If None, clears the entire cache. |

**Examples:**

```python
# Clear the entire cache (next get_config reloads everything)
manager.invalidate_cache()

# Clear a single file's entry
manager.invalidate_cache("database")

# Well-formed paths that don't resolve to a file are a no-op (no error)
manager.invalidate_cache("does.not.exist")
```

**Note:** A malformed path raises `IllegalPathError`; only well-formed-but-missing paths are silently ignored.

## Config Caching and Invalidation

`GPConfigManager` caches config objects in memory for the lifetime of the manager instance. Once a config file is loaded via `get_config`, subsequent calls return the cached object without re-reading the file from disk. This applies to **both** full-object access (`get_config("database")`) and key-path access (`get_config("database.port")`) — both populate the cache.

One state is deliberately **never** cached: a file that declares a `cfg_class_name` whose class is **not yet registered**. The raw dict such a read returns is a timing-dependent degraded state, not a final one — once the class is registered (e.g. by importing the library that owns it), the next `get_config` call re-reads the file and promotes it to a `GPConfig` instance, on the same manager. Files without a *truthy* `cfg_class_name` (absent, empty, or null — pure data) are final states and cache normally.

This is a **snapshot** model: the in-memory cache does not automatically detect external changes to the config files.

Saving a config does not leave the cache stale — no manual refresh is needed. The mechanism depends on which `save()` you call:

- **`GPConfig.save()`** — for an instance obtained via `GPConfigManager.get_config()`, the object you hold *is* the cached object itself (same reference), so its in-memory state is already reflected in the cache; `save()` simply persists that state to disk.
- **`GPConfigManager.save(config)`** — in addition to writing the file, this *registers* the config into the cache. Use this when saving a **newly-constructed** `GPConfig` instance so that it is both written into the config tree and made immediately retrievable via `get_config`.

However, if a config file is modified by other means (manual editing, another process or tool writing to it), the manager will continue serving the stale cached value.

To force a reload after an external modification, call `manager.invalidate_cache()` (clears the entire cache) or `manager.invalidate_cache(path)` (clears a single file's entry). The next `get_config` call will re-read from disk.

```python
# Cache is populated on first access
config = manager.get_config("database")  # reads disk, caches

# Subsequent calls hit the cache (no disk I/O)
config2 = manager.get_config("database")  # cache hit
assert config is config2

# External modification is NOT seen until the cache is invalidated
manager.invalidate_cache()
config3 = manager.get_config("database")  # reads disk again
```

## GPConfigFolder

Represents a subfolder in the config folder hierarchy. Provides convenient access to configs within a specific folder. Instances obtained via `manager.get_config("<folder>")` are cached by the manager, so repeated lookups for the same folder return the same `GPConfigFolder` object.

### Attributes

| Attribute | Type | Description |
|-----------|------|-------------|
| `path` | `str` | Relative path from cfg_folder using dot notation (e.g., "llm.providers") |

### Methods

#### `__init__(manager, relative_path)`

Initialize GPConfigFolder.

| Parameter | Type | Description |
|-----------|------|-------------|
| `manager` | `GPConfigManager` | The GPConfigManager instance |
| `relative_path` | `str` | Relative path from cfg_folder using dot notation |

#### `get_config(path, config_cls=None)`

Get a config object or value from this folder.

| Parameter | Type | Description |
|-----------|------|-------------|
| `path` | `str` | Config path relative to this folder |
| `config_cls` | `Type[T]` | Optional GPConfig subclass to use for loading |

**Returns:** `GPConfig` instance, `GPConfigFolder`, or config value.

#### `get_object(path)`

Get a configurable object instance from this folder.

| Parameter | Type | Description |
|-----------|------|-------------|
| `path` | `str` | Config path relative to this folder |

**Returns:** A new instance of the configured GPConfigurable subclass.

#### `list_configs()`

List all config objects in this folder.

**Returns:** `List[str]` - List of object names (config names and subfolder names).

#### `__repr__()`

Concise representation for debugging, e.g. `GPConfigFolder(relative_path='services.llm')`.
