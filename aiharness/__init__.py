"""ai-harness-kit."""
import importlib
import sys
import types


class _Lazy(types.ModuleType):
    """Stands in for a module until its first attribute is used, then imports the real one in its place.
    The network stack costs a third of start-up and most commands, every hook among them, never open a
    connection. (importlib.util.LazyLoader loads on the next `import` statement, so it does not help.)"""

    def _real(self) -> types.ModuleType:
        name = self.__dict__["__name__"]
        if sys.modules.get(name) is self:
            del sys.modules[name]
        return importlib.import_module(name)  # also rebinds the parent package's attribute

    def __getattr__(self, attr: str):
        return getattr(self._real(), attr)

    def __setattr__(self, attr: str, value) -> None:  # mock.patch through a held proxy must reach the real module
        setattr(self._real(), attr, value)

    def __delattr__(self, attr: str) -> None:
        delattr(self._real(), attr)


for _name in ("http.client", "urllib.request"):
    if _name not in sys.modules:
        _parent, _, _child = _name.rpartition(".")
        sys.modules[_name] = _Lazy(_name)
        setattr(importlib.import_module(_parent), _child, sys.modules[_name])
