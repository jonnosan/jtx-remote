"""The device-plugin registry. A plugin registers its class under a short device name; the CLI looks it up."""

_REGISTRY = {}


def register(name):
    """Class decorator: register a device plugin under `name` (e.g. `pyramid`)."""
    def deco(cls):
        cls.device_name = name
        _REGISTRY[name] = cls
        return cls
    return deco


def get(name):
    """The plugin class registered under `name`, or None."""
    return _REGISTRY.get(name)


def names():
    """All registered device names, sorted."""
    return sorted(_REGISTRY)
