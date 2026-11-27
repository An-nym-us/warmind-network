"""Built-in modules. To add one, write the file and list its class here."""

from .home import HomeModule
from .patterns import PatternsModule
from .presence import PresenceModule
from .scheduler import SchedulerModule

BUILTIN_MODULES = [HomeModule, SchedulerModule, PresenceModule, PatternsModule]
