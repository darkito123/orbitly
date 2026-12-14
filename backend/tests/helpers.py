"""Older tests work as user 1. This wraps the db module so they do not have to repeat user_id=1.
Tests about accounts use the real `orbitly.db` and pass user ids on purpose."""

import functools

from orbitly import db as _db

_NEEDS_USER = {
    "add_exception", "update_exception", "list_exceptions", "delete_exception",
    "add_event", "update_event", "list_events", "delete_event",
    "add_series", "get_series", "update_series", "list_series", "delete_series",
    "add_skip", "remove_skip", "delete_all_user_data",
}


class _AsUserOne:
    def __getattr__(self, name):
        function = getattr(_db, name)
        if name not in _NEEDS_USER:
            return function

        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            kwargs.setdefault("user_id", 1)
            return function(*args, **kwargs)

        return wrapper


db = _AsUserOne()
