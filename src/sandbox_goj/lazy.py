"""Lazy compatibility objects; no runtime resources are created on import."""

import threading

_UNSET = object()


class Lazy:
    """Thread-safe lazy proxy that defers instantiation until first attribute/call access."""

    def __init__(self, factory):
        object.__setattr__(self, "_factory", factory)
        object.__setattr__(self, "_value", _UNSET)
        object.__setattr__(self, "_lock", threading.Lock())

    def _get(self):
        value = object.__getattribute__(self, "_value")
        if value is _UNSET:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                value = object.__getattribute__(self, "_value")
                if value is _UNSET:
                    value = object.__getattribute__(self, "_factory")()
                    object.__setattr__(self, "_value", value)
        return value

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __setattr__(self, name, value):
        setattr(self._get(), name, value)

    def __delattr__(self, name):
        delattr(self._get(), name)

    def __call__(self, *args, **kwargs):
        return self._get()(*args, **kwargs)

    def __bool__(self):
        return bool(self._get())

    def __repr__(self):
        value = object.__getattribute__(self, "_value")
        if value is _UNSET:
            return f"<Lazy uninitialized factory={object.__getattribute__(self, '_factory')!r}>"
        return repr(value)
