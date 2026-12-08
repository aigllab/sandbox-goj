"""懒加载代理对象；导入本模块不会创建任何运行时资源。"""

import threading

_UNSET = object()


class Lazy:
    """线程安全的懒加载代理，首次属性访问或调用时才实例化目标对象。

    使用双检锁保证多线程下工厂函数只执行一次；属性读写、调用、
    布尔求值与 repr 均转发到实例化后的对象。

    Args:
        factory: 无参工厂函数，返回被代理的对象（允许返回 None）。
    """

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
