"""Plug launchd into the shared confirmation, scope, drain and restart protocol."""
from research.account_runtime import held
from research.power_services import Services as NativeServices, PowerError, LOCKS, TIMER, CATALOG
from . import jobs, launch


class Services(NativeServices):
    def __init__(self, base, live, runtime, paper_only=False):
        if (base, live, runtime) != (launch.STATE, launch.LIVE, launch.WORKER):
            raise PowerError("O diretório pertence a outra instalação.")
        super().__init__(base, live, runtime, paper_only)
        self.paper_only = paper_only

    def running(self):
        result = set()
        for name in self.units:
            info = launch.inspect(name)
            # Even a throttled KeepAlive worker must be unloaded during a confirmed power-off.
            persistent = self.units[name].role in ("control", "execution", "monitor", "timer")
            if launch.active(info) or (persistent and info is not None):
                result.add(name)
        return result

    def targets(self, selected, policies):
        plan = super().targets(selected, policies)
        if not self.paper_only and plan:
            # Power-on also brings back observers and both account workers, without arming an account.
            plan.update(name for name, unit in self.units.items() if unit.role in ("execution", "timer"))
        return plan

    def jobs(self):
        return jobs.running()

    def stop_jobs(self, pending):
        jobs.stop(pending)

    def validate(self, names, running):
        if not set(names) <= self.units.keys():
            raise PowerError("O serviço não pertence ao Syfra.")
        for name, unit in self.units.items():
            if unit.role in LOCKS:
                lock = unit.root / LOCKS[unit.role]
            elif unit.role == "execution":
                lock = unit.root / ("worker-bybit.lock" if unit.venue else "worker.lock")
                if name in names:
                    launch.check_execution(self.base, self.live, unit.venue)
            elif unit.role == "observe":
                lock = unit.root.with_suffix(".lock")
            else:
                continue
            if name not in running and held(lock):
                raise PowerError("Worker fora do launchd. Confira os serviços antes de prosseguir.")

    def stop(self, names):
        for name in sorted(names):
            launch.stop(name)
        # Wait for the locker, including children being reaped by launchd.
        if names:
            from research.power import wait_for
            wait_for(lambda: all(self.released(self.units[n]) for n in names), 35,
                     "Aguardando os processos anteriores liberarem as carteiras.")

    @staticmethod
    def released(unit):
        if unit.role in LOCKS:
            return not held(unit.root / LOCKS[unit.role])
        if unit.role == "execution":
            return not held(unit.root / ("worker-bybit.lock" if unit.venue else "worker.lock"))
        return unit.role != "observe" or not held(unit.root.with_suffix(".lock"))

    def start(self, name):
        unit = self.units[name]
        if unit.role in LOCKS:
            launch.controller(unit.root, unit.role)
        elif unit.role == "execution":
            launch.start_execution(self.base, self.live, unit.venue)
        elif name in (TIMER, CATALOG):
            launch.start(name, unit.role, ["execution.catalog", "--state-dir", self.live, "sync-due"])
        elif unit.role == "observe":
            launch.start(name, unit.role, ["execution.observe", "--binding", unit.root.stem, "--service"])
        else:
            raise PowerError("Serviço desconhecido.")
