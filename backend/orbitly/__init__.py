from . import envfile as _envfile

_envfile.load()  # must run before the other modules read their settings
