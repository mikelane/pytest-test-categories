"""Optional database library patching for DatabasePatchingBlocker.

This module handles patching and restoring optional database libraries
(psycopg2, psycopg, pymysql, pymongo, redis, sqlalchemy) that may or may
not be installed in the current environment.

Separating this code from the core sqlite3 patching in database.py reflects
that the two halves change for different reasons:
- Core sqlite3 logic changes when enforcement semantics change.
- Optional-library code changes when a new library needs support.

The public interface is one function, whose patches the caller restores:

    patch_optional_libraries(patches, blocker)

It does not import DatabasePatchingBlocker at runtime; the TYPE_CHECKING
guard prevents a circular import while preserving static-analysis support.

"""

from __future__ import annotations

from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_test_categories.adapters.database import DatabasePatchingBlocker
    from pytest_test_categories.adapters.patching import Patches


def patch_optional_libraries(patches: Patches, blocker: DatabasePatchingBlocker) -> None:
    """Attempt to patch each optional library. Skip libraries not installed.

    Args:
        patches: Records the replacements so that the blocker can restore them.
        blocker: The active DatabasePatchingBlocker that intercepts connections.

    """
    try:  # pragma: no cover
        import psycopg2  # noqa: PLC0415

        patches.install(psycopg2, 'connect', partial(_create_patched_generic_connect, blocker, 'psycopg2'))
    except ImportError:
        pass

    try:  # pragma: no cover
        import psycopg  # noqa: PLC0415

        patches.install(psycopg, 'connect', partial(_create_patched_generic_connect, blocker, 'psycopg'))
    except ImportError:
        pass

    try:  # pragma: no cover
        import pymysql  # noqa: PLC0415

        patches.install(pymysql, 'connect', partial(_create_patched_generic_connect, blocker, 'pymysql'))
    except ImportError:
        pass

    try:  # pragma: no cover
        import pymongo  # noqa: PLC0415

        patches.install(pymongo, 'MongoClient', partial(_create_patched_mongo_client, blocker))
    except ImportError:
        pass

    try:  # pragma: no cover
        import redis as redis_module  # noqa: PLC0415

        for name in ('Redis', 'StrictRedis'):
            create = partial(_create_patched_redis_class, blocker, f'redis.{name}')
            patches.install(redis_module, name, create)
    except ImportError:
        pass

    try:  # pragma: no cover
        import sqlalchemy  # noqa: PLC0415

        patches.install(sqlalchemy, 'create_engine', partial(_create_patched_sqlalchemy_engine, blocker))
    except ImportError:
        pass


def _create_patched_generic_connect(  # pragma: no cover
    blocker: DatabasePatchingBlocker,
    library: str,
    original_connect: Callable[..., Any],
) -> Callable[..., Any]:
    """Create a wrapper for generic connect functions.

    Args:
        blocker: The active DatabasePatchingBlocker.
        library: The database library name.
        original_connect: The original connect function.

    Returns:
        A wrapper function that checks permissions before delegating.

    """

    def patched_connect(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        connection_string = str(args[0]) if args else str(kwargs)

        if not blocker._do_check_connection_allowed(library, connection_string):  # noqa: SLF001
            blocker._do_on_violation(library, connection_string, blocker.current_test_nodeid)  # noqa: SLF001

        return original_connect(*args, **kwargs)

    return patched_connect


def _create_patched_mongo_client(  # pragma: no cover
    blocker: DatabasePatchingBlocker,
    original_client: type[Any],
) -> type[Any]:
    """Create a patched MongoDB client class.

    Args:
        blocker: The active DatabasePatchingBlocker.
        original_client: The original MongoClient class.

    Returns:
        A patched class that checks permissions before connecting.

    """

    class PatchedMongoClient(original_client):  # type: ignore[valid-type,misc]
        def __init__(self, host: str | None = None, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            connection_string = host or 'localhost'

            if not blocker._do_check_connection_allowed('pymongo', connection_string):  # noqa: SLF001
                blocker._do_on_violation('pymongo', connection_string, blocker.current_test_nodeid)  # noqa: SLF001

            super().__init__(host, *args, **kwargs)

    return PatchedMongoClient


def _create_patched_redis_class(  # pragma: no cover
    blocker: DatabasePatchingBlocker,
    library: str,
    original_class: type[Any],
) -> type[Any]:
    """Create a patched Redis client class.

    Args:
        blocker: The active DatabasePatchingBlocker.
        library: The library name (e.g., 'redis.Redis').
        original_class: The original Redis class.

    Returns:
        A patched class that checks permissions before connecting.

    """

    class PatchedRedis(original_class):  # type: ignore[valid-type,misc]
        def __init__(self, host: str = 'localhost', *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            connection_string = f'{host}:{kwargs.get("port", 6379)}'

            if not blocker._do_check_connection_allowed(library, connection_string):  # noqa: SLF001
                blocker._do_on_violation(library, connection_string, blocker.current_test_nodeid)  # noqa: SLF001

            super().__init__(host, *args, **kwargs)

    return PatchedRedis


def _create_patched_sqlalchemy_engine(  # pragma: no cover
    blocker: DatabasePatchingBlocker,
    original_create_engine: Callable[..., Any],
) -> Callable[..., Any]:
    """Create a wrapper for SQLAlchemy create_engine.

    Args:
        blocker: The active DatabasePatchingBlocker.
        original_create_engine: The original create_engine function.

    Returns:
        A wrapper function that checks permissions before creating engine.

    """

    def patched_create_engine(url: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        connection_string = str(url)

        if not blocker._do_check_connection_allowed('sqlalchemy', connection_string):  # noqa: SLF001
            blocker._do_on_violation('sqlalchemy', connection_string, blocker.current_test_nodeid)  # noqa: SLF001

        return original_create_engine(url, *args, **kwargs)

    return patched_create_engine
