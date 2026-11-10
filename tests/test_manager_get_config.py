"""Tests for GPConfigManager.get_config method."""

from typing import Any

import pytest
from pathlib import Path
from pydantic import model_validator

from gpconfig.config import GPConfig
from gpconfig.manager import GPConfigManager
from gpconfig.exceptions import ConfigNotFoundError, ConfigValidationError


class DatabaseConfig(GPConfig):
    """Test config for database."""

    host: str
    port: int = 5432


class LLMConfig(GPConfig):
    """Test config for LLM providers."""

    api_key: str
    model: str
    temperature: float = 0.7


class NamedWorkerConfig(GPConfig):
    """Config that redeclares `name` as required.

    The gpmq SubscriberConfig pattern: `name` is a business field (consumer
    group), not just manager metadata, so the subclass tightens the base
    `name: str = ""` default into a required field.
    """

    name: str
    workers: int = 1


class GatedMetadataConfig(GPConfig):
    """quant-types pattern: before-validator rejects runtime metadata keys.

    Reproduces the 0.6.0 regression reported in
    dev_docs/gpconfig-narrow-name-injection.md: the loader injected `name`
    into the constructor payload, so this gate fired on loader-injected data
    and every file load raised ConfigValidationError.
    """

    threshold: float = 0.5

    @model_validator(mode="before")
    @classmethod
    def _reject_runtime_metadata_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            offending = {"name", "cfg_file_path", "readonly"}.intersection(data)
            if offending:
                raise ValueError(
                    "runtime metadata keys are assigned by the loader and "
                    f"must not be supplied directly: {sorted(offending)}"
                )
        return data


class OwnDefaultNameConfig(GPConfig):
    """Redeclares `name` with its own optional default (third case).

    Not required, not the inherited base default — `is_required()` must
    still return False so the loader keeps the payload neutral.
    """

    name: str = "svc"
    host: str = "localhost"


@pytest.fixture
def manager_with_configs(tmp_path: Path) -> GPConfigManager:
    """Create a manager with a populated config folder."""
    (tmp_path / "global_env.yaml").write_text("version: 1.0\ndebug: true\n")
    (tmp_path / "database.yaml").write_text("host: localhost\nport: 5432\n")

    llm_folder = tmp_path / "llm"
    llm_folder.mkdir()
    (llm_folder / "openai.yaml").write_text("api_key: sk-xxx\nmodel: gpt-4\n")

    return GPConfigManager("testproject", cfg_folder=tmp_path)


class TestGetConfig:
    """Test get_config method."""

    def test_get_config_returns_config_instance(self, manager_with_configs):
        """get_config returns a GPConfig instance."""
        config = manager_with_configs.get_config("database", DatabaseConfig)
        assert isinstance(config, DatabaseConfig)
        assert config.host == "localhost"
        assert config.port == 5432

    def test_get_config_sets_name_and_path(self, manager_with_configs):
        """get_config sets name and cfg_file_path on the config."""
        config = manager_with_configs.get_config("database", DatabaseConfig)
        assert config.name == "database"
        assert config.cfg_file_path.name == "database.yaml"

    def test_get_config_caches_config(self, manager_with_configs):
        """get_config caches loaded configs."""
        config1 = manager_with_configs.get_config("database", DatabaseConfig)
        config2 = manager_with_configs.get_config("database", DatabaseConfig)
        assert config1 is config2  # Same object from cache

    def test_get_config_nested_path(self, manager_with_configs):
        """get_config works with nested paths."""
        config = manager_with_configs.get_config("llm.openai", LLMConfig)
        assert config.api_key == "sk-xxx"
        assert config.model == "gpt-4"
        assert config.name == "openai"

    def test_get_config_returns_value_for_key_path(self, manager_with_configs):
        """get_config returns specific value when key is in path."""
        host = manager_with_configs.get_config("database.host")
        assert host == "localhost"

    def test_get_config_returns_nested_value(self, manager_with_configs):
        """get_config returns nested config value."""
        model = manager_with_configs.get_config("llm.openai.model")
        assert model == "gpt-4"

    def test_get_config_global_env_value(self, manager_with_configs):
        """get_config returns global_env value."""
        debug = manager_with_configs.get_config("global_env.debug")
        assert debug is True

    def test_get_config_raises_for_nonexistent_config(self, manager_with_configs):
        """get_config raises ConfigNotFoundError for nonexistent config."""
        with pytest.raises(ConfigNotFoundError) as exc_info:
            manager_with_configs.get_config("nonexistent", DatabaseConfig)
        assert exc_info.value.path == "nonexistent"

    def test_get_config_raises_for_nonexistent_key(self, manager_with_configs):
        """get_config raises ConfigNotFoundError for nonexistent key."""
        with pytest.raises(ConfigNotFoundError):
            manager_with_configs.get_config("database.nonexistent_key")

    def test_get_config_raises_validation_error_for_invalid_yaml(self, tmp_path):
        """get_config raises ConfigValidationError for invalid config."""
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        database_yaml = tmp_path / "database.yaml"
        database_yaml.write_text("host: localhost\nport: not_a_number\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)

        with pytest.raises(ConfigValidationError) as exc_info:
            manager.get_config("database", DatabaseConfig)

        assert exc_info.value.path == "database"

    def test_validation_error_message_carries_file_path_and_field(self, tmp_path):
        """A Pydantic validation error message includes the file path and the
        offending field name, so users can locate both the file and the bad key.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        database_yaml = tmp_path / "database.yaml"
        database_yaml.write_text("host: localhost\nport: not_a_number\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)

        with pytest.raises(ConfigValidationError) as exc_info:
            manager.get_config("database", DatabaseConfig)

        msg = str(exc_info.value)
        # Logical path and on-disk file path both present.
        assert "database" in msg
        assert str(database_yaml) in msg
        # Pydantic names the offending field directly.
        assert "port" in msg

    def test_validation_error_message_carries_extra_forbidden_field(self, tmp_path):
        """An extra-forbidden field error names the unexpected key and the file."""
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        database_yaml = tmp_path / "database.yaml"
        database_yaml.write_text(
            "host: localhost\nport: 5432\ntypo_field: oops\n", encoding="utf-8"
        )

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)

        with pytest.raises(ConfigValidationError) as exc_info:
            manager.get_config("database", DatabaseConfig)

        msg = str(exc_info.value)
        assert str(database_yaml) in msg
        # The unexpected key must be named.
        assert "typo_field" in msg

    def test_validation_error_message_carries_missing_field(self, tmp_path):
        """A missing-required-field error names the missing key and the file."""
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        database_yaml = tmp_path / "database.yaml"
        # host is required; omit it.
        database_yaml.write_text("port: 5432\n", encoding="utf-8")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)

        with pytest.raises(ConfigValidationError) as exc_info:
            manager.get_config("database", DatabaseConfig)

        msg = str(exc_info.value)
        assert str(database_yaml) in msg
        assert "host" in msg


class TestGetConfigFolderDetection:
    """Test folder detection in get_config."""

    def test_get_config_returns_folder_for_subfolder(self, manager_with_configs):
        """get_config returns GPConfigFolder for a subfolder path."""
        from gpconfig.manager import GPConfigFolder

        result = manager_with_configs.get_config("llm")
        assert isinstance(result, GPConfigFolder)
        assert result.path == "llm"

    def test_folder_from_manager_can_access_nested_config(self, manager_with_configs):
        """GPConfigFolder returned by manager can access nested configs."""
        folder = manager_with_configs.get_config("llm")
        config = folder.get_config("openai", LLMConfig)
        assert config.model == "gpt-4"


class TestLoadNameInjection:
    """_load_config injects the file stem as name before validation.

    Locked in by dev_docs/gpconfig-save-minimal-fields.md (proposal 2a),
    narrowed by dev_docs/gpconfig-narrow-name-injection.md (plan A) to
    required-name subclasses only:
    subclasses may redeclare `name` as required, but validation runs before
    the post-construction stem backfill — a YAML without a name key (which
    save() always produces, since name is metadata excluded from the dump)
    failed validation and was unloadable for such subclasses.
    """

    def test_loads_yaml_without_name_for_required_name_subclass(self, tmp_path: Path):
        """YAML without a name key loads for a required-name subclass.

        The stem is injected before construction, so validation passes and
        the injected name lands in fields_set exactly like an explicit YAML
        key (relevant for exclude_unset merge consumers).
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "dataloader.yaml").write_text("workers: 4\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)
        config = manager.get_config("dataloader", NamedWorkerConfig)

        assert config.name == "dataloader"
        assert config.workers == 4
        assert "name" in config.model_fields_set

    def test_explicit_name_in_yaml_is_overridden_by_stem(self, tmp_path: Path):
        """Existing semantics preserved: the file stem always wins.

        An explicit name key in the YAML is accepted at construction but the
        post-construction backfill still overwrites it with the stem — the
        file name is the single source of truth for name.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "dataloader.yaml").write_text("name: something-else\nworkers: 2\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)
        config = manager.get_config("dataloader", NamedWorkerConfig)

        assert config.name == "dataloader"
        assert config.workers == 2


class TestOptionalNamePayloadNeutrality:
    """Optional-name classes load with an untouched constructor payload.

    Locked in by dev_docs/gpconfig-narrow-name-injection.md (plan A): the
    pre-construction `name` injection is narrowed to subclasses that redeclare
    `name` as required. For optional-name classes `name` is loader-assigned
    metadata supplied after construction — the payload stays neutral so
    before-validators can gate runtime metadata keys.
    """

    def test_gated_config_loads_from_yaml_without_name(self, tmp_path: Path):
        """A before-validator rejecting `name` in the payload no longer fires.

        0.6.0 injected the stem into the payload, so this exact load raised
        ConfigValidationError with the injected `'name': '<stem>'` as the
        offending key — nobody hand-wrote it.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "gated.yaml").write_text("threshold: 0.75\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)
        config = manager.get_config("gated", GatedMetadataConfig)

        assert config.threshold == 0.75
        assert config.name == "gated"

    def test_optional_name_comes_only_from_backfill(self, tmp_path: Path):
        """Optional-name load: YAML keys plus loader metadata in fields_set.

        With injection narrowed, `name` reaches the model only via the
        post-construction backfill assignment — which Pydantic v2 still
        records in model_fields_set (exactly as 0.5.x did). The payload
        stays neutral; fields_set = YAML keys + loader's two metadata
        assignments.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "plain.yaml").write_text("host: localhost\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)
        config = manager.get_config("plain", DatabaseConfig)

        assert config.host == "localhost"
        assert config.name == "plain"
        assert config.model_fields_set == {"host", "name", "cfg_file_path"}

    def test_redeclared_optional_name_gets_backfill_only(self, tmp_path: Path):
        """A subclass redeclaring `name` with its own default is not injected.

        `is_required()` is False for a redeclared-optional `name`, so the
        payload stays neutral (stem arrives via the post-construction
        backfill) — guards the detection predicate against a future refactor
        that checks inheritance shape instead of requiredness.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "service.yaml").write_text("host: localhost\n")

        manager = GPConfigManager("testproject", cfg_folder=tmp_path)
        config = manager.get_config("service", OwnDefaultNameConfig)

        assert config.host == "localhost"
        assert config.name == "service"
