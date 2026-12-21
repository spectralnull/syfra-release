"""Run in the offline motor process against the checkout selected by QUANTINSIGHT_ROOT."""
import ast
import importlib
from pathlib import Path
import runpy
import unittest

from validation.sources import QI, ROOT, WORKER


class QuantInsightRuntime(unittest.TestCase):
    def test_consumer_imports_resolve_inside_selected_source(self):
        # Include lazy imports (e.g. the BingX provider), without executing worker startup code.
        imports = {"quantinsight": set()}
        for folder in (ROOT / "research", ROOT / "research/sweep_validation", ROOT / "execution",
                       WORKER, WORKER / "factory", WORKER / "monitor", WORKER / "ops"):
            for path in folder.glob("*.py"):
                if path.name.startswith("test_") or path.resolve() != path:
                    continue
                for node in ast.walk(ast.parse(path.read_bytes())):
                    if isinstance(node, ast.ImportFrom) and not node.level and node.module:
                        if node.module.split(".")[0] == "quantinsight":
                            imports.setdefault(node.module, set()).update(a.name for a in node.names)
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name.startswith("quantinsight."):
                                imports.setdefault(alias.name, set())
        for module, names in sorted(imports.items()):
            with self.subTest(module=module):
                source = importlib.import_module(module)
                self.assertTrue(Path(source.__file__).resolve().is_relative_to(QI / "src/quantinsight"))
                for name in sorted(names):
                    if not hasattr(source, name):
                        importlib.import_module(f"{module}.{name}")

    def test_occ_batch_replay_and_native_ids(self):
        import occ_signal
        from quantinsight.strategies import build_builtin_strategy_registry

        example = runpy.run_path(str(QI / "scripts/occ_ema_example.py"))
        request, bars = example["fixture"]()
        batch = build_builtin_strategy_registry().run(request, bars)
        period = request.parameters["ema_period"]
        cut = occ_signal.warmup(period)
        replay = occ_signal.replay(request.context.instrument.symbol, period)
        self.assertFalse(replay.consume(bars.iloc[:cut], history_only=True)[1])
        self.assertEqual(replay.consume(bars.iloc[cut:])[1], batch.signals)
        self.assertTrue(batch.signals)
        self.assertEqual(list(example["algomaker_events"](request, bars)), [s.event_id for s in batch.signals])
