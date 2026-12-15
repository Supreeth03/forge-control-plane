"""A second FORGE process must refuse to start the engine on the same FORGE_HOME while the first is alive
(DBOS.launch would otherwise re-execute the first one's in-flight workflows), and must succeed once it exits."""
import subprocess
import sys
import textwrap

HOLD = textwrap.dedent("""
    import sys, time
    from forge.engine import lifecycle
    lifecycle._acquire_engine_lock(__import__('pathlib').Path(sys.argv[1]))
    print('held', flush=True)
    time.sleep(60)
""")
TRY = textwrap.dedent("""
    import sys
    from forge.engine import lifecycle
    try:
        lifecycle._acquire_engine_lock(__import__('pathlib').Path(sys.argv[1]))
        print('acquired')
    except lifecycle.EngineBusy:
        print('busy')
""")


def _try(home) -> str:
    return subprocess.run([sys.executable, "-c", TRY, str(home)], capture_output=True, text=True,
                          timeout=60).stdout.strip()


def test_second_engine_refused_while_first_alive(tmp_path):
    holder = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert _try(tmp_path) == "busy"
    finally:
        holder.kill()
        holder.wait()
    assert _try(tmp_path) == "acquired"          # a dead holder (crash) releases the lock


def test_same_process_reinit_is_fine(tmp_path, monkeypatch):
    from forge.engine import lifecycle
    monkeypatch.setattr(lifecycle, "_locks", {})
    lifecycle._acquire_engine_lock(tmp_path)
    lifecycle._acquire_engine_lock(tmp_path)    # idempotent within one process
    assert len(lifecycle._locks) == 1
    for fh in lifecycle._locks.values():
        fh.close()
