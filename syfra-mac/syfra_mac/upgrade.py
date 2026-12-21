"""Make sure an update cannot silently stop supervision or restart trading."""
import os
import sys
from . import launch

env = launch.environment("control",launch.settings()["node"])
os.environ.update(env)
sys.path[:0] = env["PYTHONPATH"].split(os.pathsep)

from .power import Services
from research.power import inspect


def prepare():
    services = Services(launch.STATE, launch.LIVE, launch.WORKER)
    status = inspect(services)[0]
    if status["on"] or status["incomplete"] or services.jobs():
        raise SystemExit("Há serviços em atividade. Confira posições e ordens e use Desligar no Syfra antes de atualizar.")
    services.validate(set(), set())
    launch.stop("terminal")
    if services.running() or services.jobs():
        raise SystemExit("O estado mudou. Reabra o Syfra e confira os serviços.")
    for name in services.units:
        launch.stop(name)


if __name__ == "__main__":
    prepare()
