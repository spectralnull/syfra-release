"""Pure planning over contracts and versioned, sanitized manifests. No strategy semantics here."""
from dataclasses import asdict, dataclass
import re
from typing import Callable

from .sources import ID, SECRET, canonical, digest


@dataclass(frozen=True)
class Check:
    id: str
    version: int
    capabilities: tuple
    effects: tuple
    requires: tuple
    seconds: int
    outputs: tuple
    axis: str = "technical"
    ttl: int = 86400
    direct: bool = False
    sources: tuple = ()
    after: tuple = ()
    artifacts: tuple = ()

    def describe(self):
        return asdict(self)


CHECKS: dict[str, tuple[Check, Callable]] = {}


def register(spec):
    def add(fn):
        if (spec.id in CHECKS or not ID.fullmatch(spec.id) or spec.version < 1 or not spec.outputs
                or spec.seconds <= 0 or spec.ttl < 0 or not (spec.capabilities or spec.effects)
                or any(not ID.fullmatch(a) for a in spec.artifacts)
                or (spec.after and (spec.ttl or not set(spec.after) <= CHECKS.keys()))
                or spec.axis not in ("technical", "quantitative", "economic", "operational")):
            raise ValueError("Verificador duplicado ou inválido")
        CHECKS[spec.id] = spec, fn
        return fn
    return add


def closure(seed, edges):
    seen = set(seed)
    todo = list(seed)
    while todo:
        for name in sorted(edges.get(todo.pop(), ())):
            if name not in seen:
                todo.append(name)
                seen.add(name)
    return sorted(seen)


def sanitize(value, depth=0):
    if isinstance(value, dict):
        return {k: sanitize(v, depth + 1) for k, v in value.items() if depth < 2 or not SECRET.search(k)}
    if isinstance(value, list):
        return [sanitize(item, depth + 1) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)https://(?:discord|discordapp)\.com/api/(?:v\d+/)?webhooks/\S+", "[redacted]", value)
        return re.sub(r"(?i)(?:bearer\s+|(?:api.?key|password|token|secret)\s*[:=]\s*)\S+", "[redacted]", value)
    return value


def validate(change):
    fields = {"schema", "kind", "base", "candidate", "declared", "protocol", "observations"}
    if (type(change) is not dict or change.keys() - fields or type(change.get("schema")) is not int
            or change["schema"] != 1 or change.get("kind") not in ("synthetic", "snapshot", "development")):
        raise ValueError("Versão ou tipo de mudança inválido")
    for side in ("base", "candidate"):
        if not isinstance(change.get(side), dict):
            raise ValueError("Revisão ausente")
        for name, row in change[side].items():
            if (not ID.fullmatch(name) or not isinstance(row, dict) or not row or row.keys() - {
                "compiled", "model", "data", "policy", "destination", "scope", "request", "contract",
                "interpreted", "evaluated", "published", "effects", "version", "review"
            }):
                raise ValueError("Componente ou campo de revisão inválido")
            if "request" in row and not isinstance(row["request"], str):
                raise ValueError("Texto inválido")
            if "review" in row and (not isinstance(row["review"], dict) or not row.get("version")):
                raise ValueError("Revisão operacional sem política ou versão")
            if not isinstance(row.get("compiled", {}), dict) or not isinstance(row.get("scope", {}), dict):
                raise ValueError("Perfil ou escopo inválido")
    declared = change.get("declared", {})
    if not isinstance(declared, dict) or not all(ID.fullmatch(x) for x in declared):
        raise ValueError("Declaração inválida")
    for values in [*declared.values(), *(r.get("effects", []) for s in ("base", "candidate") for r in change[s].values())]:
        if not isinstance(values, list) or not all(isinstance(v, str) and ID.fullmatch(v) for v in values):
            raise ValueError("Efeito inválido")
    if "protocol" in change and not isinstance(change["protocol"], dict):
        raise ValueError("Protocolo inválido")
    if "observations" in change and (not isinstance(change["observations"], list)
                                     or not all(isinstance(row, dict) for row in change["observations"])):
        raise ValueError("Observações inválidas")
    canonical(change)


def manifest(change, side):
    result = {}
    for name, row in change[side].items():
        effective = {k: v for k, v in row.items() if k != "request" or "compiled" not in row}
        result[name] = {"effective": digest(effective), "fields": {k: digest(v) for k, v in row.items()},
                        "scope": {k: digest(row["scope"][k]) for k in ("campaign", "account") if k in row.get("scope", {})}}
    return result


def same_inputs(doc, fresh):
    """For standalone snapshots validate all selected dependencies, ignoring unrelated edits."""
    scope = set(doc["impact"]) | {"validation"}
    for task in doc["tasks"]:
        scope.update(task.get("dependencies", ()))
    return (all(doc[k] == fresh[k] for k in ("reference", "files", "imports", "issues", "impact",
                                             "tasks", "quantitativeGaps", "protocol", "base", "candidate"))
            and all(doc["sources"].get(k) == fresh["sources"].get(k) for k in scope))


def plan(change, components, inventory, checks, history=(), now=0):
    validate(change)
    before, after = (manifest(change, side) for side in ("base", "candidate"))
    issues, gaps = list(inventory["issues"]), []
    reasons, differences = {}, {}
    dependencies = {n: set(c.get("consumes", {})) for n, c in components.items()}
    reverse = {n: set() for n in components}
    for name, c in components.items():
        for dependency, contract in c.get("consumes", {}).items():
            if components.get(dependency, {}).get("provides") != contract:
                issues.append(f"contrato incompatível: {name} <- {dependency} ({contract})")
    for spec in checks:
        for source in set(spec.sources) - components.keys():
            issues.append(f"dependência de verificador desconhecida: {spec.id}/{source}")
    for consumer, provider in inventory["imports"]:
        dependencies[consumer].add(provider)
    for consumer, deps in dependencies.items():
        for provider in deps:
            if provider in components:
                reverse[provider].add(consumer)

    def hit(name, reason):
        if name not in components:
            issues.append("registrar componente: " + name)
        else:
            reasons.setdefault(name, []).append(reason)

    effects = {k: set(c["effects"]) for k, c in components.items()}
    for name in sorted(before.keys() | after.keys()):
        left, right = before.get(name, {}), after.get(name, {})
        a, b = left.get("fields", {}), right.get("fields", {})
        differences[name] = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        for side in ("base", "candidate"):
            row = change[side].get(name, {})
            if name not in components:
                issues.append("registrar componente: " + name)
                continue
            effects[name].update(row.get("effects", ()))
            if "request" in row and "compiled" not in row:
                issues.append(f"pedido sem perfil efetivo: {name} ({side})")
            if "contract" in row and row["contract"] != components[name]["provides"]:
                issues.append(f"contrato desconhecido: {name} ({side})")
        if left.get("effective") != right.get("effective"):
            hit(name, "diferença efetiva: " + ", ".join(differences[name]))
    for name, extra in change.get("declared", {}).items():
        hit(name, "declaração")
        if name in effects:
            effects[name].update(extra)
    for path, diff in inventory["files"].items():
        if diff["component"]:
            hit(diff["component"], path)
    if ("protocol" in change or "observations" in change) and not reasons:
        for name in after:
            hit(name, "protocolo ou observações")
    if not reasons and ("protocol" in change or "observations" in change):
        issues.append("faltam componentes para a avaliação")
    direct = set(reasons)
    presenting = bool(direct) and all(effects[n] == {"visual"} for n in direct)
    queue = sorted(reasons)
    while queue:
        provider = queue.pop(0)
        for name in sorted(reverse[provider]):
            if name not in reasons:
                queue.append(name)
                hit(name, "consome " + provider)
    if presenting:
        for n in reasons.keys() - direct:
            effects[n] = {"visual"}
    # Code revisions can change the implementation of a consumer even when its
    # own settings are identical. Ask for a replay at each affected decision.
    code = {item["component"] for item in inventory["files"].values() if item["component"] in direct}
    changed_decisions = {name for name in closure(code, reverse) if "decision" in effects[name]}
    known_effects = {e for check in checks for e in check.effects}
    known_caps = {cap for check in checks for cap in check.capabilities}
    for name in reasons:
        for label in sorted(effects[name] - known_effects | (set(components[name]["capabilities"]) - known_caps)):
            issues.append(f"sem verificador: {name}/{label}")
    tasks = []
    for check in checks:
        matched = {}
        if check.axis == "economic" and "protocol" not in change:
            tasks.append(dict(check=check.id, axis=check.axis, version=check.version, subjects={},
                              action="skip", reason="sem hipótese econômica declarada"))
            continue
        targets = direct if check.direct else reasons
        if check.axis == "quantitative":
            targets = set(targets) | changed_decisions
        for name in sorted(targets):
            if presenting and name not in direct and "visual" not in check.effects:
                continue
            match = (set(check.capabilities) & set(components[name]["capabilities"])) | (set(check.effects) & effects[name])
            if match:
                matched[name] = sorted(match)
        task = dict(check=check.id, version=check.version, axis=check.axis, subjects=matched, seconds=check.seconds,
                    requires=check.requires, outputs=check.outputs)
        if check.after:
            task["after"] = check.after
        if check.artifacts:
            task["artifacts"] = check.artifacts
        tasks.append(task)
        if not matched:
            task.update(action="skip", reason="sem capacidade ou efeito atingido")
            continue
        needed = closure(set(matched) | set(check.sources), dependencies)
        fingerprints = {n: digest([components[n], inventory["sources"].get(n), sorted(dependencies[n]),
                                   before.get(n, {}).get("effective"), after.get(n, {}).get("effective")])
                        for n in needed if n in components}
        supplied = {"pair": matched.keys() <= before.keys() & after.keys(), **inventory["installed"]}
        missing = [req for req in check.requires if not (supplied.get(req) or change.get(req))]
        missing.extend(dep for dep in check.after if not any(
            t["check"] == dep and t.get("action") in ("run", "reuse") for t in tasks))
        if missing:
            task.update(action="pending", reason="falta " + ", ".join(missing))
            continue
        inputs = {k: change[k] for k in check.requires if k in change}
        changes = {k: v for k, v in inventory["files"].items() if v["component"] in needed}
        key = digest([changes, check.describe(), change["kind"], matched, fingerprints, inputs, inventory["installed"]["python"],
                      inventory.get("framework"), {k: inventory["installed"].get(k) for k in check.requires}])
        task.update(key=key, dependencies=fingerprints, action="run", reason="sem evidência")
        for saved in history:
            if saved["check"] != check.id or saved["subjects"] != matched:
                continue
            if saved["key"] != key:
                task["reason"] = "insumos, dependências ou versão mudaram"
                continue
            if saved["status"] != "pass":
                task["reason"] = "última verificação sem sucesso"
            elif not 0 <= now - saved["at"] < check.ttl:
                task["reason"] = "evidência expirada"
            else:
                task.update(action="reuse", reason="mesmos insumos e versão", evidence=saved["evidence"])
            break
    for name in sorted(direct | changed_decisions):
        paired = any(t["axis"] == "quantitative" and name in t["subjects"] for t in tasks)
        if "decision" in effects[name] and (name in changed_decisions or not paired):
            gaps.append(name)
    if "protocol" in change and not any(t["axis"] == "economic" and t["subjects"] for t in tasks):
        tasks.append(dict(check="protocol", axis="economic", action="pending", version=1, subjects={},
                          reason="hipótese sem adaptador econômico"))
    if reasons and all(t["action"] == "skip" for t in tasks):
        issues.append("sem verificadores aplicáveis")
    return {"schema": 1, "kind": change["kind"], "base": before, "candidate": after, "differences": differences,
            "reference": inventory["revision"], "referenceReport": inventory.get("referenceReport"), "files": inventory["files"], "withheld": inventory["withheld"],
            "sources": inventory["sources"], "imports": inventory["imports"], "installed": inventory["installed"], "impact": reasons,
            "issues": sorted(set(issues)), "quantitativeGaps": gaps, "tasks": tasks, "protocol": digest(change["protocol"]) if "protocol" in change else None}
