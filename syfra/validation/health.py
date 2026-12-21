"""Bounded comparisons of sanitized diagnostic observations. No commands or state access."""
from .experiment import Unsupported
from .sources import ID, digest


def review_policy(policy):
    counts = {"cadence", "minimumIntervals", "persistence", "minimumOpportunities", "maximumLatency"}
    if (policy.keys() != counts | {"owner", "tolerance"}
            or any(type(policy[k]) is not int or policy[k] < 1 for k in counts)
            or type(policy["tolerance"]) not in (int, float) or policy["tolerance"] < 0
            or not isinstance(policy["owner"], str) or not ID.fullmatch(policy["owner"])):
        raise Unsupported("política de revisão incompleta ou inválida")


def assess(samples, policy=None, component=None, version=None):
    if not samples or len(samples) > 1000:
        raise Unsupported("sem observações ou limite de 1000 excedido")
    if policy is not None:
        review_policy(policy)
        if not component or not version:
            raise Unsupported("observações sem componente ou versão")
    findings, alerts = [], []
    covered, previous = 0, None
    streaks = {}
    for row in samples:
        if (not isinstance(row, dict) or type(row.get("at")) is not int
                or (previous is not None and row["at"] <= previous)
                or any(type(row.get(k)) is not bool for k in ("service", "data", "shift", "auditor"))
                or type(row.get("opportunities")) is not int or row["opportunities"] < 0):
            raise Unsupported("observações ausentes, inválidas, duplicadas ou fora de ordem")
        layers = []
        if policy:
            if row.get("component") != component or row.get("version") != version:
                raise Unsupported("observações de outra revisão")
            if previous is not None and row["at"] - previous != policy["cadence"]:
                layers.append("cadence")
                streaks = {}
        if not row["auditor"]:
            layers.append("audit")
        elif not row["service"]:
            layers.append("service")
        elif not row["data"]:
            layers.append("data")
        else:
            if policy:
                if type(row.get("latency")) not in (int, float) or row["latency"] < 0:
                    raise Unsupported("latência ausente ou inválida")
                if row["latency"] > policy["maximumLatency"]:
                    layers.append("latency")
            if row["shift"]:
                layers.append("distribution")
            if row["opportunities"] > 0:
                if policy and row["opportunities"] < policy["minimumOpportunities"]:
                    layers.append("frequency")
                for key in ("planned", "simulated", "actual", "expectedNet", "observedNet"):
                    if type(row.get(key)) not in (int, float):
                        raise Unsupported("medição incompleta")
                tolerance = policy["tolerance"] if policy else row.get("tolerance")
                if type(tolerance) not in (int, float) or tolerance < 0:
                    raise Unsupported("tolerância inválida")
                covered += 1
                if row["planned"] != row["simulated"]:
                    layers.append("decision")
                if row["simulated"] != row["actual"]:
                    layers.append("execution")
                if not layers and row["observedNet"] < row["expectedNet"] - tolerance:
                    layers.append("performance")
            else:
                layers.append("no-opportunity")
        previous = row["at"]
        if layers:
            findings.append({"at": previous, "layers": layers})
        streaks = {k: streaks.get(k, 0) + 1 for k in layers if k != "no-opportunity"}
        for layer, count in streaks.items():
            # A lost audit or broken cadence invalidates the observation immediately.
            threshold = policy["persistence"] if policy and layer not in ("audit", "cadence", "service") else 1
            if count == threshold:
                alerts.append(dict(layer=layer, at=previous, consecutive=count))
    minimum = policy["minimumIntervals"] if policy else 1
    outcome = "investigate" if alerts else "unobserved" if covered < minimum else "watch" if streaks else "observed"
    result = dict(outcome=outcome, intervals=len(samples), covered=covered, findings=findings,
                  alerts=alerts, consecutive=streaks, start=samples[0]["at"], end=previous,
                  action="Somente diagnóstico. Investigar a primeira camada divergente e preservar proteções.")
    if policy:
        result.update(review=policy, component=component, versionHash=digest(version),
                      nextReview=previous + policy["cadence"])
    return result
