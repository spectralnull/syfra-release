"""Run upstream offline fixtures against the extracted Mac runtime in a disposable home."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parents[1]
sys.path.append(str(HERE))
from tools.install import unpack

CASES = (
    "execution.tests.test_bingx_monitor_protection",
    "execution.tests.test_monitor_methods",
    "execution.tests.test_bingx_sweep_transport",
    "execution.tests.test_bingx_sweep_flow",
    "execution.tests.test_bingx_recovery",
    "execution.tests.test_engine.EngineTest.test_income_quota_does_not_expire_another_contract_or_replay_late_signals",
    "execution.tests.test_engine.EngineTest.test_income_quota_keeps_live_fills_and_external_target_then_recovers_once",
    "execution.tests.test_engine.EngineTest.test_income_quota_allows_timed_reduction_but_missing_fills_still_block",
    "execution.tests.test_research_activation.ResearchActivationTest.test_monitor_pause_and_resume_fence_only_new_entries_for_the_bound_research",
    "execution.tests.test_research_activation.ResearchActivationTest.test_bingx_review_and_first_order_use_protection_configured_before_authorization",
    "execution.tests.test_research_activation.ResearchActivationTest.test_stale_native_bingx_alternative_cannot_arm_new_saved_monitor_methods",
    "research.tests.test_account_runtime.AccountRuntime.test_monitor_protection_reaches_only_the_bound_bingx_controller",
    "ops.test_control.ControllerTest.test_pause_configure_resume_only_this_monitor_and_skip_old_receipts",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--syfra",type=Path,default=HERE.parent/"syfra")
    sources = parser.parse_args().syfra.resolve()
    with tempfile.TemporaryDirectory(prefix="Syfra fixtures ") as tmp:
        home = Path(tmp).resolve()
        root = home/"runtime"
        version = unpack(root)["engine"]["version"]
        for package in ("execution","research"):
            origin = sources/package/"tests"
            for file in origin.rglob("*.py"):
                if file.resolve() != file:
                    raise ValueError("Symlink em testes")
                target = root/"syfra"/file.relative_to(sources)
                target.parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(file,target)
        for path in ("factory/test_sma_research.py","monitor/test_sma_monitor.py","ops/test_control.py"):
            shutil.copyfile(sources.parent/"zustmme"/path,root/"zustmme"/path)
        state = home/"Library/Application Support/Syfra/state"
        (state/"live").mkdir(parents=True)
        paths = [str(root/p) for p in ("quantinsight-lite/src","syfra","zustmme",".")]
        # Optional, explicit third party Python dependency paths for an isolated development machine.
        extra = os.environ.get("SYFRA_TEST_DEPENDENCIES")
        if extra:
            paths.append(extra)
        env = dict(HOME=str(home), TMPDIR=str(home), PATH=os.pathsep.join((str(Path(sys.executable).parent),os.environ["PATH"])),
                   ALGOMAKER_PYTHON=sys.executable, SYFRA_HOME=str(home), SYFRA_EXECUTION_DIR=str(state/"live"),
                   SYFRA_STRATEGY_STATE_DIR=str(state), SYFRA_STRATEGY_RUNTIME_DIR=str(root/"zustmme"),
                   QUANTINSIGHT_ROOT=paths[0], PYTHONPATH=os.pathsep.join(paths), PYTHONNOUSERSITE="1",
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
        def run(cwd,*args):
            subprocess.run([sys.executable,"-B",*args],cwd=root/cwd,env=env,check=True)
        run("syfra","-c","from importlib.metadata import version; import quantinsight, mm_engine; "
            "assert quantinsight.__edition__ == 'lite' and version('mm-engine') == " + repr(version))
        run("zustmme/factory","-m","unittest","test_sma_research")
        run("zustmme/monitor","-m","unittest","test_sma_monitor")
        run("syfra","-m","unittest",*CASES)


if __name__ == "__main__":
    main()
