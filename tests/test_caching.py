"""Tests for GPConfigManager caching behaviour and invalidate_cache().

Covers Task 5 (finding 3.2):
- Key-path access now populates the cache.
- Repeated key access does not re-read disk (snapshot semantics).
- invalidate_cache() clears all / one / no-op / forces reload.
- The raw-dict cache path (no registered config class) also caches.
"""

import time
from pathlib import Path
from typing import ClassVar

import pytest

from gpconfig.config import GPConfig
from gpconfig.configurable import GPConfigurable
from gpconfig.manager import GPConfigManager


class ServiceConfig(GPConfig):
    """Test config with a registered cfg_class_name."""

    cfg_class_name: ClassVar[str] = "TestCachingServiceConfig"
    port: int = 8080
    host: str = "localhost"


class OtherConfig(GPConfig):
    """A second registered config to populate a second cache entry."""

    cfg_class_name: ClassVar[str] = "TestCachingOtherConfig"
    value: int = 1


class LateRegDomainConfig(GPConfig):
    """Config class registered only mid-test (simulates late registration)."""

    cfg_class_name: ClassVar[str] = "TestLateRegDomainConfig"
    host: str = "localhost"


class LateRegDomain(GPConfigurable):
    """Configurable built from LateRegDomainConfig (late-registration pair)."""

    def __init__(self, config: LateRegDomainConfig) -> None:
        super().__init__(config)
        self.host = config.host


@pytest.fixture(autouse=True)
def reset_registry():
    """Reset class-level registries before each test."""
    GPConfigManager.reset_registries()
    yield
    GPConfigManager.reset_registries()


def _make_cfg_folder(tmp_path: Path) -> Path:
    """Create a minimal cfg folder with global_env + svc.yaml."""
    (tmp_path / "global_env.yaml").write_text("version: 1.0\ndebug: true\n")
    (tmp_path / "svc.yaml").write_text("cfg_class_name: TestCachingServiceConfig\nport: 8080\nhost: localhost\n")
    (tmp_path / "other.yaml").write_text("cfg_class_name: TestCachingOtherConfig\nvalue: 1\n")
    return tmp_path


@pytest.fixture
def manager(tmp_path: Path) -> GPConfigManager:
    """Create a manager with registered classes and a populated cfg folder."""
    GPConfigManager.register_config_class(ServiceConfig)
    GPConfigManager.register_config_class(OtherConfig)
    return GPConfigManager("testproject", cfg_folder=_make_cfg_folder(tmp_path))


class TestKeyAccessCaches:
    """Part A: key-path access now populates the cache."""

    def test_key_access_populates_cache(self, manager):
        """Calling get_config with a key path caches the underlying object.

        After get_config('svc.port'), a subsequent full get_config('svc') must
        return the SAME cached object (object identity), proving the key access
        populated the cache.
        """
        # Key access first.
        port = manager.get_config("svc.port")
        assert port == 8080

        # Cache must now contain the svc file's entry.
        svc_key = str(manager.cfg_folder / "svc.yaml")
        assert svc_key in manager._config_cache

        # Full access returns the same cached object.
        full_config = manager.get_config("svc")
        assert isinstance(full_config, ServiceConfig)

        cached_obj = manager._config_cache[svc_key]
        assert full_config is cached_obj

    def test_repeated_key_access_does_not_reread_disk(self, manager, tmp_path):
        """Repeated key access hits the cache: a disk mutation is NOT seen.

        1. get_config('svc.port') -> 8080 (loads + caches).
        2. get_config('svc.port') again -> still 8080 (cache hit).
        3. Mutate the file on disk to 9999.
        4. get_config('svc.port') -> STILL 8080 (proves cache, not disk, was hit).
        """
        assert manager.get_config("svc.port") == 8080
        assert manager.get_config("svc.port") == 8080

        # Mutate the file on disk.
        svc_path = manager.cfg_folder / "svc.yaml"
        time.sleep(0.01)  # ensure mtime change on coarse-grained filesystems
        svc_path.write_text(
            "cfg_class_name: TestCachingServiceConfig\nport: 9999\nhost: localhost\n"
        )

        # Cache hit -> stale value returned.
        assert manager.get_config("svc.port") == 8080


class TestInvalidateCache:
    """Part B: invalidate_cache() public method."""

    def test_invalidate_no_args_clears_all(self, manager):
        """invalidate_cache() with no args clears the entire cache."""
        manager.get_config("svc")
        manager.get_config("other")
        assert len(manager._config_cache) >= 2

        manager.invalidate_cache()

        assert manager._config_cache == {}

    def test_invalidate_path_clears_one_entry(self, manager):
        """invalidate_cache(path) clears only that file's entry."""
        manager.get_config("svc")
        manager.get_config("other")
        svc_key = str(manager.cfg_folder / "svc.yaml")
        other_key = str(manager.cfg_folder / "other.yaml")
        assert svc_key in manager._config_cache
        assert other_key in manager._config_cache

        manager.invalidate_cache("svc")

        assert svc_key not in manager._config_cache
        assert other_key in manager._config_cache

    def test_invalidate_unknown_path_is_noop(self, manager):
        """invalidate_cache(unknown_path) does not raise and is a no-op."""
        manager.get_config("svc")
        before = dict(manager._config_cache)

        # Well-formed path that doesn't resolve to a file -> no-op, no raise.
        manager.invalidate_cache("does.not.exist")

        assert manager._config_cache == before

    def test_invalidate_forces_reload(self, manager, tmp_path):
        """After invalidate_cache(), the next get_config re-reads disk."""
        assert manager.get_config("svc.port") == 8080

        # Mutate on disk.
        svc_path = manager.cfg_folder / "svc.yaml"
        time.sleep(0.01)
        svc_path.write_text(
            "cfg_class_name: TestCachingServiceConfig\nport: 9999\nhost: localhost\n"
        )

        # Without invalidation, stale value is served.
        assert manager.get_config("svc.port") == 8080

        # After invalidation, the new value is read from disk.
        manager.invalidate_cache()
        assert manager.get_config("svc.port") == 9999


class TestDictCache:
    """Regression: a file with no registered class returns a dict that is cached."""

    def test_dict_is_cached(self, tmp_path):
        """A file without a registered config class returns a dict, also cached.

        Key access after a full (dict) access must hit the same cached dict,
        not re-read disk.
        """
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        # No cfg_class_name -> no registered class -> raw dict.
        (tmp_path / "raw.yaml").write_text("alpha: 1\nbeta:\n  gamma: 2\n")

        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        # Full access -> raw dict cached.
        full = mgr.get_config("raw")
        assert isinstance(full, dict)
        raw_key = str(mgr.cfg_folder / "raw.yaml")
        assert raw_key in mgr._config_cache
        assert mgr._config_cache[raw_key] is full

        # Key access resolves against the cached dict.
        gamma = mgr.get_config("raw.beta.gamma")
        assert gamma == 2

        # A subsequent full access returns the SAME cached dict object.
        assert mgr.get_config("raw") is full

    def test_dict_key_access_caches(self, tmp_path):
        """Key access on a dict-only file populates the cache (no re-read)."""
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "raw.yaml").write_text("alpha: 1\n")

        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        # Key access first.
        assert mgr.get_config("raw.alpha") == 1

        # Cache now populated with the dict.
        raw_key = str(mgr.cfg_folder / "raw.yaml")
        assert raw_key in mgr._config_cache
        assert isinstance(mgr._config_cache[raw_key], dict)

        # Mutate disk; cached value still served.
        time.sleep(0.01)
        (tmp_path / "raw.yaml").write_text("alpha: 999\n")
        assert mgr.get_config("raw.alpha") == 1


class TestPendingRegistration:
    """A file declaring cfg_class_name whose class is not registered (yet).

    The raw dict such a read degrades to is a timing-dependent pending
    state, not a final one: it must NOT enter the cache, so that a later
    register_config_class() (e.g. triggered by importing the library that
    owns the class) promotes the next read on the SAME manager to a
    GPConfig instance (see
    dev_docs/gpconfig-cached-raw-dict-before-class-registration.md).
    """

    def _make_cfg_folder(self, tmp_path: Path) -> Path:
        """Create a cfg folder with a domain yaml whose class is unregistered."""
        (tmp_path / "global_env.yaml").write_text("version: 1.0\n")
        (tmp_path / "domain.yaml").write_text(
            "cfg_class_name: TestLateRegDomainConfig\nhost: example.com\n"
        )
        # Object-style config: get_object's route needs configured_class_name
        # (keyed by the configurable class __name__, like all get_object yamls).
        (tmp_path / "gateway.yaml").write_text(
            "cfg_class_name: TestLateRegDomainConfig\n"
            "configured_class_name: LateRegDomain\n"
            "host: gateway.example.com\n"
        )
        # Falsy cfg_class_name can never auto-resolve; pure-data semantics.
        (tmp_path / "empty_cls.yaml").write_text('cfg_class_name: ""\nalpha: 1\n')
        return tmp_path

    def test_pending_dict_not_cached(self, tmp_path):
        """Reading before registration returns a dict that is NOT cached."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        value = mgr.get_config("domain")
        assert isinstance(value, dict)
        assert value["host"] == "example.com"

        domain_key = str(mgr.cfg_folder / "domain.yaml")
        assert domain_key not in mgr._config_cache

    def test_read_promotes_after_late_registration(self, tmp_path):
        """After register_config_class(), the same manager's next read promotes.

        Reproduces the reported defect: the pre-registration read must not
        freeze the raw dict, so the post-registration read returns a
        LateRegDomainConfig instance (as a fresh manager already would).
        """
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        first = mgr.get_config("domain")
        assert isinstance(first, dict)

        GPConfigManager.register_config_class(LateRegDomainConfig)

        second = mgr.get_config("domain")
        assert isinstance(second, LateRegDomainConfig)
        assert second.host == "example.com"

        # Normal snapshot caching resumes once promoted.
        domain_key = str(mgr.cfg_folder / "domain.yaml")
        assert mgr._config_cache[domain_key] is second
        assert mgr.get_config("domain") is second

    def test_explicit_config_cls_after_late_registration(self, tmp_path):
        """An explicit config_cls call also sees the promotion (issue step 3b)."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        assert isinstance(mgr.get_config("domain"), dict)
        GPConfigManager.register_config_class(LateRegDomainConfig)

        value = mgr.get_config("domain", config_cls=LateRegDomainConfig)
        assert isinstance(value, LateRegDomainConfig)
        assert value.host == "example.com"

    def test_key_path_access_pending_then_promotes(self, tmp_path):
        """Key-path reads follow the same rule: resolve while pending,
        promote (and cache the instance) once the class is registered."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        # Pending: key resolves against the raw dict, nothing cached.
        assert mgr.get_config("domain.host") == "example.com"
        domain_key = str(mgr.cfg_folder / "domain.yaml")
        assert domain_key not in mgr._config_cache

        GPConfigManager.register_config_class(LateRegDomainConfig)

        # Promoted: key resolves against the cached instance's dump.
        assert mgr.get_config("domain.host") == "example.com"
        assert isinstance(mgr._config_cache[domain_key], LateRegDomainConfig)

    def test_falsy_cfg_class_name_cached_as_pure_data(self, tmp_path):
        """A falsy cfg_class_name ('' / null) can never resolve to a class:
        the dict is a final state and caches like any pure-data dict."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        value = mgr.get_config("empty_cls")
        assert isinstance(value, dict)
        assert value["alpha"] == 1

        empty_key = str(mgr.cfg_folder / "empty_cls.yaml")
        assert empty_key in mgr._config_cache
        assert mgr.get_config("empty_cls") is value

    def test_get_object_promotes_after_late_registration(self, tmp_path):
        """The issue's downstream route (get_object) also self-heals: a
        pre-registration read leaves no cached dict, so once both classes
        are registered get_object constructs the configurable."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        # Pre-registration read through the same file degrades to a dict.
        assert isinstance(mgr.get_config("gateway"), dict)

        GPConfigManager.register_config_class(LateRegDomainConfig)
        GPConfigManager.register_configurable_class(LateRegDomain)

        obj = mgr.get_object("gateway")
        assert isinstance(obj, LateRegDomain)
        assert obj.host == "gateway.example.com"

    def test_never_registered_rereads_disk_each_call(self, tmp_path):
        """A class that is never registered keeps degrading to a dict without
        raising — and without caching: disk mutations are seen immediately
        (the one performance cost Solution A accepts)."""
        self._make_cfg_folder(tmp_path)
        mgr = GPConfigManager("testproject", cfg_folder=tmp_path)

        first = mgr.get_config("domain")
        assert isinstance(first, dict)
        assert first["host"] == "example.com"

        time.sleep(0.01)  # ensure mtime change on coarse-grained filesystems
        (mgr.cfg_folder / "domain.yaml").write_text(
            "cfg_class_name: TestLateRegDomainConfig\nhost: rotated.com\n"
        )

        second = mgr.get_config("domain")
        assert isinstance(second, dict)
        assert second["host"] == "rotated.com"
